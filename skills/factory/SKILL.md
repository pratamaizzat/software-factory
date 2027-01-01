---
name: factory
description: >-
  Use this skill when the user invokes /factory or asks to run the end-to-end
  software-factory pipeline sequentially (ingest -> intake -> spec-writer ->
  builder -> approver) on the current repository or a target GitHub repository URL.
---

# Factory

Sequential **live** end-to-end orchestrator for the software factory: **`ingest` → `intake` → (plain-chat checkpoint) → `spec-writer` → `builder` → `approver`**.

- Posts `NEEDS-INFO` comments and applies/removes the `needs-info` label on GitHub via `needs_info_action.py`.
- Pauses once after `intake` with a **plain-chat open question** (no native question/picker tool) so you can confirm the recommended issue or pick from up to 3 other unblocked `solve` options.
- After the intake checkpoint, automatically runs **`spec-writer` → `builder` → `approver`** inside isolated worktrees (never disturbing your active checkout).
- Stops cleanly if `builder` hits a retry/review cap and escalates on the Draft PR, or if targeting an external URL without a local clone.

## Execution Model

- **Local checkout safety:** Never modify source files directly in the user's main checkout; `spec-writer` and `builder` run inside isolated git worktrees. Store run artifacts under `.factory/runs/` inside the target repo (or `/tmp/software-factory/<owner>-<repo>/` for an external URL). Never commit `.factory/runs/`.
- **Direct or delegated:** Coordinate sequentially in the current session, or delegate each stage to a subagent using its companion `AGENT-BRIEF.md` (and [AGENT-BRIEF.md](./AGENT-BRIEF.md) when delegating the whole run).
- **No native question tool:** At the post-`intake` checkpoint, ask in **plain chat text only** — never invoke an interactive question/picker tool.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Sequential Pipeline

1. **Parse target:**
   - Accept an optional target repository (`owner/repo` or GitHub URL such as `https://github.com/owner/repo`). If omitted, auto-detect from the current git workspace's `origin` remote.
   - Pick `<run_dir>`: `.factory/runs/` if running inside the target repo, otherwise `/tmp/software-factory/<owner>-<repo>/`.

2. **Stage 1 — `ingest` (lossless fetch):**
   - Follow [`../ingest/SKILL.md`](../ingest/SKILL.md) and run:
     ````bash
     python3 <skill_dir>/../ingest/scripts/fetch_issues.py --format json [--repo <target>]
     ````
     Forward any user-requested overrides (`--label`, `--state`, `--limit`, `--page-size`, `--cursor`, `--sort`).
   - Save output to `<run_dir>/ingest.json`. If `summary.total_matched == 0`, report 0 matched issues and stop.

3. **Stage 2 — `intake` (live verification, `NEEDS-INFO`, `spec_handoff`):**
   - Follow [`../intake/SKILL.md`](../intake/SKILL.md) over `<run_dir>/ingest.json`:
     - Run `needs_info_action.py check --input <run_dir>/ingest.json`.
     - Run Option B verification (`codebase_evidence.status` = `"not_checked_external_repo"` for external URLs).
     - Apply **Option A (strict owner split):** author/product/breaking-API/repro unknowns become `needs_info` and post via `needs_info_action.py post` (respecting `awaiting_reply` anti-spam guards; `resolve` when answered). Only internal engineering trade-offs (`"owner": "engineering"`) remain in `spec_handoff.open_decisions`.
     - Save `<run_dir>/intake.json`, validate/render via `render_intake.py --input <run_dir>/intake.json --format markdown --handoff-out <run_dir>/intake-handoff.json`.
   - Present the full rendered `intake` report. If `summary.solve == 0`, stop here.

4. **Plain-chat checkpoint (before Stages 3–5 — ban native question tool):**
   - Do **not** invoke any interactive question/picker tool. Ask in **plain chat text only**.
   - List the rank-1 recommended `solve` issue (`#<N>`) and up to 3 other unblocked `solve` issues (ranks 2–4, if available), then ask:
     > *"Would you like to continue with the recommended issue (`#<N>`), pick one of the other unblocked options (`#<A>`, `#<B>`, `#<C>`), or stop here?"*
   - **Wait for the user's reply** before continuing.
   - If the user picks an alternate unblocked `solve` issue `#<M>`, rebuild and validate `<run_dir>/intake-handoff.json` for `#<M>`. If the user stops, end cleanly.

5. **Stage 3 — `spec-writer` (live Draft PR):**
   - Follow [`../spec-writer/SKILL.md`](../spec-writer/SKILL.md) using `<run_dir>/intake-handoff.json`:
     - Run `publish_draft_pr.py inspect --repo <owner/repo> --issue <N>`.
     - Resolve internal engineering `open_decisions` with concrete `evidence` and rejected `alternatives`, write `<run_dir>/spec-<N>.raw.json`, and validate/render with `render_spec.py`.
     - Publish or update the Draft PR with `publish_draft_pr.py publish` via an isolated temp worktree.
     - If targeting an external URL without a local clone, print the validated PR body, explain that Stages 4–5 require running inside a local clone (or passing `--repo-dir <path>`), and stop cleanly here.

6. **Stage 4 — `builder` (automated TDD implementation & parallel reviews):**
   - Verify `.factory/config.json` and executable `.factory/check.sh` exist; if missing, advise running `/setup` and stop cleanly (leaving the Draft PR intact).
   - Follow [`../builder/SKILL.md`](../builder/SKILL.md) for issue `#<N>`:
     - `prepare_worktree.py prepare --issue <N> --repo-dir .`
     - Test-first (Red-Green) atomic commit per `TASK-N` in DAG order, bounded `.factory/check.sh --fast`/`--full` retry loops.
     - `select_reviewers.py` + standalone reviews (`review-code`, `review-security`, conditional `review-ui`/`review-ux`) executed in `combined` or `parallel` mode per `review_mode`, validated with `validate_build_report.py validate-review`.
     - If `status == "blocked"`, `builder` commits/pushes WIP and posts the structured escalation comment via `escalate_pr.py --commit-wip`. **Stop here** — do **not** run Stage 5 (`approver`).
     - If `status == "ready_for_approval"`, push the branch and write `.factory/runs/build-report-<N>.json`.

7. **Stage 5 — `approver` (verification proof, Draft → Ready, gate & cleanup):**
   - Follow [`../approver/SKILL.md`](../approver/SKILL.md) using `.factory/runs/build-report-<N>.json`:
     - `evaluate_gate.py --report .factory/runs/build-report-<N>.json --repo-dir .`
     - Gather non-blocking evidence (Before/After visuals when capture tools exist, or transparent transcript fallback — never hard-blocks).
     - Upload captured visual assets via `upload_evidence.py` when present.
     - Publish proof comment, flip Draft → Ready, arm native auto-merge (without polling slow CI) OR apply `needs-human-review`, and clean up the local worktree via `publish_approval.py`.

8. **Final summary:**
   - Return the PR URL, branch, key spec decisions, task commits, checks & review verdicts, evidence mode used (visual vs transcript fallback), gate decision (`auto_merge` armed vs `needs-human-review` labeled), and local worktree cleanup status.
