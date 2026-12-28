# Software Factory Plugin

Starter Antigravity plugin bundling rules, a skill, and a disabled lifecycle hook for software factory workflows.

## Directory Layout

```text
software-factory/
├── plugin.json                        # Plugin manifest
├── hooks.json                         # Lifecycle hooks (must live at plugin root)
├── rules/
│   └── AGENTS.md                      # Always-on plugin rules
├── skills/
│   ├── ingest/
│   │   ├── SKILL.md                   # GitHub issue intake & filtering skill
│   │   └── scripts/
│   │       └── fetch_issues.py        # Deterministic GraphQL fetcher (JSON/Markdown)
│   └── scaffold-feature/
│       └── SKILL.md                   # Starter on-demand workflow skill
├── scripts/
│   └── session-start.sh               # Hook script invoked by hooks.json
└── README.md
```

## Enabling the Starter Hook

The `session-bootstrap` hook in `hooks.json` is disabled by default (`"enabled": false`). To enable it, set `"enabled": true` in `hooks.json` and update `scripts/session-start.sh` to return valid protojson on `stdout`.

## Adding MCP Servers (Optional)

To expose MCP tools from this plugin, add a `mcp_config.json` file at the plugin root:

```json
{
  "mcpServers": {
    "my-server": {
      "command": "node",
      "args": ["./server.js"]
    },
    "remote-server": {
      "url": "https://mcp.example.com/mcp"
    }
  }
}
```

## Validate

```bash
agy plugin validate ./software-factory --strict
```

## Load or Install

- **Register in place** by adding the parent directory to `~/.gemini/config/plugins.json` (global) or `.agents/plugins.json` (workspace):

  ```json
  {
    "entries": [
      {
        "path": "/Users/pratamaizzat/Project/personal/ai/plugins"
      }
    ]
  }
  ```

- **Install via CLI:**

  ```bash
  agy plugin install ./software-factory
  ```
