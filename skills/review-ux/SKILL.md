---
name: review-ux
description: >-
  Use this skill when the user invokes /review-ux or asks for a read-only user
  experience and accessibility review checking flows, microcopy, keyboard/ARIA
  accessibility, feedback states, and error recovery.
---

# Review UX

Performs a strictly **read-only** user experience (UX) and accessibility review of interaction changes in a branch diff, pull request, or working tree. Works both **standalone** (invoked directly by a developer) and in **`/builder` pipeline mode** (emitting canonical Review Verdict JSON `v1.0`).

## Execution Model

- **Read-only:** Never edit files, never create commits, and never push to remotes.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Modes

- **Standalone mode:** When invoked without a pipeline spec or verdict path, review the changed user-facing flows and report concise Markdown findings grouped by severity (`blocker`, `warning`, `nit`).
- **Pipeline mode (`/builder`):** When given a spec (`.factory/runs/spec-<N>.json`), diff base, and output path, write a canonical Review Verdict JSON file matching the schema below and validate it with `validate_build_report.py validate-review`.

## Review Checklist

1. **End-to-end user flow clarity:**
   - Primary user task can be completed with minimal friction and no dead ends.
   - Navigation, back/cancel behavior, and state transitions behave predictably.
2. **Copy & microcopy:**
   - Labels, buttons, headings, empty states, and validation messages are clear, concise, domain-accurate, and action-oriented (no cryptic internal error codes exposed to users).
3. **Accessibility:**
   - Semantic HTML elements (`button`, `a`, `label`, `nav`, `main`, headings in order) over clickable generic containers.
   - Proper ARIA attributes/roles/live regions where dynamic state changes occur.
   - Complete keyboard navigation (`Tab`, `Enter`, `Space`, `Escape`), logical tab order, no keyboard traps, and restored focus on dialog/drawer close.
   - Explicit form labels, accessible names for icon-only buttons, and descriptive error associations (`aria-describedby` / `aria-invalid`).
4. **Feedback & double-submit protection:**
   - Clear pending/loading feedback during async operations.
   - Disabled/in-flight guards prevent accidental duplicate submissions or conflicting actions.
5. **Error recovery & destructive actions:**
   - Users can recover cleanly from errors without losing typed input.
   - Destructive or irreversible actions require confirmation or offer undo.

## Severity Rules

- **Anti-inflation rule:** Returning `status: "pass"` with `0` findings is valid and expected on a clean diff. Never invent hypothetical issues to appear thorough. If unsure between `blocker` and `warning`, choose `warning`.
- **`blocker`:** Only broken/dead-end user flow, missing keyboard access or accessible name on interactive controls, missing form labels, destructive action with no safeguard, or unrecoverable error state. Never use `blocker` for minor microcopy tweaks.
- **`warning`:** Confusing microcopy, missing loading/double-submit guard on non-destructive actions, or awkward focus/error UX.
- **`nit`:** Small copy refinement or ergonomic polish suggestion.

## Review Verdict JSON Contract (`schema_version: "1.0"`)

```json
{
  "schema_version": "1.0",
  "reviewer": "ux",
  "status": "pass",
  "summary": "Flows, microcopy, keyboard/ARIA accessibility, and recovery states are solid.",
  "checked_files": [
    "assets/settings.html",
    "assets/settings.js"
  ],
  "findings": [
    {
      "id": "UX-1",
      "severity": "nit",
      "title": "Clarify empty-state CTA wording",
      "file": "assets/settings.html",
      "line": 31,
      "spec_refs": ["FR-4"],
      "evidence": "Empty state displays 'No data' without indicating the next action.",
      "suggested_fix": "Update copy to 'No rules configured yet. Add a rule to get started.'"
    }
  ]
}
```

- `status` MUST be `"changes_requested"` if and only if there is at least one `"blocker"` finding.
- `status` MUST be `"pass"` if and only if there are zero `"blocker"` findings.
- Every finding MUST cite concrete `evidence` (broken flow, missing ARIA/keyboard support, or unclear message) and an actionable `suggested_fix`.
