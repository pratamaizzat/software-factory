---
name: setup
description: >-
  Use this skill when the user invokes /setup or asks to initialize or configure
  a repository for the software-factory workflow by scanning the codebase and
  generating .factory/config.json and .factory/check.sh.
---

# Setup

Scans a target repository once to generate the committed **`.factory/config.json`** profile and executable **`.factory/check.sh`** (`--fast` and `--full`) used by `builder`, reviewers, `approver`, and future factory skills. Ensures `.factory/runs/` is gitignored while keeping `.factory/config.json` and `.factory/check.sh` trackable.

## Execution Model

- **Scoped writes only:** Only creates/updates `.factory/config.json`, `.factory/check.sh`, and the `.factory/runs/` entry in `.gitignore`. Never modifies application source files and never auto-commits.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your own `AGENTS.md` / `CLAUDE.md`.

## Steps

1. **Scan the repository:**
   ```bash
   python3 <skill_dir>/scripts/scan_repo.py --repo-dir .
   ```
   - Inspects manifests, stacks, UI directories, `.github/workflows/*.yml`, custom scripts, convention docs, installed local tools (including `visual_capture_tools`), existing `.factory/` state, and GitHub auto-merge / branch protection settings.
   - Falls back gracefully when offline or if GitHub settings cannot be queried.
2. **Read key repo conventions and CI workflows:**
   - Read discovered convention docs (e.g. `AGENTS.md`, `ARCHITECTURE.md`) and `.github/workflows/*.yml` so the generated checks mirror the repository's real quality gates instead of generic guesses.
3. **Write `.factory/config.json` (`schema_version: "1.0"`):**
   - `project`: `name`, `stacks`, `default_branch`, `conventions`
   - `issue_tracker`: `default_label` (`"factory"`), `needs_info_label` (`"needs-info"`)
   - `checks`: `script` (`".factory/check.sh"`), `fast_steps`, `full_steps`, `ci_only_skipped` (heavy CI jobs such as multi-OS matrices or sharded mutation testing)
   - `reviews`: `always` (`["code", "security"]`), `conditional` (add `ui` and `ux` triggered by detected `ui_globs` only when `has_ui` is `true`)
   - `builder`: `max_check_retries` (`3`), `max_review_cycles` (`2`)
   - `evidence`: `asset_host` (`"orphan_branch"` with `asset_branch: "factory-assets"` when `has_ui`, `"none"` otherwise; `"custom_command"` supported), `preview_command`
   - `approver`: `auto_merge_enabled` (`true` only when GitHub `allow_auto_merge` AND branch protection are active; `false` otherwise), `merge_method` (`"squash"`), `require_human_globs` (high-risk paths such as auth, security, policy, migrations, CI workflows)
   - Optional `extensions`: reserved object for future domain-specific skills beyond `builder`.
4. **Write executable `.factory/check.sh` (`chmod +x`):**
   - Start with `#!/usr/bin/env bash` and `set -euo pipefail`.
   - Accept `--fast` (default) and `--full`, printing clear `==> [step]` banners.
   - `--fast`: quick checks suitable inside the `builder` retry loop (format, lint, custom guardrail scripts, targeted checks).
   - `--full`: comprehensive local verification before review and `approver` (full test suite, doc tests, build/coverage).
   - Use only tools confirmed in `available_tools` (or print clear instructions when an optional `--full` tool is missing).
5. **Update `.gitignore` safely:**
   - Ensure `.factory/runs/` is present.
   - If `.gitignore` currently ignores all of `.factory/`, replace `.factory/` with `.factory/runs/` so `.factory/config.json` and `.factory/check.sh` remain trackable.
6. **Validate:**
   ```bash
   python3 <skill_dir>/scripts/validate_setup.py --repo-dir .
   ```
   - Fix every error reported on `stderr` until exit code `0`.
7. **Self-test `--fast` on the clean repo:**
   ```bash
   ./.factory/check.sh --fast
   ```
   - Confirm it exits `0` cleanly (if a pre-existing failure occurs on `main`, report it clearly instead of modifying application source files).
8. **Hand back for review & commit:**
   - Leave `.factory/config.json`, `.factory/check.sh`, and `.gitignore` uncommitted for human review.
   - Summarize: detected stacks, `--fast` steps, `--full` steps, CI-only skipped jobs, conditional UI/UX review triggers, asset hosting mode, detected `visual_capture_tools` (noting that if none are installed on the machine, `/approver` gracefully falls back to structured verification transcripts instead of hard-blocking), and GitHub auto-merge / branch protection readiness.
