# Dalston

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

**Ollama for ASR.** A local speech-to-text server you can point your code or your AI agent at. It runs open-source models on your own machine behind OpenAI- and ElevenLabs-compatible APIs, and the same server scales out to a GPU fleet when you need it.

![Dalston transcription console — pipeline view with prepare → transcribe → diarize stages and speaker-labeled transcript](docs/assets/console-job-detail.png)

## Quick Start

No Docker, no database, no API key. You need Python 3.11+ and [uv](https://docs.astral.sh/uv/) (or plain `pip`).

```bash
git clone https://github.com/ssarunic/dalston.git && cd dalston
uv venv && source .venv/bin/activate
uv pip install -e ".[lite]" -e ./sdk -e ./cli

export DALSTON_SECURITY_MODE=none
dalston transcribe tests/audio/test_merged.wav --format json
```

```json
{
  "status": "completed",
  "text": "That was hilarious, I can't believe you said that. What do you mean, I was really serious about it?",
  "segments": [
    {"text": "That was hilarious, I can't believe you said that.", "start": 0.0, "end": 2.3}
  ]
}
```

The first run starts a local server in the background and downloads the default model (`whisper-base`, about 145 MB). It runs on CPU. CI runs this exact path on Linux for every pull request, and on macOS for every merge to main and every release ([`scripts/first_run_smoke.sh`](scripts/first_run_smoke.sh)) and reports how long it takes.

Pick another model by its short name, for example `--model whisper-turbo` or `--model accurate`; `dalston models list` shows them all. Once installed, `dalston` works from any directory.

### Install from a release

Releases start with v0.2.0. From that release on you do not need the repository:

```bash
uv tool install "dalston-cli[local]"     # or: pip install "dalston-cli[local]"
dalston transcribe meeting.wav
```

or run the server as one container:

```bash
docker run -p 8000:8000 -v dalston-data:/data ghcr.io/ssarunic/dalston:lite
```

See [Installation](docs/guides/installation.md) for both channels, and [CHANGELOG.md](CHANGELOG.md) for what each release contains.

### Use it from your AI assistant

Dalston includes an MCP server. Add it to an assistant that supports MCP and ask it to transcribe a file; the audio stays on your machine.

```json
{
  "mcpServers": {
    "dalston": {
      "command": "uvx",
      "args": ["--from", "dalston-mcp[local]", "dalston-mcp"]
    }
  }
}
```

See [Using Dalston from an AI assistant](docs/guides/25-using-with-ai-agents.md) for the tools, what the server may read, and how to run it from a checkout before v0.2.0 is published.

### What the local server does not do yet

The single-process local mode covers batch transcription with faster-whisper models. Real-time streaming, GPU engines (Parakeet, Voxtral), the web console's fleet views, and multi-node scheduling need the full stack:

```bash
make dev      # Postgres, Redis, MinIO, gateway, orchestrator and CPU engines on Docker
```

See [Pick your deployment](docs/guides/02-pick-your-deployment.md) for laptop, spot GPU and always-on AWS set-ups.

## Why Dalston

**Private by default** — audio never leaves your machine or your cloud account.

**Drop-in integration** — OpenAI and ElevenLabs compatible APIs mean you can point existing code at Dalston. The native API adds multi-engine routing, pipeline customization, and detailed engine metadata.

**Pluggable** — mix and match transcription, alignment, diarization, and PII detection models. Apache 2.0.

**Cost-aware at scale** — run locally or on on-demand/spot cloud engines. Cloud prices change by region and date; use the dated inputs in the [cost estimator](docs/guides/51-aws-cost-estimator.md).

## Features

- **Batch & Real-time** — File uploads or WebSocket streaming
- **Speaker Diarization** — Identify who said what
- **Word Timestamps** — Precise timing for every word
- **OpenAI & ElevenLabs Compatible** — Drop-in replacement for existing integrations
- **Modular Engines** — Faster Whisper, NeMo Parakeet, Voxtral, Pyannote, and more
- **Private by Default** — Runs entirely on your infrastructure, no data leaves your environment

## Documentation

**Start here:**

- [Quickstart](docs/guides/01-quickstart.md) — first transcript in 5 minutes
- [Pick your deployment](docs/guides/02-pick-your-deployment.md) — laptop / spot GPU / 24/7 AWS
- [Configuration](docs/reference/configuration.md) — generated environment reference
- [All guides →](docs/guides/) — engines, real-time, cost, principles

**Engineering reference:**

- [Documentation hub](docs/README.md) · [Architecture](docs/specs/ARCHITECTURE.md) · [REST API](docs/specs/batch/API.md) · [WebSocket API](docs/specs/realtime/WEBSOCKET_API.md)

## License

[Apache 2.0](LICENSE)
