#!/usr/bin/env python3
"""Deterministic standalone reviewer selector for the software-factory builder skill.

Matches changed files against `.factory/config.json` `reviews.conditional[].globs`
and outputs which standalone review skills should run in parallel.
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


def select_reviewers(
    config: dict[str, Any],
    changed_files: list[str],
    *,
    base_ref: str = "",
) -> dict[str, Any]:
    """Deterministically select always-on and glob-triggered conditional reviewers."""
    reviews_cfg = config.get("reviews") if isinstance(config.get("reviews"), dict) else {}
    always_list = reviews_cfg.get("always") if isinstance(reviews_cfg.get("always"), list) else ["code", "security"]
    conditional_list = reviews_cfg.get("conditional") if isinstance(reviews_cfg.get("conditional"), list) else []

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

    return {
        "base_ref": base_ref,
        "changed_files": norm_files,
        "selected_reviewers": selected,
        "skipped_reviewers": skipped,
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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        worktree = pathlib.Path(args.worktree).expanduser().resolve()
        config = _load_config(worktree, args.config)
        project_cfg = config.get("project") if isinstance(config.get("project"), dict) else {}
        base_branch = args.base or str(project_cfg.get("default_branch") or "main")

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

        result = select_reviewers(config, changed_files, base_ref=base_ref)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
