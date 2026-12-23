"""The MCP server: seven tools over stdio."""

from __future__ import annotations

import logging
import sys

from dalston_sdk import AsyncDalston
from mcp.server.mcpserver import MCPServer

from dalston_mcp import __version__
from dalston_mcp.config import Config, load_config
from dalston_mcp.runtime import Runtime
from dalston_mcp.tools import models, status, transcribe

INSTRUCTIONS = """\
Dalston transcribes speech to text on a server the user controls, by default \
one running on their own machine, so recordings stay private.

To get the contents of a recording, call transcribe with the absolute path of \
the file. That is usually the only call needed. If it returns a job id rather \
than a transcript, the recording is still being processed: call get_job with \
that id and a wait. If a transcript says it was truncated, read the rest with \
get_transcript.

Summaries, action items and translations are your job: work from the \
transcript these tools return.\
"""


def build_server(
    config: Config | None = None,
    *,
    client: AsyncDalston | None = None,
    ensure_local_server: bool = True,
) -> MCPServer:
    """Create the server. ``client`` and ``ensure_local_server`` are for tests."""
    config = config or load_config()
    kwargs = {} if ensure_local_server else {"ensure": None}
    runtime = Runtime(config, client=client, **kwargs)

    server = MCPServer(
        name="dalston",
        title="Dalston transcription",
        instructions=INSTRUCTIONS,
        version=__version__,
        website_url="https://github.com/ssarunic/dalston",
        log_level="WARNING",
    )
    transcribe.register(server, runtime)
    models.register(server, runtime)
    status.register(server, runtime)
    return server


def main() -> None:
    """Entry point of the `dalston-mcp` command: serve over stdio."""
    # stdout carries the protocol. Everything else goes to stderr.
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    build_server().run("stdio")


if __name__ == "__main__":
    main()
