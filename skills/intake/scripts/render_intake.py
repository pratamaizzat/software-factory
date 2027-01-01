#!/usr/bin/env python3
"""Validator and JSON/Markdown renderer for the software-factory intake v2 skill.

Uses only the Python standard library. Reads intake JSON from `--input` (or stdin),
normalizes derived fields, validates all four dispositions (`solve`, `skip`,
`close`, `needs_info`) plus the `spec_handoff` packet, optionally writes the
standalone handoff JSON via `--handoff-out`, and emits canonical JSON (default)
or the standardized Markdown report.
"""

from __future__ import annotations

import argparse
import copy
import json
import pathlib
import re
import sys
from typing import Any

VALID_DISPOSITIONS = {"solve", "skip", "close", "needs_info"}
VALID_DUPLICATE_RELATIONS = {
    "similar_goal_different_approach",
    "similar_bug",
    "similar_feature",
}
VALID_CLOSE_REASONS = {
    "duplicate_open",
    "duplicate_closed",
    "already_fixed_in_codebase",
}
VALID_NEEDS_INFO_STATUSES = {
    "draft",
    "posted",
    "awaiting_reply",
    "followup_posted",
}
BACKTICK_RUN_RE = re.compile(r"`+")
VALID_CODEBASE_STATUSES = {
    "verified_in_codebase",
    "not_checked_external_repo",
}
VALID_RELATED_RELATIONS = {
    "adjacent_code_area",
    "similar_goal_different_approach",
    "similar_bug",
    "similar_feature",
    "depends_on",
    "blocks",
    "mentioned",
}
NEEDS_INFO_MARKER_PREFIX = "<!-- software-factory:needs-info"

_DISPOSITION_ORDER = {
    "solve": 0,
    "needs_info": 1,
    "close": 2,
    "skip": 3,
}


def _is_non_bool_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _issue_word(count: int) -> str:
    return "issue" if count == 1 else "issues"


def count_duplicate_pairs(issues: list[dict[str, Any]]) -> int:
    """Count unique unordered duplicate-scope issue pairs."""
    pairs: set[frozenset[str]] = set()
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        src = issue.get("issue_number")
        if not isinstance(src, str) or not src:
            continue
        dups = issue.get("duplicate_scope")
        if not isinstance(dups, list):
            continue
        for entry in dups:
            if not isinstance(entry, dict):
                continue
            target = entry.get("issue_number")
            if isinstance(target, str) and target and target != src:
                pairs.add(frozenset((src, target)))
    return len(pairs)


def normalize_intake_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied intake payload with sorted issues and derived summary defaults."""
    payload = copy.deepcopy(raw)
    if not isinstance(payload, dict):
        return payload

    issues = payload.get("issues")
    if isinstance(issues, list) and all(isinstance(item, dict) for item in issues):
        issues.sort(
            key=lambda item: (
                _DISPOSITION_ORDER.get(item.get("disposition", ""), 99),
                item["priority_rank"]
                if item.get("disposition") == "solve"
                and _is_non_bool_int(item.get("priority_rank"))
                else 0,
                item["number"] if _is_non_bool_int(item.get("number")) else 0,
            )
        )

    summary = payload.get("summary")
    if not isinstance(summary, dict):
        summary = {}
        payload["summary"] = summary

    if isinstance(issues, list):
        counts = {"solve": 0, "skip": 0, "close": 0, "needs_info": 0}
        for item in issues:
            if isinstance(item, dict):
                disp = item.get("disposition")
                if disp in counts:
                    counts[disp] += 1

        if "total_matched" not in summary:
            summary["total_matched"] = len(issues)
        for key, value in counts.items():
            if key not in summary:
                summary[key] = value
        if summary.get("duplicate_scope_count") is None:
            summary["duplicate_scope_count"] = count_duplicate_pairs(issues)

        if "recommended_issue" not in summary:
            recommended = [
                item.get("issue_number")
                for item in issues
                if isinstance(item, dict)
                and item.get("disposition") == "solve"
                and item.get("recommendation") is True
            ]
            if len(recommended) == 1:
                summary["recommended_issue"] = recommended[0]
            elif counts["solve"] == 0:
                summary["recommended_issue"] = None

    if "spec_handoff" not in payload and summary.get("solve") == 0:
        payload["spec_handoff"] = None

    return payload


def _validate_spec_handoff(
    handoff: Any,
    *,
    expected_issue_number: str | None,
    top_level_commit: str | None,
    errors: list[str],
) -> None:
    if not isinstance(handoff, dict):
        errors.append("`spec_handoff` must be an object when there is a recommended solve issue.")
        return

    for field in ("issue_number", "issue_title", "issue_url", "issue_type", "problem_statement"):
        if not _is_non_empty_str(handoff.get(field)):
            errors.append(f"`spec_handoff.{field}` must be a non-empty string.")

    if expected_issue_number and handoff.get("issue_number") != expected_issue_number:
        errors.append(
            f"`spec_handoff.issue_number` ({handoff.get('issue_number')!r}) must match "
            f"the recommended solve issue ({expected_issue_number!r})."
        )

    if "raw_issue_body" not in handoff or not isinstance(handoff.get("raw_issue_body"), str):
        errors.append("`spec_handoff.raw_issue_body` must be present as a string.")

    if not isinstance(handoff.get("comments"), list):
        errors.append("`spec_handoff.comments` must be a list.")

    if handoff.get("summary_issue_comment") is not None and not isinstance(
        handoff.get("summary_issue_comment"), str
    ):
        errors.append("`spec_handoff.summary_issue_comment` must be a string or null.")

    repro = handoff.get("repro_steps")
    if not isinstance(repro, list) or not all(isinstance(s, str) for s in repro):
        errors.append("`spec_handoff.repro_steps` must be a list of strings.")

    for opt_field in ("expected_behavior", "actual_behavior", "environment", "verified_at_commit"):
        val = handoff.get(opt_field)
        if val is not None and not isinstance(val, str):
            errors.append(f"`spec_handoff.{opt_field}` must be a string or null.")

    evidence = handoff.get("codebase_evidence")
    if not isinstance(evidence, dict):
        errors.append("`spec_handoff.codebase_evidence` must be an object.")
    else:
        status = evidence.get("status")
        if not isinstance(status, str) or status not in VALID_CODEBASE_STATUSES:
            allowed = ", ".join(sorted(VALID_CODEBASE_STATUSES))
            errors.append(
                f"`spec_handoff.codebase_evidence.status` ({status!r}) must be one of: {allowed}."
            )
        elif status == "verified_in_codebase":
            effective_commit = handoff.get("verified_at_commit") or top_level_commit
            if not _is_non_empty_str(effective_commit):
                errors.append(
                    "`verified_at_commit` (on `spec_handoff` or top-level) must be a non-empty "
                    "string when `codebase_evidence.status` is 'verified_in_codebase'."
                )

        locs = evidence.get("affected_locations")
        if not isinstance(locs, list):
            errors.append("`spec_handoff.codebase_evidence.affected_locations` must be a list.")
        else:
            for idx, loc in enumerate(locs):
                prefix = f"spec_handoff.codebase_evidence.affected_locations[{idx}]"
                if not isinstance(loc, dict):
                    errors.append(f"`{prefix}` must be an object.")
                    continue
                if not _is_non_empty_str(loc.get("path")):
                    errors.append(f"`{prefix}.path` must be a non-empty string.")
                if not _is_non_empty_str(loc.get("observation")):
                    errors.append(f"`{prefix}.observation` must be a non-empty string.")

        if not isinstance(evidence.get("recent_related_commits"), list):
            errors.append("`spec_handoff.codebase_evidence.recent_related_commits` must be a list.")

    for list_field in ("constraints", "author_suggestions"):
        vals = handoff.get(list_field)
        if not isinstance(vals, list) or not all(isinstance(s, str) for s in vals):
            errors.append(f"`spec_handoff.{list_field}` must be a list of strings.")

    scope = handoff.get("scope")
    if not isinstance(scope, dict):
        errors.append("`spec_handoff.scope` must be an object.")
    else:
        in_scope = scope.get("in_scope")
        if (
            not isinstance(in_scope, list)
            or not in_scope
            or not all(_is_non_empty_str(s) for s in in_scope)
        ):
            errors.append("`spec_handoff.scope.in_scope` must be a non-empty list of non-empty strings.")
        out_scope = scope.get("out_of_scope")
        if not isinstance(out_scope, list) or not all(isinstance(s, str) for s in out_scope):
            errors.append("`spec_handoff.scope.out_of_scope` must be a list of strings.")

    related = handoff.get("related_issues")
    if not isinstance(related, list):
        errors.append("`spec_handoff.related_issues` must be a list.")
    else:
        for idx, item in enumerate(related):
            prefix = f"spec_handoff.related_issues[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            if not _is_non_empty_str(item.get("issue_number")):
                errors.append(f"`{prefix}.issue_number` must be a non-empty string.")
            rel = item.get("relation")
            if not isinstance(rel, str) or rel not in VALID_RELATED_RELATIONS:
                allowed = ", ".join(sorted(VALID_RELATED_RELATIONS))
                errors.append(f"`{prefix}.relation` ({rel!r}) must be one of: {allowed}.")
            if not _is_non_empty_str(item.get("note")):
                errors.append(f"`{prefix}.note` must be a non-empty string.")

    open_decisions = handoff.get("open_decisions")
    if not isinstance(open_decisions, list):
        errors.append("`spec_handoff.open_decisions` must be a list.")
    else:
        for idx, dec in enumerate(open_decisions):
            prefix = f"spec_handoff.open_decisions[{idx}]"
            if isinstance(dec, str):
                if not dec.strip():
                    errors.append(f"`{prefix}` string must be non-empty.")
            elif isinstance(dec, dict):
                if not _is_non_empty_str(dec.get("question")):
                    errors.append(f"`{prefix}.question` must be a non-empty string.")
                if "owner" in dec and dec["owner"] is not None:
                    if dec["owner"] != "engineering":
                        errors.append(
                            f"`{prefix}.owner` ({dec['owner']!r}) must be 'engineering'; "
                            "author/product/repro unknowns must be classified as `needs_info`. "
                            'Hint: set `"owner": "engineering"` for internal trade-offs, or move this item to a `needs_info` issue.'
                        )
                if "options" in dec and dec["options"] is not None and not isinstance(dec["options"], list):
                    errors.append(f"`{prefix}.options` must be a list if provided.")
                if "context" in dec and dec["context"] is not None and not isinstance(dec["context"], str):
                    errors.append(f"`{prefix}.context` must be a string if provided.")
            else:
                errors.append(f"`{prefix}` must be a non-empty string or an object with `question`.")


def validate_intake_payload(payload: Any) -> list[str]:
    """Validate an intake v2 JSON payload and return descriptive error messages."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Top-level payload must be a JSON object."]

    if not _is_non_empty_str(payload.get("repository")):
        errors.append("`repository` must be a non-empty string.")

    top_commit = payload.get("verified_at_commit")
    if top_commit is not None and not isinstance(top_commit, str):
        errors.append("`verified_at_commit` must be a string or null.")

    summary = payload.get("summary")
    if not isinstance(summary, dict):
        errors.append("`summary` must be an object.")
        summary = {}

    issues = payload.get("issues")
    if not isinstance(issues, list):
        errors.append("`issues` must be a list.")
        issues = []

    for key in ("total_matched", "solve", "skip", "close", "needs_info", "duplicate_scope_count"):
        val = summary.get(key)
        if not _is_non_bool_int(val) or val < 0:
            errors.append(f"`summary.{key}` must be a non-negative integer.")

    if (
        _is_non_bool_int(summary.get("total_matched"))
        and summary["total_matched"] != len(issues)
    ):
        errors.append(
            f"`summary.total_matched` ({summary['total_matched']}) must equal len(issues) ({len(issues)}). "
            f'Hint: set `"summary.total_matched": {len(issues)}` (or omit `summary` to auto-compute).'
        )

    expected_dup_pairs = count_duplicate_pairs(issues)
    if (
        _is_non_bool_int(summary.get("duplicate_scope_count"))
        and summary["duplicate_scope_count"] != expected_dup_pairs
    ):
        errors.append(
            f"`summary.duplicate_scope_count` ({summary['duplicate_scope_count']}) must equal "
            f"unique unordered duplicate pairs ({expected_dup_pairs}). "
            f'Hint: set `"summary.duplicate_scope_count": {expected_dup_pairs}` (or omit it to auto-compute).'
        )

    findings = summary.get("findings")
    if not isinstance(findings, str):
        errors.append("`summary.findings` must be a string.")
    elif len(issues) > 0 and not findings.strip():
        errors.append("`summary.findings` must be non-empty when there are matched issues.")

    ingested_numbers: set[str] = {
        item["issue_number"]
        for item in issues
        if isinstance(item, dict) and _is_non_empty_str(item.get("issue_number"))
    }

    disposition_counts = {"solve": 0, "skip": 0, "close": 0, "needs_info": 0}
    solve_issues: list[dict[str, Any]] = []
    solve_ranks: list[int] = []
    recommended_items: list[dict[str, Any]] = []

    for idx, issue in enumerate(issues):
        prefix = f"issues[{idx}]"
        if not isinstance(issue, dict):
            errors.append(f"`{prefix}` must be an object.")
            continue

        issue_number = issue.get("issue_number")
        if not _is_non_empty_str(issue_number) or not issue_number.startswith("#"):
            errors.append(f"`{prefix}.issue_number` must be a non-empty string starting with '#'.")

        number = issue.get("number")
        if not _is_non_bool_int(number):
            errors.append(f"`{prefix}.number` must be an integer.")
        elif isinstance(issue_number, str) and issue_number != f"#{number}":
            errors.append(f"`{prefix}.issue_number` ({issue_number!r}) must match `#{number}`.")

        for field in ("issue_title", "issue_url", "issue_type", "finding_summary"):
            if not _is_non_empty_str(issue.get(field)):
                errors.append(f"`{prefix}.{field}` must be a non-empty string.")

        total_comments = issue.get("total_issue_comment")
        if not _is_non_bool_int(total_comments) or total_comments < 0:
            errors.append(f"`{prefix}.total_issue_comment` must be a non-negative integer.")

        comment_summary = issue.get("summary_issue_comment")
        if comment_summary is not None and not isinstance(comment_summary, str):
            errors.append(f"`{prefix}.summary_issue_comment` must be a string or null.")

        dups = issue.get("duplicate_scope")
        if not isinstance(dups, list):
            errors.append(f"`{prefix}.duplicate_scope` must be a list.")
        else:
            for d_idx, entry in enumerate(dups):
                d_prefix = f"{prefix}.duplicate_scope[{d_idx}]"
                if not isinstance(entry, dict):
                    errors.append(f"`{d_prefix}` must be an object.")
                    continue
                target = entry.get("issue_number")
                if not _is_non_empty_str(target):
                    errors.append(f"`{d_prefix}.issue_number` must be a non-empty string.")
                elif target == issue_number:
                    errors.append(f"`{d_prefix}.issue_number` cannot reference itself ({target}).")
                elif target not in ingested_numbers:
                    errors.append(
                        f"`{d_prefix}.issue_number` ({target}) must reference an ingested factory issue."
                    )
                relation = entry.get("relation")
                if not isinstance(relation, str) or relation not in VALID_DUPLICATE_RELATIONS:
                    allowed = ", ".join(sorted(VALID_DUPLICATE_RELATIONS))
                    errors.append(f"`{d_prefix}.relation` ({relation!r}) must be one of: {allowed}.")
                if not _is_non_empty_str(entry.get("reason")):
                    errors.append(f"`{d_prefix}.reason` must be a non-empty string.")

        disposition = issue.get("disposition")
        if not isinstance(disposition, str) or disposition not in VALID_DISPOSITIONS:
            allowed = ", ".join(sorted(VALID_DISPOSITIONS))
            errors.append(f"`{prefix}.disposition` ({disposition!r}) must be one of: {allowed}.")
            continue

        disposition_counts[disposition] += 1

        if disposition == "solve":
            solve_issues.append(issue)
            rec = issue.get("recommendation")
            if not isinstance(rec, bool):
                errors.append(f"`{prefix}.recommendation` must be a boolean.")
            elif rec:
                recommended_items.append(issue)

            rec_reason = issue.get("recommendation_reason")
            if rec_reason is not None and not isinstance(rec_reason, str):
                errors.append(f"`{prefix}.recommendation_reason` must be a string or null.")
            elif rec is True and not _is_non_empty_str(rec_reason):
                errors.append(
                    f"`{prefix}.recommendation_reason` must be a non-empty string when `recommendation` is true."
                )

            rank = issue.get("priority_rank")
            if not _is_non_bool_int(rank) or rank < 1:
                errors.append(f"`{prefix}.priority_rank` must be an integer >= 1.")
            else:
                solve_ranks.append(rank)

        else:
            if issue.get("recommendation") is True:
                errors.append(
                    f"`{prefix}` with disposition {disposition!r} cannot have `recommendation: true`."
                )

            if disposition == "skip":
                if not _is_non_empty_str(issue.get("skip_reason")):
                    errors.append(f"`{prefix}.skip_reason` must be a non-empty string.")

            elif disposition == "close":
                close_reason = issue.get("close_reason")
                if not isinstance(close_reason, str) or close_reason not in VALID_CLOSE_REASONS:
                    allowed = ", ".join(sorted(VALID_CLOSE_REASONS))
                    errors.append(
                        f"`{prefix}.close_reason` ({close_reason!r}) must be one of: {allowed}."
                    )
                evidence = issue.get("close_evidence")
                if not isinstance(evidence, dict):
                    errors.append(
                        f"`{prefix}.close_evidence` must be an object. "
                        'Hint: provide {"explanation": "...", "duplicate_of": null, "pr_or_commit": null, "codebase_locations": ["path:line"]}.'
                    )
                else:
                    if not _is_non_empty_str(evidence.get("explanation")):
                        errors.append(f"`{prefix}.close_evidence.explanation` must be a non-empty string.")
                    has_dup = _is_non_empty_str(evidence.get("duplicate_of"))
                    has_pr = _is_non_empty_str(evidence.get("pr_or_commit"))
                    code_locs = evidence.get("codebase_locations")
                    has_locs = isinstance(code_locs, list) and any(
                        _is_non_empty_str(loc) for loc in code_locs
                    )
                    if not (has_dup or has_pr or has_locs):
                        errors.append(
                            f"`{prefix}.close_evidence` must cite at least one of: "
                            "`duplicate_of`, `pr_or_commit`, or `codebase_locations`."
                        )

            elif disposition == "needs_info":
                ni_status = issue.get("needs_info_status")
                if not isinstance(ni_status, str) or ni_status not in VALID_NEEDS_INFO_STATUSES:
                    allowed = ", ".join(sorted(VALID_NEEDS_INFO_STATUSES))
                    errors.append(
                        f"`{prefix}.needs_info_status` ({ni_status!r}) must be one of: {allowed}."
                    )
                missing = issue.get("missing_info")
                if (
                    not isinstance(missing, list)
                    or not missing
                    or not all(_is_non_empty_str(m) for m in missing)
                ):
                    errors.append(
                        f"`{prefix}.missing_info` must be a non-empty list of non-empty strings."
                    )
                comment_body = issue.get("comment_body")
                if comment_body is not None and not isinstance(comment_body, str):
                    errors.append(f"`{prefix}.comment_body` must be a string or null.")
                if ni_status in {"draft", "posted", "followup_posted"}:
                    if not _is_non_empty_str(comment_body):
                        errors.append(
                            f"`{prefix}.comment_body` must be a non-empty string when `needs_info_status` is {ni_status!r}. "
                            f"Hint: include the posted/drafted comment text containing '{NEEDS_INFO_MARKER_PREFIX}v1 -->'."
                        )
                    elif NEEDS_INFO_MARKER_PREFIX not in comment_body:
                        errors.append(
                            f"`{prefix}.comment_body` must include marker `{NEEDS_INFO_MARKER_PREFIX}...`."
                        )
                comment_url = issue.get("comment_url")
                if comment_url is not None and not isinstance(comment_url, str):
                    errors.append(f"`{prefix}.comment_url` must be a string or null.")
                if not isinstance(issue.get("label_applied"), bool):
                    errors.append(
                        f"`{prefix}.label_applied` must be a boolean. "
                        'Hint: set "label_applied": true after applying the needs-info label (or false for draft).'
                    )
                if ni_status == "draft":
                    if issue.get("label_applied") is True:
                        errors.append(
                            f"`{prefix}.label_applied` must be false when `needs_info_status` is 'draft'."
                        )
                    if comment_url is not None:
                        errors.append(
                            f"`{prefix}.comment_url` must be null when `needs_info_status` is 'draft'."
                        )

    for key, actual in disposition_counts.items():
        if _is_non_bool_int(summary.get(key)) and summary[key] != actual:
            errors.append(
                f"`summary.{key}` ({summary[key]}) must equal count of {key!r} issues ({actual})."
            )

    if len(solve_issues) > 0:
        expected_ranks = set(range(1, len(solve_issues) + 1))
        if len(solve_ranks) == len(solve_issues) and set(solve_ranks) != expected_ranks:
            errors.append(
                f"`priority_rank` values across solve issues must be unique and contiguous "
                f"1..{len(solve_issues)}, got {sorted(solve_ranks)}."
            )

        if len(recommended_items) != 1:
            errors.append(
                f"Exactly one solve issue must have `recommendation: true`, found {len(recommended_items)}."
            )
            _validate_spec_handoff(
                payload.get("spec_handoff"),
                expected_issue_number=None,
                top_level_commit=top_commit if isinstance(top_commit, str) else None,
                errors=errors,
            )
        else:
            rec_issue = recommended_items[0]
            if rec_issue.get("priority_rank") != 1:
                errors.append(
                    f"The recommended solve issue ({rec_issue.get('issue_number')}) must have "
                    f"`priority_rank: 1`, got {rec_issue.get('priority_rank')}."
                )
            if summary.get("recommended_issue") != rec_issue.get("issue_number"):
                errors.append(
                    f"`summary.recommended_issue` ({summary.get('recommended_issue')!r}) must match "
                    f"the recommended solve issue ({rec_issue.get('issue_number')!r})."
                )
            _validate_spec_handoff(
                payload.get("spec_handoff"),
                expected_issue_number=rec_issue.get("issue_number"),
                top_level_commit=top_commit if isinstance(top_commit, str) else None,
                errors=errors,
            )
    else:
        if summary.get("recommended_issue") is not None:
            errors.append(
                "`summary.recommended_issue` must be null when there are no solve issues."
            )
        if payload.get("spec_handoff") is not None:
            errors.append("`spec_handoff` must be null when there are no solve issues.")

    return errors


def _format_duplicate_scope(dups: list[dict[str, Any]]) -> str:
    if not dups:
        return "None"
    if len(dups) == 1:
        entry = dups[0]
        return f"{entry['issue_number']} ({entry['relation']}): {entry['reason']}"
    lines = [
        f"- {entry['issue_number']} ({entry['relation']}): {entry['reason']}"
        for entry in dups
    ]
    return "\n" + "\n".join(lines)


def _format_close_evidence(evidence: dict[str, Any]) -> str:
    citations: list[str] = []
    if _is_non_empty_str(evidence.get("duplicate_of")):
        citations.append(f"duplicate of {evidence['duplicate_of']}")
    if _is_non_empty_str(evidence.get("pr_or_commit")):
        citations.append(f"PR/commit {evidence['pr_or_commit']}")
    locs = evidence.get("codebase_locations") or []
    if locs:
        citations.append(f"code: {', '.join(locs)}")
    return "; ".join(citations)


def _fence_for(text: str) -> str:
    runs = BACKTICK_RUN_RE.findall(text)
    max_run = max((len(r) for r in runs), default=0)
    return "`" * max(3, max_run + 1)


def _format_open_decision(dec: Any) -> str:
    if isinstance(dec, str):
        return dec
    question = dec.get("question", "")
    options = dec.get("options") or []
    if options:
        opts = ", ".join(str(o) for o in options)
        return f"{question} (options: {opts})"
    return question


def render_intake_markdown(payload: dict[str, Any]) -> str:
    """Render a validated intake v2 JSON payload into the standard Markdown report."""
    summary = payload.get("summary") or {}
    pagination = payload.get("pagination") or {}
    issues = payload.get("issues") or []

    total_matched = int(summary.get("total_matched") or 0)
    solve_count = int(summary.get("solve") or 0)
    needs_info_count = int(summary.get("needs_info") or 0)
    close_count = int(summary.get("close") or 0)
    skip_count = int(summary.get("skip") or 0)
    dup_count = int(summary.get("duplicate_scope_count") or 0)
    recommended_issue = summary.get("recommended_issue") or "None"
    findings = (summary.get("findings") or "").strip() or "None"

    lines = [
        "## Summary",
        "",
        f"- Total matched: {total_matched} {_issue_word(total_matched)}",
        f"- Solve: {solve_count} {_issue_word(solve_count)}",
        f"- Needs info: {needs_info_count} {_issue_word(needs_info_count)}",
        f"- Close (recommended): {close_count} {_issue_word(close_count)}",
        f"- Skip (linked PR/Branch): {skip_count} {_issue_word(skip_count)}",
        f"- Duplicate scope flags: {dup_count}",
        f"- Recommended first: {recommended_issue}",
    ]

    if _is_non_empty_str(payload.get("verified_at_commit")):
        lines.append(f"- Verified at commit: `{payload['verified_at_commit']}`")

    if pagination.get("has_next_page") and pagination.get("end_cursor"):
        cursor = pagination["end_cursor"]
        lines.append(
            f"- Next page cursor: `{cursor}` (pass `--cursor` or `--limit 0` for all)"
        )

    lines.extend(["", "### Findings", "", findings, "", "## Issues", ""])

    solve_issues = [i for i in issues if i.get("disposition") == "solve"]
    needs_info_issues = [i for i in issues if i.get("disposition") == "needs_info"]
    close_issues = [i for i in issues if i.get("disposition") == "close"]
    skip_issues = [i for i in issues if i.get("disposition") == "skip"]

    if not solve_issues:
        lines.append("None")
    else:
        blocks: list[str] = []
        for issue in solve_issues:
            rec_suffix = " (recommend)" if issue.get("recommendation") is True else ""
            comment_summary = issue.get("summary_issue_comment")
            comment_summary_text = (
                comment_summary.strip()
                if isinstance(comment_summary, str) and comment_summary.strip()
                else "None"
            )
            dup_text = _format_duplicate_scope(issue.get("duplicate_scope") or [])

            block_lines = [
                f"Issue number: {issue['issue_number']}{rec_suffix}",
                f"Issue title: {issue['issue_title']}",
                f"Issue URL: {issue['issue_url']}",
                f"Issue type: {issue['issue_type']}",
                f"Priority rank: {issue['priority_rank']}",
                f"Finding summary: {issue['finding_summary']}",
                f"Duplicate scope: {dup_text}",
            ]

            rec_reason = issue.get("recommendation_reason")
            if isinstance(rec_reason, str) and rec_reason.strip():
                block_lines.append(f"Recommendation reason: {rec_reason.strip()}")

            block_lines.extend(
                [
                    f"Total issue comment: {issue['total_issue_comment']}",
                    f"Summary issue comment: {comment_summary_text}",
                ]
            )
            blocks.append("\n".join(block_lines))
        lines.append("\n\n---\n\n".join(blocks))

    lines.extend(["", "## Needs Info", ""])
    if not needs_info_issues:
        lines.append("None")
    else:
        for item in needs_info_issues:
            label_text = "yes" if item.get("label_applied") else "no"
            lines.append(
                f"- {item['issue_number']} — {item['issue_title']} ({item['issue_url']}) "
                f"| Status: {item['needs_info_status']} | Label: {label_text}"
            )
            for q in item.get("missing_info") or []:
                lines.append(f"  - Missing: {q}")
            if _is_non_empty_str(item.get("comment_url")):
                lines.append(f"  - Comment: {item['comment_url']}")
            if item.get("needs_info_status") == "draft" and _is_non_empty_str(item.get("comment_body")):
                draft_body = item["comment_body"].strip()
                fence = _fence_for(draft_body)
                lines.append("  - Draft comment:")
                lines.append(f"    {fence}markdown")
                for dline in draft_body.splitlines():
                    lines.append(f"    {dline}" if dline else "")
                lines.append(f"    {fence}")

    lines.extend(["", "## Recommend Close", ""])
    if not close_issues:
        lines.append("None")
    else:
        for item in close_issues:
            evidence = item.get("close_evidence") or {}
            citations = _format_close_evidence(evidence)
            lines.append(
                f"- {item['issue_number']} — {item['issue_title']} ({item['issue_url']}) "
                f"| Reason: {item['close_reason']} ({citations})"
            )
            if _is_non_empty_str(evidence.get("explanation")):
                lines.append(f"  - Evidence: {evidence['explanation']}")

    lines.extend(["", "## Skipped", ""])
    if not skip_issues:
        lines.append("None")
    else:
        for item in skip_issues:
            lines.append(
                f"- {item['issue_number']} — {item['issue_title']} "
                f"({item['issue_url']}) | Reason: {item['skip_reason']}"
            )

    handoff = payload.get("spec_handoff")
    if isinstance(handoff, dict):
        evidence = handoff.get("codebase_evidence") or {}
        scope = handoff.get("scope") or {}
        commit = handoff.get("verified_at_commit") or payload.get("verified_at_commit") or "N/A"
        lines.extend(
            [
                "",
                "## Spec Handoff",
                "",
                f"- Target issue: {handoff['issue_number']} — {handoff['issue_title']}",
                f"- Verified at commit: `{commit}`",
                f"- Codebase evidence: {evidence.get('status', 'unknown')}",
            ]
        )
        locs = evidence.get("affected_locations") or []
        if locs:
            for loc in locs:
                sym = f" ({loc['symbol']})" if _is_non_empty_str(loc.get("symbol")) else ""
                lr = f" [{loc['line_range']}]" if _is_non_empty_str(loc.get("line_range")) else ""
                lines.append(f"  - `{loc['path']}`{sym}{lr}: {loc['observation']}")
        in_scope = scope.get("in_scope") or []
        if in_scope:
            lines.append("- In scope:")
            for item in in_scope:
                lines.append(f"  - {item}")
        out_scope = scope.get("out_of_scope") or []
        if out_scope:
            lines.append("- Out of scope:")
            for item in out_scope:
                lines.append(f"  - {item}")
        open_decisions = handoff.get("open_decisions") or []
        if not open_decisions:
            lines.append("- Open decisions (engineering): None")
        else:
            lines.append("- Open decisions (engineering):")
            for dec in open_decisions:
                lines.append(f"  - {_format_open_decision(dec)}")

    return "\n".join(lines)


def _format_json_decode_error(raw_text: str, exc: json.JSONDecodeError) -> str:
    lines = raw_text.splitlines()
    snippet = lines[exc.lineno - 1].strip() if 1 <= exc.lineno <= len(lines) else ""
    hint = f" Offending line: `{snippet[:120]}`." if snippet else ""
    return (
        f"Invalid JSON input at line {exc.lineno}, column {exc.colno}: {exc.msg}.{hint} "
        "Hint: run with `--example` to print a minimal valid JSON skeleton."
    )


def example_intake_payload() -> dict[str, Any]:
    """Return a minimal valid intake v2 JSON skeleton."""
    return {
        "repository": "owner/repo",
        "verified_at_commit": "abc1234",
        "summary": {
            "total_matched": 1,
            "solve": 1,
            "skip": 0,
            "close": 0,
            "needs_info": 0,
            "duplicate_scope_count": 0,
            "recommended_issue": "#1",
            "findings": "One clear, actionable issue is ready for spec-writer.",
        },
        "issues": [
            {
                "issue_number": "#1",
                "number": 1,
                "issue_title": "Add health check endpoint",
                "issue_url": "https://github.com/owner/repo/issues/1",
                "issue_type": "Feature",
                "total_issue_comment": 0,
                "summary_issue_comment": None,
                "duplicate_scope": [],
                "disposition": "solve",
                "priority_rank": 1,
                "recommendation": True,
                "recommendation_reason": "Smallest unblocked issue with clear scope.",
                "finding_summary": "Verified no existing /health route in codebase.",
            }
        ],
        "spec_handoff": {
            "issue_number": "#1",
            "number": 1,
            "issue_title": "Add health check endpoint",
            "issue_url": "https://github.com/owner/repo/issues/1",
            "issue_type": "Feature",
            "verified_at_commit": "abc1234",
            "problem_statement": "Service lacks a lightweight /health endpoint for readiness checks.",
            "raw_issue_body": "Expose GET /health returning 200 OK.",
            "comments": [],
            "repro_steps": [],
            "codebase_evidence": {
                "status": "verified_in_codebase",
                "affected_locations": [
                    {
                        "path": "src/server.py",
                        "symbol": "router",
                        "observation": "No /health route currently registered.",
                    }
                ],
                "recent_related_commits": [],
            },
            "constraints": [],
            "author_suggestions": [],
            "scope": {
                "in_scope": ["Add GET /health returning JSON {ok: true}."],
                "out_of_scope": ["No deep dependency probes."],
            },
            "related_issues": [],
            "open_decisions": [
                {
                    "question": "Should /health reuse the existing JSON helper?",
                    "owner": "engineering",
                    "options": ["Reuse helper", "Return literal JSON"],
                    "context": "Internal implementation detail.",
                }
            ],
        },
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and render software-factory intake v2 JSON/Markdown reports."
    )
    parser.add_argument(
        "--example",
        action="store_true",
        help="Print a minimal valid intake v2 JSON skeleton and exit.",
    )
    parser.add_argument(
        "--input",
        default="-",
        help='Path to intake JSON file, or "-" to read from stdin (default: -).',
    )
    parser.add_argument(
        "--format",
        choices=["json", "markdown"],
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the intake JSON and print OK on success without rendering the payload.",
    )
    parser.add_argument(
        "--handoff-out",
        help="Optional path to write standalone `spec_handoff` JSON (e.g. .factory/runs/intake-handoff.json).",
    )
    return parser


def _load_input(path: str) -> Any:
    if path == "-":
        raw_text = sys.stdin.read()
    else:
        with open(path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(_format_json_decode_error(raw_text, exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.example:
        print(json.dumps(example_intake_payload(), indent=2, ensure_ascii=False))
        return 0

    try:
        raw = _load_input(args.input)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    payload = normalize_intake_payload(raw) if isinstance(raw, dict) else raw
    errors = validate_intake_payload(payload)
    if errors:
        print("validation failed:", file=sys.stderr)
        for err in errors:
            print(f"- {err}", file=sys.stderr)
        return 1

    if args.handoff_out:
        handoff = payload.get("spec_handoff")
        if handoff is None:
            print("info: no spec_handoff to write (0 solve issues).", file=sys.stderr)
        else:
            out_path = pathlib.Path(args.handoff_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                json.dumps(handoff, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    if args.validate_only:
        print("OK")
        return 0

    if args.format == "markdown":
        print(render_intake_markdown(payload))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
