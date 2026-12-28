---
name: factory
description: >-
  Use this skill when the user invokes /factory or asks to run the end-to-end
  software-factory pipeline sequentially (ingest -> intake -> spec-writer) on
  the current repository or a target GitHub repository URL.
---

# Factory

Sequential orchestrator chaining Steps 1–3 of the software factory: **`ingest` → `intake` → `spec-writer`**. Runs in **dry-run (preview) mode by default** so you can test the entire pipeline safely against any repository with **zero GitHub writes**, printing any drafted `NEEDS-INFO` comments and the full rendered Draft PR body directly in chat.

## Execution Modes

- **Dry-Run / Preview Mode (DEFAULT):**
  - **Zero GitHub writes:** Never posts comments, never edits labels, never creates/pushes branches, and never opens or updates Draft PRs.
  - For `needs_info` issues, runs `needs_info_action.py check` read-only, sets `needs_info_status: "draft"`, `label_applied: false`, `comment_url: null`, and prints the drafted `NEEDS-INFO` comment directly in chat.
  - For the rank-1 recommended `solve` issue, validates and renders the full Draft PR body and prints it directly in chat (skipping `publish_draft_pr.py publish` or running it with `--dry-run`).
- **Live Mode (explicit opt-in only — e.g. `--live` or explicit request to post/publish):**
  - Posts `NEEDS-INFO` comments & labels via `needs_info_action.py post` (and removes labels via `resolve` when answered).
  - Opens or updates the real Draft PR on `factory/issue-<N>` via `publish_draft_pr.py publish`.

## Execution Model

- **No source edits:** Never modify repository source files. Write local run artifacts under `.factory/` when inside the target repo, or `/tmp/software-factory/<owner>-<repo>/` when targeting an external repository URL. Never commit `.factory/` artifacts.
- **Direct or delegated:** Coordinate sequentially in the current session, or delegate each stage to a subagent using its companion `AGENT-BRIEF.md` (and [AGENT-BRIEF.md](./AGENT-BRIEF.md) when delegating the whole run).
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your own `AGENTS.md` / `CLAUDE.md`.

## Sequential Pipeline (Steps 1 → 2 → 3)

1. **Parse target & mode:**
   - Accept an optional target repository (`owner/repo` or GitHub URL such as `https://github.com/owner/repo`). If omitted, auto-detect from the current git workspace's `origin` remote.
   - Default to **Dry-Run** unless the user explicitly opts into **Live Mode** (`--live`).
   - Pick `<run_dir>`: `.factory/` if running inside the target repo, otherwise `/tmp/software-factory/<owner>-<repo>/`.

2. **Stage 1 — `ingest` (lossless fetch):**
   - Follow [`../ingest/SKILL.md`](../ingest/SKILL.md) and run:
     ```bash
     python3 <skill_dir>/../ingest/scripts/fetch_issues.py --format json [--repo <target>]
     ```
     Forward any user-requested overrides (`--label`, `--state`, `--limit`, `--page-size`, `--cursor`, `--sort`).
   - Save the output to `<run_dir>/ingest.json`.
   - If `summary.total_matched == 0`, present a concise summary showing 0 matched issues and stop.

3. **Stage 2 — `intake` (verify, classify, draft `NEEDS-INFO`, build `spec_handoff`):**
   - Follow [`../intake/SKILL.md`](../intake/SKILL.md) over `<run_dir>/ingest.json`:
     - Run read-only reply check:
       ```bash
       python3 <skill_dir>/../intake/scripts/needs_info_action.py check --input <run_dir>/ingest.json
       ```
     - Run Option B verification (ingested `factory` issues + targeted open/closed GitHub search + targeted local codebase/`git log` check when inside the target repo; set `codebase_evidence.status` to `"not_checked_external_repo"` when targeting an external URL).
     - Classify every issue into `solve`, `skip`, `close`, or `needs_info`.
     - For `needs_info` issues:
       - **Dry-Run (default):** Do **not** call `needs_info_action.py post`. Set `needs_info_status: "draft"`, `label_applied: false`, `comment_url: null`, and populate `comment_body` starting with `<!-- software-factory:needs-info:v1 -->` so the drafted questions render right in chat.
       - **Live Mode:** Use `needs_info_action.py post` / `resolve`.
     - Save `<run_dir>/intake.json`, then validate, render, and write the handoff packet:
       ```bash
       python3 <skill_dir>/../intake/scripts/render_intake.py \
         --input <run_dir>/intake.json \
         --format markdown \
         --handoff-out <run_dir>/intake-handoff.json
       ```
   - If `summary.solve == 0` (no `spec_handoff`), stop after Stage 2 and present the full `intake` report (including any drafted `NEEDS-INFO` comments and `Recommend Close` items).

4. **Stage 3 — `spec-writer` (EARS spec, design, decisions & evidence, Draft PR body):**
   - Follow [`../spec-writer/SKILL.md`](../spec-writer/SKILL.md) using `<run_dir>/intake-handoff.json` for the rank-1 recommended `solve` issue `#<N>`:
     - Run read-only PR check:
       ```bash
       python3 <skill_dir>/../spec-writer/scripts/publish_draft_pr.py inspect --repo <owner/repo> --issue <N>
       ```
     - Resolve every `open_decision` autonomously with concrete `evidence` citations and rejected `alternatives`, and write `<run_dir>/spec-<N>.raw.json` (EARS `FR`/`NFR`/`EC`, Given/When/Then `AC`, adaptive Technical Design, `TEST` seams, cycle-free `TASK` DAG).
     - Validate & render:
       ```bash
       python3 <skill_dir>/../spec-writer/scripts/render_spec.py \
         --input <run_dir>/spec-<N>.raw.json \
         --spec-out <run_dir>/spec-<N>.json \
         --pr-body-out <run_dir>/pr-body-<N>.md \
         --format markdown
       ```
     - **Dry-Run (default):** Do **not** create/push a branch or open/edit a Draft PR on GitHub.
     - **Live Mode:** Run `publish_draft_pr.py publish` with `--title "spec(#<N>): <concise title>"` and `--body-file <run_dir>/pr-body-<N>.md`.

5. **Present combined chat report:**
   Emit all three stages clearly in one response:
   - **Mode Banner:** `Dry-Run Preview (no GitHub comments, labels, branches, or Draft PRs created)` or `Live Run`.
   - **Stage 1 — `ingest`:** Target repository, active filters, and `Total matched` count.
   - **Stage 2 — `intake`:** Full rendered `intake` Markdown report — including **every drafted `NEEDS-INFO` comment** (if any), `Recommend Close` items with evidence, `Skipped` items, and the rank-1 recommended `solve` issue.
   - **Stage 3 — `spec-writer`:** When a `solve` issue exists, print the **full rendered Draft PR body** (including `## Decisions & Evidence`, EARS requirements, Acceptance Criteria, Tasks, and collapsible Technical Design / Verification / Machine Spec blocks), plus the Draft PR URL when running in Live Mode.
