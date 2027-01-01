# Contributing to Software Factory

Thank you for your interest in contributing to **Software Factory**.

## Prerequisites

- **Python** `>= 3.10` (standard library only — no third-party `pip` dependencies)
- **Git**
- **GitHub CLI (`gh`)** (authenticated for live integration workflows)
- **Antigravity CLI (`agy`)** and/or **Claude Code (`claude`)** *(optional, for strict plugin manifest validation)*

## Design Principles & Harness-Neutrality Contract

Software Factory is built as a pure-skills, vendor-neutral suite. All contributions must follow these invariants (enforced automatically by `tests/test_skill_hygiene.py`):

1. **Minimal `SKILL.md` frontmatter:** Only `name` and `description` keys are permitted in `skills/<name>/SKILL.md` YAML frontmatter, and `name` must match the directory name.
2. **Zero vendor leakage:** Do not reference vendor-specific tool names, model names, or harness-specific flags inside `skills/*/SKILL.md` or `skills/*/AGENT-BRIEF.md`.
3. **Stdlib-only Python scripts:** Helper scripts under `skills/*/scripts/*.py` must rely solely on the Python standard library.
4. **Plain-chat human checkpoints:** Never mandate vendor-specific interactive question tools inside shared skills; use plain-text prompts instead.
5. **No hardcoded local paths:** Keep docs, tests, and scripts free of machine-specific home directory paths (`/Users/...`, `/home/...`).

## Local Verification

Run the full test suite (including skill and repository hygiene checks):

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

If you have either CLI installed, validate the plugin manifests strictly. Keep the shared fields of `plugin.json` and `.claude-plugin/plugin.json` identical:

```bash
agy plugin validate . --strict
claude plugin validate . --strict
```

## Pull Request Workflow

1. Fork the repository and create a focused branch from `main`.
2. Make minimal, well-scoped changes and add or update unit tests under `tests/`.
3. Follow [Conventional Commits](https://www.conventionalcommits.org/) for commit messages (e.g., `feat(builder): ...`, `fix(intake): ...`, `docs: ...`, `chore(oss): ...`).
4. Ensure all local checks pass before opening a pull request.
5. Fill out the PR template summarizing your changes, related issue, and verification output.

## Reporting Bugs or Suggesting Features

Use the GitHub issue templates for [bug reports](.github/ISSUE_TEMPLATE/bug_report.yml) and [feature requests](.github/ISSUE_TEMPLATE/feature_request.yml). For security vulnerabilities, please follow [SECURITY.md](./SECURITY.md).
