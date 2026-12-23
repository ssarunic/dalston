"""Model tools: what can be used, and downloading one."""

from __future__ import annotations

import asyncio
import time

from dalston_sdk.types import Model
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from dalston_mcp.runtime import GATEWAY_ERRORS, Runtime

_POLL_SECONDS = 2.0
_STATUS_GRACE_SECONDS = 2.0


def _size(model: Model) -> str | None:
    if model.size_bytes:
        return f"{model.size_bytes / 1e9:.1f} GB"
    if model.size_gb:
        return f"{model.size_gb} GB"
    return None


def _line(model: Model) -> str:
    names = ", ".join(model.aliases) if model.aliases else model.id
    languages = model.capabilities.languages
    if not languages:
        spoken = "multilingual"
    elif len(languages) > 6:
        spoken = f"{len(languages)} languages"
    else:
        spoken = ", ".join(languages)
    parts = [names, spoken]
    size = _size(model)
    if size:
        parts.append(size)
    state = {"ready": "downloaded", "not_downloaded": "not downloaded"}.get(
        model.status or "", model.status or "unknown"
    )
    parts.append(state)
    if model.aliases:
        parts.append(f"id: {model.id}")
    return " | ".join(parts)


def register(server: MCPServer, runtime: Runtime) -> None:
    @server.tool(
        title="List transcription models",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def list_models(
        stage: str = "transcribe", downloaded_only: bool = False
    ) -> str:
        """List the speech models the server knows, and which are downloaded.

        Use this when the user asks what models are available or wants a
        particular one, or before pull_model. You do not need it for an
        ordinary transcription: transcribe picks a model by itself.

        The first name on each line is what to pass as `model`. "fast",
        "balanced" and "accurate" are tiers that always point at a suitable
        model.

        Args:
            stage: "transcribe" for speech-to-text models (the default),
                "diarize" for speaker labelling, "align" for word timing, or
                "all".
            downloaded_only: Only models that are ready to use right now.
        """
        client = await runtime.client()
        try:
            models = (await client.list_models()).models
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

        chosen = [
            m
            for m in models
            if (stage == "all" or m.stage == stage)
            and (not downloaded_only or m.status == "ready")
        ]
        if not chosen:
            return "No models match."
        chosen.sort(key=lambda m: (m.status != "ready", m.aliases or [m.id]))
        return "\n".join(_line(m) for m in chosen)

    @server.tool(
        title="Download a model",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def pull_model(
        model: str, ctx: Context, wait_seconds: int | None = None
    ) -> str:
        """Download a model to the server so it can be used.

        Use this when the user asks for a model that list_models shows as not
        downloaded. Models are large (hundreds of megabytes to several
        gigabytes): say so and make sure the user wants it before downloading
        a big one. Safe to call again; a finished download is not repeated.

        Args:
            model: A name from list_models, for example "whisper-turbo".
            wait_seconds: How long to wait for the download before returning.
                Leave empty for the default.
        """
        client = await runtime.client()
        deadline = time.monotonic() + runtime.config.clamp_wait(wait_seconds)
        try:
            started = await client.pull_model(model)
            model_id = started.get("model_id") or model
            state = started.get("status") or "downloading"
            while state == "downloading" and time.monotonic() < deadline:
                # A status request that outlasts the wait (plus a short grace)
                # is abandoned: the download carries on at the server and the
                # answer is "still downloading", not an error.
                allowed = max(deadline - time.monotonic(), _STATUS_GRACE_SECONDS)
                try:
                    info = await asyncio.wait_for(
                        client.get_model(model_id), timeout=allowed
                    )
                except TimeoutError:
                    break
                state = info.status or state
                if state != "downloading":
                    break
                await ctx.report_progress(
                    float(info.download_progress or 0), 100.0, "downloading"
                )
                await asyncio.sleep(
                    min(_POLL_SECONDS, max(0.0, deadline - time.monotonic()))
                )
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

        if state == "ready":
            return f"{model_id} is downloaded and ready to use."
        if state == "failed":
            raise ToolError(f"Downloading {model_id} failed. See the server log.")
        return (
            f"{model_id} is still downloading. Call pull_model again with the "
            "same name to keep waiting, or list_models to check on it."
        )
