#!/usr/bin/env python3
"""WIP push and Draft PR escalation comment helper for the software-factory builder skill.

Commits optional WIP changes in the isolated worktree, pushes the branch to `origin`,
and posts a structured blocked/failure summary comment on the Draft PR for human takeover.
Uses only the Python standard library plus `git` and authenticated `gh` CLI.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from typing import Any

_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from validate_build_report import validate_build_report  # noqa: E402

ESCALATION_MARKER = "<!-- software-factory:builder-blocked:v1 -->"


def _run_git(args: list[str], cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def render_escalation_comment(report: dict[str, Any], *, head_commit: str | None = None, pushed: bool = False) -> str:
    """Render a structured Markdown Draft PR escalation comment for human takeover."""
    esc = report["escalation"]
    checks = report["checks"]
    reviews = report["reviews"]
    commit_display = head_commit or report.get("head_commit") or "N/A"

    completed = [t for t in report["tasks"] if t["status"] == "completed"]
    remaining = [t for t in report["tasks"] if t["status"] != "completed"]

    lines = [
        ESCALATION_MARKER,
        f"## Builder Escalation — {report['issue_number']} Blocked",
        "",
        f"Automated implementation stopped and requires human review/takeover.",
        "",
        f"- **Reason:** `{esc['reason']}`",
        f"- **Failed stage:** `{esc['failed_stage']}`",
        f"- **Branch:** `{report['branch']}` (head: `{commit_display}`, WIP pushed: `{'yes' if pushed else 'no'}`)",
        f"- **Check attempts:** fast={checks['fast_attempts']}, full={checks['full_attempts']} (cap: `{checks['max_check_retries']}`)",
        f"- **Review cycles:** {reviews['cycles_run']} / `{reviews['max_review_cycles']}` (unresolved blockers: `{reviews['unresolved_blockers']}`)",
        "",
        "### Summary",
        "",
        esc["summary"].strip(),
        "",
        "### Completed Tasks",
        "",
    ]

    if completed:
        for task in completed:
            csha = f" (`{task['commit']}`)" if task.get("commit") else ""
            lines.append(f"- [x] **{task['id']}:** {task['title']}{csha}")
    else:
        lines.append("- None")

    lines.extend(["", "### Remaining / Failed Tasks", ""])
    if remaining:
        for task in remaining:
            lines.append(f"- [ ] **{task['id']}** (`{task['status']}`): {task['title']}")
    else:
        lines.append("- None")

    lines.extend(["", "### Blocking Items", ""])
    for item in esc["blocking_items"]:
        lines.append(f"- {item}")

    lines.extend(
        [
            "",
            "### Suggested Human Action",
            "",
            esc["suggested_human_action"].strip(),
        ]
    )

    return "\n".join(lines)


def _resolve_open_pr_number(repo: str, branch: str) -> int | None:
    res = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "number,url",
            "--limit",
            "1",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"gh pr list failed: {detail}")
    data = json.loads(res.stdout or "[]")
    if data and isinstance(data[0], dict) and isinstance(data[0].get("number"), int):
        return data[0]["number"]
    return None


def escalate_pr(
    *,
    report_path: str,
    worktree_dir: str,
    repo: str | None = None,
    pr_number: int | None = None,
    commit_wip: bool = False,
    skip_push: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Optionally commit WIP, push branch, and post escalation comment on the Draft PR."""
    rpath = pathlib.Path(report_path).expanduser().resolve()
    report = json.loads(rpath.read_text(encoding="utf-8"))
    errors = validate_build_report(report)
    if errors:
        raise ValueError("Invalid build report: " + "; ".join(errors))
    if report["status"] != "blocked":
        raise ValueError(f"Escalation requires build report status 'blocked', got {report['status']!r}.")

    wt = pathlib.Path(worktree_dir).expanduser().resolve()
    if not wt.is_dir():
        raise FileNotFoundError(f"Worktree directory not found: {wt}")

    branch = report["branch"]
    issue_num = report["number"]
    target_repo = repo or report["repository"]
    target_pr = pr_number if pr_number is not None else report.get("pr_number")

    wip_committed = False
    if commit_wip:
        status_res = _run_git(["status", "--porcelain"], wt)
        if status_res.returncode != 0:
            detail = status_res.stderr.strip() or status_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git status failed: {detail}")
        if status_res.stdout.strip():
            add_res = _run_git(["add", "-A"], wt)
            if add_res.returncode != 0:
                detail = add_res.stderr.strip() or add_res.stdout.strip() or "unknown error"
                raise RuntimeError(f"git add -A failed: {detail}")
            short_reason = report["escalation"]["reason"].replace("_", " ")
            msg = f"wip(#{issue_num}): blocked - {short_reason}"
            commit_res = _run_git(["commit", "-m", msg], wt)
            if commit_res.returncode != 0:
                detail = commit_res.stderr.strip() or commit_res.stdout.strip() or "unknown error"
                raise RuntimeError(f"git commit WIP failed: {detail}")
            wip_committed = True

    head_res = _run_git(["rev-parse", "--short", "HEAD"], wt)
    head_commit = head_res.stdout.strip() if head_res.returncode == 0 else report.get("head_commit")

    pushed = False
    if not skip_push:
        push_res = _run_git(["push", "-u", "origin", branch], wt)
        if push_res.returncode != 0:
            detail = push_res.stderr.strip() or push_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git push failed: {detail}")
        pushed = True

    if wip_committed and head_commit:
        report["head_commit"] = head_commit
        report["escalation"]["wip_pushed"] = pushed
        rpath.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    comment_body = render_escalation_comment(report, head_commit=head_commit, pushed=pushed)

    comment_posted = False
    comment_url: str | None = None
    if not dry_run:
        if target_pr is None:
            target_pr = _resolve_open_pr_number(target_repo, branch)
        if target_pr is None:
            raise RuntimeError(
                f"No open PR found for branch `{branch}` in `{target_repo}` to post escalation comment."
            )
        comment_res = subprocess.run(
            ["gh", "pr", "comment", str(target_pr), "--repo", target_repo, "--body-file", "-"],
            input=comment_body,
            capture_output=True,
            text=True,
            check=False,
        )
        if comment_res.returncode != 0:
            detail = comment_res.stderr.strip() or comment_res.stdout.strip() or f"exit code {comment_res.returncode}"
            raise RuntimeError(f"gh pr comment failed: {detail}")
        comment_posted = True
        for out_line in reversed((comment_res.stdout or "").splitlines()):
            candidate = out_line.strip()
            if candidate.startswith(("http://", "https://")):
                comment_url = candidate
                break

    return {
        "issue_number": issue_num,
        "repository": target_repo,
        "branch": branch,
        "pr_number": target_pr,
        "wip_committed": wip_committed,
        "head_commit": head_commit,
        "pushed": pushed,
        "comment_posted": comment_posted,
        "comment_url": comment_url,
        "dry_run": dry_run,
        "comment_body": comment_body,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Push WIP commits and post a structured blocked escalation comment on the Draft PR."
    )
    parser.add_argument("--report", required=True, help="Path to blocked build-report-<N>.json.")
    parser.add_argument("--worktree", required=True, help="Path to the isolated git worktree.")
    parser.add_argument("--repo", default=None, help="GitHub repository override (owner/repo).")
    parser.add_argument("--pr", type=int, default=None, help="Target PR number override.")
    parser.add_argument(
        "--commit-wip",
        action="store_true",
        help="Stage and commit uncommitted worktree changes as a WIP commit before pushing.",
    )
    parser.add_argument("--skip-push", action="store_true", help="Do not push the branch to origin.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Render comment and return JSON without posting to GitHub.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        result = escalate_pr(
            report_path=args.report,
            worktree_dir=args.worktree,
            repo=args.repo,
            pr_number=args.pr,
            commit_wip=args.commit_wip,
            skip_push=args.skip_push,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
