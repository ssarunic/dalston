#!/usr/bin/env python3
"""End-to-end check of the MCP server: the path an AI assistant takes.

Starts `dalston-mcp` as a subprocess over stdio, the way an MCP client does,
and calls its tools. With no Dalston server running, the first call has to
start the local one. Run by scripts/first_run_smoke.sh; needs the interpreter
of an environment that has `dalston-mcp[local]` installed.

    python scripts/mcp_smoke.py /abs/path/audio.wav [model]
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

EXPECTED_TOOLS = {
    "transcribe",
    "get_job",
    "list_jobs",
    "get_transcript",
    "list_models",
    "pull_model",
    "server_status",
}


def _text(result) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def main(audio: Path, model: str) -> int:
    env = dict(os.environ)
    env["DALSTON_MCP_ALLOWED_DIRS"] = str(audio.parent)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "dalston_mcp"], env=env
    )
    async with Client(params, read_timeout_seconds=600) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        if names != EXPECTED_TOOLS:
            print(f"FAIL: tools are {sorted(names)}", file=sys.stderr)
            return 1

        result = await client.call_tool(
            "transcribe", {"source": str(audio), "model": model}
        )
        text = _text(result)
        if result.is_error or len(text.split("\n\n", 1)[-1].strip()) < 10:
            print(f"FAIL: transcribe returned: {text}", file=sys.stderr)
            return 1
        print(f"mcp transcript: {text.split(chr(10) + chr(10), 1)[-1]}")

        refused = await client.call_tool("transcribe", {"source": "/etc/hosts"})
        if not refused.is_error:
            print("FAIL: a path outside the allow-list was accepted", file=sys.stderr)
            return 1

        status = await client.call_tool("server_status", {})
        if status.is_error or "healthy" not in _text(status):
            print(f"FAIL: server_status returned: {_text(status)}", file=sys.stderr)
            return 1
    print("mcp: PASS")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(
        asyncio.run(
            main(
                Path(sys.argv[1]).resolve(),
                sys.argv[2] if len(sys.argv) > 2 else "auto",
            )
        )
    )
