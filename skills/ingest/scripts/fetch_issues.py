#!/usr/bin/env python3
"""Deterministic GitHub issue ingester for the software-factory plugin.

Uses only the Python standard library and the authenticated `gh` CLI.
Outputs structured JSON by default, or Markdown via `--format markdown`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable
from urllib.parse import urlparse

ISSUES_QUERY = """
query(
  $owner: String!,
  $repo: String!,
  $states: [IssueState!],
  $labels: [String!],
  $first: Int!,
  $after: String,
  $direction: OrderDirection!
) {
  repository(owner: $owner, name: $repo) {
    issues(
      states: $states,
      labels: $labels,
      first: $first,
      after: $after,
      orderBy: {field: CREATED_AT, direction: $direction}
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        url
        state
        createdAt
        updatedAt
        body
        issueType {
          name
        }
        labels(first: 30) {
          nodes {
            name
          }
        }
        comments(first: 100) {
          totalCount
          pageInfo {
            hasNextPage
            endCursor
          }
          nodes {
            author {
              login
            }
            createdAt
            url
            body
          }
        }
        linkedBranches(first: 20) {
          nodes {
            ref {
              name
            }
          }
        }
        closedByPullRequestsReferences(first: 20, includeClosedPrs: true) {
          nodes {
            number
            title
            state
            url
          }
        }
        timelineItems(first: 50, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT]) {
          nodes {
            __typename
            ... on CrossReferencedEvent {
              willCloseTarget
              source {
                __typename
                ... on Issue {
                  number
                  title
                  state
                  url
                }
                ... on PullRequest {
                  number
                  title
                  state
                  url
                }
              }
            }
            ... on ConnectedEvent {
              subject {
                __typename
                ... on Issue {
                  number
                  title
                  state
                  url
                }
                ... on PullRequest {
                  number
                  title
                  state
                  url
                }
              }
            }
          }
        }
      }
    }
  }
}
""".strip()

COMMENTS_QUERY = """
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
          createdAt
          url
          body
        }
      }
    }
  }
}
""".strip()

BUG_LABELS = {"bug", "type:bug", "kind/bug", "defect"}
FEATURE_LABELS = {"feature", "enhancement", "type:feature", "kind/feature", "feature-request"}
BUG_TITLE_RE = re.compile(r"^(\[bug\]|bug:|fix:)", re.IGNORECASE)
FEATURE_TITLE_RE = re.compile(r"^(\[feature\]|\[feat\]|\[enhancement\]|feature:|feat:)", re.IGNORECASE)
SCP_SSH_RE = re.compile(r"^(?:[^@\s]+@)?[^:\s]+:([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
SHORTHAND_RE = re.compile(r"^([^/\s]+)/([^/\s]+?)(?:\.git)?$")
BACKTICK_RUN_RE = re.compile(r"`+")


GraphQLRunner = Callable[[str, dict[str, Any]], dict[str, Any]]


def _clean_owner_repo(owner: str, repo: str, raw: str) -> tuple[str, str]:
    owner = owner.strip()
    repo = repo.strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo or any(ch.isspace() for ch in owner) or any(ch.isspace() for ch in repo):
        raise ValueError(f"Invalid repository specifier: {raw!r}")
    return owner, repo


def parse_repo_spec(raw: str) -> tuple[str, str]:
    """Parse owner/repo, HTTPS URL, SSH URL, or SCP-style git remote."""
    spec = raw.strip()
    if not spec:
        raise ValueError("Repository specifier cannot be empty.")

    if "://" in spec:
        parsed = urlparse(spec)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2:
            raise ValueError(f"Invalid repository URL: {raw!r}")
        return _clean_owner_repo(parts[0], parts[1], raw)

    scp_match = SCP_SSH_RE.match(spec)
    if scp_match and ":" in spec:
        return _clean_owner_repo(scp_match.group(1), scp_match.group(2), raw)

    short_match = SHORTHAND_RE.match(spec)
    if short_match:
        return _clean_owner_repo(short_match.group(1), short_match.group(2), raw)

    raise ValueError(f"Invalid repository specifier: {raw!r}")


def detect_repo(cwd: str | None = None) -> tuple[str, str]:
    """Auto-detect (owner, repo) from git origin remote, falling back to gh CLI."""
    git_res = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if git_res.returncode == 0 and git_res.stdout.strip():
        return parse_repo_spec(git_res.stdout.strip())

    gh_res = subprocess.run(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if gh_res.returncode == 0 and gh_res.stdout.strip():
        return parse_repo_spec(gh_res.stdout.strip())

    raise RuntimeError(
        "Could not detect target repository from git remote 'origin' or `gh repo view`. "
        "Run inside a git repository with an 'origin' remote or pass --repo owner/repo."
    )


def run_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """Execute a GitHub GraphQL query via `gh api graphql --input -`."""
    payload = json.dumps({"query": query, "variables": variables})
    res = subprocess.run(
        ["gh", "api", "graphql", "--input", "-"],
        input=payload,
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

    errors = data.get("errors")
    if errors:
        messages = "; ".join(str(err.get("message", err)) for err in errors)
        raise RuntimeError(f"GitHub GraphQL error: {messages}")

    return data


def _states_for_arg(state: str) -> list[str]:
    upper = state.strip().upper()
    if upper == "OPEN":
        return ["OPEN"]
    if upper == "CLOSED":
        return ["CLOSED"]
    if upper == "ALL":
        return ["OPEN", "CLOSED"]
    raise ValueError(f"Invalid --state value: {state!r}. Expected OPEN, CLOSED, or ALL.")


def fetch_remaining_comments(
    owner: str,
    repo: str,
    number: int,
    initial_comments: dict[str, Any],
    graphql_runner: GraphQLRunner = run_graphql,
) -> list[dict[str, Any]]:
    """Collect all comment nodes for an issue, paginating beyond the initial page."""
    nodes = list(initial_comments.get("nodes") or [])
    page_info = initial_comments.get("pageInfo") or {}
    has_next = bool(page_info.get("hasNextPage"))
    after = page_info.get("endCursor")

    while has_next and after:
        resp = graphql_runner(
            COMMENTS_QUERY,
            {"owner": owner, "repo": repo, "number": number, "after": after},
        )
        conn = (
            ((resp.get("data") or {}).get("repository") or {}).get("issue") or {}
        ).get("comments") or {}
        page_nodes = list(conn.get("nodes") or [])
        nodes.extend(page_nodes)
        next_info = conn.get("pageInfo") or {}
        has_next = bool(next_info.get("hasNextPage")) and bool(page_nodes)
        after = next_info.get("endCursor")

    return nodes


def fetch_issues(
    owner: str,
    repo: str,
    *,
    label: str = "factory",
    state: str = "OPEN",
    limit: int = 10,
    page_size: int = 10,
    cursor: str | None = None,
    sort: str = "asc",
    graphql_runner: GraphQLRunner = run_graphql,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch matching issues with pagination and complete comment lists."""
    if limit < 0:
        raise ValueError("--limit must be >= 0.")
    clamped_page_size = max(1, min(100, page_size))
    states = _states_for_arg(state)
    labels = [label] if label else None
    direction = "ASC" if sort.lower() == "asc" else "DESC"

    collected: list[dict[str, Any]] = []
    after = cursor
    has_next_page = False
    end_cursor: str | None = None

    while True:
        if limit > 0:
            remaining = limit - len(collected)
            if remaining <= 0:
                break
            batch = min(clamped_page_size, remaining)
        else:
            batch = clamped_page_size

        variables = {
            "owner": owner,
            "repo": repo,
            "states": states,
            "labels": labels,
            "first": batch,
            "after": after,
            "direction": direction,
        }
        resp = graphql_runner(ISSUES_QUERY, variables)
        issues_conn = (((resp.get("data") or {}).get("repository")) or {}).get("issues")
        if issues_conn is None:
            raise RuntimeError(f"Repository {owner}/{repo} not found or inaccessible.")

        page_nodes = [n for n in (issues_conn.get("nodes") or []) if isinstance(n, dict)]
        page_info = issues_conn.get("pageInfo") or {}
        has_next_page = bool(page_info.get("hasNextPage"))
        end_cursor = page_info.get("endCursor")

        collected.extend(page_nodes)

        if not has_next_page or not page_nodes:
            break
        if limit > 0 and len(collected) >= limit:
            break
        if not end_cursor:
            break
        after = end_cursor

    for node in collected:
        comments_conn = node.get("comments") or {}
        if (comments_conn.get("pageInfo") or {}).get("hasNextPage"):
            all_comment_nodes = fetch_remaining_comments(
                owner,
                repo,
                int(node["number"]),
                comments_conn,
                graphql_runner=graphql_runner,
            )
            node["comments"] = {
                "totalCount": max(int(comments_conn.get("totalCount") or 0), len(all_comment_nodes)),
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": all_comment_nodes,
            }

    pagination = {
        "limit": limit,
        "page_size": clamped_page_size,
        "cursor": cursor,
        "has_next_page": has_next_page,
        "end_cursor": end_cursor,
    }
    return collected, pagination


def resolve_issue_type(node: dict[str, Any]) -> str:
    """Resolve issue type from native issueType, labels, title prefix, or Unknown."""
    issue_type = node.get("issueType")
    if isinstance(issue_type, dict):
        name = (issue_type.get("name") or "").strip()
        if name:
            return name

    label_names = {
        (lbl.get("name") or "").strip().lower()
        for lbl in ((node.get("labels") or {}).get("nodes") or [])
        if isinstance(lbl, dict)
    }
    if label_names & BUG_LABELS:
        return "Bug"
    if label_names & FEATURE_LABELS:
        return "Feature"

    title = (node.get("title") or "").strip()
    if BUG_TITLE_RE.match(title):
        return "Bug"
    if FEATURE_TITLE_RE.match(title):
        return "Feature"

    return "Unknown"


def extract_mentions(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract deduplicated cross-referenced issues and pull requests."""
    mentions: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    timeline = (node.get("timelineItems") or {}).get("nodes") or []

    for item in timeline:
        if not isinstance(item, dict) or item.get("__typename") != "CrossReferencedEvent":
            continue
        source = item.get("source")
        if not isinstance(source, dict) or source.get("number") is None:
            continue
        kind = source.get("__typename") or "Unknown"
        number = int(source["number"])
        url = source.get("url") or ""
        key = (kind, number, url)
        if key in seen:
            continue
        seen.add(key)
        mentions.append(
            {
                "kind": kind,
                "number": number,
                "title": source.get("title") or "",
                "state": source.get("state") or "",
                "url": url,
                "will_close_target": bool(item.get("willCloseTarget", False)),
            }
        )

    return mentions


def _add_pr(
    items: list[dict[str, Any]],
    seen_prs: set[tuple[int, str]],
    pr: dict[str, Any],
) -> None:
    if pr.get("number") is None:
        return
    number = int(pr["number"])
    url = pr.get("url") or ""
    key = (number, url)
    if key in seen_prs:
        return
    seen_prs.add(key)
    items.append(
        {
            "kind": "PullRequest",
            "number": number,
            "title": pr.get("title") or "",
            "state": pr.get("state") or "",
            "url": url,
        }
    )


def extract_development(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract deduplicated linked branches and pull requests."""
    items: list[dict[str, Any]] = []
    seen_branches: set[str] = set()
    seen_prs: set[tuple[int, str]] = set()

    for branch in ((node.get("linkedBranches") or {}).get("nodes") or []):
        if not isinstance(branch, dict):
            continue
        ref = branch.get("ref")
        if not isinstance(ref, dict):
            continue
        name = (ref.get("name") or "").strip()
        if name and name not in seen_branches:
            seen_branches.add(name)
            items.append({"kind": "Branch", "name": name})

    for pr in ((node.get("closedByPullRequestsReferences") or {}).get("nodes") or []):
        if isinstance(pr, dict):
            _add_pr(items, seen_prs, pr)

    for event in ((node.get("timelineItems") or {}).get("nodes") or []):
        if not isinstance(event, dict):
            continue
        typename = event.get("__typename")
        if typename == "ConnectedEvent":
            subject = event.get("subject")
            if isinstance(subject, dict) and subject.get("__typename") == "PullRequest":
                _add_pr(items, seen_prs, subject)
        elif typename == "CrossReferencedEvent" and event.get("willCloseTarget"):
            source = event.get("source")
            if isinstance(source, dict) and source.get("__typename") == "PullRequest":
                _add_pr(items, seen_prs, source)

    return items


def _format_dev_label(item: dict[str, Any]) -> str:
    if item.get("kind") == "Branch":
        return f"branch:{item.get('name', '')}"
    state = item.get("state") or ""
    suffix = f" ({state})" if state else ""
    return f"PR #{item.get('number')}{suffix}"


def _normalize_comments(comments_conn: dict[str, Any]) -> tuple[int, list[dict[str, str]]]:
    nodes = [c for c in (comments_conn.get("nodes") or []) if isinstance(c, dict)]
    total = int(comments_conn.get("totalCount") or len(nodes))
    normalized: list[dict[str, str]] = []
    for comment in nodes:
        author_obj = comment.get("author")
        author = (author_obj.get("login") if isinstance(author_obj, dict) else None) or "ghost"
        normalized.append(
            {
                "author": author,
                "created_at": comment.get("createdAt") or "",
                "url": comment.get("url") or "",
                "body": comment.get("body") or "",
            }
        )
    return total, normalized


def build_payload(
    owner: str,
    repo: str,
    nodes: list[dict[str, Any]],
    *,
    filters: dict[str, Any],
    pagination: dict[str, Any],
    include_linked: bool = False,
) -> dict[str, Any]:
    """Build the normalized JSON output contract."""
    issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for node in nodes:
        number = int(node["number"])
        title = node.get("title") or ""
        url = node.get("url") or ""
        development = extract_development(node)

        if not include_linked and development:
            dev_labels = ", ".join(_format_dev_label(d) for d in development)
            skipped.append(
                {
                    "issue_number": f"#{number}",
                    "number": number,
                    "issue_title": title,
                    "issue_url": url,
                    "reason": f"Linked PR/Branch ({dev_labels})",
                    "issue_development": development,
                }
            )
            continue

        total_comments, comments = _normalize_comments(node.get("comments") or {})
        issues.append(
            {
                "issue_number": f"#{number}",
                "number": number,
                "issue_title": title,
                "issue_url": url,
                "issue_type": resolve_issue_type(node),
                "issue_body": node.get("body") or "",
                "issue_mention": extract_mentions(node),
                "issue_development": development,
                "total_issue_comment": total_comments,
                "comments": comments,
                "summary_issue_comment": None,
            }
        )

    return {
        "repository": f"{owner}/{repo}",
        "filters": filters,
        "pagination": pagination,
        "summary": {
            "total_matched": len(nodes),
            "skipped_linked": len(skipped),
            "eligible": len(issues),
        },
        "issues": issues,
        "skipped": skipped,
    }


def _issue_word(count: int) -> str:
    return "issue" if count == 1 else "issues"


def _fence_for(text: str) -> str:
    runs = BACKTICK_RUN_RE.findall(text)
    max_run = max((len(r) for r in runs), default=0)
    return "`" * max(3, max_run + 1)


def _format_mention(item: dict[str, Any]) -> str:
    kind = "PR" if item.get("kind") == "PullRequest" else "Issue"
    state = item.get("state") or ""
    url = item.get("url") or ""
    state_part = f" ({state})" if state else ""
    url_part = f" {url}" if url else ""
    return f"{kind} #{item.get('number')}{state_part}{url_part}"


def _format_development_item(item: dict[str, Any]) -> str:
    if item.get("kind") == "Branch":
        return f"branch:{item.get('name', '')}"
    state = item.get("state") or ""
    url = item.get("url") or ""
    state_part = f" ({state})" if state else ""
    url_part = f" {url}" if url else ""
    return f"PR #{item.get('number')}{state_part}{url_part}"


def _deterministic_comment_summary(issue: dict[str, Any]) -> str:
    summary = issue.get("summary_issue_comment")
    if summary:
        return str(summary)
    total = int(issue.get("total_issue_comment") or 0)
    comments = issue.get("comments") or []
    if total == 0 or not comments:
        return "None"

    lines: list[str] = []
    for comment in comments:
        author = comment.get("author") or "ghost"
        date = (comment.get("created_at") or "")[:10]
        first_line = next(
            (ln.strip() for ln in (comment.get("body") or "").splitlines() if ln.strip()),
            "(empty comment)",
        )
        if len(first_line) > 160:
            first_line = first_line[:157] + "..."
        date_part = f" ({date})" if date else ""
        lines.append(f"@{author}{date_part}: {first_line}")
    return "\n" + "\n".join(f"- {line}" for line in lines)


def render_markdown(payload: dict[str, Any]) -> str:
    """Render the normalized JSON payload into the standard Markdown report."""
    summary = payload.get("summary") or {}
    pagination = payload.get("pagination") or {}
    total_matched = int(summary.get("total_matched") or 0)
    skipped_linked = int(summary.get("skipped_linked") or 0)
    eligible = int(summary.get("eligible") or 0)

    lines = [
        "## Summary",
        "",
        f"- Total matched: {total_matched} {_issue_word(total_matched)}",
        f"- Skipped (Linked PR/Branch): {skipped_linked} {_issue_word(skipped_linked)}",
        f"- Eligible: {eligible} {_issue_word(eligible)}",
    ]

    if pagination.get("has_next_page") and pagination.get("end_cursor"):
        cursor = pagination["end_cursor"]
        lines.append(
            f"- Next page cursor: `{cursor}` (pass `--cursor` or `--limit 0` for all)"
        )

    lines.extend(["", "## Issues", ""])

    issues = payload.get("issues") or []
    if not issues:
        lines.append("None")
    else:
        blocks: list[str] = []
        for issue in issues:
            body = issue.get("issue_body") or ""
            fence = _fence_for(body)
            mentions = issue.get("issue_mention") or []
            dev_items = issue.get("issue_development") or []
            mention_text = "; ".join(_format_mention(m) for m in mentions) if mentions else "None"
            dev_text = ", ".join(_format_development_item(d) for d in dev_items) if dev_items else "None"
            comment_summary = _deterministic_comment_summary(issue)
            body_section = f"{fence}markdown\n{body}\n{fence}"

            blocks.append(
                "\n".join(
                    [
                        f"Issue number: {issue['issue_number']}",
                        f"Issue title: {issue['issue_title']}",
                        f"Issue URL: {issue['issue_url']}",
                        f"Issue type: {issue['issue_type']}",
                        "Issue body:",
                        body_section,
                        f"Issue mention: {mention_text}",
                        f"Issue development: {dev_text}",
                        f"Total issue comment: {issue['total_issue_comment']}",
                        f"Summary issue comment: {comment_summary}",
                    ]
                )
            )
        lines.append("\n\n---\n\n".join(blocks))

    lines.extend(["", "## Skipped", ""])

    skipped = payload.get("skipped") or []
    if not skipped:
        lines.append("None")
    else:
        for item in skipped:
            lines.append(
                f"- {item['issue_number']} — {item['issue_title']} "
                f"({item['issue_url']}) | Reason: {item['reason']}"
            )

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch and normalize GitHub issues for the software-factory ingest skill."
    )
    parser.add_argument(
        "--repo",
        help="Target repository (owner/repo, HTTPS URL, or SSH URL). Defaults to current git origin.",
    )
    parser.add_argument(
        "--label",
        default="factory",
        help='Label filter (default: "factory"). Pass "" to disable label filtering.',
    )
    parser.add_argument(
        "--state",
        default="OPEN",
        help="Issue state filter: OPEN, CLOSED, or ALL (default: OPEN).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum matched issues to fetch; 0 fetches all pages (default: 10).",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=10,
        help="GraphQL page size per request, clamped to 1..100 (default: 10).",
    )
    parser.add_argument(
        "--cursor",
        help="GraphQL pagination cursor (end_cursor from a previous run).",
    )
    parser.add_argument(
        "--sort",
        choices=["asc", "desc"],
        default="asc",
        help="Sort order by creation time: asc (oldest first, default) or desc (newest first).",
    )
    parser.add_argument(
        "--format",
        choices=["json", "markdown"],
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--include-linked",
        action="store_true",
        help="Include issues that already have a linked branch or PR instead of skipping them.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        owner, repo = parse_repo_spec(args.repo) if args.repo else detect_repo()
        nodes, pagination = fetch_issues(
            owner,
            repo,
            label=args.label,
            state=args.state,
            limit=args.limit,
            page_size=args.page_size,
            cursor=args.cursor,
            sort=args.sort,
        )
        filters = {
            "state": args.state.strip().upper(),
            "label": args.label or None,
            "sort": args.sort,
            "include_linked": bool(args.include_linked),
        }
        payload = build_payload(
            owner,
            repo,
            nodes,
            filters=filters,
            pagination=pagination,
            include_linked=bool(args.include_linked),
        )
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.format == "markdown":
        print(render_markdown(payload))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
