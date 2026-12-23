"""Unified engine registry for batch and real-time engines (M64/M69).

Replaces the split batch/RT registry surfaces with one unified model.
Migration scaffolding (DALSTON_ENGINE_REGISTRY_MODE) removed in M69.

Redis key schema:
    dalston:engine:instances              SET of all instance IDs
    dalston:engine:instance:{id}          HASH with EngineRecord fields
    dalston:engine:engine_id:{engine_id}      SET of instance IDs per engine_id
    dalston:engine:stage:{stage}          SET of instance IDs per stage
    dalston:engine:events                 PUB/SUB channel for lifecycle events

TTL: Instance hashes expire after HEARTBEAT_TTL seconds (60s default).
Heartbeats refresh TTL. Missing key triggers re-registration from stored info.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import redis.asyncio as aioredis
import structlog

if TYPE_CHECKING:
    # EngineCapabilities is only needed for type annotations and for parsing in
    # _build_engine_record().  Importing engine_sdk.types at module level would
    # trigger engine_sdk/__init__.py → runner.py → registry.py (circular).
    from dalston.engine_sdk.types import EngineCapabilities

from dalston.common.pipeline_types import VocabularySupport
from dalston.common.streams_types import CONSUMER_GROUP

logger = structlog.get_logger()


# Redis key patterns
UNIFIED_INSTANCE_SET_KEY = "dalston:engine:instances"
UNIFIED_INSTANCE_KEY_PREFIX = "dalston:engine:instance:"
UNIFIED_RUNTIME_SET_PREFIX = "dalston:engine:engine_id:"
UNIFIED_STAGE_SET_PREFIX = "dalston:engine:stage:"
UNIFIED_EVENTS_CHANNEL = "dalston:engine:events"
# M91.7: shadow records for booting GPU workers, written by the autoscaler
# (infra/scripts/dalston-aws keeps a mirrored literal — it deliberately has
# no dalston-package dependency). Read by the gateway's /api/console/nodes.
AUTOSCALE_PENDING_KEY_PREFIX = "dalston:autoscale:pending:"
# M95: per-tick decision snapshots, the persistent configured-shapes marker,
# sustained spot-failure state, and the settings-overrides hash. Same
# mirrored-literal convention as above.
AUTOSCALE_TICK_KEY_PREFIX = "dalston:autoscale:tick:"
AUTOSCALE_SHAPES_KEY = "dalston:autoscale:shapes"
AUTOSCALE_BLOCKED_KEY_PREFIX = "dalston:autoscale:blocked:"
AUTOSCALE_OVERRIDES_KEY = "dalston:autoscale:overrides"
AUTOSCALE_TICK_SCHEMA_VERSION = 1
# Gateway-side staleness threshold for tick snapshots (3 ticks); distinct
# from the control plane's 3600s Redis TTL, which exists so a stale
# snapshot stays renderable as "not reporting" instead of vanishing.
AUTOSCALE_TICK_STALE_THRESHOLD_S = 180


def is_autoscale_tick_stale(ts_iso: str | None, now: datetime) -> bool:
    """Shared staleness predicate for autoscale tick snapshots (M95).

    Single owner on purpose: both the /api/console/nodes view and the
    settings effective-value enrichment call this, so the definition of
    "stale" cannot drift between the two surfaces. Unparseable or missing
    timestamps are stale.
    """
    if not ts_iso:
        return True
    try:
        ts = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
    except ValueError:
        return True
    return (now - ts).total_seconds() >= AUTOSCALE_TICK_STALE_THRESHOLD_S


# Heartbeat configuration
HEARTBEAT_TTL = 60  # seconds
HEARTBEAT_TIMEOUT_SECONDS = 60  # consumer-side staleness threshold


@dataclass
class EngineRecord:
    """Unified engine registration record.

    Represents batch-only, RT-only, or dual-interface engines in a single
    schema. Both batch and realtime registration flows produce this record.

    Attributes:
        instance: Unique instance identifier (e.g., "faster-whisper-a1b2c3d4")
        engine_id: Inference framework (e.g., "faster-whisper", "nemo")
        stage: Pipeline stage (e.g., "transcribe", "diarize")
        status: Current status (idle, processing, ready, busy, draining, offline)
        interfaces: Supported I/O modes (["batch"], ["realtime"], ["batch", "realtime"])
        capacity: Max concurrent work items (sessions for RT, inflight tasks for batch)
        active_batch: Number of active batch tasks
        active_realtime: Number of active realtime sessions
        models_loaded: List of currently loaded model IDs
        supports_word_timestamps: Whether engine produces word-level timestamps
        includes_diarization: Whether engine includes speaker labels
        endpoint: WebSocket endpoint URL (RT engines only)
        stream_name: Redis stream key (batch engines only)
        gpu_memory_used: GPU memory usage string
        gpu_memory_total: Total GPU memory string
        last_heartbeat: Last heartbeat timestamp
        registered_at: Registration timestamp
        capabilities: Full engine capabilities from engine.yaml
        loaded_model: Currently loaded model ID (batch engines, M36)
        execution_profile: Execution profile (container, lite, etc.)
    """

    instance: str
    engine_id: str
    stage: str
    status: str
    interfaces: list[str]
    capacity: int = 1
    active_batch: int = 0
    active_realtime: int = 0
    models_loaded: list[str] | None = None
    supports_word_timestamps: bool = False
    includes_diarization: bool = False
    endpoint: str | None = None
    stream_name: str | None = None
    gpu_memory_used: str = "0GB"
    gpu_memory_total: str = "0GB"
    last_heartbeat: datetime | None = None
    registered_at: datetime | None = None
    capabilities: EngineCapabilities | None = None
    loaded_model: str | None = None
    execution_profile: str = "container"
    vocabulary_support: VocabularySupport | None = None
    schema_version: str | None = None
    # M78: Node identity fields for infrastructure topology
    hostname: str = ""
    node_id: str = ""
    deploy_env: str = "local"
    aws_az: str | None = None
    aws_instance_type: str | None = None

    @property
    def available_capacity(self) -> int:
        """Remaining capacity for new work."""
        return max(0, self.capacity - self.active_batch - self.active_realtime)

    @property
    def is_available(self) -> bool:
        """Whether engine can accept new work.

        Available if:
        - Status is not "offline" or "draining"
        - Last heartbeat is within timeout
        - Has remaining capacity
        """
        if self.status in ("offline", "draining"):
            return False
        if self.last_heartbeat is not None:
            age = (datetime.now(UTC) - self.last_heartbeat).total_seconds()
            if age >= HEARTBEAT_TIMEOUT_SECONDS:
                return False
        return self.available_capacity > 0

    @property
    def is_healthy(self) -> bool:
        """Whether engine has a fresh heartbeat (regardless of capacity)."""
        if self.status == "offline":
            return False
        if self.last_heartbeat is not None:
            age = (datetime.now(UTC) - self.last_heartbeat).total_seconds()
            return age < HEARTBEAT_TIMEOUT_SECONDS
        return False

    def supports_interface(self, interface: str) -> bool:
        """Check if engine supports a specific interface (batch/realtime)."""
        return interface in self.interfaces


def _record_to_mapping(record: EngineRecord) -> dict[str, str]:
    """Serialize EngineRecord to a flat dict for Redis HSET."""
    now = datetime.now(UTC).isoformat()
    mapping: dict[str, str] = {
        "instance": record.instance,
        "engine_id": record.engine_id,
        "stage": record.stage,
        "status": record.status,
        "interfaces": json.dumps(record.interfaces),
        "capacity": str(record.capacity),
        "active_batch": str(record.active_batch),
        "active_realtime": str(record.active_realtime),
        "gpu_memory_used": record.gpu_memory_used,
        "gpu_memory_total": record.gpu_memory_total,
        "last_heartbeat": (
            record.last_heartbeat.isoformat() if record.last_heartbeat else now
        ),
        "registered_at": (
            record.registered_at.isoformat() if record.registered_at else now
        ),
        "supports_word_timestamps": "true"
        if record.supports_word_timestamps
        else "false",
        "includes_diarization": "true" if record.includes_diarization else "false",
        "execution_profile": record.execution_profile,
        "hostname": record.hostname,
        "node_id": record.node_id,
        "deploy_env": record.deploy_env,
    }

    if record.aws_az is not None:
        mapping["aws_az"] = record.aws_az
    if record.aws_instance_type is not None:
        mapping["aws_instance_type"] = record.aws_instance_type
    if record.models_loaded is not None:
        mapping["models_loaded"] = json.dumps(record.models_loaded)
    if record.endpoint is not None:
        mapping["endpoint"] = record.endpoint
    if record.stream_name is not None:
        mapping["stream_name"] = record.stream_name
    if record.capabilities is not None:
        mapping["capabilities"] = record.capabilities.model_dump_json()
    if record.loaded_model is not None:
        mapping["loaded_model"] = record.loaded_model
    if record.vocabulary_support is not None:
        mapping["vocabulary_support"] = record.vocabulary_support.model_dump_json()
    if record.schema_version is not None:
        mapping["schema_version"] = record.schema_version

    return mapping


def _mapping_to_record(instance: str, data: dict[str, str]) -> EngineRecord | None:
    """Deserialize Redis hash data to EngineRecord.

    Returns None if critical fields are missing (quarantines the instance).
    """
    engine_id = data.get("engine_id")
    if not engine_id:
        logger.error("unified_registry_missing_engine_id", instance=instance)
        return None

    stage = data.get("stage", "unknown")

    # Parse interfaces
    try:
        interfaces = json.loads(data.get("interfaces", '["batch"]'))
        if not isinstance(interfaces, list):
            interfaces = ["batch"]
    except (json.JSONDecodeError, ValueError):
        interfaces = ["batch"]

    # Parse numeric fields
    try:
        capacity = int(data.get("capacity", "1"))
    except (ValueError, TypeError):
        capacity = 1

    try:
        active_batch = int(data.get("active_batch", "0"))
    except (ValueError, TypeError):
        active_batch = 0

    try:
        active_realtime = int(data.get("active_realtime", "0"))
    except (ValueError, TypeError):
        active_realtime = 0

    # Parse JSON list fields
    models_loaded = _parse_json_list(data.get("models_loaded"))

    # Parse capabilities
    capabilities = None
    caps_json = data.get("capabilities")
    if caps_json:
        try:
            from dalston.engine_sdk.types import (
                EngineCapabilities,  # local import avoids circular dep at module level
            )

            capabilities = EngineCapabilities.model_validate_json(caps_json)
        except Exception:
            logger.warning(
                "unified_registry_invalid_capabilities",
                instance=instance,
            )

    # Parse vocabulary support
    vocabulary_support = None
    vocab_json = data.get("vocabulary_support")
    if vocab_json:
        try:
            vocabulary_support = VocabularySupport.model_validate_json(vocab_json)
        except Exception:
            logger.warning(
                "unified_registry_invalid_vocabulary_support",
                instance=instance,
            )

    return EngineRecord(
        instance=data.get("instance", instance),
        engine_id=engine_id,
        stage=stage,
        status=data.get("status", "offline"),
        interfaces=interfaces,
        capacity=capacity,
        active_batch=active_batch,
        active_realtime=active_realtime,
        models_loaded=models_loaded,
        supports_word_timestamps=data.get("supports_word_timestamps") == "true",
        includes_diarization=data.get("includes_diarization") == "true",
        endpoint=data.get("endpoint"),
        stream_name=data.get("stream_name"),
        gpu_memory_used=data.get("gpu_memory_used", "0GB"),
        gpu_memory_total=data.get("gpu_memory_total", "0GB"),
        last_heartbeat=_parse_datetime(data.get("last_heartbeat")),
        registered_at=_parse_datetime(data.get("registered_at")),
        capabilities=capabilities,
        loaded_model=data.get("loaded_model") or None,
        execution_profile=data.get("execution_profile", "container"),
        vocabulary_support=vocabulary_support,
        schema_version=data.get("schema_version"),
        hostname=data.get("hostname", ""),
        node_id=data.get("node_id", ""),
        deploy_env=data.get("deploy_env", "local"),
        aws_az=data.get("aws_az"),
        aws_instance_type=data.get("aws_instance_type"),
    )


def _parse_json_list(value: str | None) -> list[str] | None:
    """Parse a JSON list string, returning None if not present."""
    if value is None:
        return None
    try:
        parsed = json.loads(value)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    return None


def _parse_datetime(value: str | None) -> datetime | None:
    """Parse ISO datetime string."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


async def get_stream_backlog(
    redis: Any, stream_key: str, *, include_pending: bool = True
) -> int:
    """Tasks on an engine stream: undelivered (group lag), plus in flight.

    ``include_pending=True`` adds the consumer group's PEL (delivered, not
    yet acked), which is what "occupying the engine" means for the M105
    external-engine capacity check. The console queue board passes
    ``False`` because it shows what is *waiting*, not what an engine is
    busy with. Keep the two readings distinct.

    A missing stream or group means nothing was ever enqueued: 0. Redis
    reports ``lag`` as nil when entries newer than the group's
    last-delivered-id have been XDELed (cancelled jobs); the count becomes
    incomputable and ``nil or 0`` would read as an empty queue while real
    tasks wait. Fall back to counting the entries that still exist after
    last-delivered-id, as the M91 autoscaler does. Any other Redis error
    reads as 0 so callers never fail on a diagnostic.
    """
    try:
        groups = await redis.xinfo_groups(stream_key)
    except Exception as exc:
        if "no such key" not in str(exc).lower():
            logger.warning(
                "stream_backlog_read_failed", stream=stream_key, error=str(exc)
            )
        return 0

    for group in groups:
        name = group.get("name")
        if isinstance(name, bytes):
            name = name.decode()
        if name != CONSUMER_GROUP:
            continue

        raw_lag = group.get("lag")
        if raw_lag is None:
            last = group.get("last-delivered-id") or "0-0"
            if isinstance(last, bytes):
                last = last.decode()
            # Exclusive range after last-delivered-id, capped: callers need
            # magnitude, not exactness beyond 500.
            entries = await redis.xrange(stream_key, min=f"({last}", max="+", count=500)
            lag = len(entries)
        else:
            if isinstance(raw_lag, bytes):
                raw_lag = raw_lag.decode()
            try:
                lag = max(0, int(raw_lag))
            except (TypeError, ValueError):
                lag = 0

        pending = 0
        if include_pending:
            raw_pending = group.get("pending")
            if isinstance(raw_pending, bytes):
                raw_pending = raw_pending.decode()
            try:
                pending = max(0, int(raw_pending or 0))
            except (TypeError, ValueError):
                pending = 0
        return lag + pending
    return 0


class UnifiedEngineRegistry:
    """Async server-side registry for reading unified engine state.

    Used by orchestrator, gateway, and session router to discover engines.
    Reads from the unified Redis key namespace (dalston:engine:*).

    Example:
        registry = UnifiedEngineRegistry(redis_client)

        # Get all engines
        engines = await registry.get_all()

        # Get engines for a stage
        transcribers = await registry.get_by_stage("transcribe")

        # Get available RT workers
        rt_workers = await registry.get_available(
            interface="realtime"
        )
    """

    def __init__(self, redis_client: aioredis.Redis) -> None:  # type: ignore[type-arg]
        self._redis: Any = redis_client

    async def register(self, record: EngineRecord) -> None:
        """Write engine record to unified registry."""
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{record.instance}"
        mapping = _record_to_mapping(record)

        await self._redis.hset(instance_key, mapping=mapping)
        await self._redis.expire(instance_key, HEARTBEAT_TTL)

        # Index by instance set, engine_id, and stage
        await self._redis.sadd(UNIFIED_INSTANCE_SET_KEY, record.instance)
        await self._redis.sadd(
            f"{UNIFIED_RUNTIME_SET_PREFIX}{record.engine_id}", record.instance
        )
        await self._redis.sadd(
            f"{UNIFIED_STAGE_SET_PREFIX}{record.stage}", record.instance
        )

        logger.debug(
            "unified_registry_registered",
            instance=record.instance,
            engine_id=record.engine_id,
            interfaces=record.interfaces,
        )

    async def heartbeat(
        self,
        instance: str,
        *,
        status: str | None = None,
        active_batch: int | None = None,
        active_realtime: int | None = None,
        loaded_model: str | None = None,
        models_loaded: list[str] | None = None,
        gpu_memory_used: str | None = None,
        engine_id: str | None = None,
        stage: str | None = None,
        interfaces: list[str] | None = None,
        endpoint: str | None = None,
        capacity: int | None = None,
        hostname: str | None = None,
        node_id: str | None = None,
        deploy_env: str | None = None,
        stream_name: str | None = None,
    ) -> None:
        """Update heartbeat and dynamic fields.

        Only updates fields that are provided (not None).

        The identifying fields — ``instance``, ``engine_id``, ``stage``,
        ``interfaces``, ``endpoint``, ``capacity`` — are static, but are
        written on **every** heartbeat because the instance key carries a
        TTL. If it ever lapses (one slow heartbeat under GPU load is
        enough) the next heartbeat re-creates it from scratch, and
        whatever this method omits is gone for good: the heartbeat keeps
        refreshing the truncated key, so the record never heals without
        an engine restart.

        Omitting ``engine_id`` made :func:`_mapping_to_record` drop the
        record entirely, which removed realtime workers from the registry
        and — because the autoscaler then counted the instance as pending
        rather than live — got healthy instances reaped at
        ``boot_timeout_s``. Omitting ``interfaces`` is subtler: the record
        survives but defaults to ``["batch"]``, so a realtime engine comes
        back mis-typed and still invisible. See M101.

        Signature matches the sync :meth:`UnifiedRegistryWriter.heartbeat`
        so the two cannot drift apart again.
        """
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"
        now = datetime.now(UTC).isoformat()

        # Always present, so a re-created key is never anonymous.
        mapping: dict[str, str] = {"last_heartbeat": now, "instance": instance}

        if status is not None:
            mapping["status"] = status
        if active_batch is not None:
            mapping["active_batch"] = str(active_batch)
        if active_realtime is not None:
            mapping["active_realtime"] = str(active_realtime)
        if loaded_model is not None:
            mapping["loaded_model"] = loaded_model
        if models_loaded is not None:
            mapping["models_loaded"] = json.dumps(models_loaded)
        if gpu_memory_used is not None:
            mapping["gpu_memory_used"] = gpu_memory_used
        if engine_id is not None:
            mapping["engine_id"] = engine_id
        if stage is not None:
            mapping["stage"] = stage
        if interfaces is not None:
            mapping["interfaces"] = json.dumps(interfaces)
        if endpoint is not None:
            mapping["endpoint"] = endpoint
        if capacity is not None:
            mapping["capacity"] = str(capacity)
        if hostname is not None:
            mapping["hostname"] = hostname
        if node_id is not None:
            mapping["node_id"] = node_id
        if deploy_env is not None:
            mapping["deploy_env"] = deploy_env
        # M105: the selector reads this engine's queue through stream_name;
        # like the fields above it must survive key re-creation.
        if stream_name is not None:
            mapping["stream_name"] = stream_name

        await self._redis.hset(instance_key, mapping=mapping)
        await self._redis.expire(instance_key, HEARTBEAT_TTL)

        # The index sets must heal too. While the key is lapsed the
        # orchestrator reconciler drops the instance from the instance set,
        # and only register() ever added it, so a worker that outlived a
        # long gap (a Mac worker's lid closing) stayed invisible to get_all()
        # until restarted. SADD is idempotent.
        await self._redis.sadd(UNIFIED_INSTANCE_SET_KEY, instance)
        if engine_id is not None:
            await self._redis.sadd(f"{UNIFIED_RUNTIME_SET_PREFIX}{engine_id}", instance)
        if stage is not None:
            await self._redis.sadd(f"{UNIFIED_STAGE_SET_PREFIX}{stage}", instance)

    async def deregister(self, instance: str) -> None:
        """Remove engine from unified registry."""
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"

        # Read engine_id and stage before deletion for index cleanup
        data = await self._redis.hmget(instance_key, "engine_id", "stage")
        engine_id = data[0]
        stage = data[1]

        await self._redis.delete(instance_key)
        await self._redis.srem(UNIFIED_INSTANCE_SET_KEY, instance)

        if engine_id:
            await self._redis.srem(f"{UNIFIED_RUNTIME_SET_PREFIX}{engine_id}", instance)
        if stage:
            await self._redis.srem(f"{UNIFIED_STAGE_SET_PREFIX}{stage}", instance)

        logger.debug("unified_registry_deregistered", instance=instance)

    async def get_by_instance(self, instance: str) -> EngineRecord | None:
        """Get a single engine record by instance ID."""
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"
        data = await self._redis.hgetall(instance_key)
        if not data:
            return None
        return _mapping_to_record(instance, data)

    async def get_all(self) -> list[EngineRecord]:
        """Get all registered engines."""
        # Lite mode has no Redis; its stand-in answers None, meaning no engines
        # have registered (they run in-process and never do).
        instances = await self._redis.smembers(UNIFIED_INSTANCE_SET_KEY) or ()
        records = []
        for instance in instances:
            record = await self.get_by_instance(instance)
            if record is not None:
                records.append(record)
        return records

    async def get_by_engine_id(self, engine_id: str) -> list[EngineRecord]:
        """Get all instances for a engine_id."""
        instances = await self._redis.smembers(
            f"{UNIFIED_RUNTIME_SET_PREFIX}{engine_id}"
        )
        records = []
        for instance in instances:
            record = await self.get_by_instance(instance)
            if record is not None:
                records.append(record)
        return records

    async def get_by_stage(self, stage: str) -> list[EngineRecord]:
        """Get all engines for a pipeline stage."""
        instances = await self._redis.smembers(f"{UNIFIED_STAGE_SET_PREFIX}{stage}")
        records = []
        for instance in instances:
            record = await self.get_by_instance(instance)
            if record is not None:
                records.append(record)
        return records

    async def get_available(
        self,
        *,
        stage: str | None = None,
        interface: str | None = None,
        engine_id: str | None = None,
        model: str | None = None,
        valid_engine_ids: set[str] | None = None,
    ) -> list[EngineRecord]:
        """Get available engines matching filters.

        Args:
            stage: Filter by pipeline stage
            interface: Filter by interface ("batch" or "realtime")
            engine_id: Filter by engine_id framework
            model: Filter by loaded model
            valid_engine_ids: Only consider engines with these engine_ids

        Returns:
            Available engines sorted by available capacity (descending)
        """
        if stage:
            candidates = await self.get_by_stage(stage)
        elif engine_id:
            candidates = await self.get_by_engine_id(engine_id)
        else:
            candidates = await self.get_all()

        available = []
        for record in candidates:
            if not record.is_available:
                continue

            if interface and not record.supports_interface(interface):
                continue

            if engine_id and record.engine_id != engine_id:
                continue

            if (
                valid_engine_ids is not None
                and record.engine_id not in valid_engine_ids
            ):
                continue

            if model is not None:
                if record.models_loaded and model in record.models_loaded:
                    pass  # Model already loaded
                elif engine_id and record.engine_id == engine_id:
                    pass  # Runtime matches, can load model dynamically
                elif (
                    record.capabilities
                    and record.capabilities.model_variants
                    and model in record.capabilities.model_variants
                ):
                    pass  # Engine declares model as supported variant
                else:
                    continue

            available.append(record)

        # Sort by available capacity descending; prefer model-loaded
        if model:
            available.sort(
                key=lambda r: (
                    model not in (r.models_loaded or []),
                    -r.available_capacity,
                )
            )
        else:
            available.sort(key=lambda r: -r.available_capacity)

        return available

    async def get_engine(self, engine_id: str) -> EngineRecord | None:
        """Get first available instance for a engine_id (compat with batch registry)."""
        instances = await self.get_by_engine_id(engine_id)
        if not instances:
            return None
        for inst in instances:
            if inst.is_available:
                return inst
        return instances[0]

    async def get_stream_backlog(self, stream_key: str) -> int:
        """Undelivered plus in-flight tasks on ``stream_key`` (M105)."""
        return await get_stream_backlog(self._redis, stream_key)

    async def is_engine_available(self, engine_id: str) -> bool:
        """Check if a engine_id has at least one healthy instance."""
        instances = await self.get_by_engine_id(engine_id)
        return any(inst.is_healthy for inst in instances)

    async def mark_instance_offline(self, instance: str) -> None:
        """Mark an engine instance as offline."""
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"
        await self._redis.hset(instance_key, "status", "offline")
        logger.warning("unified_registry_marked_offline", instance=instance)


class UnifiedRegistryWriter:
    """Sync writer for unified registry, used by batch engine runners.

    Batch engines use synchronous Redis, so this provides a sync interface
    for dual-write during the migration period.
    """

    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url
        self._redis: Any = None

    def _get_redis(self) -> Any:
        """Get or create sync Redis connection."""
        if self._redis is None:
            import redis

            self._redis = redis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._redis

    def register(self, record: EngineRecord) -> None:
        """Write engine record to unified registry (sync)."""
        r = self._get_redis()
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{record.instance}"
        mapping = _record_to_mapping(record)

        r.hset(instance_key, mapping=mapping)
        r.expire(instance_key, HEARTBEAT_TTL)
        r.sadd(UNIFIED_INSTANCE_SET_KEY, record.instance)
        r.sadd(f"{UNIFIED_RUNTIME_SET_PREFIX}{record.engine_id}", record.instance)
        r.sadd(f"{UNIFIED_STAGE_SET_PREFIX}{record.stage}", record.instance)

    def heartbeat(
        self,
        instance: str,
        *,
        status: str | None = None,
        active_batch: int | None = None,
        active_realtime: int | None = None,
        loaded_model: str | None = None,
        models_loaded: list[str] | None = None,
        gpu_memory_used: str | None = None,
        engine_id: str | None = None,
        stage: str | None = None,
        interfaces: list[str] | None = None,
        endpoint: str | None = None,
        capacity: int | None = None,
        hostname: str | None = None,
        node_id: str | None = None,
        deploy_env: str | None = None,
        stream_name: str | None = None,
    ) -> None:
        """Update heartbeat (sync).

        Signature matches the async ``UnifiedEngineRegistry.heartbeat``
        so both batch and realtime runners can report the same fields.

        The identifying fields are written on every heartbeat so that if
        the Redis key expires and is re-created by the heartbeat, they
        are always present (preventing silent quarantine by
        _mapping_to_record).

        ``interfaces`` is included for the same reason (M101). Batch
        engines previously survived re-creation only because
        _mapping_to_record defaults a missing value to ``["batch"]`` —
        luck rather than design, and wrong for a unified engine
        advertising ``["batch", "realtime"]``, which would silently lose
        its realtime half.
        """
        r = self._get_redis()
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"
        now = datetime.now(UTC).isoformat()

        # Always present, so a re-created key is never anonymous.
        mapping: dict[str, str] = {"last_heartbeat": now, "instance": instance}
        if status is not None:
            mapping["status"] = status
        if active_batch is not None:
            mapping["active_batch"] = str(active_batch)
        if active_realtime is not None:
            mapping["active_realtime"] = str(active_realtime)
        if loaded_model is not None:
            mapping["loaded_model"] = loaded_model
        if models_loaded is not None:
            mapping["models_loaded"] = json.dumps(models_loaded)
        if gpu_memory_used is not None:
            mapping["gpu_memory_used"] = gpu_memory_used
        if engine_id is not None:
            mapping["engine_id"] = engine_id
        if stage is not None:
            mapping["stage"] = stage
        if interfaces is not None:
            mapping["interfaces"] = json.dumps(interfaces)
        if endpoint is not None:
            mapping["endpoint"] = endpoint
        if capacity is not None:
            mapping["capacity"] = str(capacity)
        if hostname is not None:
            mapping["hostname"] = hostname
        if node_id is not None:
            mapping["node_id"] = node_id
        if deploy_env is not None:
            mapping["deploy_env"] = deploy_env
        # M105: the selector reads this engine's queue through stream_name;
        # like the fields above it must survive key re-creation.
        if stream_name is not None:
            mapping["stream_name"] = stream_name

        r.hset(instance_key, mapping=mapping)
        r.expire(instance_key, HEARTBEAT_TTL)

        # Re-index on every beat; see UnifiedEngineRegistry.heartbeat.
        r.sadd(UNIFIED_INSTANCE_SET_KEY, instance)
        if engine_id is not None:
            r.sadd(f"{UNIFIED_RUNTIME_SET_PREFIX}{engine_id}", instance)
        if stage is not None:
            r.sadd(f"{UNIFIED_STAGE_SET_PREFIX}{stage}", instance)

    def deregister(self, instance: str) -> None:
        """Remove engine from unified registry (sync)."""
        r = self._get_redis()
        instance_key = f"{UNIFIED_INSTANCE_KEY_PREFIX}{instance}"

        data = r.hmget(instance_key, "engine_id", "stage")
        engine_id = data[0]
        stage = data[1]

        r.delete(instance_key)
        r.srem(UNIFIED_INSTANCE_SET_KEY, instance)

        if engine_id:
            r.srem(f"{UNIFIED_RUNTIME_SET_PREFIX}{engine_id}", instance)
        if stage:
            r.srem(f"{UNIFIED_STAGE_SET_PREFIX}{stage}", instance)

    def close(self) -> None:
        """Close Redis connection."""
        if self._redis is not None:
            self._redis.close()
            self._redis = None
