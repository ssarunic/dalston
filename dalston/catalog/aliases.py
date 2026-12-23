"""Short names for catalog models.

Each model YAML may list ``aliases``: short, memorable names such as
``whisper-large-v3`` for ``Systran/faster-whisper-large-v3``. The YAML is the
only place a short name is defined; this module builds an in-memory index from
the catalog and is the only place a short name is interpreted.

Canonical ids, not aliases, are what jobs, sessions and tasks store.
"""

from __future__ import annotations

import difflib
import re
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dalston.gateway.services.model_yaml_loader import ModelYAMLEntry

# lowercase family[-size][-version]; no slashes, so an alias can never be
# mistaken for a Hugging Face repository id.
ALIAS_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]{1,38}[a-z0-9]$")

# Names that move between models over time. Each must be on exactly one
# transcribe model.
TIER_ALIASES = ("fast", "balanced", "accurate")

# Names that belong to someone else's product. They are handled by the
# compatibility layers and can never be catalog aliases.
RESERVED_NAMES = frozenset(
    {
        "auto",
        "whisper-1",
        "gpt-4o-transcribe",
        "gpt-4o-mini-transcribe",
        "gpt-4o-transcribe-diarize",
        "gpt-4o-transcribe-latest",
        "scribe_v1",
        "scribe_v1_experimental",
        "scribe_v2",
    }
)


def alias_errors(entries: list[ModelYAMLEntry]) -> list[str]:
    """Return every naming-rule violation across the catalog (empty if valid)."""
    errors: list[str] = []
    ids = {entry.id.lower() for entry in entries}
    owner: dict[str, str] = {}

    for entry in entries:
        if not entry.aliases:
            errors.append(f"{entry.id}: no aliases; every model needs a short name")
        for alias in entry.aliases:
            if not ALIAS_PATTERN.match(alias):
                errors.append(
                    f"{entry.id}: alias {alias!r} must be 3-40 characters of "
                    "lowercase letters, digits, '.' or '-'"
                )
            if alias in RESERVED_NAMES:
                errors.append(f"{entry.id}: alias {alias!r} is a reserved name")
            if alias in ids:
                errors.append(f"{entry.id}: alias {alias!r} is also a model id")
            if alias in owner:
                errors.append(
                    f"{entry.id}: alias {alias!r} is already used by {owner[alias]}"
                )
            owner.setdefault(alias, entry.id)

    by_id = {entry.id: entry for entry in entries}
    for tier in TIER_ALIASES:
        if tier not in owner:
            errors.append(f"tier alias {tier!r} is not assigned to any model")
        elif by_id[owner[tier]].stage != "transcribe":
            errors.append(f"tier alias {tier!r} must be on a transcribe model")
    return errors


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """Build (alias -> id, id -> aliases) from the packaged catalog."""
    from dalston.gateway.services.model_yaml_loader import load_model_yamls

    try:
        entries = load_model_yamls()
    except FileNotFoundError:
        return {}, {}
    # The packaged catalog has passed alias_errors(). A user-supplied catalog
    # has not, so an alias that could shadow something is dropped here rather
    # than trusted: one that is not lowercase-safe, is reserved, equals a
    # model id, or is already taken (first file wins).
    ids = {e.id.lower() for e in entries}
    alias_to_id: dict[str, str] = {}
    id_to_aliases: dict[str, tuple[str, ...]] = {}
    for entry in entries:
        kept = []
        for alias in entry.aliases:
            if (
                not ALIAS_PATTERN.match(alias)
                or alias in RESERVED_NAMES
                or alias in ids
                or alias in alias_to_id
            ):
                continue
            alias_to_id[alias] = entry.id
            kept.append(alias)
        id_to_aliases[entry.id] = tuple(kept)
    return alias_to_id, id_to_aliases


def resolve_alias(name: str) -> str:
    """Return the canonical model id for an alias; any other name unchanged.

    Matching is case-insensitive. Ids, Hugging Face repository ids and unknown
    names pass through, so callers can apply this to whatever the user typed.
    """
    return _index()[0].get(name.strip().lower(), name)


def aliases_for(model_id: str) -> list[str]:
    """Short names of a catalog model, tier names last; empty for other models."""
    aliases = _index()[1].get(model_id, ())
    return sorted(aliases, key=lambda alias: alias in TIER_ALIASES)


def short_name(model_id: str) -> str | None:
    """The preferred short name for a catalog model, if it has one."""
    aliases = aliases_for(model_id)
    return aliases[0] if aliases else None


def suggest(name: str, *, limit: int = 3) -> list[str]:
    """Up to ``limit`` known names that look like ``name`` (aliases first)."""
    alias_to_id, id_to_aliases = _index()
    wanted = name.strip().lower()
    matches = difflib.get_close_matches(wanted, list(alias_to_id), n=limit, cutoff=0.6)
    if len(matches) < limit:
        by_lower = {model_id.lower(): model_id for model_id in id_to_aliases}
        for close in difflib.get_close_matches(
            wanted, list(by_lower), n=limit - len(matches), cutoff=0.6
        ):
            matches.append(by_lower[close])
    return matches
