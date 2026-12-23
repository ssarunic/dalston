#!/usr/bin/env bash
# First-run smoke test (M106).
#
# Does what a new user does: installs the packages the README names into a
# fresh virtualenv, runs the README's first command against a real audio file
# with a real model, and fails unless a transcript comes back. No fakes.
#
# Usage: scripts/first_run_smoke.sh
# Optional environment:
#   SMOKE_WHEEL_DIR  directory of built wheels (dalston, dalston-sdk,
#                    dalston-cli). When set, the script installs
#                    "dalston-cli[local]" from those files and runs from an
#                    empty directory outside the checkout, as a release would.
#                    When unset it installs the checkout in editable mode.
#   SMOKE_MODEL   model to transcribe with (default: Systran/faster-whisper-tiny)
#   SMOKE_AUDIO   audio file (default: tests/audio/test_merged.wav)
#   SMOKE_PYTHON  python version for the virtualenv (default: 3.12)
#   SMOKE_PORT    local port for the ghost server (default: 8765)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SMOKE_MODEL="${SMOKE_MODEL:-Systran/faster-whisper-tiny}"
SMOKE_AUDIO="${SMOKE_AUDIO:-$REPO_ROOT/tests/audio/test_merged.wav}"
SMOKE_AUDIO="$(cd "$(dirname "$SMOKE_AUDIO")" && pwd)/$(basename "$SMOKE_AUDIO")"
SMOKE_WHEEL_DIR="${SMOKE_WHEEL_DIR:-}"
SMOKE_PYTHON="${SMOKE_PYTHON:-3.12}"
SMOKE_PORT="${SMOKE_PORT:-8765}"

WORK_DIR="$(mktemp -d)"
VENV="$WORK_DIR/venv"
SERVER_URL="http://127.0.0.1:${SMOKE_PORT}"

# Isolate CLI state (pid file, logs) from the developer's real ~/.dalston,
# but keep the Hugging Face cache where CI caches it.
export HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}"
export HOME="$WORK_DIR/home"
mkdir -p "$HOME"
export DALSTON_SECURITY_MODE=none
export DALSTON_LOCAL_SERVER_URL="$SERVER_URL"

cleanup() {
  status=$?
  if [ -x "$VENV/bin/dalston" ]; then
    "$VENV/bin/dalston" --server "$SERVER_URL" server stop >/dev/null 2>&1 || true
  fi
  if [ "$status" -ne 0 ] && [ -f "$HOME/.dalston/logs/ghost-server.log" ]; then
    echo "--- last lines of ghost server log ---" >&2
    tail -n 40 "$HOME/.dalston/logs/ghost-server.log" >&2
  fi
  rm -rf "$WORK_DIR"
  exit "$status"
}
trap cleanup EXIT

now() { python3 -c 'import time; print(time.time())'; }
elapsed() { python3 -c 'import sys; print(f"{float(sys.argv[2]) - float(sys.argv[1]):.1f}")' "$1" "$2"; }

transcribe_and_check() {
  local out="$1"
  "$VENV/bin/dalston" --server "$SERVER_URL" transcribe "$SMOKE_AUDIO" \
    --model "$SMOKE_MODEL" --format json > "$out"
  "$VENV/bin/python" - "$out" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
text = (data.get("text") or "").strip()
if not text:
    sys.exit("FAIL: transcript text is empty")
print(f"transcript: {text}")
PY
}

t_start="$(now)"

echo "==> Installing into a fresh virtualenv (python ${SMOKE_PYTHON})"
uv venv --quiet --python "$SMOKE_PYTHON" "$VENV"
if [ -n "$SMOKE_WHEEL_DIR" ]; then
  SMOKE_WHEEL_DIR="$(cd "$SMOKE_WHEEL_DIR" && pwd)"
  cli_wheel="$(ls "$SMOKE_WHEEL_DIR"/dalston_cli-*.whl)"
  mcp_wheel="$(ls "$SMOKE_WHEEL_DIR"/dalston_mcp-*.whl)"
  # Our four packages come from the built files; everything else from PyPI.
  uv pip install --quiet --python "$VENV/bin/python" \
    --find-links "$SMOKE_WHEEL_DIR" "${cli_wheel}[local]" "${mcp_wheel}[local]"
  # Run from an empty directory so nothing can be read from the checkout.
  mkdir -p "$WORK_DIR/cwd"
  cd "$WORK_DIR/cwd"
else
  uv pip install --quiet --python "$VENV/bin/python" \
    -e ".[lite]" -e ./sdk -e ./cli -e ./mcp
fi
t_installed="$(now)"

echo "==> Cold run (starts the server, downloads ${SMOKE_MODEL})"
transcribe_and_check "$WORK_DIR/cold.json"
t_cold="$(now)"

echo "==> Warm run (server already running, model cached)"
transcribe_and_check "$WORK_DIR/warm.json"
t_warm="$(now)"

# The path an AI assistant takes: the MCP server over stdio. It is run twice:
# against the server the CLI left running, and from nothing, where the first
# tool call has to start the server itself.
echo "==> MCP server (local server already running)"
export DALSTON_SERVER="$SERVER_URL"
"$VENV/bin/python" "$REPO_ROOT/scripts/mcp_smoke.py" "$SMOKE_AUDIO" "$SMOKE_MODEL"
echo "==> MCP server (starts the local server itself)"
"$VENV/bin/dalston" --server "$SERVER_URL" server stop >/dev/null 2>&1 || true
"$VENV/bin/python" "$REPO_ROOT/scripts/mcp_smoke.py" "$SMOKE_AUDIO" "$SMOKE_MODEL"
t_mcp="$(now)"

install_s="$(elapsed "$t_start" "$t_installed")"
cold_s="$(elapsed "$t_installed" "$t_cold")"
warm_s="$(elapsed "$t_cold" "$t_warm")"
mcp_s="$(elapsed "$t_warm" "$t_mcp")"
total_s="$(elapsed "$t_start" "$t_cold")"

summary="$(cat <<TABLE
| Step | Seconds |
| --- | --- |
| Install | ${install_s} |
| Cold first transcript | ${cold_s} |
| Warm transcript | ${warm_s} |
| MCP server, two runs | ${mcp_s} |
| **Clean machine to first transcript** | **${total_s}** |
TABLE
)"
echo
echo "$summary"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "### First-run smoke ($(uname -s), ${SMOKE_MODEL})"
    echo
    echo "$summary"
  } >> "$GITHUB_STEP_SUMMARY"
fi
echo
echo "PASS"
