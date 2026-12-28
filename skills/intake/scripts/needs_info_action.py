#!/usr/bin/env python3
"""Deterministic NEEDS-INFO marker, reply checker, and GitHub comment/label helper.

Uses only the Python standard library and the authenticated `gh` CLI.
Prevents duplicate NEEDS-INFO spam using an invisible HTML marker and tracks
replies from both the issue author and other contributors/collaborators.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any

MARKER_PREFIX = "<!-- software-factory:needs-info"
MARKER_TAG = "<!-- software-factory:needs-info:v1 -->"
DEFAULT_LABEL = "needs-info"
COLLABORATOR_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}

LIVE_ISSUE_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      number
      author {
        login
      }
      labels(first: 30) {
        nodes {
          name
        }
      }
      comments(first: 100) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          author {
            login
          }
          authorAssociation
          createdAt
          url
          body
        }
      }
    }
  }
}
""".strip()

LIVE_COMMENTS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      comments(first: 100, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          author {
            login
          }
          authorAssociation
          createdAt
          url
          body
        }
      }
    }
  }
}
""".strip()


def format_needs_info_comment(body: str) -> str:
    """Prepend the invisible NEEDS-INFO marker if not already present."""
    cleaned = body.strip()
    if not cleaned:
        raise ValueError("NEEDS-INFO comment body cannot be empty.")
    if MARKER_PREFIX in cleaned:
        return cleaned
    return f"{MARKER_TAG}\n{cleaned}"


def inspect_needs_info_state(
    issue: dict[str, Any],
    label: str = DEFAULT_LABEL,
) -> dict[str, Any]:
    """Inspect an issue's comments/labels to determine NEEDS-INFO reply state."""
    issue_author = (issue.get("issue_author") or "").strip()
    issue_number = issue.get("issue_number") or (
        f"#{issue['number']}" if issue.get("number") is not None else None
    )
    raw_labels = issue.get("labels") or []
    label_names = {
        (lbl["name"] if isinstance(lbl, dict) else str(lbl)).strip().lower()
        for lbl in raw_labels
        if lbl
    }
    has_label = label.strip().lower() in label_names
    comments = [c for c in (issue.get("comments") or []) if isinstance(c, dict)]

    last_marker_idx: int | None = None
    last_marker_at: str | None = None
    for idx, comment in enumerate(comments):
        body = comment.get("body") or ""
        if MARKER_PREFIX in body:
            last_marker_idx = idx
            last_marker_at = comment.get("created_at") or None

    if last_marker_idx is None:
        return {
            "issue_number": issue_number,
            "has_marker": False,
            "has_needs_info_label": has_label,
            "status": "no_marker",
            "last_marker_at": None,
            "replies_after_marker": [],
            "author_or_collaborator_replied": False,
            "can_post_initial": True,
            "can_post_followup": False,
        }

    replies: list[dict[str, Any]] = []
    for comment in comments[last_marker_idx + 1 :]:
        body = comment.get("body") or ""
        author = (comment.get("author") or "").strip()
        if MARKER_PREFIX in body:
            continue
        if author.endswith("[bot]"):
            continue
        assoc = (comment.get("author_association") or "NONE").strip().upper()
        is_author = bool(issue_author) and author == issue_author
        is_collab = assoc in COLLABORATOR_ASSOCIATIONS
        replies.append(
            {
                "author": author or "ghost",
                "author_association": assoc,
                "created_at": comment.get("created_at") or "",
                "url": comment.get("url") or "",
                "body": body,
                "is_issue_author": is_author,
                "is_collaborator": is_collab,
            }
        )

    if not replies:
        return {
            "issue_number": issue_number,
            "has_marker": True,
            "has_needs_info_label": has_label,
            "status": "awaiting_reply",
            "last_marker_at": last_marker_at,
            "replies_after_marker": [],
            "author_or_collaborator_replied": False,
            "can_post_initial": False,
            "can_post_followup": False,
        }

    author_or_collab = any(r["is_issue_author"] or r["is_collaborator"] for r in replies)
    return {
        "issue_number": issue_number,
        "has_marker": True,
        "has_needs_info_label": has_label,
        "status": "has_new_replies",
        "last_marker_at": last_marker_at,
        "replies_after_marker": replies,
        "author_or_collaborator_replied": author_or_collab,
        "can_post_initial": False,
        "can_post_followup": author_or_collab,
    }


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


def _split_repo(repo: str) -> tuple[str, str]:
    parts = [p.strip() for p in repo.strip().split("/") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Expected --repo in owner/repo format, got {repo!r}.")
    return parts[0], parts[1]


def fetch_live_issue_state(repo: str, issue_number: int) -> dict[str, Any]:
    """Fetch a single issue's author, labels, and full comment thread from GitHub."""
    owner, name = _split_repo(repo)
    resp = _run_graphql(
        LIVE_ISSUE_QUERY,
        {"owner": owner, "repo": name, "number": issue_number},
    )
    issue = (((resp.get("data") or {}).get("repository")) or {}).get("issue")
    if not isinstance(issue, dict):
        raise RuntimeError(f"Issue #{issue_number} not found in {repo}.")

    comments_conn = issue.get("comments") or {}
    comment_nodes = list(comments_conn.get("nodes") or [])
    page_info = comments_conn.get("pageInfo") or {}
    has_next = bool(page_info.get("hasNextPage"))
    after = page_info.get("endCursor")

    while has_next and after:
        more = _run_graphql(
            LIVE_COMMENTS_QUERY,
            {"owner": owner, "repo": name, "number": issue_number, "after": after},
        )
        conn = (
            ((more.get("data") or {}).get("repository") or {}).get("issue") or {}
        ).get("comments") or {}
        page_nodes = list(conn.get("nodes") or [])
        comment_nodes.extend(page_nodes)
        next_info = conn.get("pageInfo") or {}
        has_next = bool(next_info.get("hasNextPage")) and bool(page_nodes)
        after = next_info.get("endCursor")

    author_obj = issue.get("author")
    issue_author = (author_obj.get("login") if isinstance(author_obj, dict) else None) or "ghost"
    labels = [
        lbl["name"]
        for lbl in ((issue.get("labels") or {}).get("nodes") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    ]
    comments = [
        {
            "author": (c["author"]["login"] if isinstance(c.get("author"), dict) and c["author"].get("login") else "ghost"),
            "author_association": c.get("authorAssociation") or "NONE",
            "created_at": c.get("createdAt") or "",
            "url": c.get("url") or "",
            "body": c.get("body") or "",
        }
        for c in comment_nodes
        if isinstance(c, dict)
    ]

    return {
        "issue_number": f"#{issue_number}",
        "number": issue_number,
        "issue_author": issue_author,
        "labels": labels,
        "comments": comments,
    }


def _load_json_input(path: str) -> Any:
    if path == "-":
        raw = sys.stdin.read()
    else:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc


def _cmd_check(args: argparse.Namespace) -> int:
    data = _load_json_input(args.input)
    if isinstance(data, dict) and isinstance(data.get("issues"), list):
        items = data["issues"]
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("Input must be an ingest JSON payload or a single issue JSON object.")

    results = [inspect_needs_info_state(item, label=args.label) for item in items]
    print(json.dumps({"issues": results}, indent=2, ensure_ascii=False))
    return 0


def _read_body_arg(args: argparse.Namespace) -> str:
    if args.body_file:
        with open(args.body_file, "r", encoding="utf-8") as fh:
            return fh.read()
    return args.body or ""


def _cmd_post(args: argparse.Namespace) -> int:
    if args.state_json:
        raw_state = _load_json_input(args.state_json)
        if not isinstance(raw_state, dict):
            raise ValueError("--state-json must contain a JSON object.")
    else:
        raw_state = fetch_live_issue_state(args.repo, args.issue)

    state = inspect_needs_info_state(raw_state, label=args.label)

    if state["status"] == "awaiting_reply":
        print(
            json.dumps(
                {
                    "action": "skipped",
                    "status": "awaiting_reply",
                    "comment_body": None,
                    "comment_url": None,
                    "label_applied": state["has_needs_info_label"],
                    "reason": "NEEDS-INFO comment already posted and awaiting reply.",
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if state["status"] == "has_new_replies" and not (
        args.allow_followup and state["can_post_followup"]
    ):
        print(
            json.dumps(
                {
                    "action": "skipped",
                    "status": "awaiting_reply",
                    "comment_body": None,
                    "comment_url": None,
                    "label_applied": state["has_needs_info_label"],
                    "reason": "Follow-up skipped (requires author/collaborator reply and --allow-followup).",
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    formatted = format_needs_info_comment(_read_body_arg(args))
    target_status = "followup_posted" if state["has_marker"] else "posted"

    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "dry_run",
                    "status": target_status,
                    "comment_body": formatted,
                    "comment_url": None,
                    "label_applied": False,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    comment_res = subprocess.run(
        ["gh", "issue", "comment", str(args.issue), "--repo", args.repo, "--body-file", "-"],
        input=formatted,
        capture_output=True,
        text=True,
        check=False,
    )
    if comment_res.returncode != 0:
        detail = comment_res.stderr.strip() or comment_res.stdout.strip() or "unknown error"
        raise RuntimeError(f"gh issue comment failed: {detail}")
    comment_url = comment_res.stdout.strip() or None

    # Best-effort label creation (fails harmlessly if the label already exists).
    subprocess.run(
        [
            "gh",
            "label",
            "create",
            args.label,
            "--repo",
            args.repo,
            "--color",
            "d876e3",
            "--description",
            "More information requested by software-factory intake",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    label_res = subprocess.run(
        ["gh", "issue", "edit", str(args.issue), "--repo", args.repo, "--add-label", args.label],
        capture_output=True,
        text=True,
        check=False,
    )
    if label_res.returncode != 0:
        detail = label_res.stderr.strip() or label_res.stdout.strip() or "unknown error"
        raise RuntimeError(f"gh issue edit --add-label failed: {detail}")

    print(
        json.dumps(
            {
                "action": "posted",
                "status": target_status,
                "comment_body": formatted,
                "comment_url": comment_url,
                "label_applied": True,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "dry_run",
                    "label_removed": False,
                    "label": args.label,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    res = subprocess.run(
        ["gh", "issue", "edit", str(args.issue), "--repo", args.repo, "--remove-label", args.label],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or "unknown error"
        raise RuntimeError(f"gh issue edit --remove-label failed: {detail}")

    print(
        json.dumps(
            {
                "action": "resolved",
                "label_removed": True,
                "label": args.label,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check, post, or resolve software-factory NEEDS-INFO comments and labels."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Inspect NEEDS-INFO marker and reply state from JSON.")
    p_check.add_argument(
        "--input",
        default="-",
        help='Path to ingest JSON or single issue JSON, or "-" for stdin (default: -).',
    )
    p_check.add_argument(
        "--label",
        default=DEFAULT_LABEL,
        help=f'Label name representing NEEDS-INFO state (default: "{DEFAULT_LABEL}").',
    )

    p_post = sub.add_parser("post", help="Post a marked NEEDS-INFO comment and apply the label.")
    p_post.add_argument("--repo", required=True, help="Target repository (owner/repo).")
    p_post.add_argument("--issue", required=True, type=int, help="GitHub issue number.")
    body_group = p_post.add_mutually_exclusive_group(required=True)
    body_group.add_argument("--body", help="Comment body text.")
    body_group.add_argument("--body-file", help="Path to a file containing the comment body.")
    p_post.add_argument(
        "--label",
        default=DEFAULT_LABEL,
        help=f'Label to add after commenting (default: "{DEFAULT_LABEL}").',
    )
    p_post.add_argument(
        "--allow-followup",
        action="store_true",
        help="Allow posting a single follow-up if the issue author or a collaborator replied.",
    )
    p_post.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate guardrails and print the comment without calling GitHub write commands.",
    )
    p_post.add_argument(
        "--state-json",
        help="Optional path to pre-fetched issue JSON state (used instead of querying GitHub).",
    )

    p_resolve = sub.add_parser("resolve", help="Remove the NEEDS-INFO label from an issue.")
    p_resolve.add_argument("--repo", required=True, help="Target repository (owner/repo).")
    p_resolve.add_argument("--issue", required=True, type=int, help="GitHub issue number.")
    p_resolve.add_argument(
        "--label",
        default=DEFAULT_LABEL,
        help=f'Label to remove (default: "{DEFAULT_LABEL}").',
    )
    p_resolve.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be done without modifying GitHub.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "post":
            return _cmd_post(args)
        if args.command == "resolve":
            return _cmd_resolve(args)
        raise ValueError(f"Unknown command: {args.command}")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
