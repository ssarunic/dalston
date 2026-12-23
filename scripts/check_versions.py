#!/usr/bin/env python3
"""Check that the three published packages carry one version.

``dalston``, ``dalston-sdk`` and ``dalston-cli`` release together. Each reads
its version from its own module; this script fails when they disagree, when
the CLI's pins on the other two do not match the current minor, or when a
release tag (``--tag v0.2.0``) names a different version.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILES = {
    "dalston": ROOT / "dalston" / "__init__.py",
    "dalston-sdk": ROOT / "sdk" / "dalston_sdk" / "_version.py",
    "dalston-cli": ROOT / "cli" / "dalston_cli" / "__init__.py",
}
_VERSION = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)


def read_version(path: Path) -> str:
    match = _VERSION.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit(f"{path.relative_to(ROOT)}: no __version__ found")
    return match.group(1)


def cli_pins() -> list[str]:
    project = tomllib.loads((ROOT / "cli" / "pyproject.toml").read_text())["project"]
    requirements = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        requirements.extend(extra)
    return [r for r in requirements if re.match(r"dalston(-sdk|\[)", r)]


def check(tag: str | None) -> list[str]:
    versions = {name: read_version(path) for name, path in VERSION_FILES.items()}
    errors: list[str] = []
    if len(set(versions.values())) != 1:
        errors.append(f"package versions differ: {versions}")
        return errors

    version = next(iter(versions.values()))
    for requirement in cli_pins():
        if not requirement.endswith(f"~={version}"):
            errors.append(
                f"cli/pyproject.toml: {requirement!r} should end with '~={version}'"
            )
    if tag is not None and tag.removeprefix("v") != version:
        errors.append(f"tag {tag!r} does not match package version {version!r}")
    if not errors:
        print(f"versions: {version}: ok")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="release tag to compare against, e.g. v0.2.0")
    args = parser.parse_args()
    errors = check(args.tag)
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
