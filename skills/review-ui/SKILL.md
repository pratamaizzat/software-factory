---
name: review-ui
description: >-
  Use this skill when the user invokes /review-ui or asks for a read-only visual
  UI review checking layout, hierarchy, responsiveness, design-system tokens,
  visual states, and asset integrity.
---

# Review UI

Performs a strictly **read-only** visual UI review of frontend/interface changes in a branch diff, pull request, or working tree. Works both **standalone** (invoked directly by a developer) and in **`/builder` pipeline mode** (emitting canonical Review Verdict JSON `v1.0`).

## Execution Model

- **Read-only:** Never edit files, never create commits, and never push to remotes.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Modes

- **Standalone mode:** When invoked without a pipeline spec or verdict path, review the changed UI files (and screenshots/previews if available) and report concise Markdown findings grouped by severity (`blocker`, `warning`, `nit`).
- **Pipeline mode (`/builder`):** When given a spec (`.factory/runs/spec-<N>.json`), diff base, and output path, write a canonical Review Verdict JSON file matching the schema below and validate it with `validate_build_report.py validate-review`.

## Review Checklist

1. **Visual hierarchy & clarity:**
   - Primary actions, headings, and status indicators stand out clearly without visual clutter.
   - Spacing, alignment, typography scale, and grouping follow a consistent rhythm.
2. **Layout, overflow & responsiveness:**
   - Works cleanly across narrow/mobile and wide/desktop viewports without clipping, overlap, horizontal scrollbars, or collapsed controls.
   - Handles long strings, dynamic counts, and variable container widths gracefully.
3. **Design-system & token consistency:**
   - Reuses existing colors, spacing variables, typography tokens, borders, and shared components instead of ad-hoc magic values or conflicting themes.
   - Preserves contrast and readability across supported themes (e.g., light/dark mode when applicable).
4. **Visual states:**
   - Distinct, intentional rendering for empty, loading, error, disabled, hover, active, and focus-visible states.
5. **Asset & icon integrity:**
   - Referenced images, fonts, SVGs, and icons exist, render at crisp scale, avoid broken paths, and align optically with surrounding text.

## Severity Rules

- **Anti-inflation rule:** Returning `status: "pass"` with `0` findings is valid and expected on a clean diff. Never invent hypothetical issues to appear thorough. If unsure between `blocker` and `warning`, choose `warning`.
- **`blocker`:** Only real layout breakage/overlap/clipping at supported viewports, unreadable text contrast, missing/broken asset or icon, or missing spec-required visual state. Never use `blocker` for subjective aesthetic polish.
- **`warning`:** Design-token drift, inconsistent spacing/alignment, or fragile layout under long text/edge-case content.
- **`nit`:** Subtle visual polish, spacing tweak, or minor styling cleanup.

## Review Verdict JSON Contract (`schema_version: "1.0"`)

```json
{
  "schema_version": "1.0",
  "reviewer": "ui",
  "status": "pass",
  "summary": "Layout, tokens, responsive behavior, and visual states match the existing design system.",
  "checked_files": [
    "assets/dashboard.css",
    "assets/dashboard.html"
  ],
  "findings": [
    {
      "id": "UI-1",
      "severity": "warning",
      "title": "Use existing CSS surface token instead of hardcoded hex",
      "file": "assets/dashboard.css",
      "line": 24,
      "spec_refs": ["FR-3"],
      "evidence": "Card background uses #f4f5f7 instead of var(--color-surface-muted).",
      "suggested_fix": "Replace #f4f5f7 with var(--color-surface-muted) so dark theme overrides remain consistent."
    }
  ]
}
```

- `status` MUST be `"changes_requested"` if and only if there is at least one `"blocker"` finding.
- `status` MUST be `"pass"` if and only if there are zero `"blocker"` findings.
- Every finding MUST cite concrete `evidence` (file/line/style rule or viewport failure) and an actionable `suggested_fix`.
