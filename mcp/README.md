# dalston-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant
transcribe audio with [Dalston](https://github.com/ssarunic/dalston). By
default it uses a Dalston server on your own machine, started on first use, so
recordings are not sent anywhere.

## Set up

Add this to your MCP client's configuration:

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

Then ask your assistant to transcribe a file by its full path.

`dalston-mcp[local]` includes the local server. Plain `dalston-mcp` is a thin
client for a Dalston server that already runs somewhere; set `DALSTON_SERVER`
and `DALSTON_API_KEY` for it.

## Tools

| Tool | What it does |
| --- | --- |
| `transcribe` | Transcribe a local file or URL. Returns the transcript, or a job id if it takes longer than the wait. |
| `get_job` | Status of a job, and its transcript once finished. |
| `list_jobs` | Recent jobs, newest first. |
| `get_transcript` | One page of a finished transcript, by segment offset or time range. |
| `list_models` | Models the server knows and which are downloaded. |
| `pull_model` | Download a model. |
| `server_status` | Whether the server is up and what it can do. |

There is no tool that deletes anything.

## Settings

Set as environment variables of the MCP server.

| Variable | Meaning | Default |
| --- | --- | --- |
| `DALSTON_SERVER` | URL of the Dalston server | `http://127.0.0.1:8000` |
| `DALSTON_API_KEY` | API key, for a server that needs one | none |
| `DALSTON_MCP_ALLOWED_DIRS` | Directories the server may read audio from, separated by `:` (`;` on Windows) | your home directory |
| `DALSTON_MCP_WAIT_SECONDS` | How long `transcribe` waits before handing back a job id (at most 600) | `120` |
| `DALSTON_MCP_MAX_CHARS` | Largest transcript returned in one result | `20000` |

## What it can read

Only files inside the allowed directories, after following symlinks, and not
inside hidden directories such as `~/.ssh` unless you list one explicitly. The
file is uploaded to the server at `DALSTON_SERVER`; with the default local
server that is your own machine.

Full guide: [Using Dalston with AI agents](https://github.com/ssarunic/dalston/blob/main/docs/guides/25-using-with-ai-agents.md).

## Licence

Apache-2.0.
