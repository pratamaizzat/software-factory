---
name: spec-writer
description: >-
  Use this skill when the user invokes /spec-writer or asks to turn an intake
  handoff or GitHub issue into a crystal-clear specification (EARS requirements,
  Given/When/Then acceptance criteria, technical design, decisions with evidence,
  and atomic tasks) published as a Draft PR.
---

# Spec Writer

Transforms the recommended issue from `.factory/runs/intake-handoff.json` (or an explicitly requested `#<N>`) into a **single source of truth** covering **Requirements Analysis + Specification + Technical Design + Atomic Implementation Tasks**. Validates every traceability link via [render_spec.py](./scripts/render_spec.py) and publishes or updates a **Draft PR** on `factory/issue-<N>` via [publish_draft_pr.py](./scripts/publish_draft_pr.py) without disturbing your active checkout.

## Execution Model

- **No source edits:** Never modify repository source files. Only write local artifacts under `.factory/runs/` (never commit `.factory/runs/`) and create/update the Draft PR via [publish_draft_pr.py](./scripts/publish_draft_pr.py).
- **Direct or delegated:** Delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents; otherwise execute directly in the current session.
- **Pairs naturally with `/plan`:** Run Phase 1 (investigation, requirements, design, and task breakdown) in read-only planning mode when available, then execute Phase 2 (deterministic validation and Draft PR publishing).
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your repository convention docs.

## Two-Phase Workflow

### Phase 1 — Read-Only Investigation & Spec Authoring

1. **Load input:**
   - Read `.factory/runs/intake-handoff.json` (or accept a specified issue `#<N>` / `intake` JSON).
2. **Inspect existing Draft PR (update-in-place):**
   ```bash
   python3 <skill_dir>/scripts/publish_draft_pr.py inspect --repo <owner/repo> --issue <N>
   ```
   - If an open Draft PR already exists on `factory/issue-<N>`, read all human PR comments and inline review comments so the revised spec addresses every piece of feedback.
3. **Ground deeply in the codebase:**
   - Read repository conventions (`AGENTS.md`, `GLOSSARY.md`, ADRs), the cited files/symbols at `verified_at_commit`, and existing test harnesses / integration seams.
   - Never fabricate metrics, paths, symbols, or behavior not supported by the issue, comments, or verified code.
4. **Autonomously resolve every decision with evidence:**
   - Resolve every internal engineering `open_decision` from `intake` (plus any newly discovered internal implementation trade-off) using the most codebase-consistent option. *(Author/product/breaking-API/repro unknowns are routed to `needs_info` during `intake` rather than passed here.)*
   - Every decision (`DEC-1..N`) **must** appear visibly in the Draft PR under `## Decisions & Evidence` with:
     - `chosen` option and `from_open_decision` flag
     - `rationale`
     - **non-empty `evidence`** (exact `file:line`, symbol, ADR/doc, or issue/PR citations)
     - **non-empty `alternatives`** (rejected options and why)
5. **Author `spec-<N>.json` (adaptive sizing):**
   - **Always required:**
     - `sizing`: `"bug"` or `"feature"` (Compact Spec Mode still sets `sizing` to `"bug"` or `"feature"`, never `"compact"`; run `python3 <skill_dir>/scripts/render_spec.py --example` if a minimal valid JSON skeleton is needed)
     - `problem_statement`, `goals`, and mandatory `non_goals` (explicit out-of-scope guardrail)
     - **EARS Requirements:** `FR-1..N` (must contain `SHALL`), optional `NFR-1..N` (each requires `id`, `category`, and `ears` containing `SHALL`), optional `EC-1..N` (each requires `id`, `trigger`, `expected_behavior`, and `traces_to`)
     - **Acceptance Criteria:** `AC-1..N` in **Given / When / Then** format (every `FR-*` covered by ≥1 `AC-*`)
     - **Technical Design:** `current_behavior`, `proposed_design.summary`, `affected_modules`, `decisions`, and `testing_seams` (`TEST-1..N`, covering every `AC-*`)
     - **Atomic Tasks:** `TASK-1..N` with `traces_to`, target `files`, `verification`, cycle-free `depends_on`, and optional `tdd_mode` (`"strict"` | `"verify_after"` | `"none"`, defaulting to `"strict"`):
     - **`"strict"` (default):** mandatory for any task adding or changing runtime behavior, logic, parsers, APIs, or bugfixes.
     - **`"verify_after"`:** behavior-preserving internal refactors and pure UI/CSS layout tasks.
     - **`"none"`:** pure documentation or non-logic config changes with no behavioral seam.
     - Target `TEST-*` seams strictly at **public behavior seams**, never private implementation details.
   - **Compact Spec Mode (small single-behavior fixes, `1–2` files):** Stay inside the same unified pipeline, but keep the spec minimal — `1` `FR-1`, `1` `AC-1`, `1` `TEST-1`, `1` `TASK-1`, `"N/A"`/`null` for non-applicable sections, and no padded prose.
   - **Adaptive (include when applicable, explicit `"N/A"` / `null` otherwise):**
     - `proposed_design.mermaid_diagram`
     - `data_and_migration`
     - `security_and_rollout`

### Phase 2 — Validate, Render & Publish Draft PR

1. **Validate and render deterministically:**
   ```bash
   python3 <skill_dir>/scripts/render_spec.py \
     --input <spec-draft.json> \
     --spec-out .factory/runs/spec-<N>.json \
     --pr-body-out .factory/runs/pr-body-<N>.md \
     --format markdown
   ```
   - Fix every validation error reported on `stderr` until exit code `0`.
   - Confirm `## Decisions & Evidence` is visible outside `<details>` blocks, Technical Design / Verification Seams / Machine Spec JSON are collapsible, and GitHub's 65KB PR body limit is respected.
2. **Publish or update the Draft PR (isolated worktree):**
   ```bash
   python3 <skill_dir>/scripts/publish_draft_pr.py publish \
     --repo <owner/repo> \
     --issue <N> \
     --title "spec(#<N>): <concise title>" \
     --body-file .factory/runs/pr-body-<N>.md
   ```
   - Optional: add `--label spec-review` if the repo uses a review label.
   - Creates `factory/issue-<N>` in a temporary git worktree off `origin`'s default branch with one empty anchor commit (`chore(factory): draft spec for #<N>`), pushes, opens a Draft PR (`Closes #<N>`), and removes the temp worktree — or updates the existing Draft PR body in place via `gh pr edit`.
3. **Report back:**
   - Return the Draft PR URL (created or updated), branch name, anchor commit (if newly created), local `.factory/runs/spec-<N>.json` path, and a concise summary of key decisions & evidence for human review before implementation begins.

## Draft PR Structure

- **Always visible:** `Closes #<N>`, Problem Statement, Goals & Non-Goals, Requirements (EARS), Acceptance Criteria (`Given / When / Then`), **Decisions & Evidence**, Implementation Tasks checklist (`TASK-1..N`).
- **Collapsible `<details>`:** Technical Design (Current vs. Proposed, Mermaid diagram if present, Affected Modules table, Data/Migration, Security/Rollout), Verification & Testing Seams (`TEST-1..N`), Machine Spec (minified `spec-<N>.json` embedded when under 65,000 chars).
