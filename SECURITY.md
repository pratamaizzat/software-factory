# Security Policy

## Supported Versions

| Version | Supported |
| ------- | --------- |
| `0.1.x` / `main` | Yes |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, report them privately via GitHub Security Advisories:

- **https://github.com/pratamaizzat/software-factory/security/advisories/new**

Include as much detail as possible:

- Affected skill, script, or workflow
- Steps to reproduce or a minimal proof of concept
- Expected vs. actual security boundary behavior
- Potential impact

Maintainers will acknowledge the report, evaluate severity, and coordinate a fix and disclosure timeline with you.

## Built-In Pipeline Security Boundaries

Software Factory enforces several deterministic guardrails by design:

- **No auto-closing issues:** `intake` only recommends `close` with cited evidence; closing issues remains a human decision.
- **High-risk path gate:** `approver` overrides `auto_merge` to `human_review` whenever changed files match `approver.require_human_globs`.
- **Private-repo-safe visual evidence:** `orphan_branch` uploads Before/After screenshots into a dedicated branch within the same repository instead of sending assets to third-party hosts.
- **Draft PR escalation:** When retries are exhausted, `builder` pushes WIP commits to a Draft PR with a structured blocker comment instead of bypassing checks or calling `approver`.
- **No secret exfiltration:** Scripts rely exclusively on Python's standard library and the user's existing local `git` / `gh` authentication.
