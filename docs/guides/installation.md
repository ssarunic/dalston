# Installation

Dalston is released through two channels: Python packages and one Docker
image. Both give you the local server: gateway, orchestrator and the
faster-whisper engine in a single process, on CPU, with SQLite and local files.
For GPU engines, real-time streaming and multi-node deployments see
[Pick your deployment](02-pick-your-deployment.md).

Releases start with v0.2.0. To run an unreleased version, install from source
as described in the [quickstart](01-quickstart.md).

## Python packages

Requires Python 3.11, 3.12 or 3.13 on Linux or macOS.

```bash
uv tool install "dalston-cli[local]"
dalston transcribe meeting.wav
```

`pip install "dalston-cli[local]"` works too. To try it without installing:

```bash
uvx --from "dalston-cli[local]" dalston transcribe meeting.wav
```

The first `transcribe` starts a server in the background on `127.0.0.1` and
downloads the default model. Stop it with `dalston server stop`.

| Package | What it is |
| --- | --- |
| `dalston-cli` | The `dalston` command. On its own it is a thin client for a server running elsewhere. |
| `dalston-cli[local]` | The command plus the local server (`dalston[lite]`). |
| `dalston[lite]` | The server and the faster-whisper engine, without the command-line tool. |
| `dalston-sdk` | Python client library. |
| `dalston-mcp` | MCP server for AI assistants. `dalston-mcp[local]` includes the local server. |

The four packages are released together and share one version number.

### For an AI assistant

`dalston-mcp` is the MCP server. It is normally run by the assistant, not
installed by hand; see
[Using Dalston from an AI assistant](25-using-with-ai-agents.md).

```bash
uvx --from "dalston-mcp[local]" dalston-mcp
```

## Docker

```bash
docker run -d --name dalston -p 8000:8000 -v dalston-data:/data ghcr.io/ssarunic/dalston:lite
docker logs dalston
```

The container listens on all interfaces, so API-key security is on. On first
start the log shows a generated admin key; it is shown once. To choose the key
yourself, pass it in:

```bash
docker run -d --name dalston -p 8000:8000 -v dalston-data:/data \
  -e DALSTON_API_KEY="<your key>" ghcr.io/ssarunic/dalston:lite
```

Then call the API:

```bash
curl -H "Authorization: Bearer <your key>" \
  -F file=@meeting.wav http://localhost:8000/v1/audio/transcriptions
```

`/data` holds the SQLite database, job artifacts and downloaded models. Keep it
on a volume so models are not downloaded again after a restart.

Image tags: `:lite` is the latest release, `:0.2` the latest patch of a minor,
`:0.2.0` an exact version. Images are built for `linux/amd64` and
`linux/arm64`.

## What is not covered

- Windows is not tested.
- There is no GPU variant of the lite image; GPU engines run as separate
  containers in the full stack.
- Speaker diarization is not part of the local server's default install.
