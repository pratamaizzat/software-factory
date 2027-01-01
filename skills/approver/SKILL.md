---
name: approver
description: >-
  Use this skill when the user invokes /approver or asks to verify, attach
  proof evidence, flip a Draft PR to Ready for Review, and arm auto-merge or
  label for human review from a ready build report (.factory/runs/build-report-<N>.json).
---

# Approver

Consumes any validated **`ready_for_approval`** worker report (`.factory/runs/build-report-<N>.json` — generic via `worker_type` so future non-`builder` workers can reuse this gate unchanged) and `.factory/config.json` (`evidence` and `approver` sections). Posts a structured verification proof comment, flips Draft → Ready, applies either slow-CI-safe native auto-merge or the `needs-human-review` label, and cleans up the local issue worktree.

## Execution Model

- **Non-blocking evidence:** Never hard-block approval if visual capture software is missing on the user's machine or headless capture is unavailable; fall back transparently to a structured verification transcript.
- **Slow-CI safe:** When auto-merging, arm GitHub's native auto-merge (`gh pr merge --auto`) and exit immediately. Never poll or block waiting for long-running CI jobs.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Steps

### 1. Evaluate Gate & Evidence Plan

Run the deterministic gate evaluator against `.factory/runs/build-report-<N>.json`:

````bash
python3 <skill_dir>/scripts/evaluate_gate.py \
  --report .factory/runs/build-report-<N>.json \
  --repo-dir .
````

- Rejects reports that are invalid, not `ready_for_approval`, or have unresolved blockers.
- Checks `approver.auto_merge_enabled` and matches `changed_files` against `approver.require_human_globs`:
  - **`auto_merge`:** `auto_merge_enabled: true` AND zero high-risk glob matches.
  - **`human_review`:** `auto_merge_enabled: false` OR any high-risk glob matched (applies `needs-human-review`).
- Detects locally installed `visual_capture_tools` and outputs a non-blocking `evidence_plan.mode`:
  - `before_and_after_visual` (UI changed + `asset_host != "none"` + `preview_command` + capture tools present)
  - `visual_if_available` (UI changed + `asset_host != "none"` + capture tools present, no `preview_command`)
  - `transcript_fallback_no_capture_tool` (UI changed + `asset_host != "none"` + no capture tools installed — **never blocks**)
  - `transcript_only` (no UI files changed or `asset_host == "none"`)

Save the JSON output to `.factory/runs/gate-<N>.json`.

### 2. Gather Verification Evidence (3-Tier Non-Blocking Fallback)

Follow `evidence_plan.mode` without hard-blocking:

- **Tier 1 — Before & After visual capture:** When `evidence_plan.mode` is `before_and_after_visual` (and a capture tool works locally), capture **Before** screenshots/GIF on `default_branch` and **After** screenshots/GIF on `factory/issue-<N>` into `.factory/runs/evidence/issue-<N>/` using labels `before-<view>` and `after-<view>`. Prefer resolved executable paths from `evidence_plan.visual_capture_paths` when present (e.g. desktop Chrome app bundles), and pass `--user-data-dir=<evidence_dir>/chrome-profile` when running headless Chrome in restricted environments.
- **Tier 2 — After-only visual capture:** If Before capture cannot run cleanly (e.g., new screen or base branch preview failure), keep After screenshots and record a clear `visual_note` explaining why Before was omitted.
- **Tier 3 — Structured transcript fallback:** If no visual capture tools are installed (`transcript_fallback_no_capture_tool`), capture fails, or no UI files changed (`transcript_only`), assemble a concise `transcript` summarizing key verification commands/outputs plus a transparent `visual_note` when UI files changed without screenshots.

### 3. Upload Visual Assets (When Captured)

If Tier 1 or Tier 2 produced local image/GIF files and `evidence.asset_host != "none"`:

````bash
python3 <skill_dir>/scripts/upload_evidence.py \
  --repo-dir . \
  --pr <PR_NUMBER> \
  --commit <HEAD_SHORT> \
  --asset before-main=.factory/runs/evidence/issue-<N>/before-main.png \
  --asset after-main=.factory/runs/evidence/issue-<N>/after-main.png
````

- `orphan_branch` (default for UI repos): commits to `factory-assets` under `pr-<N>/<commit>/` via an isolated temp worktree and returns GitHub `?raw=true` URLs (works on both public and private repos).
- `custom_command`: runs `evidence.custom_upload_command` with shell-escaped placeholders.
- `none`: skips upload.

Write `.factory/runs/evidence-<N>.json` combining `assets` (from `upload_evidence.py`), `transcript`, and `visual_note`.

### 4. Publish Proof Comment, Transition PR, Gate & Clean Up Worktree

````bash
python3 <skill_dir>/scripts/publish_approval.py \
  --report .factory/runs/build-report-<N>.json \
  --gate-json .factory/runs/gate-<N>.json \
  --spec .factory/runs/spec-<N>.json \
  --evidence-json .factory/runs/evidence-<N>.json \
  --repo-dir .
````

What `publish_approval.py` performs deterministically:

1. Posts a structured verification proof comment (`<!-- software-factory:approver:v1 -->`) with gate rationale, Before/After table (or transcript fallback note), checks & parallel reviewers table, completed atomic task commits, and collapsible spec traceability.
2. Flips the PR from **Draft → Ready for Review** (`gh pr ready`).
3. Applies the gate decision:
   - **`auto_merge`:** runs `gh pr merge --auto --<merge_method> --delete-branch` and **exits immediately** (if GitHub rejects `--auto`, automatically falls back to applying `needs-human-review`).
   - **`human_review`:** ensures `needs-human-review` label exists and applies it to the PR.
4. Cleans up the local issue worktree (`.factory/runs/worktrees/issue-<N>`) while keeping the remote branch intact (pass `--keep-worktree` to retain it).

### 5. Final Summary

Report the PR URL, gate decision (`auto_merge` armed vs `human_review` labeled `needs-human-review`), evidence mode used (Before/After visuals vs transcript fallback), and worktree cleanup status.

**After** updating the PR, also check `local_tool_gaps` and `newly_available_tools` returned by `publish_approval.py` (in plain chat text — never invoke a native question/picker tool):

- If **`local_tool_gaps`** is non-empty, tell the user which blocking CI check(s) were **not** verified locally because the tool is missing, show each recommended `install_hint`, and offer: if they install the tool(s), they can either re-run `/setup` or let you directly update `.factory/config.json` and `.factory/check.sh`.
- If **`newly_available_tools`** is non-empty, note that the previously missing tool(s) are now installed locally and offer to re-run `/setup` or directly update `.factory/config.json` and `.factory/check.sh` to enable them.
