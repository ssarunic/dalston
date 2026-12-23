# Using the `dalston` CLI

> One command transcribes a file. One command listens to your mic. One
> command tells you the server is healthy. The CLI is the fastest path from
> "audio sitting on disk" to "transcript on stdout."

```bash
pip install "dalston-cli[local]"    # from release v0.2.0; see installation.md
pip install -e ./sdk -e ./cli       # from a checkout
```

The CLI is built on Typer. Run `dalston --help` for the auto-generated tour.
This page covers the most useful commands with realistic examples.

---

## Configuration

Three places, in priority order:

1. CLI flags: `--server`, `--api-key`
2. Environment: `DALSTON_SERVER`, `DALSTON_API_KEY`
3. Config file: `~/.dalston/config.yaml`

```bash
export DALSTON_SERVER=https://dalston-control-plane.<your-tailnet>.ts.net
export DALSTON_API_KEY=dk_...
```

Or the YAML form:

```yaml
# ~/.dalston/config.yaml
server: https://dalston-control-plane.tail-xyz.ts.net
api_key: dk_...
```

---

## Top-level commands

```
dalston transcribe [FILES] [OPTIONS]   # batch transcribe one or more files
dalston listen     [OPTIONS]           # real-time microphone capture
dalston export     JOB_ID  [OPTIONS]   # download a transcript in another format
dalston status                         # health check
dalston engines                        # list registered engines
dalston jobs       (list|get|wait|cancel)
dalston sessions   (list|get|delete)   # real-time sessions
dalston models     (list|pull)
dalston server     (status|stop)       # local ghost-server helpers
```

---

## `dalston transcribe` — the headline command

Source: [`cli/dalston_cli/commands/transcribe.py`](../../cli/dalston_cli/commands/transcribe.py).

```bash
# Simplest: one file, auto model, auto language
dalston transcribe meeting.mp3

# Pick an engine + language explicitly
dalston transcribe meeting.mp3 --model faster-whisper --language en

# With diarization and word timestamps
dalston transcribe meeting.mp3 --speakers diarize --timestamps word

# Hint speaker count
dalston transcribe interview.mp3 --speakers diarize --num-speakers 2

# SRT subtitles use the export endpoint after submission
JOB_ID=$(dalston transcribe lecture.mp4 --no-wait --json | jq -r '.id')
dalston jobs wait "$JOB_ID"
dalston export "$JOB_ID" --format srt -o lecture.srt

# Show word timestamps in the printed output
dalston transcribe meeting.mp3 --show-words

# Boost domain vocabulary (engineering jargon)
dalston transcribe standup.mp3 -v "PostgreSQL" -v "Kubernetes" -v "Tailscale"

# Multiple files at once (output to a directory)
dalston transcribe *.mp3 -o ./transcripts/

# From a URL (HTTPS, S3 presigned, GDrive, Dropbox)
dalston transcribe --url https://example.com/audio.mp3

# JSON output for scripting
dalston transcribe meeting.mp3 --json | jq -r '.text'

# Don't wait, just submit and exit
dalston transcribe meeting.mp3 --no-wait
# → prints job_id; poll later with `dalston jobs get <id>`
```

Common flags:

| Flag | What |
|---|---|
| `-m`, `--model` | Engine ID or `auto` (default) |
| `-l`, `--language` | Language code or `auto` (default) |
| `-v`, `--vocab` | Term to boost (repeatable) |
| `-o`, `--output` | Output file (or directory for multi-file) |
| `-f`, `--format` | `txt` or `json`; use `dalston export` for `srt`/`vtt` |
| `--speakers` | `none` (default), `diarize`, `per-channel` |
| `--num-speakers`, `--min-speakers`, `--max-speakers` | Speaker count hints |
| `--timestamps` | `none`, `segment`, `word` (default) |
| `--show-words` | Print word-level timing in `txt` output |
| `--wait` / `--no-wait` | Block until done (default) or just submit |
| `--json` | Machine-readable output |
| `--pii` | Detect PII in the transcript |
| `--pii-entities` | Comma-separated entity types to detect |
| `--redact-audio` | Generate redacted audio (requires `--pii`) |
| `--redaction-mode` | `silence` or `beep` |
| `-r`, `--retention` | `0` transient, `-1` permanent, or `1`–`3650` days |
| `--profile` | Lite pipeline: `core`, `speaker`, or `compliance` |

---

## `dalston listen` — real-time microphone

Source: [`cli/dalston_cli/commands/listen.py`](../../cli/dalston_cli/commands/listen.py).

```bash
# Capture from default mic, stream to stdout
dalston listen

# List input devices
dalston listen --list-devices

# Pick a specific device
dalston listen --device "MacBook Pro Microphone"

# English only
dalston listen --language en

# Replay a file as if it were a live stream (for testing)
dalston listen --file recorded.wav
# Short form: dalston listen -i recorded.wav
```

Outputs partial transcripts as you speak (interim results), then "commits"
final transcripts on silence (VAD events drive this — see
[40-realtime-overview.md](40-realtime-overview.md)).

The CLI still exposes legacy `--store-audio` and `--store-transcript` switches,
but the current native gateway derives persistence from its session retention
setting; those switches do not override it.

---

## `dalston jobs` — manage submitted jobs

```bash
dalston jobs list                       # paginated list
dalston jobs list --status running
dalston jobs list --limit 100 --json

# Filter by created_at; --since accepts ISO 8601, a relative offset
# (90m / 24h / 7d), 'today' (UTC midnight), or 'yesterday'.
dalston jobs list --since 24h
dalston jobs list --since today --limit 100
dalston jobs list --since 2026-05-13T17:23:00Z

dalston jobs get JOB_ID                 # full detail
dalston jobs wait JOB_ID                # block until completed/failed
dalston jobs cancel JOB_ID
```

Job deletion is available through the REST API and web console, not the CLI:

```bash
curl -X DELETE "$DALSTON_SERVER/v1/audio/transcriptions/$JOB_ID" \
  -H "Authorization: Bearer $DALSTON_API_KEY"
```

The table has columns:

- **Duration** — audio length of the input.
- **Wait** — total queue time across the pipeline, computed server-side
  as the **union** of every task's `ready_at → started_at` interval.
  Parallel waits are merged (not summed) so concurrent stages don't
  double-count. This is the same math the control plane uses for
  `total_wait_ms` on the per-job detail view.
- **Took** — total engine busy time, computed server-side as the union
  of every task's `started_at → completed_at` interval. Parallel
  stages merged. Excludes queue wait.
- **Speed** — realtime factor (`audio_duration / took`). `5.6x` means the
  pipeline finished 5.6× faster than the audio length. This is the right
  number for fleet throughput and cost-per-audio-hour math; Wait does
  not enter the calculation because idle GPUs aren't billable in
  proportion to queue depth.

The footer summarises totals across the rows
(e.g. `36 jobs, 36 with duration — total audio: 31h26m (31.44h); total compute: 1h12m (avg speed 26x)`),
useful for back-of-envelope cost-per-audio-hour calculations.

---

## `dalston export` — alternate formats

A job's transcript is stored once; export converts on read.

```bash
dalston export JOB_ID -f srt -o subtitles.srt
dalston export JOB_ID -f vtt
dalston export JOB_ID -f json   # full JSON with words and speakers
dalston export JOB_ID -f srt --max-line-length 42 --max-lines 2
```

---

## `dalston engines` — what's running

```bash
dalston engines
# ┌─────────────────────────┬─────────┬────────┬──────────┬──────────────┐
# │ engine_id               │ stage   │ status │ capacity │ models loaded│
# ├─────────────────────────┼─────────┼────────┼──────────┼──────────────┤
# │ faster-whisper          │ trans.. │ ready  │ 4        │ large-v3-tu..│
# │ pyannote-4.0            │ diarize │ ready  │ 1        │ comm-1       │
# │ phoneme-align           │ align   │ ready  │ 4        │ wav2vec2-..  │
# └─────────────────────────┴─────────┴────────┴──────────┴──────────────┘
```

---

## `dalston status` — health check

```bash
dalston status
# server: http://127.0.0.1:8000
# state:  healthy
# version: ...
```

If something is wrong, this is your first stop.

---

## `dalston sessions` — real-time

```bash
dalston sessions list                  # active + recent sessions
dalston sessions get SESSION_ID
dalston sessions delete SESSION_ID
```

---

## `dalston models` — model catalog

```bash
dalston models list
dalston models list --engine_id nemo
dalston models pull MODEL_ID
```

---

## `dalston server` — local lite mode

Source: [`cli/dalston_cli/commands/server.py`](../../cli/dalston_cli/commands/server.py).

`dalston transcribe` can automatically start a local ghost server when the
target is the default localhost URL and the gateway dependencies are installed.
Use `dalston server status` to inspect that process and `dalston server stop` to
stop it. There is no explicit `server start` command.

The published `dalston-cli` package is only the client. Automatic local startup
also requires the Dalston backend and Uvicorn, as provided by a source
development install. Otherwise start the server with `make dev` or point
`DALSTON_SERVER` at an existing deployment.

---

## Scripting recipes

**Transcribe a directory of files in parallel** (xargs respects `-P`):

```bash
ls audio/*.mp3 | xargs -n1 -P4 -I{} dalston transcribe {} -o transcripts/ -f json
```

**Submit and check later** (CI use-case):

```bash
JOB_ID=$(dalston transcribe big_file.mp3 --no-wait --json | jq -r '.id')
echo $JOB_ID
# ...
dalston jobs wait $JOB_ID
dalston export $JOB_ID -f srt -o big_file.srt
```

**Daily catalog batch** (cron):

```bash
#!/bin/bash
for f in /podcast/incoming/*.mp3; do
  dalston transcribe "$f" \
    --model nemo \
    --speakers diarize \
    --timestamps word \
    --format json \
    -o "/podcast/transcripts/$(basename "$f" .mp3).json"
done
```

---

## See also

- [01-quickstart.md](01-quickstart.md) — start here
- [24-using-the-python-sdk.md](24-using-the-python-sdk.md) — programmatic API
- [22-using-the-web-console.md](22-using-the-web-console.md) — visual companion
- [40-realtime-overview.md](40-realtime-overview.md) — what `dalston listen` does under the hood
