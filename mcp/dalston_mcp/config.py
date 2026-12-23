"""Configuration, read from the environment only."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"
DEFAULT_WAIT_SECONDS = 120
#: No tool call is held open longer than this, whatever the caller asks for.
MAX_WAIT_SECONDS = 600
#: Largest transcript a tool returns in one result. Roughly 5,000 tokens.
DEFAULT_MAX_CHARS = 20_000


@dataclass(frozen=True)
class Config:
    server_url: str
    api_key: str | None
    allowed_dirs: tuple[Path, ...]
    wait_seconds: int
    max_chars: int = DEFAULT_MAX_CHARS

    def clamp_wait(self, requested: int | None) -> int:
        """Wait budget for one call: the request or the default, within limits."""
        wanted = self.wait_seconds if requested is None else requested
        return max(0, min(wanted, MAX_WAIT_SECONDS))


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value else default
    except ValueError:
        return default


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env

    raw_dirs = env.get("DALSTON_MCP_ALLOWED_DIRS", "")
    dirs = [Path(d).expanduser() for d in raw_dirs.split(os.pathsep) if d.strip()]
    if not dirs:
        dirs = [Path.home()]

    return Config(
        server_url=(env.get("DALSTON_SERVER") or DEFAULT_SERVER_URL).rstrip("/"),
        api_key=env.get("DALSTON_API_KEY") or None,
        allowed_dirs=tuple(dirs),
        wait_seconds=max(
            0,
            min(
                _int(env.get("DALSTON_MCP_WAIT_SECONDS"), DEFAULT_WAIT_SECONDS),
                MAX_WAIT_SECONDS,
            ),
        ),
        max_chars=max(1_000, _int(env.get("DALSTON_MCP_MAX_CHARS"), DEFAULT_MAX_CHARS)),
    )
