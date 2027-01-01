# Software Factory

[![CI](https://github.com/pratamaizzat/software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/pratamaizzat/software-factory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](https://www.python.org/)

An autonomous, harness-neutral GitHub issue-to-PR pipeline packaged as portable agent skills and deterministic, stdlib-only Python helper scripts. It takes labeled GitHub issues from lossless ingestion and triage through EARS specifications, isolated worktree TDD builds, standalone code/security/UI/UX reviews, visual proof upload, and safe Draft-to-Ready merge gating.

## When to Use It

| Workflow | Recommended Approach | Why |
| --- | --- | --- |
| Interactive coding at your keyboard | Direct session + `./.factory/check.sh --full` | Faster and cheaper; you act as the reviewer and merge gate. |
| Unattended / async issue-to-PR automation | **`/factory`** pipeline | Adds lossless triage, `NEEDS-INFO` anti-spam comments, `require_human_globs` overrides, visual proof hosting, slow-CI-safe `--auto` merge, and Draft PR escalation. |

## Pipeline Overview

```mermaid
flowchart LR
    S["/setup"] --> I["/ingest"]
    I --> T["/intake"]
    T --> C["Human Checkpoint"]
    C --> W["/spec-writer"]
    W --> B["/builder"]
    B --> R["review-*"]
    R --> B
    B --> A["/approver"]
```

- **Repository Setup (`/setup`):** Scans stacks, CI checks, local capture tools, and GitHub settings to generate committed `.factory/config.json` and `.factory/check.sh`.
- **Triage (`/ingest` -> `/intake`):** Losslessly fetches issues, verifies duplicates/already-fixed items against the codebase, posts/resolves `NEEDS-INFO` comments with anti-spam markers, and emits a grounded handoff.
- **Specification (`/spec-writer`):** Turns the selected issue into EARS requirements, `Given/When/Then` acceptance criteria, decisions with evidence, and atomic tasks on a Draft PR.
- **Build & Review (`/builder` + `review-*`):** Implements tasks in an isolated git worktree with per-task `tdd_mode`, runs bounded check loops, executes `combined` or `parallel` read-only reviews, and escalates cleanly on retry exhaustion.
- **Approval Gate (`/approver`):** Evaluates risk globs, attaches Before/After visual proof when available (3-tier non-blocking fallback), flips Draft -> Ready, arms `gh pr merge --auto` or labels `needs-human-review`, and cleans up the worktree.

## Included Skills

| Skill | Purpose | Standalone |
| --- | --- | --- |
| `factory` | End-to-end live orchestrator (`ingest` -> `intake` -> checkpoint -> `spec-writer` -> `builder` -> `approver`). | Pipeline orchestrator |
| `setup` | Scans the repository and generates `.factory/config.json` and `.factory/check.sh`. | Yes |
| `ingest` | Losslessly fetches and normalizes GitHub issues via GraphQL. | Yes |
| `intake` | Verifies issues, assigns dispositions, handles `NEEDS-INFO`, and creates `spec_handoff`. | Yes |
| `spec-writer` | Produces EARS specifications, traceability, decisions, and Draft PRs. | Yes |
| `builder` | Executes spec tasks in isolated worktrees with checks, reviews, and escalation. | Yes |
| `approver` | Captures/uploads proof, evaluates merge gates, flips Draft -> Ready, and cleans up. | Yes |
| `review-code` | Read-only code quality, spec compliance, and test review. | Yes |
| `review-security` | Read-only security, auth/authz, injection, and secret-leak review. | Yes |
| `review-ui` | Read-only visual UI, layout, token, and responsive review. | Yes |
| `review-ux` | Read-only UX flow, microcopy, feedback state, and accessibility review. | Yes |

## Prerequisites

- **Git**
- **GitHub CLI (`gh`)** — authenticated (`gh auth status`) for live issue and PR operations
- **Python `>= 3.10`** — standard library only (zero `pip` dependencies)

## Installation

### Google Antigravity

Install directly via the Antigravity CLI:

```bash
agy plugin install https://github.com/pratamaizzat/software-factory
```

Or install from a local clone:

```bash
agy plugin install ./software-factory
```

To register the plugin in place, add its parent directory to `~/.gemini/config/plugins.json` (global) or `.agents/plugins.json` (workspace):

```json
{
  "entries": [
    {
      "path": "<path-to-plugins-dir>"
    }
  ]
}
```

### Claude Code

Install from this repository's marketplace manifest:

```text
/plugin install software-factory --marketplace pratamaizzat/software-factory
```

Or load a local clone for one session:

```bash
claude --plugin-dir ./software-factory
```

Plugin skills are namespaced, so invoke them as `/software-factory:setup`, `/software-factory:factory`, `/software-factory:review-code`, and so on.

### Other Agent Harnesses (Skills CLI, OpenAI Codex)

All skills follow a harness-neutral pure-skills structure (minimal `name`/`description` frontmatter, vendor-free `AGENT-BRIEF.md`, stdlib-only Python scripts, and plain-chat checkpoints). Cross-harness packaging and live smoke testing are tracked in:

- [#6](https://github.com/pratamaizzat/software-factory/issues/6) — `npx skills@latest add pratamaizzat/software-factory` packaging
- [#7](https://github.com/pratamaizzat/software-factory/issues/7) — OpenAI Codex compatibility verification

## Quickstart

1. **Configure a target repository once:**

   ```text
   /setup
   ```

   Commit the generated `.factory/config.json` and `.factory/check.sh` (keep `.factory/runs/` in `.gitignore`).

2. **Run the full pipeline on `factory`-labeled issues:**

   ```text
   /factory
   ```

3. **Or invoke individual skills standalone:**

   ```text
   /intake
   /review-code
   /review-security
   ```

## Repository Layout

```text
software-factory/
├── plugin.json                        # Plugin manifest
├── .claude-plugin/                    # Claude Code plugin & marketplace manifests
├── assets/
│   └── logo.svg                       # Plugin icon
├── skills/
│   ├── factory/                       # End-to-end pipeline orchestrator
│   ├── setup/                         # Repo scan & .factory/{config.json,check.sh}
│   ├── ingest/                        # Lossless GitHub issue fetcher
│   ├── intake/                        # Verification, dispositions, NEEDS-INFO & handoff
│   ├── spec-writer/                   # EARS specs & Draft PR publisher
│   ├── builder/                       # Worktree TDD builder, reviews & escalation
│   ├── approver/                      # Proof upload, Draft -> Ready, gate & cleanup
│   ├── review-code/                   # Standalone & pipeline code reviewer
│   ├── review-security/               # Standalone & pipeline security reviewer
│   ├── review-ui/                     # Standalone & pipeline UI reviewer
│   └── review-ux/                     # Standalone & pipeline UX/accessibility reviewer
├── tests/                             # Unit tests + skill/repo hygiene checks
├── .github/
│   ├── ISSUE_TEMPLATE/                # Bug report & feature request forms
│   ├── PULL_REQUEST_TEMPLATE.md
│   └── workflows/ci.yml               # GitHub Actions CI matrix (Python 3.10, 3.12)
├── LICENSE                            # MIT License
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── CHANGELOG.md
└── README.md
```

## Development & Verification

Run the full unit and hygiene test suite:

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

Validate the plugin manifests strictly (when the matching CLI is installed):

```bash
agy plugin validate . --strict
claude plugin validate . --strict
```

See [CONTRIBUTING.md](./CONTRIBUTING.md), [SECURITY.md](./SECURITY.md), and [CHANGELOG.md](./CHANGELOG.md) for guidelines, vulnerability reporting, and release history.

## License

Licensed under the [MIT License](./LICENSE).
