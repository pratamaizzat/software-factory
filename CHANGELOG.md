# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Open-source community and governance files: MIT `LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, and `CHANGELOG.md`.
- GitHub issue forms (`.github/ISSUE_TEMPLATE/bug_report.yml`, `feature_request.yml`, `config.yml`), PR template (`.github/PULL_REQUEST_TEMPLATE.md`), and GitHub Actions CI workflow (`.github/workflows/ci.yml`).
- Plugin vector logo (`assets/logo.svg`) and expanded `plugin.json` metadata (`author`, `homepage`, `repository`, `logo`).
- Automated skill and repository hygiene test suite (`tests/test_skill_hygiene.py`).
- Claude Code packaging (`.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`) and install docs; skills are unchanged.

### Changed
- Rewrote `README.md` with pipeline overview, Mermaid diagram, skills reference, prerequisites, quickstart, and generic installation paths.
- Removed leftover host-specific convention doc reference in `skills/ingest/SKILL.md`.

### Removed
- Unused starter plugin boilerplate: `rules/`, `scripts/`, `hooks.json`, and `skills/scaffold-feature/`.

## [0.1.0] - 2027-01-01

### Added
- End-to-end autonomous GitHub issue-to-PR pipeline (`/factory`) uniting `/setup`, `/ingest`, `/intake`, `/spec-writer`, `/builder`, standalone reviewers (`review-code`, `review-security`, `review-ui`, `review-ux`), and `/approver`.
- Deterministic stdlib-only Python helper scripts for lossless issue fetching, `NEEDS-INFO` anti-spam commenting/resolution, EARS spec rendering and Draft PR publishing, isolated git worktrees, DAG task ordering, reviewer selection, build report validation, Draft PR escalation, gate evaluation, asset uploading, and approval publishing.
- Combined vs. parallel review mode selection (`reviews.parallel_diff_line_threshold`), minified embedded spec JSON in Draft PR bodies, per-task `tdd_mode` (`strict`, `verify_after`, `none`), compact spec guidance, actionable validator `Hint:` messages with `--example` flags, diff-scoped CI gate guidance, and `visual_capture_paths` resolution.
- 95 unit tests covering all pipeline helper scripts.
