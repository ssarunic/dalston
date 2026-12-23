#!/usr/bin/env python3
"""Check the short-name rules across the model catalog.

Fails when an alias breaks the naming pattern, collides with a model id,
another alias or a compatibility name, when a model has no alias, or when a
tier name (fast, balanced, accurate) is not on exactly one transcribe model.

The same rules run when the server loads the catalog and in the unit tests;
this script is for checking a catalog change by hand.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dalston.catalog import MODELS_DIR  # noqa: E402
from dalston.catalog.aliases import alias_errors  # noqa: E402
from dalston.gateway.services.model_yaml_loader import _load_single_yaml  # noqa: E402


def main() -> int:
    entries = [_load_single_yaml(path) for path in sorted(MODELS_DIR.glob("*.yaml"))]
    errors = alias_errors(entries)
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    count = sum(len(entry.aliases) for entry in entries)
    print(f"model aliases: {len(entries)} models, {count} aliases: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
