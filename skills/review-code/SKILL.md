---
name: review-code
description: >-
  Use this skill when the user invokes /review-code or asks for a read-only
  code review checking specification compliance, test quality, conventions,
  error handling, and diff minimality.
---

# Review Code

Performs a strictly **read-only** code review of a branch diff, pull request, or working tree. Works both **standalone** (invoked directly by a developer) and in **`/builder` pipeline mode** (emitting canonical Review Verdict JSON `v1.0`).

## Execution Model

- **Read-only:** Never edit files, never create commits, and never push to remotes.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Modes

- **Standalone mode:** When invoked without a pipeline spec or verdict path, review the target diff (`git diff <base>...HEAD`, PR diff, or specified files) and present a concise Markdown summary grouped by severity (`blocker`, `warning`, `nit`).
- **Pipeline mode (`/builder`):** When given a spec (`.factory/runs/spec-<N>.json`), diff base, and output path, write a canonical Review Verdict JSON file matching the schema below and validate it with `validate_build_report.py validate-review`.

## Review Checklist

1. **Specification compliance (when spec is provided):**
   - Every `FR-*`, `NFR-*`, `EC-*`, and `AC-*` relevant to the diff is satisfied.
   - Chosen `DEC-*` design decisions are honored; no unapproved approach drift.
   - Nothing listed under `non_goals` leaked into the diff.
2. **Test quality & TDD integrity:**
   - Mapped `TEST-*` seams have real assertions covering happy paths and edge cases (no empty, tautological, or skipped tests).
   - Assertions verify observable behavior rather than private implementation trivia.
   - Flag misusing `tdd_mode: "none"` or `"verify_after"` on tasks that add or change runtime logic/behavior.
3. **Code quality & repository conventions:**
   - Matches conventions listed in `.factory/config.json` `project.conventions` (when present) and surrounding repository style.
   - Explicit error handling (no silent failures, swallowed errors, or vague panic paths where errors should be surfaced).
   - Clear naming, small cohesive functions, no dead code or unnecessary duplication.
4. **Diff minimality:**
   - Changes stay strictly scoped to the task/PR goal; no drive-by refactors or unrelated formatting churn.

## Severity Rules

- **Anti-inflation rule:** Returning `status: "pass"` with `0` findings is valid and expected on a clean diff. Never invent hypothetical issues to appear thorough. If unsure between `blocker` and `warning`, choose `warning`.
- **`blocker`:** Only an unmet `FR-*`/`AC-*`/`EC-*`, real bug/regression, missing or vacuous test for an `AC-*`, broken error handling causing incorrect behavior, or explicit `non_goals`/convention violation. Never mark naming, style, or speculative refactor preferences as `blocker`.
- **`warning`:** Maintainability risk, weak edge-case coverage, or subtle design concern worth addressing.
- **`nit`:** Minor readability, naming, or polish suggestion that must not block merging.

## Review Verdict JSON Contract (`schema_version: "1.0"`)

```json
{
  "schema_version": "1.0",
  "reviewer": "code",
  "status": "pass",
  "summary": "All spec requirements, tests, and conventions are satisfied with zero blockers.",
  "checked_files": [
    "src/example.py",
    "tests/test_example.py"
  ],
  "findings": [
    {
      "id": "CODE-1",
      "severity": "nit",
      "title": "Extract repeated header normalization helper",
      "file": "src/example.py",
      "line": 42,
      "spec_refs": ["FR-1"],
      "evidence": "Lines 42 and 79 repeat the same strip/lower normalization sequence.",
      "suggested_fix": "Move the logic into a small helper and reuse it at both call sites."
    }
  ]
}
```

- `status` MUST be `"changes_requested"` if and only if there is at least one `"blocker"` finding.
- `status` MUST be `"pass"` if and only if there are zero `"blocker"` findings.
- Every finding MUST cite concrete `evidence` (file/line/snippet or missing requirement) and an actionable `suggested_fix`.
