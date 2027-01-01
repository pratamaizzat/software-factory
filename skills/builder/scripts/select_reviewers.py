#!/usr/bin/env python3
"""Deterministic standalone reviewer selector for the software-factory builder skill.

Matches changed files against `.factory/config.json` `reviews.conditional[].globs`
and outputs which standalone review skills should run and whether to use
`combined` (standard diff) or `parallel` (high-risk/large diff) review mode.
Uses only the Python standard library and `git`.
"""

from __future__ import annotations

import argparse
import functools
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

DEFAULT_PARALLEL_DIFF_LINE_THRESHOLD = 300


def _run_git(args: list[str], cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _normalize_posix(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


@functools.lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob pattern supporting `**`, `*`, and `?`."""
    pat = _normalize_posix(pattern)
    i = 0
    n = len(pat)
    out = ["^"]
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and pat[j] in ("!", "^"):
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape("["))
                i += 1
            else:
                stuff = pat[i + 1 : j].replace("\\", "\\\\")
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                out.append(f"[{stuff}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def glob_match(path: str, pattern: str) -> bool:
    """Return True if POSIX-style `path` matches glob `pattern`."""
    norm_path = _normalize_posix(path)
    return bool(_compile_glob(pattern).match(norm_path))


def reviewer_to_skill(reviewer: str) -> str:
    """Map a reviewer identifier (e.g. 'code') to its standalone skill name."""
    name = reviewer.strip()
    return name if name.startswith("review-") else f"review-{name}"


def _resolve_base_ref(worktree: pathlib.Path, base_branch: str) -> str:
    remote_ref = f"refs/remotes/origin/{base_branch}"
    if _run_git(["rev-parse", "--verify", remote_ref], worktree).returncode == 0:
        return f"origin/{base_branch}"
    return base_branch


def collect_changed_files(
    worktree: pathlib.Path,
    base_ref: str,
    *,
    include_working_tree: bool = False,
) -> list[str]:
    """Return sorted unique POSIX paths changed between `base_ref...HEAD` (and optionally working tree)."""
    files: set[str] = set()

    diff_res = _run_git(["diff", "--name-only", f"{base_ref}...HEAD"], worktree)
    if diff_res.returncode != 0:
        # Fall back to two-dot diff when no merge base exists (e.g., orphan or synthetic history).
        diff_res = _run_git(["diff", "--name-only", base_ref, "HEAD"], worktree)
        if diff_res.returncode != 0:
            detail = diff_res.stderr.strip() or diff_res.stdout.strip() or "unknown error"
            raise RuntimeError(f"git diff against {base_ref!r} failed: {detail}")

    for line in diff_res.stdout.splitlines():
        if line.strip():
            files.add(_normalize_posix(line))

    if include_working_tree:
        for cmd in (
            ["diff", "--name-only"],
            ["diff", "--name-only", "--cached"],
            ["ls-files", "--others", "--exclude-standard"],
        ):
            res = _run_git(cmd, worktree)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if line.strip():
                        files.add(_normalize_posix(line))

    return sorted(files)


def _load_config(worktree: pathlib.Path, config_override: str | None) -> dict[str, Any]:
    candidates: list[pathlib.Path] = []
    if config_override:
        candidates.append(pathlib.Path(config_override).expanduser().resolve())
    else:
        candidates.append(worktree / ".factory" / "config.json")
        candidates.append(pathlib.Path(".").resolve() / ".factory" / "config.json")

    for path in candidates:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"Config must be a JSON object: {path}")
            return data

    raise FileNotFoundError(
        "Could not find `.factory/config.json`. Run `/setup` or pass `--config <path>`."
    )


def _count_file_lines(path: pathlib.Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if b"\x00" in data[:8192]:
        return 0
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def collect_diff_changed_lines(
    worktree: pathlib.Path,
    base_ref: str,
    *,
    include_working_tree: bool = False,
) -> int:
    """Return total added + deleted non-binary lines against `base_ref`."""
    diff_args = ["diff", "--numstat", base_ref] if include_working_tree else ["diff", "--numstat", f"{base_ref}...HEAD"]
    res = _run_git(diff_args, worktree)
    if res.returncode != 0 and not include_working_tree:
        res = _run_git(["diff", "--numstat", base_ref, "HEAD"], worktree)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or "unknown error"
        raise RuntimeError(f"git diff --numstat against {base_ref!r} failed: {detail}")

    total = 0
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s = parts[0].strip(), parts[1].strip()
        if add_s == "-" or del_s == "-":
            continue
        if add_s.isdigit():
            total += int(add_s)
        if del_s.isdigit():
            total += int(del_s)

    if include_working_tree:
        untracked = _run_git(["ls-files", "--others", "--exclude-standard"], worktree)
        if untracked.returncode == 0:
            for rel in untracked.stdout.splitlines():
                rel_clean = rel.strip()
                if rel_clean:
                    total += _count_file_lines(worktree / rel_clean)

    return total


def select_reviewers(
    config: dict[str, Any],
    changed_files: list[str],
    *,
    base_ref: str = "",
    diff_changed_lines: int | None = None,
) -> dict[str, Any]:
    """Deterministically select always-on and glob-triggered conditional reviewers and review mode."""
    reviews_cfg = config.get("reviews") if isinstance(config.get("reviews"), dict) else {}
    always_list = reviews_cfg.get("always") if isinstance(reviews_cfg.get("always"), list) else ["code", "security"]
    conditional_list = reviews_cfg.get("conditional") if isinstance(reviews_cfg.get("conditional"), list) else []

    raw_threshold = reviews_cfg.get("parallel_diff_line_threshold")
    if isinstance(raw_threshold, int) and not isinstance(raw_threshold, bool) and raw_threshold >= 1:
        threshold = raw_threshold
    else:
        threshold = DEFAULT_PARALLEL_DIFF_LINE_THRESHOLD

    approver_cfg = config.get("approver") if isinstance(config.get("approver"), dict) else {}
    raw_human_globs = approver_cfg.get("require_human_globs") if isinstance(approver_cfg.get("require_human_globs"), list) else []
    human_globs = [g.strip() for g in raw_human_globs if isinstance(g, str) and g.strip()]

    norm_files = sorted({_normalize_posix(f) for f in changed_files if isinstance(f, str) and f.strip()})
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_selected: set[str] = set()

    for item in always_list:
        if not isinstance(item, str) or not item.strip():
            continue
        name = item.strip()
        if name in seen_selected:
            continue
        seen_selected.add(name)
        selected.append(
            {
                "reviewer": name,
                "skill": reviewer_to_skill(name),
                "reason": "always",
                "matched_files": norm_files,
            }
        )

    for entry in conditional_list:
        if not isinstance(entry, dict):
            continue
        name = entry.get("reviewer")
        globs = entry.get("globs")
        if not isinstance(name, str) or not name.strip() or not isinstance(globs, list):
            continue
        name = name.strip()
        if name in seen_selected:
            continue
        clean_globs = [g.strip() for g in globs if isinstance(g, str) and g.strip()]
        matched = [f for f in norm_files if any(glob_match(f, g) for g in clean_globs)]
        if matched:
            seen_selected.add(name)
            selected.append(
                {
                    "reviewer": name,
                    "skill": reviewer_to_skill(name),
                    "reason": "glob_match",
                    "matched_files": matched,
                }
            )
        else:
            skipped.append(
                {
                    "reviewer": name,
                    "skill": reviewer_to_skill(name),
                    "reason": "no_matching_files",
                    "globs": clean_globs,
                }
            )

    matched_human_globs = sorted({g for g in human_globs if any(glob_match(f, g) for f in norm_files)})
    matched_human_files = sorted({f for f in norm_files if any(glob_match(f, g) for g in human_globs)})

    escalation_reasons: list[str] = []
    if matched_human_files:
        escalation_reasons.append(
            f"changed files matched approver.require_human_globs ({', '.join(matched_human_globs)})"
        )
    if diff_changed_lines is not None and diff_changed_lines > threshold:
        escalation_reasons.append(
            f"diff size ({diff_changed_lines} changed lines) exceeds parallel threshold ({threshold})"
        )

    if escalation_reasons and len(selected) > 1:
        review_mode = "parallel"
        review_mode_reasons = escalation_reasons
    else:
        review_mode = "combined"
        if len(selected) <= 1:
            review_mode_reasons = ["only one reviewer selected"]
        else:
            review_mode_reasons = [
                f"standard diff (no approver.require_human_globs matched and changed lines within threshold {threshold})"
            ]

    return {
        "base_ref": base_ref,
        "changed_files": norm_files,
        "selected_reviewers": selected,
        "skipped_reviewers": skipped,
        "review_mode": review_mode,
        "review_mode_reasons": review_mode_reasons,
        "diff_changed_lines": diff_changed_lines,
        "parallel_diff_line_threshold": threshold,
        "matched_human_globs": matched_human_globs,
        "matched_human_files": matched_human_files,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Select standalone review skills based on changed files and .factory/config.json."
    )
    parser.add_argument("--worktree", default=".", help="Path to the git worktree or repo (default: .).")
    parser.add_argument("--config", default=None, help="Path to .factory/config.json (auto-detected if omitted).")
    parser.add_argument("--base", default=None, help="Base branch override (default: config.project.default_branch).")
    parser.add_argument(
        "--include-working-tree",
        action="store_true",
        help="Also include staged, unstaged, and untracked files in changed_files.",
    )
    parser.add_argument(
        "--changed-files-json",
        default=None,
        help="Optional JSON file containing a list of changed file paths (bypasses git diff).",
    )
    parser.add_argument(
        "--diff-lines",
        type=int,
        default=None,
        help="Optional explicit total changed line count (additions + deletions).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        worktree = pathlib.Path(args.worktree).expanduser().resolve()
        config = _load_config(worktree, args.config)
        project_cfg = config.get("project") if isinstance(config.get("project"), dict) else {}
        base_branch = args.base or str(project_cfg.get("default_branch") or "main")

        diff_changed_lines: int | None = None
        if args.diff_lines is not None:
            if args.diff_lines < 0:
                raise ValueError("--diff-lines must be >= 0.")
            diff_changed_lines = args.diff_lines

        if args.changed_files_json:
            raw = json.loads(pathlib.Path(args.changed_files_json).read_text(encoding="utf-8"))
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise ValueError("--changed-files-json must contain a JSON list of strings.")
            changed_files = raw
            base_ref = base_branch
        else:
            base_ref = _resolve_base_ref(worktree, base_branch)
            changed_files = collect_changed_files(
                worktree,
                base_ref,
                include_working_tree=args.include_working_tree,
            )
            if diff_changed_lines is None:
                diff_changed_lines = collect_diff_changed_lines(
                    worktree,
                    base_ref,
                    include_working_tree=args.include_working_tree,
                )

        result = select_reviewers(
            config,
            changed_files,
            base_ref=base_ref,
            diff_changed_lines=diff_changed_lines,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
