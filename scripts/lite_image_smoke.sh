#!/usr/bin/env bash
# Smoke test for the lite Docker image (M107).
#
# Starts the image, checks that an unauthenticated request is refused, and
# transcribes one real file through the HTTP API with a real model.
#
# Usage: scripts/lite_image_smoke.sh <image>
# Optional environment:
#   SMOKE_MODEL  model to transcribe with (default: Systran/faster-whisper-tiny)
#   SMOKE_AUDIO  audio file (default: tests/audio/test_merged.wav)
#   SMOKE_PORT   host port (default: 8766)
set -euo pipefail

IMAGE="${1:?usage: lite_image_smoke.sh <image>}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SMOKE_MODEL="${SMOKE_MODEL:-Systran/faster-whisper-tiny}"
SMOKE_AUDIO="${SMOKE_AUDIO:-$REPO_ROOT/tests/audio/test_merged.wav}"
SMOKE_PORT="${SMOKE_PORT:-8766}"
NAME="dalston-lite-smoke-$$"
URL="http://127.0.0.1:${SMOKE_PORT}"
# A throwaway key for this one container; nothing else ever accepts it.
KEY="dk_smoke_$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
OUT="$(mktemp)"

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- container log ---" >&2
    docker logs --tail 60 "$NAME" >&2 || true
  fi
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -f "$OUT"
  exit "$status"
}
trap cleanup EXIT

docker run -d --name "$NAME" -p "127.0.0.1:${SMOKE_PORT}:8000" \
  -e DALSTON_API_KEY="$KEY" "$IMAGE" >/dev/null

echo "==> Waiting for /health"
for _ in $(seq 1 60); do
  if curl -sf "$URL/health" >/dev/null; then break; fi
  sleep 1
done
curl -sf "$URL/health" >/dev/null

echo "==> A request without a key must be refused"
code="$(curl -s -o /dev/null -w '%{http_code}' \
  -F "file=@${SMOKE_AUDIO}" "$URL/v1/audio/transcriptions")"
if [ "$code" != "401" ]; then
  echo "FAIL: expected 401 without a key, got $code" >&2
  exit 1
fi

echo "==> Transcribing with ${SMOKE_MODEL}"
curl -sf -H "Authorization: Bearer ${KEY}" \
  -F "file=@${SMOKE_AUDIO}" -F "model=${SMOKE_MODEL}" \
  "$URL/v1/audio/transcriptions" > "$OUT"
python3 - "$OUT" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
text = (data.get("text") or "").strip()
if data.get("status") != "completed" or not text:
    sys.exit(f"FAIL: unexpected response: {str(data)[:300]}")
print(f"transcript: {text}")
PY
echo "PASS"
