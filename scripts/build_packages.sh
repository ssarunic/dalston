#!/usr/bin/env bash
# Build sdist and wheel for the three published packages into one directory.
#
# Usage: scripts/build_packages.sh [outdir]   (default: dist)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-dist}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

cd "$REPO_ROOT"
# Order matters only for publishing (sdk, then dalston, then cli, then mcp).
for package in sdk . cli mcp; do
  uv build --quiet --out-dir "$OUT" "$package"
done
ls -1 "$OUT"
