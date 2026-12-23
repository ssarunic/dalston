# MCP Server for Dalston

|              |                                                              |
| ------------ | ------------------------------------------------------------ |
| **Idea**     | Expose Dalston as an MCP server so assistants and agents can use it |
| **Status**   | Built. See [M109](../plan/milestones/M109-mcp-server.md)      |

The batch half of this idea shipped as the `dalston-mcp` package:

- How to use it: [Using Dalston from an AI assistant](../guides/25-using-with-ai-agents.md)
- What was built and why: [M109: MCP Server](../plan/milestones/M109-mcp-server.md)

Still open from the original proposal, and not planned yet:

- **Real-time tools.** Streaming audio does not fit request/response tools,
  and the local server has no real-time mode.
- **Serving MCP over HTTP from the gateway**, so a remote assistant can
  connect without installing anything. It needs an auth design first.
- **Administrative tools** (keys, webhooks, retention). Left out on purpose:
  an assistant should not hold them by default.
