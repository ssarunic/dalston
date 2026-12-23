"""Start the local server on first use, the same way the CLI does."""

from __future__ import annotations

from dalston_cli.bootstrap import LocalServerError, ensure_local_server


class ServerNotReadyError(Exception):
    """The Dalston server could not be reached or started."""


def ensure_server(server_url: str) -> None:
    """Make sure a local server answers at ``server_url``; start one if not.

    Does nothing for a remote URL: a local server is never started as a
    silent stand-in for a remote one. Blocking: call through a thread.
    """
    try:
        ensure_local_server(server_url)
    except LocalServerError as exc:
        message = str(exc)
        if exc.missing_local_extra:
            message = (
                "No Dalston server is running and the local server is not "
                "installed. Install it by running the MCP server as "
                '`uvx --from "dalston-mcp[local]" dalston-mcp`, or set '
                "DALSTON_SERVER to a server that is already running."
            )
        raise ServerNotReadyError(message) from exc
