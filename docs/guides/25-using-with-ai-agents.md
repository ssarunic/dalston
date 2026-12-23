# Using Dalston from an AI assistant

Dalston ships an [MCP](https://modelcontextprotocol.io) server, `dalston-mcp`.
With it, an assistant that supports MCP can transcribe a recording when you
ask, and then work with the text: summarise it, pull out decisions, answer
questions about it.

By default it uses a Dalston server on your own machine, which it starts the
first time it is needed. In that set-up your audio is not sent to anyone.

## Set up

Add this to your MCP client's configuration. Where that lives depends on the
client; look for "MCP servers" in its settings.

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

That needs [uv](https://docs.astral.sh/uv/) installed. The first transcription
downloads the default model (about 145 MB) and takes longer than later ones.

From a checkout of this repository, before a release is on PyPI:

```bash
uv venv && uv pip install -e ".[lite]" -e ./sdk -e ./cli -e ./mcp
```

and use `"command": "/path/to/dalston/.venv/bin/dalston-mcp"` with no `args`.

## Try it

Give the assistant the full path of a file:

> Transcribe /Users/ana/Recordings/standup.m4a and list what each person
> agreed to do.

The assistant calls `transcribe`, gets the text back, and does the rest
itself. Paths must be absolute; the server refuses relative ones.

## Tools

| Tool | What it does | Changes anything? |
| --- | --- | --- |
| `transcribe` | Transcribe a local file or a URL | Creates a job |
| `get_job` | Status of a job, and its transcript once finished | No |
| `list_jobs` | Recent jobs, newest first | No |
| `get_transcript` | One page of a finished transcript, by position or time range | No |
| `list_models` | Models the server knows and which are downloaded | No |
| `pull_model` | Download a model | Downloads files |
| `server_status` | Whether the server is up and what it can do | No |

The read-only tools are marked as such, so a client can let them run without
asking. There are deliberately no tools for deleting jobs, managing API keys
or changing settings.

### Long recordings

`transcribe` waits up to two minutes. If the recording is not finished by
then it returns an id, and the assistant continues with `get_job`. With the
local server that id starts with `pending-` and lasts until the assistant
restarts the MCP server. No call
is held open for more than ten minutes.

A transcript longer than about 20,000 characters is cut at a segment boundary.
The result says so and names the `get_transcript` call that returns the next
part, so a two-hour recording does not flood the assistant's context.

### Choosing a model

The assistant can pass a model by its short name. `fast`, `balanced` and
`accurate` always work on the local server; `list_models` shows the rest.
Without a choice the server's default is used.

### Speaker labels

`transcribe` has a `speakers` option. It needs a server with a diarization
engine. The single-process local server does not include one, so use a
[full deployment](02-pick-your-deployment.md) for "who said what".

## What it can read

The server reads only files inside the directories you allow, which by default
is your home directory. Before reading, it resolves symlinks and checks where
the real file is, so a link inside an allowed directory cannot point it at a
file outside. Files inside hidden directories (`~/.ssh`, `~/.config` and the
like) are refused unless you list that directory yourself.

A file the assistant names is uploaded to the Dalston server you configured.
With the default local server that is a process on your machine. If you point
`DALSTON_SERVER` at a remote server, the audio goes there.

To narrow access, set the allowed directories:

```json
{
  "mcpServers": {
    "dalston": {
      "command": "uvx",
      "args": ["--from", "dalston-mcp[local]", "dalston-mcp"],
      "env": {
        "DALSTON_MCP_ALLOWED_DIRS": "/Users/ana/Recordings:/Users/ana/Downloads"
      }
    }
  }
}
```

## Settings

| Variable | Meaning | Default |
| --- | --- | --- |
| `DALSTON_SERVER` | URL of the Dalston server | `http://127.0.0.1:8000` |
| `DALSTON_API_KEY` | API key, for a server that requires one | none |
| `DALSTON_MCP_ALLOWED_DIRS` | Directories audio may be read from, separated by `:` (`;` on Windows) | your home directory |
| `DALSTON_MCP_WAIT_SECONDS` | How long `transcribe` waits before returning a job id, at most 600 | `120` |
| `DALSTON_MCP_MAX_CHARS` | Largest transcript returned in one result | `20000` |

## Using a server that already runs

To use a team server or the Docker image instead of a local server started on
demand, install without the `local` extra and say where the server is:

```json
{
  "mcpServers": {
    "dalston": {
      "command": "uvx",
      "args": ["dalston-mcp"],
      "env": {
        "DALSTON_SERVER": "https://dalston.example.com",
        "DALSTON_API_KEY": "<your key>"
      }
    }
  }
}
```

If that server cannot be reached, tool calls fail with a message saying so.
A local server is never started in its place.

## How it behaves on the local server

- The local server does not keep jobs unless asked to, so `list_jobs` is
  usually empty there. The MCP server remembers the last few transcripts it
  produced, which is what lets `get_transcript` page through a long one. That
  memory lasts as long as the MCP server process.
- The local server stops by itself after a period without use and is started
  again on the next call.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| "the local server is not installed" | The client is running plain `dalston-mcp`. Use `dalston-mcp[local]`, or set `DALSTON_SERVER`. |
| "is outside the directories this server may read" | Move the file, or add its directory to `DALSTON_MCP_ALLOWED_DIRS`. |
| "Cannot reach the Dalston server" | Check `DALSTON_SERVER`. For a local server, look at `~/.dalston/logs/ghost-server.log`. |
| The first call is slow | It is downloading the model. Later calls reuse it. |
