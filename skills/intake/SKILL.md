---
name: intake
description: >-
  Use this skill when the user invokes /intake or asks to analyze or summarize
  ingested software-factory GitHub issues, detect duplicates or already-fixed
  issues, handle NEEDS-INFO comments, recommend which issue to solve first, or
  produce a spec_handoff packet for spec-writer.
---

# Intake

Builds on the lossless `ingest` skill ([fetch_issues.py](../ingest/scripts/fetch_issues.py)) to verify and classify every matched `factory` issue into **`solve`**, **`skip`**, **`close`**, or **`needs_info`**, auto-post marked `NEEDS-INFO` comments via [needs_info_action.py](./scripts/needs_info_action.py), recommend a single rank-1 `solve` issue with evidence, and emit a validated report + grounded `spec_handoff` packet via [render_intake.py](./scripts/render_intake.py).

## Execution Model

- **No source edits:** Never create, edit, or delete repository source files. Only write `.factory/runs/intake-handoff.json` when `--handoff-out` is requested (never commit `.factory/runs/` artifacts), and only post/update `needs-info` comments & labels via [needs_info_action.py](./scripts/needs_info_action.py). Never auto-close GitHub issues.
- **Direct or delegated:** Delegate to a fast/lightweight subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents; otherwise execute directly in the current session.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your repository convention docs.

## Steps

1. **Obtain lossless `ingest` JSON:**
   - Reuse pre-fetched `ingest` JSON if provided; otherwise run from the current git repository (auto-detects `origin`; only pass `--repo` when explicitly requested):
     ```bash
     python3 <skill_dir>/../ingest/scripts/fetch_issues.py --format json
     ```
2. **Check `NEEDS-INFO` reply state:**
   ```bash
   python3 <skill_dir>/scripts/needs_info_action.py check --input <ingest.json>
   ```
   - Tracks the invisible `<!-- software-factory:needs-info:v1 -->` marker and replies from both the issue author and other contributors/collaborators.
3. **Verify each issue (Option B — full evidence layers):**
   - **Layer 1 (ingested `factory` issues):** Compare all matched `factory` issues, including ones with active linked branches or PRs in `issue_development`.
   - **Layer 2 (targeted GitHub search):** Search open & recently closed issues/PRs by key symbols/error codes to catch duplicates without the `factory` label or fixes already merged.
   - **Layer 3–4 (targeted local codebase + `git log`):** When inside the target repo, read only the files/symbols cited in the issue and check recent commits touching them. Record `verified_at_commit` (`git rev-parse --short HEAD`). When targeting an external `--repo` not checked out locally, set `codebase_evidence.status` to `not_checked_external_repo`.
4. **Classify into the 4 dispositions:**
   - **`skip`:** Active linked branch or open PR exists in `issue_development`. Provide `skip_reason`. Do not recommend closing.
   - **`close`:** High-confidence duplicate of another open/closed issue, or verified already fixed in a merged PR / codebase. Provide `close_reason` (`duplicate_open` | `duplicate_closed` | `already_fixed_in_codebase`) and `close_evidence` citing exact `#N`, PR/commit, or `file:line`. Never auto-close.
   - **`needs_info`:** Missing author, product, breaking-API, or repro details (cannot reproduce, unclear core goal, missing expected behavior, ambiguous user-facing or breaking API/schema choice).
     - **Strict owner split (Option A):** Any question that requires the issue author or product owner to decide **must** be classified as `needs_info` and posted on the issue — **never** placed into `spec_handoff.open_decisions`.
     - **Grill rule:** Never ask the author anything the codebase or docs can already answer. Read referenced code/docs first, then ask only 2–5 crisp, numbered questions.
     - **Auto-post & anti-spam rules:**
       - `no_marker`: post comment + apply `needs-info` label via (prefer `--body-file` or single-quoted input over double-quoted `--body "..."` so backticked code/paths like `` `/health` `` are never shell-expanded):
         ```bash
         python3 <skill_dir>/scripts/needs_info_action.py post --repo <owner/repo> --issue <N> --body-file .factory/runs/needs-info-<N>.md
         ```
       - `awaiting_reply`: **do not re-comment**; keep `needs_info_status: "awaiting_reply"`.
       - `has_new_replies`: re-evaluate using the full thread (whether the replier is the author or someone else). If resolved, run `resolve` to remove `needs-info` and reclassify (`solve` / `close`). If bystander noise ("+1") leaves questions unanswered, keep `awaiting_reply` without commenting. If the author or a collaborator (`OWNER`/`MEMBER`/`COLLABORATOR`) gave a partial answer, post at most one follow-up with `--allow-followup`.
   - **`solve`:** Real, unresolved, unblocked, and sufficiently specified (user-facing expected behavior is clear).
     - Synthesize `summary_issue_comment` (`null` when `total_issue_comment == 0`), per-issue `finding_summary`, and `summary.findings`.
     - Record any overlapping `factory` issues in `duplicate_scope` (`similar_goal_different_approach`, `similar_bug`, `similar_feature`).
     - Rank `solve` issues `1..K` using: (1) severity/impact, (2) dependencies/blockers, (3) repro clarity & bounded blast radius, (4) oldest first as tie-breaker.
     - Mark **only rank 1** with `"recommendation": true` and a concrete `recommendation_reason`.
     - **Internal engineering trade-offs only** may remain in `spec_handoff.open_decisions` (with `"owner": "engineering"`) for `spec-writer` to resolve with evidence in the Draft PR.
5. **Build the grounded `spec_handoff` packet** for the rank-1 `solve` issue (or `null` if 0 `solve` issues):
   - Preserve `raw_issue_body` and `comments` verbatim (no telephone-game loss).
   - Anchor `codebase_evidence` (`affected_locations`, `recent_related_commits`) to `verified_at_commit`.
   - Separate verified `constraints` from non-binding `author_suggestions`.
   - State explicit `scope.in_scope`, `scope.out_of_scope`, `related_issues`, and internal engineering-only `open_decisions` (`"owner": "engineering"`).
   - Use `null` / `[]` for anything not stated or verified — never fabricate details.
6. **Validate, render, and write `.factory/runs/intake-handoff.json`:**
   ```bash
   python3 <skill_dir>/scripts/render_intake.py --format markdown --handoff-out .factory/runs/intake-handoff.json
   ```
   - Use `--format json` when JSON is requested (or `--validate-only` to verify without rendering).
   - Fix any validation errors reported on `stderr` before returning.
7. **End-of-intake plain-chat checkpoint (ban native question tool):**
   - **Never** invoke an interactive question/picker tool. Ask in **plain chat text only**.
   - Whenever `summary.solve >= 1`, end the response by showing the rank-1 recommended issue and up to 3 other unblocked `solve` issues (ranks 2–4, if present), then asking in plain chat:
     > *"Would you like to continue with the recommended issue (`#<N>`), pick one of the other unblocked options (`#<A>`, `#<B>`, `#<C>`), or stop here?"*
   - If the user picks one of the other unblocked `solve` issues (`#<M>`), build and write a validated `spec_handoff` for `#<M>` to `.factory/runs/intake-handoff.json` before invoking `spec-writer`.

## Output Sections (Markdown)

- `## Summary` (counts for `Total matched`, `Solve`, `Needs info`, `Close (recommended)`, `Skip (linked PR/Branch)`, `Duplicate scope flags`, `Recommended first`, optional `Verified at commit` & `Next page cursor`, plus `### Findings`)
- `## Issues` (`solve` issues sorted by rank; rank 1 marked `Issue number: #<N> (recommend)`)
- `## Needs Info` (status, label state, missing info bullets, posted comment URL)
- `## Recommend Close` (close reason, cited evidence, explanation)
- `## Skipped` (compact one-liners for active linked branches/PRs)
- `## Spec Handoff` (target issue, commit, codebase evidence, scope boundaries, engineering-only open decisions)
