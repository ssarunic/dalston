# Changelog

All notable changes are listed here, one section per release, written for
people who run Dalston. The three Python packages (`dalston`, `dalston-sdk`,
`dalston-cli`) and the `lite` Docker image share one version number.

## 0.2.0

First release you can install without cloning the repository.

### Added

- Short model names. `--model whisper-turbo`, `--model parakeet-v3` and the
  tiers `fast`, `balanced` and `accurate` work wherever a model id does: the
  native batch and real-time APIs, the model routes and the CLI. Responses
  report the canonical id, model listings include `aliases`, and a mistyped
  name gets "did you mean" suggestions.
- `dalston-mcp`, an MCP server that lets AI assistants transcribe audio
  through Dalston: seven tools over stdio (`transcribe`, `get_job`,
  `list_jobs`, `get_transcript`, `list_models`, `pull_model`,
  `server_status`). It starts the local server on first use, reads only from
  allowed directories, hands back a job id for long recordings and pages long
  transcripts. See `docs/guides/25-using-with-ai-agents.md`.
- `dalston bench`: measures word error rate and speed of any model on
  LibriSpeech test-clean or your own recordings, through the API of a local
  or remote server. Results are published in `docs/benchmarks/`.
- SDK: jobs report the `model` used and `audio_duration_seconds`.
- SDK: `pull_model()` on both clients; models report `status`, `size_bytes`
  and `download_progress`.
- `dalston pull <name>` as a short form of `dalston models pull <name>`.
- Whisper large-v3-turbo in the catalog as `whisper-turbo`.
- The local server lists the model catalog (`dalston models list`,
  `GET /v1/models`); it was empty before.

- `pip install "dalston-cli[local]"` installs the `dalston` command together
  with a local server. `dalston transcribe file.wav` starts the server on first
  use and transcribes on CPU with faster-whisper. No Docker, database or API
  key is needed.
- A single-container image, `ghcr.io/ssarunic/dalston:lite`, for
  `linux/amd64` and `linux/arm64`. It keeps API-key security on and logs a
  generated admin key on first start.
- `--model` on the local server accepts any faster-whisper model from the
  catalog, or a Hugging Face repository ID. An unknown model, or one that needs
  a different engine, is refused with a message saying why.
- The local server can use API-key security (`DALSTON_SECURITY_MODE=api_key`).

### Changed

- The default local model is `whisper-base` (the `fast` tier).
- `dalston transcribe --format json` writes valid JSON when piped.
- The local server no longer needs to be started from a repository checkout:
  the model catalog, the faster-whisper engine and the database migrations are
  part of the `dalston` package.
- `dalston-sdk` and `dalston-cli` are now licensed under Apache-2.0, like the
  server, and require Python 3.11 or later.

### Fixed

- The first `dalston transcribe` on a clean machine failed for several
  independent reasons (missing engine dependencies, an S3 model source by
  default, a default model that did not exist, an incompatible PyAV release).
  CI now runs that command on Linux and macOS on every change.
- The CLI refused to start the local server when no `uvicorn` executable was on
  `PATH`, which is the normal case for a tool install.

### Known limits

- The local server does batch transcription only. Real-time streaming, GPU
  engines and speaker diarization need the full stack.
- Each local job loads the model again, so short files are dominated by load
  time.
- Windows is not tested.
