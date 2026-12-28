---
name: scaffold-feature
description: >-
  Use this skill when the user asks to scaffold a new feature using the
  software-factory workflow.
---

# Scaffold Feature

Starter workflow for planning and scaffolding a new feature consistently. Customize these steps to match your repository's stack and conventions.

## Steps

1. Clarify the feature scope, inputs, outputs, and acceptance criteria.
2. Inspect existing modules in the target repository to follow established directory layout and naming conventions.
3. Implement the minimal vertical slice of the feature (types/interfaces, core logic, and entry point or wiring).
4. Add focused unit or integration tests covering the primary path and key edge cases.
5. Run the relevant build, lint, and test commands and verify everything passes.

## Extending This Skill

- Add helper scripts in `scripts/` and link them here with relative paths.
- Place bulky templates or reference docs in `references/` so they load only when needed.
