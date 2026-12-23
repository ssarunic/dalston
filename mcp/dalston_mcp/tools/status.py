"""Server status: is it up, and what can it do right now."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from dalston_mcp.runtime import GATEWAY_ERRORS, Runtime


def register(server: MCPServer, runtime: Runtime) -> None:
    @server.tool(
        title="Dalston server status",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def server_status() -> str:
        """Report whether the Dalston server is up and what it can transcribe now.

        Use this when a transcription fails in a way you cannot explain, or the
        user asks whether Dalston is working. Not needed before an ordinary
        transcription.
        """
        client = await runtime.client()
        lines = [f"Server: {runtime.config.server_url}"]
        try:
            health = await client.health()
            lines.append(f"Health: {health.status}")
        except GATEWAY_ERRORS as exc:
            raise runtime.error(exc) from exc

        try:
            engines = (await client.list_engines()).engines
        except GATEWAY_ERRORS:
            engines = []
        # The catalog lists every engine that could run; only the running ones
        # say anything about what works right now.
        engines = [e for e in engines if e.status == "running"]
        if engines:
            lines.append("Running engines:")
            for engine in engines:
                loaded = (
                    f", loaded: {engine.loaded_model}" if engine.loaded_model else ""
                )
                lines.append(f"  {engine.id} ({engine.stage}): {engine.status}{loaded}")

        try:
            models = (await client.list_models()).models
        except GATEWAY_ERRORS:
            models = []
        ready = [m for m in models if m.status == "ready" and m.stage == "transcribe"]
        if ready:
            names = ", ".join((m.aliases or [m.id])[0] for m in ready)
            lines.append(f"Downloaded transcription models: {names}")
        elif models:
            lines.append(
                "No transcription model is downloaded yet. The default one is "
                "downloaded on the first transcription."
            )
        return "\n".join(lines)
