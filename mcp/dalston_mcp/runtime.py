"""What every tool needs: configuration, a ready server and an SDK client."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable

import httpx
from dalston_sdk import AsyncDalston
from dalston_sdk.exceptions import ConnectError, DalstonError, NotFoundError
from dalston_sdk.types import Job, JobStatus
from mcp.server.mcpserver.exceptions import ToolError

from dalston_mcp.bootstrap import ServerNotReadyError, ensure_server
from dalston_mcp.config import Config

#: What talking to the gateway can raise. The SDK turns HTTP error responses
#: and connection failures into DalstonError; a connection dropped mid-request
#: surfaces as an httpx error.
GATEWAY_ERRORS = (DalstonError, httpx.HTTPError)

#: Finished jobs remembered by this process, so a long transcript can be paged.
RECENT_JOBS = 16


class Runtime:
    """Shared by all tools of one MCP server process.

    The only state is a small memory of finished jobs. The local server does
    not store jobs by default (nothing is kept on disk unless retention is
    asked for), so without it `get_transcript` could not read the rest of a
    transcript that `transcribe` had to truncate.
    """

    def __init__(
        self,
        config: Config,
        *,
        client: AsyncDalston | None = None,
        ensure: Callable[[str], None] | None = ensure_server,
    ) -> None:
        self.config = config
        self._client = client
        self._ensure = ensure
        self._lock = asyncio.Lock()
        self._recent: OrderedDict[str, Job] = OrderedDict()

    async def client(self) -> AsyncDalston:
        """SDK client for a server that is up.

        Checked on every call rather than once: the local server stops when
        idle, and a cheap health probe is how we notice. Nothing here runs at
        MCP start-up, so `initialize` is answered at once.
        """
        if self._ensure is not None:
            async with self._lock:
                try:
                    await asyncio.to_thread(self._ensure, self.config.server_url)
                except ServerNotReadyError as exc:
                    raise ToolError(str(exc)) from exc
        if self._client is None:
            self._client = AsyncDalston(
                base_url=self.config.server_url,
                api_key=self.config.api_key,
                timeout=600.0,
            )
        return self._client

    def remember(self, job: Job) -> Job:
        if job.status == JobStatus.COMPLETED and job.transcript is not None:
            self._recent[str(job.id)] = job
            self._recent.move_to_end(str(job.id))
            while len(self._recent) > RECENT_JOBS:
                self._recent.popitem(last=False)
        return job

    async def get_job(self, job_id: str) -> Job:
        """The job from the server, or from memory if the server did not keep it."""
        client = await self.client()
        try:
            return self.remember(await client.get_job(job_id))
        except NotFoundError:
            if job_id in self._recent:
                return self._recent[job_id]
            raise

    def error(self, exc: Exception) -> ToolError:
        """A gateway or connection error as a tool error, message unchanged."""
        if isinstance(exc, httpx.HTTPError):
            return ToolError(
                f"Lost the connection to the Dalston server at "
                f"{self.config.server_url} ({type(exc).__name__}). Try again; "
                "server_status shows whether it is up."
            )
        if not isinstance(exc, DalstonError):
            return ToolError(str(exc))
        if isinstance(exc, ConnectError):
            return ToolError(
                f"Cannot reach the Dalston server at {self.config.server_url}. "
                "Check that it is running and that DALSTON_SERVER is right."
            )
        code = f" (HTTP {exc.status_code})" if exc.status_code else ""
        return ToolError(f"Dalston server error{code}: {exc.message}")
