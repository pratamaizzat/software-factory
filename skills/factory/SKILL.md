---
name: factory
description: >-
  Use this skill when the user invokes /factory or asks to run the end-to-end
  software-factory pipeline sequentially (ingest -> intake -> spec-writer) on
  the current repository or a target GitHub repository URL.
---

# Factory

Sequential **live** orchestrator chaining Steps 1–3 of the software factory: **`ingest` → `intake` → (plain-chat checkpoint) → `spec-writer`**.

- Posts `NEEDS-INFO` comments and applies/removes the `needs-info` label on GitHub via `needs_info_action.py`.
- Pauses after `intake` with a **plain-chat open question** (no native question/picker tool) so you can confirm the recommended issue or pick from up to 3 other unblocked `solve` options.
- Publishes or updates the real Draft PR on `factory/issue-<N>` via `publish_draft_pr.py publish` using an isolated temporary git worktree (never disturbs your active checkout).

## Execution Model

- **No source edits:** Never modify repository source files. Write local run artifacts under `.factory/runs/` when inside the target repo, or `/tmp/software-factory/<owner>-<repo>/` when targeting an external repository URL. Never commit `.factory/runs/` artifacts.
- **Direct or delegated:** Coordinate sequentially in the current session, or delegate each stage to a subagent using its companion `AGENT-BRIEF.md` (and [AGENT-BRIEF.md](./AGENT-BRIEF.md) when delegating the whole run).
- **No native question tool:** At the post-`intake` checkpoint, ask in **plain chat text only** — never invoke an interactive question/picker tool.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your own `AGENTS.md` / `CLAUDE.md`.

## Sequential Pipeline (Steps 1 → 2 → Checkpoint → 3)

1. **Parse target:**
   - Accept an optional target repository (`owner/repo` or GitHub URL such as `https://github.com/owner/repo`). If omitted, auto-detect from the current git workspace's `origin` remote.
   - Pick `<run_dir>`: `.factory/runs/` if running inside the target repo, otherwise `/tmp/software-factory/<owner>-<repo>/`.

2. **Stage 1 — `ingest` (lossless fetch):**
   - Follow [`../ingest/SKILL.md`](../ingest/SKILL.md) and run:
     ```bash
     python3 <skill_dir>/../ingest/scripts/fetch_issues.py --format json [--repo <target>]
     ```
     Forward any user-requested overrides (`--label`, `--state`, `--limit`, `--page-size`, `--cursor`, `--sort`).
   - Save the output to `<run_dir>/ingest.json`.
   - If `summary.total_matched == 0`, present a concise summary showing 0 matched issues and stop.

3. **Stage 2 — `intake` (live verification, `NEEDS-INFO` commenting, `spec_handoff`):**
   - Follow [`../intake/SKILL.md`](../intake/SKILL.md) over `<run_dir>/ingest.json`:
     - Run reply state check:
       ```bash
       python3 <skill_dir>/../intake/scripts/needs_info_action.py check --input <run_dir>/ingest.json
       ```
     - Run Option B verification (ingested `factory` issues + targeted open/closed GitHub search + targeted local codebase/`git log` check when inside the target repo; set `codebase_evidence.status` to `"not_checked_external_repo"` when targeting an external URL).
     - Apply **Option A (strict owner split):**
       - Author/product/breaking-API/repro unknowns **must** be classified as `needs_info` and posted on the issue via `needs_info_action.py post` (respecting anti-spam `awaiting_reply` guards; remove label via `resolve` when answered).
       - Only internal engineering trade-offs (`"owner": "engineering"`) may remain in `spec_handoff.open_decisions` for `spec-writer`.
     - Save `<run_dir>/intake.json`, then validate, render, and write the handoff packet:
       ```bash
       python3 <skill_dir>/../intake/scripts/render_intake.py \
         --input <run_dir>/intake.json \
         --format markdown \
         --handoff-out <run_dir>/intake-handoff.json
       ```
   - Present the full rendered `intake` report (including any posted `NEEDS-INFO` comments, `Recommend Close` items with evidence, and `Skipped` items).
   - If `summary.solve == 0` (no `spec_handoff`), stop here.

4. **Plain-chat checkpoint (before Stage 3 — ban native question tool):**
   - Do **not** invoke any interactive question/picker tool. Ask in **plain chat text only**.
   - List the rank-1 recommended `solve` issue (`#<N>`) and up to 3 other unblocked `solve` issues (ranks 2–4, if available), then ask:
     > *"Would you like to continue with the recommended issue (`#<N>`), pick one of the other unblocked options (`#<A>`, `#<B>`, `#<C>`), or stop here?"*
   - **Wait for the user's reply** before starting Stage 3.
   - If the user picks an alternate unblocked `solve` issue `#<M>`, build and validate `<run_dir>/intake-handoff.json` for `#<M>` before running `spec-writer`. If the user chooses to stop, end cleanly.

5. **Stage 3 — `spec-writer` (live Draft PR):**
   - Follow [`../spec-writer/SKILL.md`](../spec-writer/SKILL.md) using `<run_dir>/intake-handoff.json` for the chosen issue `#<N>`:
     - Inspect existing Draft PR:
       ```bash
       python3 <skill_dir>/../spec-writer/scripts/publish_draft_pr.py inspect --repo <owner/repo> --issue <N>
       ```
     - Resolve every internal engineering `open_decision` autonomously with concrete `evidence` citations and rejected `alternatives`, and write `<run_dir>/spec-<N>.raw.json` (EARS `FR`/`NFR`/`EC`, Given/When/Then `AC`, adaptive Technical Design, `TEST` seams, cycle-free `TASK` DAG).
     - Validate & render:
       ```bash
       python3 <skill_dir>/../spec-writer/scripts/render_spec.py \
         --input <run_dir>/spec-<N>.raw.json \
         --spec-out <run_dir>/spec-<N>.json \
         --pr-body-out <run_dir>/pr-body-<N>.md \
         --format markdown
       ```
     - Publish or update the real Draft PR via an isolated temporary git worktree:
       ```bash
       python3 <skill_dir>/../spec-writer/scripts/publish_draft_pr.py publish \
         --repo <owner/repo> \
         --issue <N> \
         --title "spec(#<N>): <concise title>" \
         --body-file <run_dir>/pr-body-<N>.md
       ```
     - If targeting an external repository URL that is not checked out locally, tell the user that creating the `factory/issue-<N>` worktree requires running inside a local clone of that repository (or passing `--repo-dir <path>`), and print the validated PR body in chat so nothing is lost.

6. **Final summary:**
   - Return the Draft PR URL (created or updated), branch name, anchor commit (if newly created), local `.factory/runs/spec-<N>.json` path, and a concise summary of key decisions & evidence for human review before implementation begins.
