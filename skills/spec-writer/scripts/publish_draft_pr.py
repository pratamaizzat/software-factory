#!/usr/bin/env python3
"""Isolated worktree branch & Draft PR publisher for the software-factory spec-writer skill.

Uses only the Python standard library plus `git` and the authenticated `gh` CLI.
Never switches or disturbs the user's current working tree when creating `factory/issue-<N>`.
Updates an existing open Draft PR in place when one already exists for the branch.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from typing import Any, Callable

OPEN_PR_QUERY = """
query($owner: String!, $repo: String!, $branch: String!) {
  repository(owner: $owner, name: $repo) {
    pullRequests(headRefName: $branch, states: [OPEN], first: 5) {
      nodes {
        number
        title
        url
        isDraft
        body
        baseRefName
        headRefName
        comments(first: 100) {
          nodes {
            author {
              login
            }
            createdAt
            url
            body
          }
        }
        reviews(first: 50) {
          nodes {
            author {
              login
            }
            state
            submittedAt
            body
            comments(first: 50) {
              nodes {
                author {
                  login
                }
                path
                line
                body
                createdAt
              }
            }
          }
        }
      }
    }
  }
}
""".strip()

GraphQLRunner = Callable[[str, dict[str, Any]], dict[str, Any]]


def default_branch_name(issue_number: int) -> str:
    return f"factory/issue-{issue_number}"


def _split_repo(repo: str) -> tuple[str, str]:
    parts = [p.strip() for p in repo.strip().split("/") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Expected --repo in owner/repo format, got {repo!r}.")
    return parts[0], parts[1]


def _run_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    res = subprocess.run(
        ["gh", "api", "graphql", "--input", "-"],
        input=json.dumps({"query": query, "variables": variables}),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"gh api graphql failed: {detail}")
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON returned by gh api graphql: {exc}") from exc
    if data.get("errors"):
        messages = "; ".join(str(err.get("message", err)) for err in data["errors"])
        raise RuntimeError(f"GitHub GraphQL error: {messages}")
    return data


def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        check=False,
    )


def detect_base_branch(repo_dir: str) -> str:
    """Detect the default branch from origin/HEAD, falling back to main."""
    sym = _run_git(["symbolic-ref", "refs/remotes/origin/HEAD"], repo_dir)
    if sym.returncode == 0 and sym.stdout.strip():
        ref = sym.stdout.strip()
        prefix = "refs/remotes/origin/"
        if ref.startswith(prefix):
            return ref[len(prefix) :]
        return ref.rsplit("/", 1)[-1]

    check_main = _run_git(["rev-parse", "--verify", "refs/remotes/origin/main"], repo_dir)
    if check_main.returncode == 0:
        return "main"

    check_master = _run_git(["rev-parse", "--verify", "refs/remotes/origin/master"], repo_dir)
    if check_master.returncode == 0:
        return "master"

    return "main"


def find_open_pr(
    repo: str,
    branch: str,
    *,
    graphql_runner: GraphQLRunner = _run_graphql,
) -> dict[str, Any] | None:
    """Return normalized details for the first open PR matching head branch, or None."""
    owner, name = _split_repo(repo)
    resp = graphql_runner(OPEN_PR_QUERY, {"owner": owner, "repo": name, "branch": branch})
    nodes = (
        (((resp.get("data") or {}).get("repository")) or {}).get("pullRequests") or {}
    ).get("nodes") or []
    if not nodes:
        return None

    pr = nodes[0]
    if not isinstance(pr, dict):
        return None

    def _login(obj: Any) -> str:
        author = obj.get("author") if isinstance(obj, dict) else None
        return (author.get("login") if isinstance(author, dict) else None) or "ghost"

    comments = [
        {
            "author": _login(c),
            "created_at": c.get("createdAt") or "",
            "url": c.get("url") or "",
            "body": c.get("body") or "",
        }
        for c in ((pr.get("comments") or {}).get("nodes") or [])
        if isinstance(c, dict)
    ]

    reviews: list[dict[str, Any]] = []
    for rev in ((pr.get("reviews") or {}).get("nodes") or []):
        if not isinstance(rev, dict):
            continue
        inline_comments = [
            {
                "author": _login(rc),
                "path": rc.get("path") or "",
                "line": rc.get("line"),
                "body": rc.get("body") or "",
                "created_at": rc.get("createdAt") or "",
            }
            for rc in ((rev.get("comments") or {}).get("nodes") or [])
            if isinstance(rc, dict)
        ]
        reviews.append(
            {
                "author": _login(rev),
                "state": rev.get("state") or "",
                "submitted_at": rev.get("submittedAt") or "",
                "body": rev.get("body") or "",
                "comments": inline_comments,
            }
        )

    return {
        "number": pr.get("number"),
        "title": pr.get("title") or "",
        "url": pr.get("url") or "",
        "is_draft": bool(pr.get("isDraft", False)),
        "base_ref": pr.get("baseRefName") or "",
        "head_ref": pr.get("headRefName") or branch,
        "body": pr.get("body") or "",
        "comments": comments,
        "reviews": reviews,
    }


def create_branch_with_empty_commit_via_worktree(
    repo_dir: str,
    branch: str,
    base: str,
    issue_number: int,
    *,
    push: bool = True,
    fetch: bool = True,
) -> dict[str, Any]:
    """Create a branch with an empty anchor commit in an isolated temp worktree."""
    if fetch:
        _run_git(["fetch", "origin", base], repo_dir)

    remote_ref = f"refs/remotes/origin/{base}"
    if _run_git(["rev-parse", "--verify", remote_ref], repo_dir).returncode == 0:
        start_ref = f"origin/{base}"
    else:
        start_ref = base

    commit_msg = f"chore(factory): draft spec for #{issue_number}"

    with tempfile.TemporaryDirectory(prefix="sf-spec-wt-") as wt_dir:
        add_res = _run_git(["worktree", "add", "-B", branch, wt_dir, start_ref], repo_dir)
        if add_res.returncode != 0:
            detail = add_res.stderr.strip() or add_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git worktree add failed: {detail}")

        try:
            commit_res = _run_git(["commit", "--allow-empty", "-m", commit_msg], wt_dir)
            if commit_res.returncode != 0:
                detail = commit_res.stderr.strip() or commit_res.stdout.strip() or "unknown error"
                raise RuntimeError(f"git commit --allow-empty failed: {detail}")

            sha_res = _run_git(["rev-parse", "--short", "HEAD"], wt_dir)
            sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""

            if push:
                push_res = _run_git(["push", "-u", "origin", branch], wt_dir)
                if push_res.returncode != 0:
                    detail = push_res.stderr.strip() or push_res.stdout.strip() or "unknown error"
                    raise RuntimeError(f"git push failed: {detail}")
        finally:
            _run_git(["worktree", "remove", "--force", wt_dir], repo_dir)
            _run_git(["worktree", "prune"], repo_dir)

    return {
        "branch": branch,
        "base": base,
        "commit": sha,
        "pushed": push,
    }


def _cmd_inspect(args: argparse.Namespace) -> int:
    branch = args.branch or default_branch_name(args.issue)
    pr = find_open_pr(args.repo, branch)
    if pr is None:
        print(json.dumps({"exists": False, "branch": branch, "pr": None}, indent=2, ensure_ascii=False))
    else:
        print(json.dumps({"exists": True, "branch": branch, "pr": pr}, indent=2, ensure_ascii=False))
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    branch = args.branch or default_branch_name(args.issue)
    existing = find_open_pr(args.repo, branch)

    if existing is not None:
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "action": "dry_run_update",
                        "pr_number": existing["number"],
                        "pr_url": existing["url"],
                        "branch": branch,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0

        edit_res = subprocess.run(
            [
                "gh",
                "pr",
                "edit",
                str(existing["number"]),
                "--repo",
                args.repo,
                "--title",
                args.title,
                "--body-file",
                args.body_file,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if edit_res.returncode != 0:
            detail = edit_res.stderr.strip() or edit_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"gh pr edit failed: {detail}")

        print(
            json.dumps(
                {
                    "action": "updated",
                    "pr_number": existing["number"],
                    "pr_url": existing["url"],
                    "branch": branch,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    base = args.base or detect_base_branch(args.repo_dir)
    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "dry_run_create",
                    "branch": branch,
                    "base": base,
                    "title": args.title,
                    "label": args.label or None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    wt_info = create_branch_with_empty_commit_via_worktree(
        args.repo_dir,
        branch,
        base,
        args.issue,
        push=True,
    )

    create_res = subprocess.run(
        [
            "gh",
            "pr",
            "create",
            "--draft",
            "--repo",
            args.repo,
            "--base",
            base,
            "--head",
            branch,
            "--title",
            args.title,
            "--body-file",
            args.body_file,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if create_res.returncode != 0:
        detail = create_res.stderr.strip() or create_res.stdout.strip() or "unknown error"
        raise RuntimeError(f"gh pr create --draft failed: {detail}")
    pr_url = create_res.stdout.strip()

    label_applied = False
    if args.label:
        subprocess.run(
            [
                "gh",
                "label",
                "create",
                args.label,
                "--repo",
                args.repo,
                "--color",
                "0e8a16",
                "--description",
                "Draft spec ready for human review",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        lbl_res = subprocess.run(
            ["gh", "pr", "edit", pr_url, "--repo", args.repo, "--add-label", args.label],
            capture_output=True,
            text=True,
            check=False,
        )
        label_applied = lbl_res.returncode == 0

    print(
        json.dumps(
            {
                "action": "created",
                "pr_url": pr_url,
                "branch": branch,
                "base": base,
                "anchor_commit": wt_info["commit"],
                "label_applied": label_applied,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect or publish Draft PR specs using an isolated git worktree."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Check for an existing open Draft PR and review feedback.")
    p_inspect.add_argument("--repo", required=True, help="Target repository (owner/repo).")
    p_inspect.add_argument("--issue", required=True, type=int, help="GitHub issue number.")
    p_inspect.add_argument("--branch", help="Head branch name (default: factory/issue-<N>).")

    p_publish = sub.add_parser("publish", help="Create or update the Draft PR for a spec.")
    p_publish.add_argument("--repo", required=True, help="Target repository (owner/repo).")
    p_publish.add_argument("--issue", required=True, type=int, help="GitHub issue number.")
    p_publish.add_argument("--title", required=True, help="Draft PR title.")
    p_publish.add_argument("--body-file", required=True, help="Path to rendered PR body Markdown.")
    p_publish.add_argument("--branch", help="Head branch name (default: factory/issue-<N>).")
    p_publish.add_argument("--base", help="Base branch (default: auto-detected origin default).")
    p_publish.add_argument("--label", help="Optional label to apply on newly created Draft PRs.")
    p_publish.add_argument("--repo-dir", default=".", help="Local git repository path (default: .).")
    p_publish.add_argument("--dry-run", action="store_true", help="Report planned action without writing.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "inspect":
            return _cmd_inspect(args)
        if args.command == "publish":
            return _cmd_publish(args)
        raise ValueError(f"Unknown command: {args.command}")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
