# Agent integrations

The common interface is a local MCP stdio process. Each process is bound to one repository with `--root`; tool arguments cannot switch it to a different root. It needs filesystem access to that repository and write access to its configured cache directory.

For actual investigation recipes and MCP argument examples, see the [query guide](querying.md) or [hướng dẫn truy vấn tiếng Việt](querying.vi.md).

## Codex

Merge [examples/codex-config.toml](../examples/codex-config.toml) into your Codex `config.toml`, replacing the absolute executable and project paths. Alternatively register a server from the CLI:

```sh
codex mcp add code-graph -- /absolute/path/to/code-graph/.venv/bin/code-graph --root /absolute/path/to/project serve
```

Use [skills/code-graph/SKILL.md](../skills/code-graph/SKILL.md) as the optional agent skill. Follow your client's skill installation workflow; the MCP server works without installing the skill.

Configuration reference: [official Codex MCP guide](https://developers.openai.com/codex/mcp).

## Claude Code plugin

The root `.claude-plugin/plugin.json`, `.mcp.json`, and `skills/code-graph/` form the plugin. Load it locally:

```sh
claude --plugin-dir /absolute/path/to/code-graph
```

Start Claude in the target project and activate the Python environment containing the parser extras first. `.mcp.json` uses `python3`, `${CLAUDE_PLUGIN_ROOT}/scripts/code_graph.py`, and `${CLAUDE_PROJECT_DIR}` so the plugin source and target source are independent. This also works for a target different from the plugin checkout. Loading the plugin does not automatically build a graph; the agent uses `graph_build` when needed. Normal builds reuse unchanged extraction fragments; `graph_build` accepts `full: true` to reparse everything. Run the CLI `watch` in a separate terminal to keep the shared cache updated while the MCP server serves queries.

Reference: [official Claude plugin manifest reference](https://code.claude.com/docs/en/plugins-reference).

## Other MCP clients

Use [examples/mcp.json](../examples/mcp.json) with clients that accept an `mcpServers` object. If a client expects a different configuration shape, keep the same command and arguments in its stdio server settings. The executable runs locally, needs no credentials, and writes only JSON-RPC messages to stdout.

Supported negotiated protocol versions: `2025-11-25`, `2025-06-18`, and `2024-11-05`. The server implements initialize, ping, tools/list, tools/call, and notifications; it advertises only tools. It does not implement resources, prompts, HTTP transport, background tasks, or newer stateless protocol revisions. Requests execute sequentially; an active build occupies that server process until completion.

References: [MCP stdio transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) and [MCP tools](https://modelcontextprotocol.io/specification/2025-06-18/server/tools).

## Check a connection

Ask the agent to call `graph_status`, `graph_build`, and then `graph_search` for a known declaration. `graph_context` should return repository-relative paths, source lines, a generation ID, and budget metadata. If extraction fails, inspect the reported file or missing grammar. No client credentials or API keys are needed by Code Graph.
