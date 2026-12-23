"""Transcription API endpoints.

POST /v1/audio/transcriptions - Submit audio for transcription
GET /v1/audio/transcriptions/{job_id} - Get job status and results
GET /v1/audio/transcriptions - List jobs
GET /v1/audio/transcriptions/{job_id}/export/{format} - Export transcript
DELETE /v1/audio/transcriptions/{job_id} - Delete a completed/failed job

OpenAI Compatibility (M38):
The POST endpoint also supports OpenAI-style requests. Detection is based on the
`model` parameter - if it matches an OpenAI model ID (whisper-1, gpt-4o-transcribe, etc.),
the request is handled in OpenAI mode with synchronous response and OpenAI response formats.
"""

import json
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from dalston.catalog.aliases import resolve_alias
from dalston.common.audit import AuditService
from dalston.common.events import publish_job_cancel_requested, publish_job_created
from dalston.common.model_selection_keys import (
    MODEL_PARAM_ALIGN,
    MODEL_PARAM_DIARIZE,
    MODEL_PARAM_PII_DETECT,
    MODEL_PARAM_TRANSCRIBE,
)
from dalston.common.models import (
    JobStatus,
    validate_retention,
)
from dalston.common.timeouts import S3_PRESIGNED_URL_EXPIRY_SECONDS
from dalston.common.utils import (
    compute_duration_ms,
    compute_interval_union_ms,
    generate_display_name,
)
from dalston.config import Settings

# OpenAI compatibility imports (M38)
from dalston.gateway.api.v1.openai_audio import (
    OPENAI_MAX_FILE_SIZE,
    OpenAIEndpoint,
    attach_openai_rate_limit_headers,
    format_openai_response,
    is_openai_model,
    map_openai_loaded_model,
    map_openai_model,
    raise_openai_error,
    validate_openai_request,
)
from dalston.gateway.dependencies import (
    RateLimiter,
    check_request_rate_limit,
    get_audit_service,
    get_db,
    get_export_service,
    get_ingestion_service,
    get_jobs_service,
    get_principal,
    get_principal_with_job_rate_limit,
    get_rate_limiter,
    get_redis,
    get_security_manager,
    get_settings,
    get_storage_service,
)
from dalston.gateway.error_codes import Err
from dalston.gateway.models.responses import (
    AudioUrlResponse,
    JobCancelledResponse,
    JobCreatedResponse,
    JobListResponse,
    JobRenameRequest,
    JobResponse,
    JobSummary,
    PIIInfo,
    RetentionInfo,
    StageResponse,
)
from dalston.gateway.security.exceptions import ResourceNotFoundError
from dalston.gateway.security.manager import SecurityManager
from dalston.gateway.security.permissions import Permission
from dalston.gateway.security.principal import Principal
from dalston.gateway.services.export import ExportService
from dalston.gateway.services.ingestion import AudioIngestionService
from dalston.gateway.services.jobs import JobsService
from dalston.gateway.services.polling import wait_for_job_completion
from dalston.gateway.services.storage import StorageService

router = APIRouter(prefix="/audio/transcriptions", tags=["transcriptions"])

logger = structlog.get_logger()


def _build_retention_info(
    retention_days: int,
    *,
    purge_after: datetime | None = None,
    purged_at: datetime | None = None,
) -> RetentionInfo:
    """Map integer retention sentinel values to API retention payload."""
    if retention_days == 0:
        mode = "none"
        hours = None
    elif retention_days == -1:
        mode = "keep"
        hours = None
    else:
        mode = "auto_delete"
        hours = retention_days * 24

    return RetentionInfo(
        mode=mode,
        hours=hours,
        purge_after=purge_after,
        purged_at=purged_at,
    )


@router.post(
    "",
    response_model=None,
    summary="Create transcription job",
    description=(
        "Upload an audio file for transcription. Returns a job ID to poll for "
        "results (Dalston native), except in lite mode with retention=0 where "
        "the completed transcript is returned inline. OpenAI-compatible requests "
        "always return inline."
    ),
    responses={
        200: {"description": "Inline transcription result"},
        201: {"description": "Job created (Dalston native mode)"},
        400: {"description": "Invalid request"},
        401: {"description": "Invalid API key"},
        408: {"description": "Request timeout (OpenAI mode)"},
    },
)
async def create_transcription(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(get_principal_with_job_rate_limit)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    file: UploadFile | None = File(
        default=None, description="Audio file to transcribe"
    ),
    audio_url: Annotated[
        str | None,
        Form(
            description="URL to audio file (HTTPS, S3/GCS presigned URL, Google Drive, Dropbox)"
        ),
    ] = None,
    name: Annotated[
        str | None,
        Form(
            description="Optional display name for the job. Auto-generated from filename/URL if omitted."
        ),
    ] = None,
    model: Annotated[
        str,
        Form(
            description="Engine ID (e.g., faster-whisper-base) or OpenAI model (whisper-1, gpt-4o-transcribe)"
        ),
    ] = "auto",
    model_diarize: Annotated[
        str | None,
        Form(
            description="Optional model registry ID for diarization stage (stage must be diarize)"
        ),
    ] = None,
    model_align: Annotated[
        str | None,
        Form(
            description="Optional model registry ID for alignment stage (stage must be align)"
        ),
    ] = None,
    model_pii_detect: Annotated[
        str | None,
        Form(
            description="Optional model registry ID for PII detection stage (stage must be pii_detect)"
        ),
    ] = None,
    language: Annotated[
        str | None, Form(description="Language code or 'auto' for detection")
    ] = None,
    vocabulary: Annotated[
        str | None,
        Form(
            description='JSON array of terms to boost recognition (e.g., \'["Dalston", "FastAPI"]\'). Max 100 terms.',
        ),
    ] = None,
    # OpenAI-compatible parameters (M38)
    prompt: Annotated[
        str | None,
        Form(
            description="OpenAI: Vocabulary hints to guide transcription (max 224 tokens)"
        ),
    ] = None,
    known_speaker_names: Annotated[
        str | None,
        Form(
            description="OpenAI: JSON array of known speaker names (diarization models only)"
        ),
    ] = None,
    chunking_strategy: Annotated[
        str | None,
        Form(description="OpenAI: Chunking strategy object (JSON)"),
    ] = None,
    response_format: Annotated[
        str | None,
        Form(
            description="OpenAI: Output format (json, text, srt, verbose_json, vtt, diarized_json)"
        ),
    ] = None,
    temperature: Annotated[
        float | None,
        Form(description="OpenAI: Randomness 0.0-1.0", ge=0.0, le=1.0),
    ] = None,
    timestamp_granularities: Annotated[
        list[str] | None,
        Form(
            alias="timestamp_granularities[]",
            description="OpenAI: Timestamp granularities (word, segment) - requires verbose_json",
        ),
    ] = None,
    include: Annotated[
        list[str] | None,
        Form(
            alias="include[]",
            description="OpenAI: Optional include fields",
        ),
    ] = None,
    # Dalston native parameters
    speaker_detection: Annotated[
        str, Form(description="Speaker detection: 'none', 'diarize', 'per_channel'")
    ] = "none",
    num_speakers: Annotated[
        int | None, Form(description="Exact number of speakers", ge=1, le=32)
    ] = None,
    min_speakers: Annotated[
        int | None,
        Form(
            description="Minimum speakers for diarization auto-detection", ge=1, le=32
        ),
    ] = None,
    max_speakers: Annotated[
        int | None,
        Form(
            description="Maximum speakers for diarization auto-detection", ge=1, le=32
        ),
    ] = None,
    timestamps_granularity: Annotated[
        str, Form(description="Timestamp granularity: 'none', 'segment', 'word'")
    ] = "word",
    # PII Detection (M26)
    pii_detection: Annotated[
        bool,
        Form(description="Enable PII detection in transcript"),
    ] = False,
    pii_entity_types: Annotated[
        str | None,
        Form(
            description='JSON array of entity types to detect (e.g., \'["ssn","credit_card_number"]\')'
        ),
    ] = None,
    redact_pii_audio: Annotated[
        bool,
        Form(description="Generate redacted audio file with PII removed"),
    ] = False,
    pii_redaction_mode: Annotated[
        str,
        Form(description="Audio redaction mode: 'silence', 'beep'"),
    ] = "silence",
    # Retention: 0=transient, -1=permanent, N=days, None=server default
    retention: Annotated[
        int | None,
        Form(
            description="Retention in days: 0 (transient), -1 (permanent), 1-3650 (days), or omit for server default"
        ),
    ] = None,
    # Lite mode profile selection (M58). Ignored in distributed mode.
    lite_profile: Annotated[
        str,
        Form(
            description=(
                "Lite mode pipeline profile: 'core' (default), 'speaker', 'compliance'. "
                "Ignored when DALSTON_MODE=distributed."
            )
        ),
    ] = "core",
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings),
    jobs_service: JobsService = Depends(get_jobs_service),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
    audit_service: AuditService = Depends(get_audit_service),
    ingestion_service: AudioIngestionService = Depends(get_ingestion_service),
    export_service: ExportService = Depends(get_export_service),
    storage: StorageService = Depends(get_storage_service),
) -> JobCreatedResponse | JobResponse | Response | dict[str, Any]:
    """Create a new transcription job.

    Accepts either:
    - file: Direct file upload
    - audio_url: URL to audio file (HTTPS, Google Drive, Dropbox, S3/GCS presigned)

    **OpenAI Compatibility (M38):**
    If `model` is an OpenAI model ID (whisper-1, gpt-4o-transcribe, etc.), the request
    is handled in OpenAI mode: synchronous response with OpenAI response formats.

    **Dalston Native Mode:**
    Returns job ID immediately for async polling, except lite mode with
    ``retention=0`` which returns completed transcript inline.
    """
    security_manager.require_permission(principal, Permission.JOB_CREATE)

    # Detect OpenAI mode based on model parameter
    openai_mode = is_openai_model(model)
    openai_rate_headers = (
        getattr(request.state, "openai_rate_limit_headers", None)
        if openai_mode
        else None
    )
    parsed_known_speaker_names: list[str] | None = None
    parsed_chunking_strategy: dict[str, Any] | None = None

    # Handle OpenAI-specific validation and parameter mapping
    if openai_mode:
        # Default response_format to json for OpenAI mode
        if response_format is None:
            response_format = "json"

        if known_speaker_names:
            parsed_known_speaker_names_payload: Any = None
            try:
                parsed_known_speaker_names_payload = json.loads(known_speaker_names)
            except json.JSONDecodeError as e:
                raise_openai_error(
                    400,
                    f"Invalid known_speaker_names JSON: {e}",
                    param="known_speaker_names",
                    code="invalid_request",
                )

            if not isinstance(parsed_known_speaker_names_payload, list) or not all(
                isinstance(name, str) and name.strip()
                for name in parsed_known_speaker_names_payload
            ):
                raise_openai_error(
                    400,
                    "known_speaker_names must be a JSON array of non-empty strings",
                    param="known_speaker_names",
                    code="invalid_request",
                )
            parsed_known_speaker_names = [
                name.strip() for name in parsed_known_speaker_names_payload
            ]

        if chunking_strategy:
            try:
                parsed_chunking_strategy = json.loads(chunking_strategy)
            except json.JSONDecodeError as e:
                raise_openai_error(
                    400,
                    f"Invalid chunking_strategy JSON: {e}",
                    param="chunking_strategy",
                    code="invalid_request",
                )
            if not isinstance(parsed_chunking_strategy, dict):
                raise_openai_error(
                    400,
                    "chunking_strategy must be a JSON object",
                    param="chunking_strategy",
                    code="invalid_request",
                )

        # Validate OpenAI request parameters
        validate_openai_request(
            model,
            response_format,
            timestamp_granularities,
            endpoint=OpenAIEndpoint.TRANSCRIPTIONS,
            prompt=prompt,
            known_speaker_names=parsed_known_speaker_names,
            chunking_strategy=parsed_chunking_strategy,
            include=include,
        )

    # Ingest audio (validates input, downloads from URL if needed, probes metadata)
    try:
        ingested = await ingestion_service.ingest(
            file=file,
            url=audio_url,
            max_bytes=OPENAI_MAX_FILE_SIZE if openai_mode else None,
        )
    except HTTPException as e:
        if openai_mode:
            detail = str(e.detail)
            error_code = (
                "file_too_large"
                if "too large" in detail.lower()
                else "invalid_file_format"
            )
            raise_openai_error(
                e.status_code,
                detail,
                param="file",
                code=error_code,
            )
        raise

    # Enforce OpenAI 25MB file size limit
    if openai_mode and len(ingested.content) > OPENAI_MAX_FILE_SIZE:
        raise_openai_error(
            400,
            Err.OPENAI_FILE_TOO_LARGE.format(
                size_mb=len(ingested.content) / 1024 / 1024
            ),
            param="file",
            code="file_too_large",
        )

    # Validate per_channel mode requires stereo audio
    if speaker_detection == "per_channel" and ingested.metadata.channels < 2:
        if openai_mode:
            raise_openai_error(
                400,
                Err.OPENAI_PER_CHANNEL_REQUIRES_STEREO.format(
                    channels=ingested.metadata.channels
                ),
                param="file",
                code="invalid_audio_channels",
            )
        raise HTTPException(
            status_code=400,
            detail=Err.PER_CHANNEL_REQUIRES_STEREO.format(
                channels=ingested.metadata.channels
            ),
        )

    # Build parameters
    if openai_mode:
        # OpenAI mode: map OpenAI model alias to configured engine_id engine.
        parameters: dict = {
            "language": language or "auto",
            MODEL_PARAM_TRANSCRIBE: map_openai_model(model),
            "timestamps_granularity": "word"
            if timestamp_granularities and "word" in timestamp_granularities
            else "segment",
        }
        loaded_model_id = map_openai_loaded_model(model)
        if loaded_model_id:
            parameters[MODEL_PARAM_TRANSCRIBE] = loaded_model_id
        # Preserve OpenAI free-text prompt semantics end-to-end.
        if prompt:
            parameters["prompt"] = prompt
        if parsed_known_speaker_names:
            parameters["known_speaker_names"] = parsed_known_speaker_names
        if parsed_chunking_strategy is not None:
            parameters["chunking_strategy"] = parsed_chunking_strategy
        if include and "item.input_audio_transcription.logprobs" in include:
            parameters["include_transcription_logprobs"] = True
        if temperature is not None:
            parameters["temperature"] = temperature
    else:
        # Dalston native mode
        # If model is "auto", let orchestrator select engine based on capabilities
        # Otherwise, pass the engine ID directly
        parameters = {
            "language": language or "auto",
            "speaker_detection": speaker_detection,
            "num_speakers": num_speakers,
            "min_speakers": min_speakers,
            "max_speakers": max_speakers,
            "timestamps_granularity": timestamps_granularity,
        }
        # Short names ("whisper-large-v3", "fast") become canonical ids here,
        # so jobs and tasks only ever store ids.
        if model.lower() != "auto":
            parameters[MODEL_PARAM_TRANSCRIBE] = resolve_alias(model)

        # Stage-specific model overrides (M55)
        if model_diarize and model_diarize.strip():
            parameters[MODEL_PARAM_DIARIZE] = resolve_alias(model_diarize)
        if model_align and model_align.strip():
            parameters[MODEL_PARAM_ALIGN] = resolve_alias(model_align)
        if model_pii_detect and model_pii_detect.strip():
            parameters[MODEL_PARAM_PII_DETECT] = resolve_alias(model_pii_detect)
    # Parse and validate vocabulary (Dalston native mode only)
    if not openai_mode and vocabulary is not None:
        try:
            parsed_vocabulary = json.loads(vocabulary)
            if not isinstance(parsed_vocabulary, list):
                raise HTTPException(
                    status_code=400,
                    detail=Err.VOCABULARY_MUST_BE_ARRAY,
                )
            if len(parsed_vocabulary) > 100:
                raise HTTPException(
                    status_code=400,
                    detail=Err.VOCABULARY_EXCEED_LIMIT,
                )
            # Validate all items are strings
            for term in parsed_vocabulary:
                if not isinstance(term, str):
                    raise HTTPException(
                        status_code=400,
                        detail=Err.VOCABULARY_MUST_BE_STRINGS,
                    )
            parameters["vocabulary"] = parsed_vocabulary
        except json.JSONDecodeError as e:
            raise HTTPException(
                status_code=400,
                detail=Err.VOCABULARY_INVALID_JSON.format(error=e),
            ) from e

    # Apply server default retention if not specified
    if retention is None:
        retention = settings.retention_default_days

    # Validate retention parameter (0=transient, -1=permanent, 1-3650=days)
    try:
        validate_retention(retention)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # PII detection parameters (M26)
    if pii_detection:
        parameters["pii_detection"] = True
        if pii_entity_types:
            try:
                parsed_entity_types = json.loads(pii_entity_types)
                if isinstance(parsed_entity_types, list):
                    parameters["pii_entity_types"] = parsed_entity_types
            except json.JSONDecodeError:
                # If it's not JSON, treat as comma-separated
                parameters["pii_entity_types"] = [
                    t.strip() for t in pii_entity_types.split(",")
                ]
        if redact_pii_audio:
            parameters["redact_pii_audio"] = True
            parameters["pii_redaction_mode"] = pii_redaction_mode

    # Lite mode: validate profile and parameters before any I/O (M58).
    # This is the fail-fast guardrail — unsupported features return actionable
    # errors before a job record is written to the database.
    # Imports are deferred to avoid loading the lite subsystem in distributed-mode
    # processes, where these modules are never needed.
    if settings.runtime_mode == "lite":
        from dalston.orchestrator.lite_capabilities import (
            LitePrerequisiteMissingError,
            LiteProfileNotFoundError,
            LiteUnsupportedFeatureError,
            check_prerequisites,
            resolve_profile,
            validate_request,
        )
        from dalston.orchestrator.lite_models import (
            LITE_TRANSCRIBE_ENGINE_ID,
            LiteModelNotAvailableError,
            resolve_lite_transcribe_model,
        )

        try:
            cap = resolve_profile(lite_profile)
        except LiteProfileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        real_transcribe = settings.lite_transcribe_backend == "real"
        # The engine's packages are only checked here when the engine runs
        # in this interpreter. With DALSTON_LITE_VENV_PYTHON set they live
        # in another environment that this process cannot inspect.
        missing = check_prerequisites(
            cap.profile,
            real_transcribe=real_transcribe and not settings.lite_venv_python,
        )
        if missing:
            raise HTTPException(
                status_code=422,
                detail=LitePrerequisiteMissingError(cap.profile, missing).to_dict(),
            )

        try:
            validate_request(cap.profile, parameters)
        except LiteUnsupportedFeatureError as exc:
            raise HTTPException(
                status_code=422,
                detail=exc.to_dict(),
            ) from exc

        if real_transcribe:
            try:
                resolve_lite_transcribe_model(
                    parameters.get(MODEL_PARAM_TRANSCRIBE),
                    default=settings.default_model,
                    engine_id=LITE_TRANSCRIBE_ENGINE_ID,
                )
            except LiteModelNotAvailableError as exc:
                raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

    # Generate display name: user-provided name > filename > URL segment > "Untitled"
    display_name = (
        name.strip()[:255]
        if name and name.strip()
        else generate_display_name(
            filename=ingested.filename,
            url=audio_url,
        )
    )

    request_id = getattr(request.state, "request_id", None)

    # Lite + transient retention: run fully in-process and return inline result.
    # No audio/job persistence is performed in this branch.
    if settings.runtime_mode == "lite" and retention == 0:
        from dalston.orchestrator.lite_capabilities import LitePrerequisiteMissingError
        from dalston.orchestrator.lite_main import build_pipeline

        job_id = uuid4()
        started_at = datetime.now(UTC)
        completed_at: datetime

        try:
            pipeline = build_pipeline(profile=lite_profile, retention_days=retention)
            result = await pipeline.run_job(
                ingested.content,
                job_id=str(job_id),
                parameters=parameters,
            )
            completed_at = datetime.now(UTC)
        except LitePrerequisiteMissingError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        except Exception as e:
            logger.error(
                "lite_transcription_failed",
                job_id=str(job_id),
                error=str(e),
                engine_stderr=getattr(e, "stderr", None),
            )
            if openai_mode:
                raise_openai_error(
                    500,
                    Err.TRANSCRIPTION_FAILED.format(error=str(e)),
                    error_type="server_error",
                    code="processing_failed",
                )
            raise HTTPException(
                status_code=500,
                detail=Err.LITE_TRANSCRIPTION_FAILED.format(error=e),
            ) from e

        transcript = result.get("transcript")
        if not isinstance(transcript, dict):
            raise HTTPException(
                status_code=500,
                detail=Err.TRANSCRIPT_LOAD_FAILED,
            )

        if openai_mode:
            payload = format_openai_response(
                transcript,
                response_format,
                timestamp_granularities,
                export_service,
                model=model,
            )
            attach_openai_rate_limit_headers(payload, response, openai_rate_headers)
            return payload

        pii_enabled = bool(parameters.get("pii_detection"))
        pii_meta = transcript.get("pii_metadata") or {}
        model_for_response = parameters.get(MODEL_PARAM_TRANSCRIBE)

        response.status_code = 200
        return JobResponse(
            id=job_id,
            status=JobStatus.COMPLETED,
            display_name=display_name,
            created_at=started_at,
            started_at=started_at,
            completed_at=completed_at,
            model=model_for_response,
            text=transcript.get("text"),
            words=transcript.get("words"),
            segments=transcript.get("segments"),
            speakers=transcript.get("speakers"),
            retention=_build_retention_info(0),
            redacted_text=transcript.get("redacted_text"),
            entities=transcript.get("pii_entities"),
            pii=(
                PIIInfo(
                    enabled=pii_enabled or bool(pii_meta),
                    entities_detected=pii_meta.get(
                        "entities_detected", len(transcript.get("pii_entities", []))
                    ),
                    entity_summary=pii_meta.get("entity_count_by_type"),
                    redacted_audio_available=(
                        pii_meta.get("redacted_audio_artifact_id") is not None
                        or pii_meta.get("redacted_audio_uri") is not None
                    ),
                )
                if pii_meta or pii_enabled
                else None
            ),
            audio_duration_seconds=ingested.metadata.duration,
            result_language_code=(
                transcript.get("metadata", {}).get("language")
                or transcript.get("language_code")
            ),
            result_word_count=len(transcript.get("words") or []),
            result_segment_count=len(transcript.get("segments") or []),
            result_speaker_count=len(transcript.get("speakers") or []),
            result_character_count=(
                len(transcript.get("text")) if transcript.get("text") else None
            ),
        )

    # Generate job ID upfront so we can upload to the correct artifact path.
    job_id = uuid4()

    # Upload audio to configured artifact backend (S3 in distributed, file in lite).
    audio_uri = await storage.upload_audio(
        job_id=job_id,
        file_content=ingested.content,
        filename=ingested.filename,
    )

    # Parse PII entity types for dedicated column
    pii_entity_types_list: list[str] | None = None
    if pii_detection and pii_entity_types:
        pii_entity_types_list = parameters.get("pii_entity_types")

    # Create job in database
    job = await jobs_service.create_job(
        db=db,
        job_id=job_id,
        tenant_id=principal.tenant_id,
        audio_uri=audio_uri,
        parameters=parameters,
        audio_format=ingested.metadata.format,
        audio_duration=ingested.metadata.duration,
        audio_sample_rate=ingested.metadata.sample_rate,
        audio_channels=ingested.metadata.channels,
        audio_bit_depth=ingested.metadata.bit_depth,
        # Retention
        retention=retention,
        display_name=display_name,
        # PII fields (M26)
        pii_detection_enabled=pii_detection,
        pii_entity_types=pii_entity_types_list,
        pii_redact_audio=redact_pii_audio,
        pii_redaction_mode=pii_redaction_mode if redact_pii_audio else None,
        # Ownership tracking (M45)
        created_by_key_id=principal.id,
    )

    await audit_service.log_job_created(
        job_id=job.id,
        tenant_id=principal.tenant_id,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        correlation_id=request_id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    # Lite mode runs the scoped pipeline inline (no Redis/orchestrator dependency).
    if settings.runtime_mode == "lite":
        from dalston.orchestrator.lite_capabilities import LitePrerequisiteMissingError
        from dalston.orchestrator.lite_main import build_pipeline

        try:
            job.status = JobStatus.RUNNING.value
            job.started_at = datetime.now(UTC)
            await db.commit()

            pipeline = build_pipeline(
                profile=lite_profile,
                retention_days=retention,
            )
            await pipeline.run_job(
                ingested.content,
                job_id=str(job.id),
                parameters=parameters,
            )

            job.status = JobStatus.COMPLETED.value
            job.completed_at = datetime.now(UTC)
            await db.commit()
            await db.refresh(job)
        except LitePrerequisiteMissingError as exc:
            job.status = JobStatus.FAILED.value
            job.error = str(exc)
            job.completed_at = datetime.now(UTC)
            await db.commit()
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        except Exception as e:
            logger.error(
                "lite_transcription_failed",
                job_id=str(job.id),
                error=str(e),
                engine_stderr=getattr(e, "stderr", None),
            )
            job.status = JobStatus.FAILED.value
            job.error = str(e)
            job.completed_at = datetime.now(UTC)
            await db.commit()
            await db.refresh(job)
            if openai_mode:
                raise_openai_error(
                    500,
                    Err.TRANSCRIPTION_FAILED.format(error=job.error or "Unknown error"),
                    error_type="server_error",
                    code="processing_failed",
                )
            raise HTTPException(
                status_code=500,
                detail=Err.LITE_TRANSCRIPTION_FAILED.format(error=e),
            ) from e

        if not openai_mode:
            response.status_code = 201
            return JobCreatedResponse(
                id=job.id,
                status=JobStatus(job.status),
                display_name=job.display_name,
                created_at=job.created_at,
            )

        transcript = await storage.get_transcript(job.id)
        if transcript is None:
            raise_openai_error(
                500,
                Err.TRANSCRIPT_LOAD_FAILED,
                error_type="server_error",
                code="processing_failed",
            )
        payload = format_openai_response(
            transcript,
            response_format,
            timestamp_granularities,
            export_service,
            model=model,
        )
        attach_openai_rate_limit_headers(payload, response, openai_rate_headers)
        return payload

    # Publish event for orchestrator (include request_id for correlation)
    structlog.contextvars.bind_contextvars(job_id=str(job.id))
    await publish_job_created(redis, job.id, request_id=request_id)

    # Track concurrent job for rate limiting
    await rate_limiter.increment_concurrent_jobs(principal.tenant_id)

    # For Dalston native mode, return job ID immediately
    if not openai_mode:
        response.status_code = 201
        return JobCreatedResponse(
            id=job.id,
            status=JobStatus(job.status),
            display_name=job.display_name,
            created_at=job.created_at,
        )

    # OpenAI mode: wait for completion and return result
    result = await wait_for_job_completion(db, job)

    if result.completed:
        transcript = await storage.get_transcript(job.id)
        payload = format_openai_response(
            transcript,
            response_format,
            timestamp_granularities,
            export_service,
            model=model,
        )
        attach_openai_rate_limit_headers(payload, response, openai_rate_headers)
        return payload

    if result.failed:
        raise_openai_error(
            500,
            Err.TRANSCRIPTION_FAILED.format(error=job.error or "Unknown error"),
            error_type="server_error",
            code="processing_failed",
        )

    if result.cancelled:
        raise_openai_error(
            400,
            Err.TRANSCRIPTION_CANCELLED,
            code="cancelled",
        )

    # Timeout
    raise_openai_error(
        408,
        Err.OPENAI_TRANSCRIPTION_TIMEOUT,
        error_type="timeout_error",
        code="timeout",
    )


@router.get(
    "/{job_id}",
    response_model=JobResponse,
    summary="Get transcription job",
    description="Get the status and results of a transcription job.",
)
async def get_transcription(
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
    storage: StorageService = Depends(get_storage_service),
) -> JobResponse:
    """Get job status and transcript if complete.

    1. Fetch job from PostgreSQL with tasks
    2. Build stages array from tasks
    3. If completed, fetch transcript from S3
    4. Return job with transcript data and stages
    """
    job = await jobs_service.get_job_with_tasks_authorized(
        db, job_id, principal, security_manager
    )

    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Build stages array from tasks (if any)
    stages = None
    total_wait_ms = None
    if job.tasks:
        sorted_tasks = jobs_service._topological_sort_tasks(list(job.tasks))
        stages = [
            StageResponse(
                stage=task.stage,
                task_id=task.id,
                engine_id=task.engine_id,
                status=task.status,
                required=task.required,
                ready_at=task.ready_at,
                started_at=task.started_at,
                completed_at=task.completed_at,
                wait_ms=compute_duration_ms(task.ready_at, task.started_at),
                duration_ms=compute_duration_ms(task.started_at, task.completed_at),
                retries=task.retries if task.retries > 0 else None,
                error=task.error,
            )
            for task in sorted_tasks
        ]
        total_wait_ms = compute_interval_union_ms(
            (task.ready_at, task.started_at) for task in sorted_tasks
        )

    retention_info = _build_retention_info(
        job.retention if job.retention is not None else 30,
        purge_after=job.purge_after,
        purged_at=job.purged_at,
    )

    # Extract model from parameters (set when user specifies a model)
    model = None
    if job.parameters:
        model = job.parameters.get(MODEL_PARAM_TRANSCRIBE)

    # Build response
    response = JobResponse(
        id=job.id,
        status=JobStatus(job.status),
        display_name=job.display_name,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        model=model,
        error=job.error,
        stages=stages,
        total_wait_ms=total_wait_ms,
        retention=retention_info,
        # Result stats (populated on job completion)
        audio_duration_seconds=job.audio_duration,
        result_language_code=job.result_language_code,
        result_word_count=job.result_word_count,
        result_segment_count=job.result_segment_count,
        result_speaker_count=job.result_speaker_count,
        result_character_count=job.result_character_count,
    )

    # If completed, fetch transcript from S3
    if job.status == JobStatus.COMPLETED.value:
        transcript = await storage.get_transcript(job.id)

        if transcript:
            response.language_code = transcript.get("metadata", {}).get("language")
            response.languages = transcript.get("metadata", {}).get("languages")
            response.text = transcript.get("text")
            response.words = transcript.get("words")
            response.segments = transcript.get("segments")
            response.speakers = transcript.get("speakers")
            # PII data (M26)
            response.redacted_text = transcript.get("redacted_text")
            response.entities = transcript.get("pii_entities")
            pii_enabled = bool(job.parameters and job.parameters.get("pii_detection"))
            pii_meta = transcript.get("pii_metadata") or {}
            if pii_meta or pii_enabled:
                response.pii = PIIInfo(
                    enabled=pii_enabled or bool(pii_meta),
                    entities_detected=pii_meta.get(
                        "entities_detected", len(response.entities or [])
                    ),
                    entity_summary=pii_meta.get("entity_count_by_type"),
                    redacted_audio_available=(
                        pii_meta.get("redacted_audio_artifact_id") is not None
                        or pii_meta.get("redacted_audio_uri") is not None
                    ),
                )

    return response


@router.get(
    "",
    response_model=JobListResponse,
    summary="List transcription jobs",
    description="List transcription jobs with cursor-based pagination and optional status filter.",
)
async def list_transcriptions(
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    limit: Annotated[int, Query(ge=1, le=100, description="Max results")] = 20,
    cursor: Annotated[
        str | None, Query(description="Pagination cursor from previous response")
    ] = None,
    status: Annotated[JobStatus | None, Query(description="Filter by status")] = None,
    since: Annotated[
        datetime | None,
        Query(
            description="Only return jobs created at or after this ISO 8601 timestamp"
        ),
    ] = None,
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
) -> JobListResponse:
    """List jobs for the current tenant with cursor-based pagination."""
    try:
        jobs, has_more = await jobs_service.list_jobs_authorized(
            db=db,
            principal=principal,
            security_manager=security_manager,
            limit=limit,
            cursor=cursor,
            status=status,
            since=since,
        )
    except ValueError as e:
        if "cursor" in str(e).lower():
            raise HTTPException(
                status_code=400, detail=Err.INVALID_CURSOR_FORMAT
            ) from None
        raise

    # Compute next cursor from last job
    next_cursor = (
        jobs_service.encode_job_cursor(jobs[-1]) if jobs and has_more else None
    )

    # Batch-fetch pipeline timings (union of task intervals — same math as
    # the control plane's queue board, so parallel waits don't double-count).
    timings = await jobs_service.compute_job_timings(db, [j.id for j in jobs])

    return JobListResponse(
        jobs=[
            JobSummary(
                id=job.id,
                status=JobStatus(job.status),
                display_name=job.display_name,
                created_at=job.created_at,
                started_at=job.started_at,
                completed_at=job.completed_at,
                audio_duration_seconds=job.audio_duration,
                result_language_code=job.result_language_code,
                result_word_count=job.result_word_count,
                result_segment_count=job.result_segment_count,
                result_speaker_count=job.result_speaker_count,
                wait_ms=timings.get(job.id, (None, None))[0],
                processing_ms=timings.get(job.id, (None, None))[1],
            )
            for job in jobs
        ],
        cursor=next_cursor,
        has_more=has_more,
    )


@router.patch(
    "/{job_id}",
    response_model=JobResponse,
    summary="Update transcription job",
    description="Update a job's display name.",
    responses={
        200: {"description": "Job updated"},
        404: {"description": "Job not found"},
        422: {"description": "Invalid request body"},
    },
)
async def update_transcription(
    request: Request,
    job_id: UUID,
    body: JobRenameRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
    audit_service: AuditService = Depends(get_audit_service),
) -> JobResponse:
    """Update a job's display name.

    Allows renaming a job to a more meaningful label at any time.
    Requires jobs:write scope (JOB_UPDATE_OWN permission).
    """
    # Update display name (returns old name for audit)
    old_name, job = await jobs_service.update_display_name_authorized(
        db, job_id, body.display_name, principal, security_manager
    )

    # Audit log the rename
    request_id = getattr(request.state, "request_id", None)
    await audit_service.log_job_renamed(
        job_id=job_id,
        tenant_id=principal.tenant_id,
        old_name=old_name,
        new_name=body.display_name,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        correlation_id=request_id,
        ip_address=request.client.host if request.client else None,
    )

    # Extract model from parameters
    model = None
    if job.parameters:
        model = job.parameters.get(MODEL_PARAM_TRANSCRIBE)

    return JobResponse(
        id=job.id,
        status=JobStatus(job.status),
        display_name=job.display_name,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        model=model,
        error=job.error,
        audio_duration_seconds=job.audio_duration,
        result_language_code=job.result_language_code,
        result_word_count=job.result_word_count,
        result_segment_count=job.result_segment_count,
        result_speaker_count=job.result_speaker_count,
        result_character_count=job.result_character_count,
    )


@router.get(
    "/{job_id}/export/{format}",
    summary="Export transcription",
    description="Export transcript in specified format: srt, vtt, txt, json",
    responses={
        200: {
            "description": "Exported transcript",
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "text/vtt": {"schema": {"type": "string"}},
                "application/json": {"schema": {"type": "object"}},
            },
        },
        400: {"description": "Job not completed or unsupported format"},
        404: {"description": "Job not found"},
    },
)
async def export_transcription(
    request: Request,
    job_id: UUID,
    format: str,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    include_speakers: Annotated[
        bool, Query(description="Include speaker labels in output")
    ] = True,
    max_line_length: Annotated[
        int, Query(ge=10, le=200, description="Max characters per subtitle line")
    ] = 42,
    max_lines: Annotated[
        int, Query(ge=1, le=10, description="Max lines per subtitle block")
    ] = 2,
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
    export_service: ExportService = Depends(get_export_service),
    audit_service: AuditService = Depends(get_audit_service),
    storage: StorageService = Depends(get_storage_service),
) -> Response:
    """Export transcript in specified format.

    Supported formats:
    - srt: SubRip subtitle format (uses segments)
    - vtt/webvtt: WebVTT subtitle format (uses segments)
    - txt: Plain text with speaker labels (uses words when available)
    - json: Full transcript JSON
    """
    # Validate format
    export_format = export_service.validate_format(format)

    # Get job with authorization
    job = await jobs_service.get_job_authorized(db, job_id, principal, security_manager)
    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Check job is completed
    if job.status != JobStatus.COMPLETED.value:
        raise HTTPException(
            status_code=400,
            detail=Err.JOB_NOT_COMPLETED.format(status=job.status),
        )

    # Fetch transcript from S3
    transcript = await storage.get_transcript(job.id)

    request_id = getattr(request.state, "request_id", None)
    await audit_service.log_transcript_exported(
        job_id=job.id,
        tenant_id=principal.tenant_id,
        export_format=export_format,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        correlation_id=request_id,
        ip_address=request.client.host if request.client else None,
    )

    # Generate and return export response
    return export_service.create_export_response(
        transcript=transcript,
        export_format=export_format,
        include_speakers=include_speakers,
        max_line_length=max_line_length,
        max_lines=max_lines,
    )


@router.get(
    "/{job_id}/audio",
    response_model=AudioUrlResponse,
    summary="Get original audio download URL",
    description="Get a presigned URL to download the original audio file for a job.",
    responses={
        200: {"description": "Presigned URL for audio download"},
        404: {"description": "Job not found or audio not available"},
        409: {"description": "Job not in terminal state"},
        410: {"description": "Audio has been purged"},
    },
)
async def get_job_audio(
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    jobs_service: JobsService = Depends(get_jobs_service),
    storage: StorageService = Depends(get_storage_service),
    download: bool = Query(
        False,
        description=(
            "Sign a Content-Disposition: attachment header into the URL so "
            "browsers save the file instead of playing it inline."
        ),
    ),
) -> AudioUrlResponse:
    """Get presigned URL for original job audio.

    Requirements:
    1. Job must exist and belong to the tenant
    2. Job must be in a terminal state (completed, failed, cancelled)
    3. Audio must not have been purged by retention policy
    """
    if settings.runtime_mode == "lite":
        raise HTTPException(
            status_code=409,
            detail=Err.structured(
                "lite_mode_unsupported",
                message=Err.DISTRIBUTED_MODE_REQUIRED.format(
                    feature="Audio download URLs"
                ),
                feature="job_audio_download_url",
            ),
        )

    job = await jobs_service.get_job_authorized(db, job_id, principal, security_manager)

    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Check job is in terminal state
    terminal_states = {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
    if job.status not in terminal_states:
        raise HTTPException(
            status_code=409,
            detail=Err.JOB_NOT_TERMINAL.format(status=job.status),
        )

    # Check if audio has been purged by retention policy
    if job.purged_at is not None:
        raise HTTPException(
            status_code=410,
            detail=Err.structured("audio_purged", purged_at=job.purged_at.isoformat()),
        )

    # Parse and validate S3 URI
    try:
        bucket, key = storage.parse_s3_uri(job.audio_uri or "")
    except ValueError:
        raise HTTPException(
            status_code=404, detail=Err.ORIGINAL_AUDIO_NOT_FOUND
        ) from None

    if bucket != settings.s3_bucket:
        logger.warning(
            "audio_bucket_mismatch",
            job_id=str(job_id),
            expected_bucket=settings.s3_bucket,
            actual_bucket=bucket,
        )
        raise HTTPException(status_code=404, detail=Err.ORIGINAL_AUDIO_NOT_FOUND)

    # Verify exact S3 object exists (handles manual deletion via DELETE /audio)
    if not await storage.object_exists(key):
        raise HTTPException(
            status_code=410,
            detail=Err.structured("audio_deleted"),
        )

    # Generate presigned URL
    try:
        url = await storage.generate_presigned_url(
            key,
            expires_in=S3_PRESIGNED_URL_EXPIRY_SECONDS,
            content_disposition=(
                storage.attachment_disposition(str(job_id), key) if download else None
            ),
        )
        return AudioUrlResponse(
            url=url,
            expires_in=S3_PRESIGNED_URL_EXPIRY_SECONDS,
            type="original",
        )
    except Exception as e:
        logger.warning(
            "audio_presigned_url_failed",
            job_id=str(job_id),
            key=key,
            error=str(e),
        )
        raise HTTPException(
            status_code=404,
            detail=Err.FAILED_AUDIO_DOWNLOAD_URL,
        ) from None


@router.get(
    "/{job_id}/audio/redacted",
    response_model=AudioUrlResponse,
    summary="Get redacted audio download URL",
    description="Get a presigned URL to download the PII-redacted audio file for a job.",
    responses={
        200: {"description": "Presigned URL for redacted audio download"},
        404: {"description": "Job not found or redacted audio not available"},
        409: {"description": "Job not completed"},
        410: {"description": "Audio has been purged"},
    },
)
async def get_job_audio_redacted(
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    jobs_service: JobsService = Depends(get_jobs_service),
    storage: StorageService = Depends(get_storage_service),
    download: bool = Query(
        False,
        description=(
            "Sign a Content-Disposition: attachment header into the URL so "
            "browsers save the file instead of playing it inline."
        ),
    ),
) -> AudioUrlResponse:
    """Get presigned URL for PII-redacted job audio.

    Requirements:
    1. Job must exist and belong to the tenant
    2. Job must be completed (redaction only happens on successful jobs)
    3. PII detection with audio redaction must have been enabled
    4. Audio must not have been purged by retention policy
    5. Redacted audio must actually exist in S3

    Note: Uses transcript's pii_metadata redacted audio reference as source of truth,
    matching the UI's redacted_audio_available flag behavior.
    """
    if settings.runtime_mode == "lite":
        raise HTTPException(
            status_code=409,
            detail=Err.structured(
                "lite_mode_unsupported",
                message=Err.DISTRIBUTED_MODE_REQUIRED.format(
                    feature="Redacted audio download URLs"
                ),
                feature="job_redacted_audio_download_url",
            ),
        )

    job = await jobs_service.get_job_authorized(db, job_id, principal, security_manager)

    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Redacted audio only exists for completed jobs
    if job.status != JobStatus.COMPLETED.value:
        raise HTTPException(
            status_code=409,
            detail=Err.REDACTED_AUDIO_REQUIRES_COMPLETED.format(status=job.status),
        )

    # Check if PII redaction was enabled
    if not job.pii_redact_audio:
        raise HTTPException(
            status_code=404,
            detail=Err.PII_NOT_ENABLED,
        )

    # Check if audio has been purged
    if job.purged_at is not None:
        raise HTTPException(
            status_code=410,
            detail=Err.structured("audio_purged", purged_at=job.purged_at.isoformat()),
        )

    # Get redacted audio URI from transcript's pii_metadata (matches UI availability flag)
    # This ensures consistency with the UI's redacted_audio_available indicator
    transcript = await storage.get_transcript(job.id)

    if not transcript:
        raise HTTPException(
            status_code=404,
            detail=Err.TRANSCRIPT_NOT_FOUND,
        )

    pii_metadata = transcript.get("pii_metadata")
    if not pii_metadata:
        raise HTTPException(
            status_code=404,
            detail=Err.PII_METADATA_NOT_AVAILABLE,
        )

    redacted_audio_uri = pii_metadata.get("redacted_audio_uri")
    if not redacted_audio_uri:
        redacted_audio_artifact_id = pii_metadata.get("redacted_audio_artifact_id")
        if redacted_audio_artifact_id:
            logical_name = redacted_audio_artifact_id.split(":", 1)[-1]
            redacted_audio_uri = (
                f"s3://{settings.s3_bucket}/jobs/{job.id}/artifacts/"
                f"{redacted_audio_artifact_id}/{logical_name}.wav"
            )
    if not redacted_audio_uri:
        raise HTTPException(
            status_code=404,
            detail=Err.REDACTED_AUDIO_INCOMPLETE,
        )

    # Parse and validate S3 URI
    try:
        bucket, key = storage.parse_s3_uri(redacted_audio_uri)
    except ValueError:
        logger.warning(
            "invalid_redacted_audio_uri",
            job_id=str(job_id),
            uri=redacted_audio_uri,
        )
        raise HTTPException(
            status_code=404, detail=Err.REDACTED_AUDIO_NOT_FOUND
        ) from None

    if bucket != settings.s3_bucket:
        logger.warning(
            "redacted_audio_bucket_mismatch",
            job_id=str(job_id),
            expected_bucket=settings.s3_bucket,
            actual_bucket=bucket,
        )
        raise HTTPException(status_code=404, detail=Err.REDACTED_AUDIO_NOT_FOUND)

    # Verify the S3 object exists (handles manual deletion)
    if not await storage.object_exists(key):
        raise HTTPException(
            status_code=410,
            detail=Err.structured(
                "audio_deleted", message="Redacted audio has been deleted"
            ),
        )

    # Generate presigned URL
    try:
        url = await storage.generate_presigned_url(
            key,
            expires_in=S3_PRESIGNED_URL_EXPIRY_SECONDS,
            content_disposition=(
                storage.attachment_disposition(f"{job_id}-redacted", key)
                if download
                else None
            ),
        )
        return AudioUrlResponse(
            url=url,
            expires_in=S3_PRESIGNED_URL_EXPIRY_SECONDS,
            type="redacted",
        )
    except Exception as e:
        logger.warning(
            "redacted_audio_presigned_url_failed",
            job_id=str(job_id),
            key=key,
            error=str(e),
        )
        raise HTTPException(
            status_code=404,
            detail=Err.FAILED_REDACTED_AUDIO_DOWNLOAD_URL,
        ) from None


@router.post(
    "/{job_id}/cancel",
    response_model=JobCancelledResponse,
    summary="Cancel transcription job",
    description="Cancel a pending or running transcription job. Running tasks complete naturally.",
    responses={
        200: {"description": "Cancellation requested"},
        404: {"description": "Job not found"},
        409: {"description": "Job is not in a cancellable state"},
    },
)
async def cancel_transcription(
    request: Request,
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    jobs_service: JobsService = Depends(get_jobs_service),
    audit_service: AuditService = Depends(get_audit_service),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> JobCancelledResponse:
    """Cancel a transcription job.

    Cancellation is "soft": running tasks complete naturally, only
    queued/pending work is cancelled. This follows industry practice
    (AWS, Google, AssemblyAI) since ML inference has no safe interruption points.

    Steps:
    1. Validate job exists and is cancellable (PENDING or RUNNING)
    2. Mark PENDING/READY tasks as CANCELLED
    3. Set job status to CANCELLING (or CANCELLED if nothing running)
    4. Publish job.cancel_requested event for orchestrator
    5. If immediate CANCELLED, decrement concurrent job counter
    """
    try:
        result = await jobs_service.cancel_job_authorized(
            db, job_id, principal, security_manager
        )
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND) from None
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None

    if result is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Publish event for orchestrator to remove tasks from Redis queues
    await publish_job_cancel_requested(redis, job_id)

    request_id = getattr(request.state, "request_id", None)
    await audit_service.log_job_cancel_requested(
        job_id=job_id,
        tenant_id=principal.tenant_id,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        correlation_id=request_id,
        ip_address=request.client.host if request.client else None,
    )

    # If job was immediately cancelled (no running tasks), decrement counter now.
    # Uses idempotent helper to prevent double-decrement if orchestrator also tries.
    if result.status == JobStatus.CANCELLED:
        await rate_limiter.decrement_concurrent_jobs_once(job_id, principal.tenant_id)

    return JobCancelledResponse(
        id=result.job.id,
        status=result.status,
        message=result.message,
    )


@router.delete(
    "/{job_id}/audio",
    status_code=204,
    summary="Delete job audio",
    description="Delete audio and intermediate artifacts for a job, preserving the transcript. Job must be in terminal state.",
    responses={
        204: {"description": "Audio deleted successfully"},
        404: {"description": "Job not found"},
        409: {"description": "Job is not in a terminal state"},
        410: {"description": "Audio already purged"},
    },
)
async def delete_audio(
    request: Request,
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    _rate_limited: Annotated[None, Depends(check_request_rate_limit)],
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
    audit_service: AuditService = Depends(get_audit_service),
    storage: StorageService = Depends(get_storage_service),
) -> Response:
    """Delete audio while preserving transcript.

    Requires jobs:write scope (JOB_DELETE_OWN permission).
    Rate limited to prevent abuse.

    1. Validate job exists and is in a terminal state
    2. Check audio hasn't already been purged
    3. Delete S3 audio and task artifacts (keep transcript)
    4. Return 204 No Content
    """
    # Check delete permission (destructive operation)
    from dalston.gateway.security.permissions import Permission

    security_manager.require_permission(principal, Permission.JOB_DELETE_OWN)

    # Get job with authorization (includes ownership check)
    job = await jobs_service.get_job_authorized(db, job_id, principal, security_manager)
    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Check job is in terminal state
    terminal_states = {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
    if job.status not in terminal_states:
        raise HTTPException(
            status_code=409,
            detail=Err.JOB_NOT_TERMINAL.format(status=job.status),
        )

    # Check if audio already purged
    if not await storage.has_audio(job_id):
        raise HTTPException(status_code=410, detail=Err.AUDIO_ALREADY_PURGED)

    # Delete audio and task artifacts (preserves transcript)
    await storage.delete_job_audio(job_id)

    # Audit log
    request_id = getattr(request.state, "request_id", None)
    await audit_service.log_audio_deleted(
        job_id=job_id,
        tenant_id=principal.tenant_id,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        correlation_id=request_id,
        ip_address=request.client.host if request.client else None,
    )

    return Response(status_code=204)


@router.delete(
    "/{job_id}",
    status_code=204,
    summary="Delete transcription job",
    description="Delete a transcription job and its artifacts. Only terminal-state jobs (completed, failed, cancelled) can be deleted.",
    responses={
        204: {"description": "Job deleted successfully"},
        404: {"description": "Job not found"},
        409: {"description": "Job is not in a terminal state"},
    },
)
async def delete_transcription(
    request: Request,
    job_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    security_manager: Annotated[SecurityManager, Depends(get_security_manager)],
    _rate_limited: Annotated[None, Depends(check_request_rate_limit)],
    db: AsyncSession = Depends(get_db),
    jobs_service: JobsService = Depends(get_jobs_service),
    audit_service: AuditService = Depends(get_audit_service),
    storage: StorageService = Depends(get_storage_service),
) -> Response:
    """Delete a job and all associated artifacts.

    Rate limited to prevent abuse.

    1. Validate job exists and is in a terminal state
    2. Delete S3 artifacts (audio, task outputs, transcript)
    3. Delete database record (cascades to tasks)
    4. Return 204 No Content
    """
    request_id = getattr(request.state, "request_id", None)

    try:
        job = await jobs_service.delete_job_authorized(
            db,
            job_id,
            principal,
            security_manager,
            audit_service=audit_service,
            correlation_id=request_id,
            ip_address=request.client.host if request.client else None,
        )
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND) from None
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None

    if job is None:
        raise HTTPException(status_code=404, detail=Err.JOB_NOT_FOUND)

    # Clean up S3 artifacts (best-effort; DB record is already gone)
    try:
        await storage.delete_job_artifacts(job_id)
    except Exception:
        logger.warning(
            "Failed to delete S3 artifacts for job %s", job_id, exc_info=True
        )

    return Response(status_code=204)
