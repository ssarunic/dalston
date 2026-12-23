"""Which local files the server may read.

A tool call names a file, and the file's bytes are uploaded to the Dalston
server. The assistant choosing the path may be acting on text it read
somewhere, so the check does not trust it: the real path, after following
symlinks, has to sit inside an allowed directory.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


class PathNotAllowedError(Exception):
    """The file is outside the allowed directories, or is not a readable file."""


def _allowed_roots(allowed_dirs: Iterable[Path]) -> list[Path]:
    roots = []
    for directory in allowed_dirs:
        try:
            roots.append(directory.expanduser().resolve())
        except OSError:
            continue
    return roots


def resolve_audio_path(source: str, allowed_dirs: Iterable[Path]) -> Path:
    """Return the real path of ``source`` if the server may read it.

    Blocking (touches the filesystem): call through ``asyncio.to_thread``.

    Raises:
        PathNotAllowedError: with a message fit to show the assistant.
    """
    path = Path(source).expanduser()
    if not path.is_absolute():
        raise PathNotAllowedError(
            f"'{source}' is not an absolute path. Pass the full path to the file."
        )

    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise PathNotAllowedError(f"No such file: {source}") from None

    roots = _allowed_roots(allowed_dirs)
    matching = [r for r in roots if real == r or r in real.parents]
    if not matching:
        listed = ", ".join(str(r) for r in roots) or "(none)"
        raise PathNotAllowedError(
            f"'{source}' is outside the directories this server may read "
            f"({listed}). The user can allow more with the "
            "DALSTON_MCP_ALLOWED_DIRS setting of the MCP server."
        )

    # Hidden directories (~/.ssh, ~/.config, ...) hold credentials, not
    # recordings. They are readable only when allowed by name: some allowed
    # directory must reach the file without passing through a hidden one.
    # Every matching root is tried, so the order of the list does not matter.
    hidden = None
    for root in matching:
        hidden = next(
            (p for p in real.relative_to(root).parts[:-1] if p.startswith(".")),
            None,
        )
        if hidden is None:
            break
    if hidden is not None:
        raise PathNotAllowedError(
            f"'{source}' is inside a hidden directory ('{hidden}'), which this "
            "server does not read unless that directory is listed in "
            "DALSTON_MCP_ALLOWED_DIRS."
        )

    if not real.is_file():
        raise PathNotAllowedError(f"'{source}' is not a file.")
    return real


def is_url(source: str) -> bool:
    return source.lower().startswith(("http://", "https://"))
