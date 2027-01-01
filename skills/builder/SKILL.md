---
name: builder
description: >-
  Use this skill when the user invokes /builder or asks to implement a
  software-factory specification (.factory/runs/spec-<N>.json) in an isolated
  worktree using test-first atomic commits, bounded check retries, parallel
  standalone reviews, and Draft PR escalation on cap exhaustion.
---

# Builder

Implements a validated specification (`.factory/runs/spec-<N>.json`) inside an isolated git worktree on `factory/issue-<N>` using **test-first (Red-Green) atomic commits per `TASK-N`**, bounded `.factory/check.sh` retry loops, and **parallel standalone reviewers** (`review-code`, `review-security`, and conditional `review-ui`/`review-ux`). Emits a generic worker handoff envelope (`.factory/runs/build-report-<N>.json`) for downstream `/approver` — keeping the contract extensible for future domain-specific workers beyond `builder`.

## Execution Model

- **Isolated worktree only:** Perform every file edit, test run, and commit inside the worktree returned by `prepare_worktree.py` (default `.factory/runs/worktrees/issue-<N>`). Never modify or switch the user's active main checkout.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.
- **Plain-chat communication:** If you need user input before proceeding (for example, missing `.factory/config.json`), ask in plain text. Do not invoke vendor-specific question tools.

## Steps

### 1. Preflight & Worktree Setup

Require `.factory/config.json` and executable `.factory/check.sh` (advise running `/setup` if missing). Then prepare or reuse the isolated worktree and compute the DAG-ordered task list with mapped `TEST-*` seams:

````bash
python3 <skill_dir>/scripts/prepare_worktree.py prepare \
  --issue <N> \
  --repo-dir .
````

- Resolves `spec-<N>.json` in order: `--spec-file` -> `.factory/runs/spec-<N>.json` -> embedded `Machine Spec` JSON inside the open Draft PR on `factory/issue-<N>`.
- Reuses `spec-writer`'s `factory/issue-<N>` branch without disturbing the main checkout.
- Reports `intake_handoff` (local `.factory/runs/intake-handoff.json` match, `raw_chars`, `comment_count`, `within_preflight_cap` against the `12,000`-char / `~3,000`-token cap), `completed_task_ids`, `remaining_task_ids`, `max_check_retries`, `max_review_cycles`, and `check_script_in_worktree` (fall back to `check_script_in_repo` if `.factory/check.sh` has not yet been merged into the branch base).
- Skip tasks already listed in `completed_task_ids` when resuming an interrupted run.

**Raw Issue Sanity Check (Run #1, bounded & spec-subordinate):**
- If `intake_handoff.path` is present and `intake_handoff.within_preflight_cap` is `true` (`<= 12,000` chars / `~3,000` tokens), read `raw_issue_body` and `comments` once during Run #1 Preflight.
- If `intake_handoff.raw_chars > 12,000`, read only `raw_issue_body` (first ~6,000 chars) and the latest 3–5 author/maintainer comments on Run #1; inspect the full thread only if stuck (`retry >= 2`).
- If `intake_handoff.path` is `null` (standalone `/builder` run), optionally run best-effort `gh issue view <N> --comments` (skip cleanly if offline).
- **Strict precedence rule:** `spec-<N>.json` is authoritative for scope, `FR-*`, `AC-*`, `DEC-*`, and `non_goals`. Never silently override a `DEC-*` or pull in `non_goals` from raw comments. If Preflight or a retry uncovers a direct factual contradiction between `spec-<N>.json` and the raw issue/codebase, stop immediately and escalate as `spec_or_env_blocked` citing the exact mismatch.

### 2. Atomic Task Loop (`TASK-1..N`, per-task `tdd_mode`)

Process each remaining task in the topological order returned by `prepare_worktree.py`, respecting `task.tdd_mode` (defaults to `"strict"`):

1. **Test strategy by `task.tdd_mode`:**
   - **`"strict"` (default — logic, APIs, parsers, bugfixes):** Red first — write or update the mapped `TEST-*` seam(s) (in `task.tests`) and run the seam command to confirm failure for the expected reason before writing production code. Then implement minimally to turn Green (`tdd_verified: true`).
   - **`"verify_after"` (behavior-preserving refactors, pure UI/CSS layout):** Implement cleanly without forcing an artificial failing test, then verify existing tests and checks remain green (`tdd_verified: false`).
   - **`"none"` (pure docs or non-logic config):** Make the scoped edit with no artificial unit test (`tdd_verified: false`).
   - Always honor every `DEC-*` decision and stay outside `non_goals`.
2. **Fast check gate (bounded by `max_check_retries`):** Run `<check_script> --fast` inside the worktree. If it fails, diagnose and fix inside the worktree, re-running up to `max_check_retries` times. If retries are exhausted, jump to **Step 6 (Escalation)**.
3. **Atomic commit per `TASK-N`:** Stage only the files belonging to the task and commit:
   - `feat(#<N>): TASK-<k> <short title>` (or `fix(#<N>): TASK-<k> <short title>` for bug specs).
   - Never amend unrelated commits and never commit `.factory/runs/` files.

### 3. Full Check Gate

After all `TASK-N` items are committed, run `<check_script> --full` inside the worktree (bounded by `max_check_retries`).

- On failure, fix the root cause (keeping tests honest), commit `fix(#<N>): resolve full check failure`, and re-run `<check_script> --full`.
- If `max_check_retries` is exhausted, jump to **Step 6 (Escalation)**.

### 4. Standalone Review Loop

Deterministically select which standalone review skills apply to the branch diff and whether to run them in `combined` or `parallel` mode:

````bash
python3 <skill_dir>/scripts/select_reviewers.py \
  --worktree <worktree_dir>
````

- Always selects `review-code` and `review-security`.
- Selects `review-ui` and `review-ux` only when changed files match `.factory/config.json` `reviews.conditional[].globs`.
- Emits `review_mode`:
  - **`"combined"` (standard diffs — no `approver.require_human_globs` matched and `diff_changed_lines <= parallel_diff_line_threshold`, default `300`):** Invoke **one** read-only review pass/subagent that loads the diff, spec, and every selected skill's `SKILL.md` + `AGENT-BRIEF.md` once in a single shared context, avoiding cold-context cache misses across multiple reviewers. It still writes **one separate canonical verdict JSON file per selected reviewer** (`.factory/runs/reviews/issue-<N>-<reviewer>.json`).
  - **`"parallel"` (high-risk or large diffs — matches `approver.require_human_globs` or exceeds `parallel_diff_line_threshold`):** Invoke one dedicated read-only subagent per selected reviewer **in parallel** for independent scrutiny.

For each review cycle (`1..max_review_cycles`):

1. Run the selected standalone skills (`review-code`, `review-security`, and optional `review-ui`/`review-ux`) read-only against `<worktree_dir>`, `<base_ref>...HEAD`, and `.factory/runs/spec-<N>.json` according to `review_mode` (`combined` single shared-context pass vs. `parallel` dedicated subagents). Save each verdict JSON under `.factory/runs/reviews/issue-<N>-<reviewer>.json`.
   - **Scoped re-reviews on cycle `2+`:** After fixing blockers and passing `--full`, only re-run reviewers that returned `changes_requested` plus any reviewer whose diff scope/globs match files newly modified by the fix commit. Retain passing verdicts from unaffected reviewers instead of re-invoking them.
2. Validate every verdict JSON:
   ````bash
   python3 <skill_dir>/scripts/validate_build_report.py validate-review \
     --input .factory/runs/reviews/issue-<N>-<reviewer>.json
   ````
3. Check for `"blocker"` findings across all verdicts:
   - **Zero blockers:** Proceed to **Step 5**.
   - **One or more blockers:**
     - If `cycle == max_review_cycles`, jump to **Step 6 (Escalation)**.
     - Otherwise, fix every blocker (test-first where behavior changes), commit `fix(#<N>): address review cycle <c> blockers`, re-run `<check_script> --full` (bounded by `max_check_retries`), and repeat Step 4.

### 5. Push & Emit Build Report (`ready_for_approval`)

1. Push the green `factory/issue-<N>` branch to `origin` from inside `<worktree_dir>`.
2. Write the raw report JSON (`worker_type: "builder"`, `status: "ready_for_approval"`, `escalation: null`) and validate/save the canonical handoff envelope:
   ````bash
   python3 <skill_dir>/scripts/validate_build_report.py build-report \
     --input .factory/runs/build-report-<N>-raw.json \
     --review .factory/runs/reviews/issue-<N>-code.json \
     --review .factory/runs/reviews/issue-<N>-security.json \
     --out .factory/runs/build-report-<N>.json \
     --format markdown
   ````
   (Include `--review` flags for every selected conditional reviewer as well.)
3. Leave the worktree intact for downstream `/approver` (or remove it later with `prepare_worktree.py cleanup --issue <N>`). Present the Markdown summary clearly to the user.

### 6. Escalation (Retry or Review Cap Exhausted)

When `max_check_retries` or `max_review_cycles` is exceeded (or a spec/environment blocker prevents progress):

1. Write a `status: "blocked"` build report JSON with a populated `escalation` object (`reason`, `summary`, `failed_stage`, `blocking_items`, `suggested_human_action`, `wip_pushed`) and validate it via `validate_build_report.py build-report --out .factory/runs/build-report-<N>.json`.
2. Commit WIP changes (if any), push `factory/issue-<N>` to `origin`, and post the structured escalation summary comment on the Draft PR for human takeover:
   ````bash
   python3 <skill_dir>/scripts/escalate_pr.py \
     --report .factory/runs/build-report-<N>.json \
     --worktree <worktree_dir> \
     --commit-wip
   ````
3. Report the blocked summary, PR link, and pushed WIP commit SHA back in chat.

## Worker Handoff Envelope (`build-report-<N>.json`, `schema_version: "1.0"`)

Downstream `/approver` reads this generic envelope:

- `schema_version`: `"1.0"`
- `worker_type`: `"builder"` (future domain workers supply their own identifier while preserving this contract)
- `status`: `"ready_for_approval"` | `"blocked"`
- `repository`, `number`, `issue_number`, `pr_number`, `pr_url`, `branch`, `base_branch`, `head_commit`, `spec_path`, `changed_files`
- `tasks[]`: `{ id, title, status, commit, tdd_verified, verification_command }`
- `checks`: `{ script, fast_attempts, full_attempts, max_check_retries, last_full_passed, summary }`
- `reviews`: `{ cycles_run, max_review_cycles, selected, skipped, verdicts, unresolved_blockers }`
- `escalation`: `null` when ready; `{ reason, summary, failed_stage, blocking_items, suggested_human_action, wip_pushed }` when blocked
- `extensions`: optional object for future worker-specific metadata
