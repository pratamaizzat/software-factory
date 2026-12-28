---
name: ingest
description: >-
  Use this skill when the user invokes /ingest or asks to ingest, fetch, or
  query GitHub issues for the software-factory workflow.
---

# Ingest

Deterministically fetches and normalizes GitHub issues using [fetch_issues.py](./scripts/fetch_issues.py). Acts as a **lossless fetcher** — every matched issue is returned under `issues` / `## Issues` with full metadata (including `issue_author`, `labels`, `issue_development`, and comment `author_association`) so downstream `intake` handles deduplication, triage, and recommendations.

## Execution Model

- **Read-only:** Never create, edit, or delete repository files.
- **Direct or delegated:** Run directly in the current session, or delegate to a fast/lightweight subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents (recommended when issues have many comments or to keep raw JSON out of the main thread).
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific model or tool preferences in your own `AGENTS.md` / `CLAUDE.md`.

## Defaults

- **Repository:** Auto-detected from the current git workspace's `origin` remote (falls back to `gh repo view`). Do not require the user to pass a repo URL when running inside a git repository.
- **State:** `OPEN`
- **Label:** `factory`
- **Pagination:** `--limit 10` and `--page-size 10` (`0` fetches all pages)
- **Sort:** `asc` (oldest first by `createdAt`)
- **Lossless output:** No skipping or deduplication happens in `ingest`; all matched issues appear under `issues` / `## Issues`.
- **Script output:** `json` by default (`--format markdown` available for direct CLI use)

## Steps

1. Locate [`scripts/fetch_issues.py`](./scripts/fetch_issues.py) relative to this `SKILL.md` directory.
2. Run the script with `--format json` (default) from the user's current working directory:
   ```bash
   python3 <skill_dir>/scripts/fetch_issues.py
   ```
   - Only pass `--repo <owner/repo|url>` if the user explicitly specifies a repository or when not running inside a git repository with an `origin` remote.
   - Forward optional overrides when requested by the user: `--label`, `--state` (`OPEN` | `CLOSED` | `ALL`), `--limit`, `--page-size`, `--cursor`, `--sort` (`asc` | `desc`).
   - Note: `gh` CLI requires authentication and network access. If a sandbox blocks `~/.config/gh` or outbound network access, re-run the command outside the sandbox.
3. Format the response:
   - If the user explicitly asked for raw JSON, return the script's JSON output directly (with `summary_issue_comment` populated where comments exist).
   - Otherwise, render the Markdown report below using the JSON fields exactly:
     - For any issue with `total_issue_comment > 0`, write a concise, accurate `Summary issue comment` synthesized from the issue's `comments` array. When `total_issue_comment == 0`, output `None`.
     - Wrap each `Issue body` in a fenced `markdown` block using at least 3 backticks (or one more backtick than the longest backtick run inside the body, so nested code blocks never break the fence).
     - If `pagination.has_next_page` is `true`, include the `end_cursor` under `## Summary` so the user can request the next page with `--cursor`.

## Report Template

````markdown
## Summary

- Total matched: <N> issue(s)
- Next page cursor: `<end_cursor>` (only when has_next_page is true)

## Issues

Issue number: #<N>
Issue title: <title>
Issue URL: <url>
Issue type: <Feature / Bug / Unknown>
Issue body:
```markdown
<raw markdown body>
```
Issue mention: <formatted cross-references or None>
Issue development: <formatted linked branches/PRs or None>
Total issue comment: <count>
Summary issue comment: <LLM summary of comments or None>

---

(repeat for every matched issue, or output `None` when 0 matched)
````

## Troubleshooting

- **Missing git remote / not a repo:** Ask the user for `owner/repo` or a GitHub URL and re-run with `--repo`.
- **`gh` authentication error:** Instruct the user to run `gh auth login` (or `gh auth status` to inspect).
- **Zero matched issues:** Still output `## Summary` with `- Total matched: 0 issues` and `None` under `## Issues`.
