"""Transcription tools: submit audio, follow a job, read a transcript."""

from __future__ import annotations

import asyncio
import time
from typing import Literal

from dalston_sdk.types import Job, JobStatus
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from dalston_mcp.formatting import fit, render_transcript, segment_blocks, timestamp
from dalston_mcp.paths import PathNotAllowedError, is_url, resolve_audio_path
from dalston_mcp.runtime import GATEWAY_ERRORS, Runtime

Output = Literal["text", "segments", "srt"]

_FINISHED = {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
_POLL_SECONDS = 1.0
_STATUS_GRACE_SECONDS = 2.0
#: Least time a first status lookup gets, whatever the wait asked for.
_LOOKUP_SECONDS = 10.0


def register(server: MCPServer, runtime: Runtime) -> None:
    @server.tool(
        title="Transcribe audio",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    async def transcribe(
        source: str,
        ctx: Context,
        model: str = "auto",
        language: str | None = None,
        speakers: bool = False,
        output: Output = "text",
        wait_seconds: int | None = None,
    ) -> str:
        """Transcribe an audio or video file to text with the user's Dalston server.

        Use this whenever the user wants the contents of a recording: a meeting,
        a call, a voice memo, a podcast, a video. With the default local server
        the audio is processed on the user's machine and is not sent anywhere.

        Args:
            source: Absolute path of a local file (for example
                /Users/ana/Recordings/standup.m4a), or an http(s) URL the server
                can download. Relative paths are refused.
            model: Leave as "auto" unless the user asks for something else.
                "fast" favours speed, "balanced" is a good middle, "accurate"
                favours accuracy and is slowest. A specific model name from
                list_models also works (for example "whisper-turbo").
            language: Language code such as "en" or "de" when the user has said
                what language is spoken. Leave empty to detect it.
            speakers: True to label who is speaking (diarization). Slower, and
                needs a server with a diarization engine. Use it for
                conversations when the user cares who said what.
            output: "text" for readable paragraphs (the default, and what you
                want for summarising or answering questions), "segments" for one
                line per utterance with timestamps, "srt" for subtitles.
            wait_seconds: How long to wait for the result before returning.
                Leave empty for the default.

        Returns the transcript. If the recording takes longer than the wait,
        returns a job id instead: call get_job with it to carry on. A long
        transcript is cut at a segment boundary and says how to fetch the rest
        with get_transcript.
        """
        client = await runtime.submit_client()

        file_path = None
        if not is_url(source):
            try:
                file_path = await asyncio.to_thread(
                    resolve_audio_path, source, runtime.config.allowed_dirs
                )
            except PathNotAllowedError as exc:
                raise ToolError(str(exc)) from exc

        async def request() -> Job:
            # Errors are turned into tool errors here, not by the caller: this
            # may finish long after the tool call that started it returned.
            try:
                return await client.transcribe(
                    file=file_path,
                    audio_url=source if file_path is None else None,
                    model=model or "auto",
                    language=language or "auto",
                    speaker_detection="diarize" if speakers else "none",
                    lite_profile="speaker" if speakers else "core",
                )
            except GATEWAY_ERRORS as exc:
                error = runtime.error(exc)
                if speakers:
                    error = ToolError(
                        f"{error} Speaker labelling needs a diarization engine; "
                        "the single-process local server does not include one. "
                        "Retry with speakers=false, or use a full Dalston server."
                    )
                raise error from exc

        # One budget covers both ways a server can be slow: answering the
        # submission (the local server transcribes before it answers) and
        # finishing a job it has queued.
        budget = runtime.config.clamp_wait(wait_seconds)
        started = time.monotonic()
        pending_id, job = await runtime.submit(request(), budget)
        if job is None:
            return _pending_line(pending_id)
        try:
            remaining = max(0.0, budget - (time.monotonic() - started))
            job = await _wait(runtime, ctx, str(job.id), remaining, job)
            return _describe(runtime, job, output)
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

    @server.tool(
        title="Check a transcription job",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_job(
        job_id: str,
        ctx: Context,
        output: Output = "text",
        wait_seconds: int = 0,
    ) -> str:
        """Get the status of a transcription job, and its transcript once finished.

        Use this after transcribe returned a job id instead of a transcript, or
        to read a job found with list_jobs.

        Args:
            job_id: The id transcribe or list_jobs gave. An id that starts
                with "pending-" is good for this session only.
            output: "text", "segments" or "srt", as for transcribe.
            wait_seconds: Wait up to this long for a running job to finish
                before answering. 0 answers at once. Prefer a value such as 60
                over calling repeatedly.
        """
        try:
            if runtime.is_pending(job_id):
                collected = await runtime.pending(
                    job_id, runtime.config.clamp_wait(wait_seconds)
                )
                if collected is None:
                    return _pending_line(job_id)
                return _describe(runtime, runtime.remember(collected), output)
            # The first lookup counts against the wait too. With no state to
            # fall back on, a server that does not answer in time gets a plain
            # "ask again" rather than a minute-long hang and an error.
            budget = runtime.config.clamp_wait(wait_seconds)
            started = time.monotonic()
            allowed = max(float(budget), _LOOKUP_SECONDS)
            try:
                job = await asyncio.wait_for(runtime.get_job(job_id), timeout=allowed)
            except TimeoutError:
                return (
                    f"The server did not answer a status request for job {job_id} "
                    f"within {allowed:.0f} seconds; it may be busy. Call "
                    f'get_job(job_id="{job_id}", wait_seconds=60) to try again.'
                )
            remaining = budget - (time.monotonic() - started)
            if remaining > 0:
                job = await _wait(runtime, ctx, job_id, remaining, job)
            return _describe(runtime, job, output)
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

    @server.tool(
        title="List transcription jobs",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def list_jobs(
        limit: int = 10,
        cursor: str | None = None,
        status: Literal["pending", "running", "completed", "failed"] | None = None,
    ) -> str:
        """List recent transcription jobs on the server, newest first.

        Use this to find an earlier transcript ("the call I transcribed
        yesterday") or to see what is still running.

        Args:
            limit: How many jobs to return, 1 to 50.
            cursor: The cursor from a previous call, to get the next page.
            status: Only jobs in this state.
        """
        client = await runtime.client()
        try:
            page = await client.list_jobs(
                limit=max(1, min(limit, 50)), cursor=cursor, status=status
            )
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

        if not page.jobs:
            return "No jobs."
        lines = []
        for job in page.jobs:
            parts = [str(job.id), job.status.value, f"{job.created_at:%Y-%m-%d %H:%M}"]
            if job.display_name:
                parts.append(job.display_name)
            if job.audio_duration_seconds:
                parts.append(f"{timestamp(job.audio_duration_seconds)} long")
            if job.result_word_count:
                parts.append(f"{job.result_word_count} words")
            lines.append(" | ".join(parts))
        if page.has_more and page.cursor:
            lines.append(f'More jobs: call list_jobs(cursor="{page.cursor}").')
        return "\n".join(lines)

    @server.tool(
        title="Read part of a transcript",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_transcript(
        job_id: str,
        offset: int = 0,
        limit: int = 200,
        start_time: float | None = None,
        end_time: float | None = None,
    ) -> str:
        """Read a finished transcript one page at a time, with timestamps.

        Use this when transcribe or get_job said the transcript was truncated,
        or to look at one part of a long recording ("what was said around
        minute 40").

        Args:
            job_id: The job whose transcript to read.
            offset: Index of the first segment to return. Use the value the
                previous result named.
            limit: Most segments to return.
            start_time: Only segments ending after this many seconds.
            end_time: Only segments starting before this many seconds.
        """
        try:
            job = await runtime.get_job(job_id)
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc
        if job.status != JobStatus.COMPLETED or job.transcript is None:
            return _status_line(job)

        segments = job.transcript.segments or []
        if not segments:
            return render_transcript(
                job.transcript,
                job_id=job_id,
                output="text",
                max_chars=runtime.config.max_chars,
            )

        offset = max(0, offset)
        chosen = [
            (index, segment)
            for index, segment in enumerate(segments)
            if index >= offset
            and (start_time is None or segment.end > start_time)
            and (end_time is None or segment.start < end_time)
        ][: max(1, limit)]
        if not chosen:
            return f"No segments in that range. The transcript has {len(segments)}."

        blocks = [segment_blocks([seg], index)[0] for index, seg in chosen]
        text, used = fit(blocks, runtime.config.max_chars, "\n")
        last = chosen[used - 1][0]
        header = f"Segments {chosen[0][0]}-{last} of {len(segments)}."
        if last + 1 < len(segments) and (
            end_time is None or segments[last + 1].start < end_time
        ):
            header += (
                f' More: get_transcript(job_id="{job_id}", offset={last + 1}'
                + (f", end_time={end_time}" if end_time is not None else "")
                + ")."
            )
        return f"{header}\n{text}"


def _pending_line(pending_id: str | None) -> str:
    return (
        f"Still transcribing (id {pending_id}). The transcript is not ready "
        f'yet. Call get_job(job_id="{pending_id}", wait_seconds=60) to wait '
        "for it."
    )


async def _wait(
    runtime: Runtime, ctx: Context, job_id: str, budget: float, job: Job
) -> Job:
    """Poll until the job finishes or the budget runs out. Never open-ended.

    A status request that outlasts the budget (plus a short grace) is abandoned
    and the last known state returned, so a stalled server cannot hold the
    tool call open.
    """
    deadline = time.monotonic() + budget
    while job.status not in _FINISHED and time.monotonic() < deadline:
        await ctx.report_progress(
            float(job.progress or 0), 100.0, job.current_stage or job.status.value
        )
        await asyncio.sleep(min(_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        # The last poll lands on the deadline; it still gets a moment to answer.
        allowed = max(deadline - time.monotonic(), _STATUS_GRACE_SECONDS)
        try:
            job = await asyncio.wait_for(runtime.get_job(job_id), timeout=allowed)
        except TimeoutError:
            break
    return runtime.remember(job)


def _status_line(job: Job) -> str:
    if job.status == JobStatus.FAILED:
        return f"Job {job.id} failed: {job.error or 'no reason given'}"
    if job.status == JobStatus.CANCELLED:
        return f"Job {job.id} was cancelled."
    progress = f", {job.progress}% done" if job.progress is not None else ""
    stage = f", stage: {job.current_stage}" if job.current_stage else ""
    return (
        f"Job {job.id} is still {job.status.value}{progress}{stage}. "
        "The transcript is not ready yet. Call "
        f'get_job(job_id="{job.id}", wait_seconds=60) to wait for it.'
    )


def _describe(runtime: Runtime, job: Job, output: str) -> str:
    if job.status == JobStatus.FAILED:
        raise ToolError(f"Transcription failed: {job.error or 'no reason given'}")
    if job.status != JobStatus.COMPLETED or job.transcript is None:
        return _status_line(job)

    job_id = str(job.id)
    body = render_transcript(
        job.transcript,
        job_id=job_id,
        output=output,
        max_chars=runtime.config.max_chars,
    )
    if output == "srt" and job.transcript.segments:
        return body
    language = job.transcript.language_code
    header = f"Job {job_id}" + (f" (language: {language})" if language else "")
    return f"{header}\n\n{body}" if body else f"{header}\n\n(No speech found.)"
