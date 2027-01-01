#!/usr/bin/env python3
"""Deterministic approval gate and evidence plan evaluator for the software-factory /approver skill.

Validates the worker build report (`.factory/runs/build-report-<N>.json`), evaluates
`.factory/config.json` `approver.require_human_globs` and `approver.auto_merge_enabled`,
and builds a non-blocking visual evidence plan based on changed UI files and installed
visual capture tools.

Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import pathlib
import re
import shutil
import sys
from typing import Any, Callable

DEFAULT_HUMAN_REVIEW_LABEL = "needs-human-review"
VISUAL_CAPTURE_BINARIES = [
    "playwright",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "chrome",
    "shot-scraper",
    "ffmpeg",
    "screencapture",
    "magick",
    "import",
]
REPO_LOCAL_CAPTURE_BINS = ("playwright", "cypress", "puppeteer")
MACOS_CHROME_PATH = pathlib.Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

_VALIDATOR_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "builder"
    / "scripts"
    / "validate_build_report.py"
)


def _load_validate_build_report() -> Callable[[Any], list[str]]:
    spec = importlib.util.spec_from_file_location("approver_validate_build_report", _VALIDATOR_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load build report validator from {_VALIDATOR_PATH}.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("approver_validate_build_report", mod)
    spec.loader.exec_module(mod)
    return mod.validate_build_report


def _normalize_posix(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


@functools.lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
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
    return bool(_compile_glob(pattern).match(_normalize_posix(path)))


def detect_visual_capture_paths(root: pathlib.Path) -> dict[str, str]:
    """Detect locally installed visual capture tools and their resolved executable paths."""
    found: dict[str, str] = {}
    for tool in VISUAL_CAPTURE_BINARIES:
        resolved = shutil.which(tool)
        if resolved:
            found[tool] = resolved
    local_bin = root / "node_modules" / ".bin"
    for tool in REPO_LOCAL_CAPTURE_BINS:
        candidate = local_bin / tool
        if candidate.is_file() and os.access(candidate, os.X_OK):
            found[tool] = str(candidate)
    if "google-chrome" not in found and MACOS_CHROME_PATH.is_file():
        found["google-chrome"] = str(MACOS_CHROME_PATH)
    return {k: found[k] for k in sorted(found)}


def detect_visual_capture_tools(root: pathlib.Path) -> list[str]:
    """Detect locally installed visual capture tools without failing if none exist."""
    return sorted(detect_visual_capture_paths(root).keys())


def _is_tool_installed(tool: str, root: pathlib.Path) -> bool:
    if shutil.which(tool):
        return True
    local_bin = root / "node_modules" / ".bin" / tool
    return local_bin.is_file() and os.access(local_bin, os.X_OK)


def _match_globs(files: list[str], globs: list[str]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for raw_glob in globs:
        if not isinstance(raw_glob, str) or not raw_glob.strip():
            continue
        pat = raw_glob.strip()
        hit_files = [f for f in files if glob_match(f, pat)]
        if hit_files:
            matches.append({"glob": pat, "files": hit_files})
    return matches


def _collect_ui_globs(config: dict[str, Any]) -> list[str]:
    reviews = config.get("reviews") if isinstance(config.get("reviews"), dict) else {}
    conditional = reviews.get("conditional") if isinstance(reviews.get("conditional"), list) else []
    ui_globs: list[str] = []
    seen: set[str] = set()
    for entry in conditional:
        if not isinstance(entry, dict):
            continue
        reviewer = str(entry.get("reviewer") or "").strip().lower()
        if reviewer not in {"ui", "ux"}:
            continue
        for g in entry.get("globs") or []:
            if isinstance(g, str) and g.strip() and g.strip() not in seen:
                seen.add(g.strip())
                ui_globs.append(g.strip())
    return ui_globs


def evaluate_gate(
    report: dict[str, Any],
    config: dict[str, Any],
    *,
    repo_dir: str = ".",
    changed_files_override: list[str] | None = None,
    capture_tools_detector: Callable[[pathlib.Path], list[str]] = detect_visual_capture_tools,
    tool_checker: Callable[[str, pathlib.Path], bool] = _is_tool_installed,
) -> dict[str, Any]:
    """Validate build report and deterministically compute gate decision and evidence plan."""
    validate_fn = _load_validate_build_report()
    errors = validate_fn(report)
    if errors:
        raise ValueError("Invalid build report: " + "; ".join(errors))

    if report["status"] != "ready_for_approval":
        raise ValueError(
            f"Approval gate requires build report status 'ready_for_approval', got {report['status']!r}."
        )
    if report["reviews"]["unresolved_blockers"] > 0:
        raise ValueError(
            f"Approval gate cannot approve with {report['reviews']['unresolved_blockers']} unresolved blocker(s)."
        )

    raw_files = changed_files_override if changed_files_override is not None else report.get("changed_files", [])
    changed_files = sorted({_normalize_posix(f) for f in raw_files if isinstance(f, str) and f.strip()})

    approver_cfg = config.get("approver") if isinstance(config.get("approver"), dict) else {}
    auto_merge_enabled = bool(approver_cfg.get("auto_merge_enabled", False))
    merge_method = str(approver_cfg.get("merge_method") or "squash")
    human_globs = approver_cfg.get("require_human_globs") if isinstance(approver_cfg.get("require_human_globs"), list) else []

    matched_human_globs = _match_globs(changed_files, human_globs)
    gate_reasons: list[str] = []
    if not auto_merge_enabled:
        gate_reasons.append("approver.auto_merge_enabled is false in .factory/config.json.")
    if matched_human_globs:
        glob_names = ", ".join(f"`{m['glob']}`" for m in matched_human_globs)
        gate_reasons.append(f"Changed files matched high-risk human-review glob(s): {glob_names}.")

    if auto_merge_enabled and not matched_human_globs:
        gate = "auto_merge"
        gate_reasons.append("auto_merge_enabled is true, checks/reviews passed, and no high-risk globs matched.")
    else:
        gate = "human_review"

    ui_globs = _collect_ui_globs(config)
    ui_matches = _match_globs(changed_files, ui_globs)
    ui_changed_files = sorted({f for m in ui_matches for f in m["files"]})

    evidence_cfg = config.get("evidence") if isinstance(config.get("evidence"), dict) else {}
    asset_host = str(evidence_cfg.get("asset_host") or "none")
    preview_command = evidence_cfg.get("preview_command")
    has_preview_cmd = isinstance(preview_command, str) and bool(preview_command.strip())

    root = pathlib.Path(repo_dir).expanduser().resolve()
    visual_capture_tools = capture_tools_detector(root)
    detected_paths = detect_visual_capture_paths(root)
    visual_capture_paths = {t: detected_paths[t] for t in visual_capture_tools if t in detected_paths}

    checks_cfg = config.get("checks") if isinstance(config.get("checks"), dict) else {}
    declared_missing = checks_cfg.get("missing_local_tools")
    local_tool_gaps: list[dict[str, str]] = []
    newly_available_tools: list[dict[str, str]] = []
    if isinstance(declared_missing, list):
        for item in declared_missing:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or "").strip()
            ci_job = str(item.get("ci_job") or "").strip()
            install_hint = str(item.get("install_hint") or "").strip()
            if not tool or not ci_job or not install_hint:
                continue
            entry = {"tool": tool, "ci_job": ci_job, "install_hint": install_hint}
            if tool_checker(tool, root):
                newly_available_tools.append(entry)
            else:
                local_tool_gaps.append(entry)

    if not ui_changed_files:
        evidence_mode = "transcript_only"
        evidence_note = "No UI files changed; structured verification transcript is sufficient."
    elif asset_host == "none":
        evidence_mode = "transcript_only"
        evidence_note = "evidence.asset_host is 'none'; using structured verification transcript."
    elif not visual_capture_tools:
        evidence_mode = "transcript_fallback_no_capture_tool"
        evidence_note = (
            "UI files changed, but no visual capture tools were detected locally; "
            "falling back gracefully to a structured verification transcript (non-blocking)."
        )
    elif has_preview_cmd:
        evidence_mode = "before_and_after_visual"
        evidence_note = (
            "UI files changed with preview_command and local capture tools available; "
            "attempt Before (default branch) + After capture, falling back gracefully if capture fails."
        )
    else:
        evidence_mode = "visual_if_available"
        evidence_note = (
            "UI files changed with local capture tools available but no preview_command configured; "
            "capture screenshots if a preview is runnable, otherwise fall back to transcript."
        )

    return {
        "schema_version": "1.0",
        "issue_number": report["number"],
        "repository": report["repository"],
        "branch": report["branch"],
        "pr_number": report.get("pr_number"),
        "worker_type": report["worker_type"],
        "gate": gate,
        "merge_method": merge_method,
        "auto_merge_enabled": auto_merge_enabled,
        "human_review_label": DEFAULT_HUMAN_REVIEW_LABEL,
        "gate_reasons": gate_reasons,
        "changed_files": changed_files,
        "matched_human_globs": matched_human_globs,
        "local_tool_gaps": local_tool_gaps,
        "newly_available_tools": newly_available_tools,
        "evidence_plan": {
            "mode": evidence_mode,
            "blocking": False,
            "ui_changed_files": ui_changed_files,
            "asset_host": asset_host,
            "preview_command": preview_command if has_preview_cmd else None,
            "visual_capture_tools": visual_capture_tools,
            "visual_capture_paths": visual_capture_paths,
            "note": evidence_note,
        },
    }


def _load_json(path: str) -> dict[str, Any]:
    data = json.loads(pathlib.Path(path).expanduser().resolve().read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}.")
    return data


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate approval gate and non-blocking visual evidence plan."
    )
    parser.add_argument("--report", required=True, help="Path to build-report-<N>.json.")
    parser.add_argument("--config", default=None, help="Path to .factory/config.json (default: <repo-dir>/.factory/config.json).")
    parser.add_argument("--repo-dir", default=".", help="Repository directory (default: .).")
    parser.add_argument(
        "--changed-files-json",
        default=None,
        help="Optional JSON file containing changed file list override.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        report = _load_json(args.report)
        config_path = args.config or str(pathlib.Path(args.repo_dir).resolve() / ".factory" / "config.json")
        config = _load_json(config_path)
        override = None
        if args.changed_files_json:
            raw = json.loads(pathlib.Path(args.changed_files_json).expanduser().resolve().read_text(encoding="utf-8"))
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise ValueError("--changed-files-json must contain a JSON list of strings.")
            override = raw
        result = evaluate_gate(report, config, repo_dir=args.repo_dir, changed_files_override=override)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
