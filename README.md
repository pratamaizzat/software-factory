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
│   ├── factory/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral full-pipeline orchestrator brief
│   │   └── SKILL.md                   # End-to-end ingest -> intake -> [checkpoint] -> spec-writer -> builder -> approver
│   ├── ingest/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral read-only subagent brief
│   │   ├── SKILL.md                   # GitHub issue intake & filtering skill
│   │   └── scripts/
│   │       └── fetch_issues.py        # Deterministic GraphQL fetcher (JSON/Markdown)
│   ├── setup/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral setup engineer brief
│   │   ├── SKILL.md                   # Repo scan, .factory/config.json & check.sh generator
│   │   └── scripts/
│   │       ├── scan_repo.py           # Manifest, CI, UI, tools & GitHub settings scanner
│   │       └── validate_setup.py      # Config, check.sh syntax & .gitignore validator
│   ├── intake/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral intake analyst brief
│   │   ├── SKILL.md                   # Verification, dispositions, NEEDS-INFO & handoff skill
│   │   └── scripts/
│   │       ├── needs_info_action.py   # NEEDS-INFO marker, reply check & comment/label helper
│   │       └── render_intake.py       # Intake v2 JSON validator, Markdown renderer & handoff writer
│   ├── spec-writer/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral spec writer brief
│   │   ├── SKILL.md                   # EARS requirements, design, decisions & Draft PR skill
│   │   └── scripts/
│   │       ├── publish_draft_pr.py    # Isolated worktree branch & Draft PR publisher/updater
│   │       └── render_spec.py         # Spec JSON validator, traceability & Draft PR renderer
│   ├── builder/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral software builder brief
│   │   ├── SKILL.md                   # Worktree TDD builder, check loop, parallel reviews & escalation
│   │   └── scripts/
│   │       ├── escalate_pr.py         # WIP push & structured Draft PR escalation comment helper
│   │       ├── prepare_worktree.py    # Isolated worktree setup, DAG sort & TEST-* seam mapper
│   │       ├── select_reviewers.py    # Diff glob matcher selecting standalone review skills
│   │       └── validate_build_report.py # Review verdict & generic build-report validator/renderer
│   ├── review-code/
│   │   ├── AGENT-BRIEF.md             # Read-only code reviewer brief
│   │   └── SKILL.md                   # Standalone & pipeline code/spec/test review skill
│   ├── review-security/
│   │   ├── AGENT-BRIEF.md             # Read-only security reviewer brief
│   │   └── SKILL.md                   # Standalone & pipeline security audit skill
│   ├── review-ui/
│   │   ├── AGENT-BRIEF.md             # Read-only UI reviewer brief
│   │   └── SKILL.md                   # Standalone & pipeline visual UI review skill
│   ├── review-ux/
│   │   ├── AGENT-BRIEF.md             # Read-only UX/accessibility reviewer brief
│   │   └── SKILL.md                   # Standalone & pipeline UX & accessibility review skill
│   ├── approver/
│   │   ├── AGENT-BRIEF.md             # Harness-neutral approval & proof gate brief
│   │   ├── SKILL.md                   # Proof comment, Draft -> Ready, auto-merge/label & cleanup skill
│   │   └── scripts/
│   │       ├── evaluate_gate.py       # Gate decision & non-blocking evidence plan evaluator
│   │       ├── publish_approval.py    # Proof comment, Draft -> Ready, --auto merge/label & cleanup
│   │       └── upload_evidence.py     # Orphan-branch, custom-command & none asset uploader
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
