# M109: MCP Server

|                    |                                                              |
| ------------------ | ------------------------------------------------------------ |
| **Goal**           | Let AI agents and assistants transcribe audio through Dalston by shipping an MCP server that wraps the gateway API |
| **Duration**       | 4–5 days                                                     |
| **Dependencies**   | M107 (Release Pipeline and v0.2), M12 (Python SDK); M108 (Short Model Names) recommended |
| **Deliverable**    | `dalston-mcp` package with a stdio server and seven tools, zero-config local start, agent set-up guide with copy-paste client configuration, tests against a fake gateway |
| **Status**         | Completed                                                    |

## Implementation notes

Differences from the plan below:

- **MCP SDK 2.x.** The package is built on `mcp>=2.4,<3`, where the high-level server class is `MCPServer` (the 1.x `FastMCP` was renamed).
- **Tests live in `tests/unit/test_mcp_server.py`**, not `mcp/tests/`, so the existing CI test job runs them. They drive the server through the SDK's in-process client and fake the gateway at the HTTP layer, so the Dalston SDK's request building and error mapping are covered too.
- **The end-to-end check is `scripts/mcp_smoke.py`**, called from `scripts/first_run_smoke.sh`, rather than a pytest integration test. It runs the real stdio server in the first-run CI job on Linux and macOS, from built wheels: once against a running local server and once from nothing, where the first tool call has to start the server.
- **A small memory of finished jobs.** The plan said the server holds no state. The local server does not store jobs by default, so `get_transcript` could not page a transcript that `transcribe` had truncated. The MCP server keeps the last 16 finished jobs in memory for that. Nothing is written to disk.
- **Subtitles are built in the MCP server** from the segments instead of calling the export route, for the same reason.
- **Hidden directories are refused** inside an allowed directory unless listed by name. The default allow-list is the home directory, which contains `~/.ssh` and similar; a file named by the assistant is uploaded to the configured server.
- **`get_job` takes `wait_seconds`** so an assistant can wait for a long job in one call instead of polling.
- **`cli/dalston_cli/bootstrap` exports `ensure_local_server`**, the stable entry point the MCP server calls. It never starts a local server for a remote URL.
- **Found and fixed on the way:** `GET /v1/engines` failed on the local server (the engine registry assumed Redis); the SDK showed gateway errors as raw JSON.
- **Not done:** speaker labels on the local server. The tool has the option and reports clearly that the local server has no diarization engine.

## User Story

> *"As someone working with an AI assistant, I want to say 'transcribe this recording and tell me what was decided', so that the audio never leaves my machine and I never touch an API."*

---

## Outcomes

| Scenario | Current | After M109 |
| -------- | ------- | ---------- |
| Agent needs a transcript | It has to be told to shell out to the CLI or hand-write HTTP calls | It calls the `transcribe` tool with a file path |
| Set-up in an MCP client | Not possible | One JSON block running `uvx --from "dalston-mcp[local]" dalston-mcp` |
| No Dalston server running | — | The MCP server starts the local lite server on first use, as the CLI does |
| Two-hour recording | — | `transcribe` returns a job id when its wait budget runs out; the agent polls with `get_job` |
| Long transcript in a small context window | — | Tools return compact text by default and page on request |

---

## Motivation

`docs/icebox/mcp-server.md` already makes the argument and rates this as
likely more important than the web console in the long run. It has stayed in
the icebox while the console grew to nineteen pages.

It is cheap because of where it sits: it is a client of the gateway, next to
the CLI and SDK, and needs no change to the orchestrator or engines. It is
valuable now because local, private transcription is exactly what an agent
working on someone's files needs, and a hosted API cannot offer that.

This milestone implements the batch half of the icebox proposal and supersedes
that document.

---

## Architecture

```
┌──────────────────┐  stdio (MCP)   ┌──────────────────────────────┐
│  MCP client      │◀──────────────▶│  dalston-mcp                 │
│  (assistant,     │                │                              │
│   IDE agent)     │                │  tools ─▶ dalston_sdk client │
└──────────────────┘                │  bootstrap ─▶ ghost server   │
                                    └──────────────┬───────────────┘
                                                   │ HTTP + API key
                                                   ▼
                                    ┌──────────────────────────────┐
                                    │  Gateway (lite or remote)    │
                                    └──────────────────────────────┘
```

The server holds no state of its own. Auth, rate limits, validation and audit
stay in the gateway.

---

## Steps

### 109.1: Package skeleton

**Files modified:**

- `mcp/pyproject.toml` *(new)* — package `dalston-mcp`, script `dalston-mcp`
- `mcp/dalston_mcp/__init__.py`, `server.py`, `config.py` *(new)*
- `mcp/README.md` *(new)*
- `.github/workflows/release.yml` — build and publish the fourth package
- `.github/workflows/ci.yml` — lint, type-check and test `mcp/`
- `.github/dependabot.yml` — add the new directory

**Deliverables:**

Built on the official MCP Python SDK, stdio transport.

Dependencies follow the same split as the CLI (M107.2):

```toml
dependencies = ["mcp", "dalston-sdk~=0.2.0", "dalston-cli~=0.2.0"]

[project.optional-dependencies]
local = ["dalston-cli[local]"]
```

Plain `dalston-mcp` is a thin client for a remote gateway: it has the
bootstrap module but not the server that module launches. `dalston-mcp[local]`
adds the gateway and the lite engine, so the zero-config start in 109.4 works
on a clean machine, through the same code path the CLI uses rather than a copy.
The documented local set-up always installs the `local` extra.

Configuration by environment only:

| Variable | Meaning | Default |
| -------- | ------- | ------- |
| `DALSTON_SERVER` | Gateway URL | `http://127.0.0.1:8000` |
| `DALSTON_API_KEY` | API key | none (local, security mode none) |
| `DALSTON_MCP_ALLOWED_DIRS` | Path prefixes the server may read audio from, separated by the OS path separator | the user's home directory |
| `DALSTON_MCP_WAIT_SECONDS` | How long `transcribe` blocks before returning a job id | `120` |

Logging goes to stderr with structlog; stdout belongs to the protocol.

---

### 109.2: Transcription tools

**Files modified:**

- `mcp/dalston_mcp/tools/transcribe.py` *(new)*
- `mcp/dalston_mcp/formatting.py` *(new)*

**Deliverables:**

| Tool | Does | Read-only |
| ---- | ---- | --------- |
| `transcribe` | Submit a local file or URL, wait up to the budget, return the transcript or a job id | no |
| `get_job` | Status, and the transcript when complete | yes |
| `list_jobs` | Recent jobs, newest first, cursor-paginated | yes |
| `get_transcript` | A page of a finished transcript by time range or segment offset | yes |

```python
async def transcribe(
    source: str,                      # absolute file path or http(s) URL
    model: str = "auto",              # short name (M108) or full id
    language: str | None = None,
    speakers: bool = False,           # run diarization
    output: Literal["text", "segments", "srt"] = "text",
    wait_seconds: int | None = None,
) -> TranscribeResult: ...
```

Behaviour that matters:

- **Paths.** Resolve symlinks, then require the real path to sit under an allowed directory. Refuse anything else with a message that names the setting.
- **Waiting.** Report progress through MCP progress notifications while polling. On budget expiry return `{job_id, status}` and say in the result text that `get_job` continues it. Never hold a tool call open indefinitely.
- **Size.** `text` output is speaker-labelled paragraphs with no per-word data. Results over a fixed character budget are truncated at a segment boundary with the total length and the `get_transcript` call that fetches the rest.
- **Errors.** Gateway error codes are passed through as tool errors with the gateway's own message; no retries beyond what the SDK does.

All blocking file reads go through `asyncio.to_thread`.

---

### 109.3: Model and status tools

**Files modified:**

- `mcp/dalston_mcp/tools/models.py` *(new)*
- `mcp/dalston_mcp/tools/status.py` *(new)*

**Deliverables:**

| Tool | Maps to | Read-only |
| ---- | ------- | --------- |
| `list_models` | `GET /v1/models` — name, languages, size, whether downloaded | yes |
| `pull_model` | `POST /v1/models/{id}/pull` — starts a download, reports progress, returns when ready or on budget expiry | no |
| `server_status` | `GET /health` and `GET /v1/engines` — what is running and what can be transcribed right now | yes |

Tool descriptions are written for a model to read: when to use the tool, what
a good `model` choice is for speed versus accuracy, and what to do when a
result is a job id. They are reviewed as carefully as the code.

Each tool carries the MCP read-only / destructive annotations so clients can
auto-approve the safe ones. There is deliberately no delete tool.

---

### 109.4: Zero-config local start

**Files modified:**

- `mcp/dalston_mcp/bootstrap.py` *(new)* — thin wrapper over `dalston_cli.bootstrap`
- `cli/dalston_cli/bootstrap/__init__.py` — export a stable entry point for reuse

**Deliverables:**

On the first tool call, if `DALSTON_SERVER` is local and nothing answers,
start the ghost server exactly as `dalston transcribe` does, including the
default-model ensure. If the server packages are not installed (plain
`dalston-mcp` without the `local` extra), the tool call fails with a message
that names the extra instead of a missing-module traceback. If the server is remote and unreachable, fail with a
clear message; never start a local server as a silent fallback for a remote
one.

Start-up of the MCP server itself must not block on this: clients time out
servers that are slow to answer `initialize`.

---

### 109.5: Tests

**Files modified:**

- `mcp/tests/test_tools.py`, `test_paths.py`, `test_formatting.py` *(new)*
- `tests/integration/test_mcp_first_run.py` *(new)*

**Deliverables:**

Unit tests drive the server through the MCP SDK's in-memory client against a
fake gateway. They cover the path allow-list (including symlink escape), wait
budget expiry, truncation at segment boundaries, and error pass-through.

One integration test runs the real stdio server against a real lite server
and transcribes `tests/audio/test_merged.wav`. It joins the M106 first-run job
so the agent path is gated the same way as the CLI path.

No test creates API keys; the integration test runs in local mode.

---

### 109.6: Docs

**Files modified:**

- `docs/guides/25-using-with-ai-agents.md` *(new)*
- `README.md` — a short "Use it from your AI assistant" section
- `docs/icebox/mcp-server.md` — replaced by a pointer to this milestone and the guide
- `docs/icebox/README.md`

**Deliverables:**

The guide gives the configuration block and one worked example prompt, and
states plainly what the server can read and that local mode sends no audio
off the machine.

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

---

## Non-Goals

- **Realtime session tools** — audio streaming does not fit request/response tools, and lite mode has no realtime yet. Revisit after lite gains realtime.
- **Streamable HTTP transport / hosting the MCP server in the gateway** — needs an auth design for remote clients. stdio covers the local use case.
- **Microphone capture** — a client concern.
- **Summaries, action items, translation** — the calling model does these from the transcript; the server's job is accurate text with speakers and times.
- **Administrative tools** (keys, webhooks, retention, delete) — an agent should not hold them by default.
- **A separate agent skill document** — the tool descriptions carry the guidance; add a skill only if real use shows they are not enough.

---

## Verification

```bash
# Server lists its tools (MCP inspector CLI, stdio)
npx @modelcontextprotocol/inspector --cli uvx --from "dalston-mcp[local]" dalston-mcp --method tools/list \
  | jq -e '[.tools[].name] | index("transcribe") != null'

# End to end against a local lite server
npx @modelcontextprotocol/inspector --cli uvx --from "dalston-mcp[local]" dalston-mcp \
  --method tools/call --tool-name transcribe \
  --tool-arg source="$PWD/tests/audio/test_merged.wav" | jq '.'

# Path outside the allow-list is refused
npx @modelcontextprotocol/inspector --cli uvx --from "dalston-mcp[local]" dalston-mcp \
  --method tools/call --tool-name transcribe --tool-arg source=/etc/hosts | jq -e '.isError == true'

pytest mcp/tests -q
```

---

## Checkpoint

- [x] `dalston-mcp` builds, is published by the release workflow, and starts over stdio
- [ ] `transcribe`, `get_job`, `list_jobs`, `get_transcript` work against lite and distributed servers (verified against the lite server and a fake gateway; not run against a distributed stack)
- [x] `list_models`, `pull_model`, `server_status` work
- [x] File access is limited to allowed directories; symlink escape is tested
- [x] Long jobs hand back a job id instead of timing out
- [x] Large transcripts are truncated at a segment boundary with a way to fetch the rest
- [x] First tool call starts a local server when none is running (`local` extra); without the extra the error names it
- [x] End-to-end check in the first-run CI job (`scripts/mcp_smoke.py`)
- [x] Agent guide published; icebox entry retired
