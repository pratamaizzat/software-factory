#!/usr/bin/env python3
"""Validator and Draft PR body renderer for the software-factory spec-writer skill.

Uses only the Python standard library. Validates Requirements (EARS), Given/When/Then
Acceptance Criteria, Technical Design (with mandatory Decisions & Evidence), Testing
Seams, Atomic Tasks (cycle-free DAG), and full ID traceability before emitting canonical
`spec-<N>.json` and a scannable GitHub Draft PR body with collapsible `<details>` blocks.
"""

from __future__ import annotations

import argparse
import copy
import json
import pathlib
import re
import sys
from typing import Any

SCHEMA_VERSION = "1.0"
VALID_SIZING = {"bug", "feature"}
VALID_CHANGE_TYPES = {"modify", "create", "delete"}
VALID_TEST_TYPES = {"unit", "integration", "e2e", "contract"}
VALID_TDD_MODES = {"strict", "verify_after", "none"}
DEFAULT_MAX_PR_BODY_CHARS = 65000

FR_ID_RE = re.compile(r"^FR-\d+$")
NFR_ID_RE = re.compile(r"^NFR-\d+$")
EC_ID_RE = re.compile(r"^EC-\d+$")
AC_ID_RE = re.compile(r"^AC-\d+$")
DEC_ID_RE = re.compile(r"^DEC-\d+$")
TEST_ID_RE = re.compile(r"^TEST-\d+$")
TASK_ID_RE = re.compile(r"^TASK-\d+$")
SHALL_RE = re.compile(r"\bSHALL\b", re.IGNORECASE)
BACKTICK_RUN_RE = re.compile(r"`+")


def _is_non_bool_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _fence_for(text: str) -> str:
    runs = BACKTICK_RUN_RE.findall(text)
    max_run = max((len(r) for r in runs), default=0)
    return "`" * max(3, max_run + 1)


def normalize_spec_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Deep-copy raw spec JSON and apply safe metadata defaults."""
    payload = copy.deepcopy(raw)
    if not isinstance(payload, dict):
        return payload

    if "schema_version" not in payload or payload["schema_version"] is None:
        payload["schema_version"] = SCHEMA_VERSION

    number = payload.get("number")
    if (
        "issue_number" not in payload or not _is_non_empty_str(payload.get("issue_number"))
    ) and _is_non_bool_int(number) and number > 0:
        payload["issue_number"] = f"#{number}"
    if (
        "branch" not in payload or not _is_non_empty_str(payload.get("branch"))
    ) and _is_non_bool_int(number) and number > 0:
        payload["branch"] = f"factory/issue-{number}"

    tasks = payload.get("tasks")
    if isinstance(tasks, list):
        for task in tasks:
            if isinstance(task, dict) and ("tdd_mode" not in task or task["tdd_mode"] is None):
                task["tdd_mode"] = "strict"

    return payload


def _has_dependency_cycle(tasks: list[dict[str, Any]]) -> list[str] | None:
    """Return a cycle path description if task dependencies contain a cycle, else None."""
    graph: dict[str, list[str]] = {}
    for task in tasks:
        tid = task.get("id")
        deps = task.get("depends_on")
        if isinstance(tid, str) and isinstance(deps, list):
            graph[tid] = [d for d in deps if isinstance(d, str)]

    # 0 = unvisited, 1 = visiting, 2 = visited
    state: dict[str, int] = {}
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in graph:
                continue
            nxt_state = state.get(nxt, 0)
            if nxt_state == 1:
                idx = stack.index(nxt)
                return stack[idx:] + [nxt]
            if nxt_state == 0:
                found = dfs(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in graph:
        if state.get(node, 0) == 0:
            cycle = dfs(node)
            if cycle:
                return cycle
    return None


def _check_non_empty_str_list(
    value: Any,
    field: str,
    errors: list[str],
    *,
    allow_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"`{field}` must be a list of strings.")
        return []
    if not allow_empty and not value:
        errors.append(f"`{field}` must be a non-empty list.")
        return []
    result: list[str] = []
    for idx, item in enumerate(value):
        if not _is_non_empty_str(item):
            errors.append(f"`{field}[{idx}]` must be a non-empty string.")
        else:
            result.append(item)
    return result


def validate_spec_payload(payload: Any) -> list[str]:
    """Validate a spec JSON payload and return descriptive error messages."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Top-level spec payload must be a JSON object."]

    # 1. Top-level metadata
    if payload.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"`schema_version` must be {SCHEMA_VERSION!r}.")

    number = payload.get("number")
    if not _is_non_bool_int(number) or number <= 0:
        errors.append("`number` must be a positive integer.")

    issue_number = payload.get("issue_number")
    if not _is_non_empty_str(issue_number) or not issue_number.startswith("#"):
        errors.append("`issue_number` must be a non-empty string starting with '#'.")
    elif _is_non_bool_int(number) and issue_number != f"#{number}":
        errors.append(f"`issue_number` ({issue_number!r}) must match `#{number}`.")

    for field in ("repository", "issue_title", "issue_url", "issue_type", "branch", "problem_statement"):
        if not _is_non_empty_str(payload.get(field)):
            errors.append(f"`{field}` must be a non-empty string.")

    commit = payload.get("verified_at_commit")
    if commit is not None and not _is_non_empty_str(commit):
        errors.append("`verified_at_commit` must be a non-empty string or null.")

    sizing = payload.get("sizing")
    if not isinstance(sizing, str) or sizing not in VALID_SIZING:
        allowed = ", ".join(sorted(VALID_SIZING))
        errors.append(f"`sizing` ({sizing!r}) must be one of: {allowed}.")

    _check_non_empty_str_list(payload.get("goals"), "goals", errors, allow_empty=False)
    _check_non_empty_str_list(payload.get("non_goals"), "non_goals", errors, allow_empty=False)

    # 2. Requirements (EARS)
    fr_ids: set[str] = set()
    nfr_ids: set[str] = set()
    ec_ids: set[str] = set()

    reqs = payload.get("requirements")
    if not isinstance(reqs, dict):
        errors.append("`requirements` must be an object.")
        reqs = {}

    functional = reqs.get("functional")
    if not isinstance(functional, list) or not functional:
        errors.append("`requirements.functional` must be a non-empty list.")
    else:
        for idx, item in enumerate(functional):
            prefix = f"requirements.functional[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            rid = item.get("id")
            if not isinstance(rid, str) or not FR_ID_RE.match(rid):
                errors.append(f"`{prefix}.id` ({rid!r}) must match FR-<n>.")
            elif rid in fr_ids:
                errors.append(f"Duplicate functional requirement ID: {rid}.")
            else:
                fr_ids.add(rid)
            ears = item.get("ears")
            if not _is_non_empty_str(ears):
                errors.append(f"`{prefix}.ears` must be a non-empty string.")
            elif not SHALL_RE.search(ears):
                errors.append(
                    f"`{prefix}.ears` must use EARS syntax containing 'SHALL'. "
                    'Hint: rewrite as "When <trigger>, the <system> SHALL <behavior>."'
                )
            if not _is_non_empty_str(item.get("rationale")):
                errors.append(f"`{prefix}.rationale` must be a non-empty string.")

    non_functional = reqs.get("non_functional")
    if not isinstance(non_functional, list):
        errors.append("`requirements.non_functional` must be a list.")
    else:
        for idx, item in enumerate(non_functional):
            prefix = f"requirements.non_functional[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            rid = item.get("id")
            if not isinstance(rid, str) or not NFR_ID_RE.match(rid):
                errors.append(f"`{prefix}.id` ({rid!r}) must match NFR-<n>.")
            elif rid in nfr_ids:
                errors.append(f"Duplicate non-functional requirement ID: {rid}.")
            else:
                nfr_ids.add(rid)
            if not _is_non_empty_str(item.get("category")):
                errors.append(f"`{prefix}.category` must be a non-empty string.")
            ears = item.get("ears")
            if not _is_non_empty_str(ears):
                errors.append(f"`{prefix}.ears` must be a non-empty string.")
            elif not SHALL_RE.search(ears):
                errors.append(
                    f"`{prefix}.ears` must use EARS syntax containing 'SHALL'. "
                    'Hint: rewrite as "When <trigger>, the <system> SHALL <behavior>."'
                )
            if not _is_non_empty_str(item.get("rationale")):
                errors.append(f"`{prefix}.rationale` must be a non-empty string.")

    req_ids_for_ec = fr_ids | nfr_ids
    edge_cases = reqs.get("edge_cases")
    if not isinstance(edge_cases, list):
        errors.append("`requirements.edge_cases` must be a list.")
    else:
        for idx, item in enumerate(edge_cases):
            prefix = f"requirements.edge_cases[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            rid = item.get("id")
            if not isinstance(rid, str) or not EC_ID_RE.match(rid):
                errors.append(f"`{prefix}.id` ({rid!r}) must match EC-<n>.")
            elif rid in ec_ids:
                errors.append(f"Duplicate edge case ID: {rid}.")
            else:
                ec_ids.add(rid)
            for field in ("trigger", "expected_behavior"):
                if not _is_non_empty_str(item.get(field)):
                    errors.append(f"`{prefix}.{field}` must be a non-empty string.")
            traces = _check_non_empty_str_list(item.get("traces_to"), f"{prefix}.traces_to", errors)
            for tid in traces:
                if tid not in req_ids_for_ec:
                    errors.append(f"`{prefix}.traces_to` references unknown ID: {tid}.")

    all_req_ids = fr_ids | nfr_ids | ec_ids

    # 3. Acceptance Criteria (Given / When / Then)
    ac_ids: set[str] = set()
    ac_to_frs: dict[str, set[str]] = {}
    frs_covered_by_ac: set[str] = set()

    acs = payload.get("acceptance_criteria")
    if not isinstance(acs, list) or not acs:
        errors.append("`acceptance_criteria` must be a non-empty list.")
    else:
        for idx, item in enumerate(acs):
            prefix = f"acceptance_criteria[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            acid = item.get("id")
            if not isinstance(acid, str) or not AC_ID_RE.match(acid):
                errors.append(f"`{prefix}.id` ({acid!r}) must match AC-<n>.")
            elif acid in ac_ids:
                errors.append(f"Duplicate acceptance criteria ID: {acid}.")
            else:
                ac_ids.add(acid)
            traces = _check_non_empty_str_list(item.get("traces_to"), f"{prefix}.traces_to", errors)
            linked_frs: set[str] = set()
            for tid in traces:
                if tid not in all_req_ids:
                    errors.append(f"`{prefix}.traces_to` references unknown ID: {tid}.")
                elif tid in fr_ids:
                    linked_frs.add(tid)
                    frs_covered_by_ac.add(tid)
            if isinstance(acid, str):
                ac_to_frs[acid] = linked_frs
            for field in ("given", "when", "then"):
                if not _is_non_empty_str(item.get(field)):
                    errors.append(f"`{prefix}.{field}` must be a non-empty string.")

    for fr_id in sorted(fr_ids - frs_covered_by_ac):
        errors.append(
            f"Functional requirement {fr_id} is not covered by any acceptance criterion. "
            f'Hint: add `"{fr_id}"` to `acceptance_criteria[].traces_to`.'
        )

    # 4. Technical Design
    td = payload.get("technical_design")
    test_ids: set[str] = set()
    acs_covered_by_test: set[str] = set()

    if not isinstance(td, dict):
        errors.append("`technical_design` must be an object.")
        td = {}
    else:
        if not _is_non_empty_str(td.get("current_behavior")):
            errors.append("`technical_design.current_behavior` must be a non-empty string.")

        proposed = td.get("proposed_design")
        if not isinstance(proposed, dict):
            errors.append("`technical_design.proposed_design` must be an object.")
        else:
            if not _is_non_empty_str(proposed.get("summary")):
                errors.append("`technical_design.proposed_design.summary` must be a non-empty string.")
            mermaid = proposed.get("mermaid_diagram")
            if mermaid is not None and not isinstance(mermaid, str):
                errors.append("`technical_design.proposed_design.mermaid_diagram` must be a string or null.")

        modules = td.get("affected_modules")
        if not isinstance(modules, list) or not modules:
            errors.append("`technical_design.affected_modules` must be a non-empty list.")
        else:
            for idx, mod in enumerate(modules):
                prefix = f"technical_design.affected_modules[{idx}]"
                if not isinstance(mod, dict):
                    errors.append(f"`{prefix}` must be an object.")
                    continue
                if not _is_non_empty_str(mod.get("path")):
                    errors.append(f"`{prefix}.path` must be a non-empty string.")
                sym = mod.get("symbol")
                if sym is not None and not isinstance(sym, str):
                    errors.append(f"`{prefix}.symbol` must be a string or null.")
                ctype = mod.get("change_type")
                if not isinstance(ctype, str) or ctype not in VALID_CHANGE_TYPES:
                    allowed = ", ".join(sorted(VALID_CHANGE_TYPES))
                    errors.append(f"`{prefix}.change_type` ({ctype!r}) must be one of: {allowed}.")
                if not _is_non_empty_str(mod.get("summary")):
                    errors.append(f"`{prefix}.summary` must be a non-empty string.")
                if not isinstance(mod.get("contract_changes"), str):
                    errors.append(f"`{prefix}.contract_changes` must be a string.")

        for field in ("data_and_migration", "security_and_rollout"):
            if not _is_non_empty_str(td.get(field)):
                errors.append(f"`technical_design.{field}` must be a non-empty string (use 'N/A' if not applicable).")

        # Decisions & Evidence (mandatory evidence + rejected alternatives per decision)
        decisions = td.get("decisions")
        dec_ids: set[str] = set()
        if not isinstance(decisions, list):
            errors.append("`technical_design.decisions` must be a list.")
        else:
            for idx, dec in enumerate(decisions):
                prefix = f"technical_design.decisions[{idx}]"
                if not isinstance(dec, dict):
                    errors.append(f"`{prefix}` must be an object.")
                    continue
                did = dec.get("id")
                if not isinstance(did, str) or not DEC_ID_RE.match(did):
                    errors.append(f"`{prefix}.id` ({did!r}) must match DEC-<n>.")
                elif did in dec_ids:
                    errors.append(f"Duplicate decision ID: {did}.")
                else:
                    dec_ids.add(did)
                for field in ("topic", "chosen", "rationale"):
                    if not _is_non_empty_str(dec.get(field)):
                        errors.append(f"`{prefix}.{field}` must be a non-empty string.")
                if not isinstance(dec.get("from_open_decision"), bool):
                    errors.append(f"`{prefix}.from_open_decision` must be a boolean.")
                _check_non_empty_str_list(dec.get("evidence"), f"{prefix}.evidence", errors, allow_empty=False)
                alts = dec.get("alternatives")
                if not isinstance(alts, list) or not alts:
                    errors.append(
                        f"`{prefix}.alternatives` must be a non-empty list. "
                        'Hint: add at least one `{"option": "...", "rejected_reason": "..."}`.'
                    )
                else:
                    for a_idx, alt in enumerate(alts):
                        a_prefix = f"{prefix}.alternatives[{a_idx}]"
                        if not isinstance(alt, dict):
                            errors.append(f"`{a_prefix}` must be an object.")
                            continue
                        if not _is_non_empty_str(alt.get("option")):
                            errors.append(f"`{a_prefix}.option` must be a non-empty string.")
                        if not _is_non_empty_str(alt.get("rejected_reason")):
                            errors.append(f"`{a_prefix}.rejected_reason` must be a non-empty string.")

        # Testing Seams
        valid_test_traces = all_req_ids | ac_ids
        seams = td.get("testing_seams")
        if not isinstance(seams, list) or not seams:
            errors.append("`technical_design.testing_seams` must be a non-empty list.")
        else:
            for idx, seam in enumerate(seams):
                prefix = f"technical_design.testing_seams[{idx}]"
                if not isinstance(seam, dict):
                    errors.append(f"`{prefix}` must be an object.")
                    continue
                tid = seam.get("id")
                if not isinstance(tid, str) or not TEST_ID_RE.match(tid):
                    errors.append(f"`{prefix}.id` ({tid!r}) must match TEST-<n>.")
                elif tid in test_ids:
                    errors.append(f"Duplicate testing seam ID: {tid}.")
                else:
                    test_ids.add(tid)
                traces = _check_non_empty_str_list(seam.get("traces_to"), f"{prefix}.traces_to", errors)
                for ref in traces:
                    if ref not in valid_test_traces:
                        errors.append(f"`{prefix}.traces_to` references unknown ID: {ref}.")
                    elif ref in ac_ids:
                        acs_covered_by_test.add(ref)
                ttype = seam.get("test_type")
                if not isinstance(ttype, str) or ttype not in VALID_TEST_TYPES:
                    allowed = ", ".join(sorted(VALID_TEST_TYPES))
                    errors.append(f"`{prefix}.test_type` ({ttype!r}) must be one of: {allowed}.")
                for field in ("seam", "description", "command"):
                    if not _is_non_empty_str(seam.get(field)):
                        errors.append(f"`{prefix}.{field}` must be a non-empty string.")

    for ac_id in sorted(ac_ids - acs_covered_by_test):
        errors.append(
            f"Acceptance criterion {ac_id} is not covered by any testing seam. "
            f'Hint: add `"{ac_id}"` to `technical_design.testing_seams[].traces_to`.'
        )

    # 5. Atomic Tasks
    valid_task_traces = all_req_ids | ac_ids | test_ids
    tasks = payload.get("tasks")
    task_ids: set[str] = set()
    frs_covered_by_task: set[str] = set()
    valid_task_dicts: list[dict[str, Any]] = []

    if not isinstance(tasks, list) or not tasks:
        errors.append("`tasks` must be a non-empty list.")
    else:
        for idx, task in enumerate(tasks):
            prefix = f"tasks[{idx}]"
            if not isinstance(task, dict):
                errors.append(f"`{prefix}` must be an object.")
                continue
            valid_task_dicts.append(task)
            tid = task.get("id")
            if not isinstance(tid, str) or not TASK_ID_RE.match(tid):
                errors.append(f"`{prefix}.id` ({tid!r}) must match TASK-<n>.")
            elif tid in task_ids:
                errors.append(f"Duplicate task ID: {tid}.")
            else:
                task_ids.add(tid)
            if not _is_non_empty_str(task.get("title")):
                errors.append(f"`{prefix}.title` must be a non-empty string.")
            if not _is_non_empty_str(task.get("verification")):
                errors.append(f"`{prefix}.verification` must be a non-empty string.")
            _check_non_empty_str_list(task.get("files"), f"{prefix}.files", errors, allow_empty=False)
            traces = _check_non_empty_str_list(task.get("traces_to"), f"{prefix}.traces_to", errors)
            for ref in traces:
                if ref not in valid_task_traces:
                    errors.append(f"`{prefix}.traces_to` references unknown ID: {ref}.")
                elif ref in fr_ids:
                    frs_covered_by_task.add(ref)
                elif ref in ac_to_frs:
                    frs_covered_by_task.update(ac_to_frs[ref])
            deps = task.get("depends_on")
            if not isinstance(deps, list):
                errors.append(f"`{prefix}.depends_on` must be a list.")
            tdd_mode = task.get("tdd_mode")
            if tdd_mode is not None and (not isinstance(tdd_mode, str) or tdd_mode not in VALID_TDD_MODES):
                allowed = ", ".join(sorted(VALID_TDD_MODES))
                errors.append(
                    f"`{prefix}.tdd_mode` ({tdd_mode!r}) must be one of: {allowed}. "
                    'Hint: use `"strict"` for logic/behavior changes, `"verify_after"` for refactors/UI layout, or `"none"` for docs/config.'
                )

        for idx, task in enumerate(valid_task_dicts):
            tid = task.get("id")
            deps = task.get("depends_on")
            if not isinstance(deps, list):
                continue
            for dep in deps:
                if not isinstance(dep, str) or dep not in task_ids:
                    errors.append(f"`tasks[{idx}].depends_on` references unknown task ID: {dep!r}.")
                elif dep == tid:
                    errors.append(f"`tasks[{idx}].depends_on` cannot reference itself ({tid}).")

        cycle = _has_dependency_cycle(valid_task_dicts)
        if cycle:
            errors.append(
                f"Task dependency cycle detected: {' -> '.join(cycle)}. "
                "Hint: remove a back-edge in `tasks[].depends_on` to make it a DAG."
            )

    for fr_id in sorted(fr_ids - frs_covered_by_task):
        errors.append(
            f"Functional requirement {fr_id} is not covered by any task. "
            f'Hint: add `"{fr_id}"` (or an AC covering it) to `tasks[].traces_to`.'
        )

    return errors


def _build_body_without_json(payload: dict[str, Any]) -> str:
    commit = payload.get("verified_at_commit") or "N/A"
    reqs = payload["requirements"]
    td = payload["technical_design"]
    proposed = td["proposed_design"]

    lines = [
        f"Closes {payload['issue_number']}",
        "",
        (
            f"**Issue:** [{payload['issue_number']} — {payload['issue_title']}]({payload['issue_url']}) "
            f"· **Type:** {payload['issue_type']} "
            f"· **Sizing:** {payload['sizing']} "
            f"· **Commit:** `{commit}` "
            f"· **Branch:** `{payload['branch']}`"
        ),
        "",
        "## Problem Statement",
        "",
        payload["problem_statement"].strip(),
        "",
        "## Goals & Non-Goals",
        "",
        "### Goals",
        "",
    ]
    for goal in payload["goals"]:
        lines.append(f"- {goal}")

    lines.extend(["", "### Non-Goals (Out of Scope)", ""])
    for ng in payload["non_goals"]:
        lines.append(f"- {ng}")

    lines.extend(["", "## Requirements (EARS)", "", "### Functional Requirements", ""])
    for fr in reqs["functional"]:
        lines.append(f"- **{fr['id']}:** {fr['ears']} *(Rationale: {fr['rationale']})*")

    if reqs.get("non_functional"):
        lines.extend(["", "### Non-Functional Requirements", ""])
        for nfr in reqs["non_functional"]:
            lines.append(
                f"- **{nfr['id']}** ({nfr['category']}): {nfr['ears']} *(Rationale: {nfr['rationale']})*"
            )

    if reqs.get("edge_cases"):
        lines.extend(["", "### Edge Cases", ""])
        for ec in reqs["edge_cases"]:
            traces = ", ".join(ec["traces_to"])
            lines.append(
                f"- **{ec['id']}** (traces: {traces}): When {ec['trigger']} -> {ec['expected_behavior']}"
            )

    lines.extend(["", "## Acceptance Criteria", ""])
    for ac in payload["acceptance_criteria"]:
        traces = ", ".join(ac["traces_to"])
        lines.append(
            f"- **{ac['id']}** (traces: {traces}): "
            f"**Given** {ac['given']}, **When** {ac['when']}, **Then** {ac['then']}"
        )

    lines.extend(["", "## Decisions & Evidence", ""])
    decisions = td.get("decisions") or []
    if not decisions:
        lines.append("None")
    else:
        for idx, dec in enumerate(decisions):
            if idx > 0:
                lines.append("")
            origin = "from intake open_decision" if dec["from_open_decision"] else "design decision"
            lines.append(f"### {dec['id']}: {dec['topic']}")
            lines.append(f"- **Chosen:** {dec['chosen']} *({origin})*")
            lines.append(f"- **Rationale:** {dec['rationale']}")
            lines.append("- **Evidence:**")
            for ev in dec["evidence"]:
                lines.append(f"  - {ev}")
            lines.append("- **Alternatives Rejected:**")
            for alt in dec["alternatives"]:
                lines.append(f"  - **{alt['option']}:** {alt['rejected_reason']}")

    lines.extend(["", "## Implementation Tasks", ""])
    for task in payload["tasks"]:
        traces = ", ".join(task["traces_to"])
        deps = ", ".join(task["depends_on"]) if task["depends_on"] else "None"
        files = ", ".join(f"`{f}`" for f in task["files"])
        tdd_mode = task.get("tdd_mode") or "strict"
        lines.append(
            f"- [ ] **{task['id']}:** {task['title']} *(traces: {traces}; depends on: {deps}; tdd: `{tdd_mode}`)*"
        )
        lines.append(f"  - Files: {files}")
        lines.append(f"  - Verify: {task['verification']}")

    # Collapsible Block 1: Technical Design
    lines.extend(
        [
            "",
            "<details>",
            "<summary>Technical Design (Affected Modules, Contracts, Architecture & Risk)</summary>",
            "",
            "### Current Behavior",
            "",
            td["current_behavior"].strip(),
            "",
            "### Proposed Design",
            "",
            proposed["summary"].strip(),
        ]
    )

    mermaid = proposed.get("mermaid_diagram")
    if _is_non_empty_str(mermaid):
        fence = _fence_for(mermaid)
        lines.extend(["", f"{fence}mermaid", mermaid.strip(), fence])

    lines.extend(
        [
            "",
            "### Affected Modules",
            "",
            "| Path | Symbol | Change | Summary | Contract Changes |",
            "|---|---|---|---|---|",
        ]
    )
    for mod in td["affected_modules"]:
        sym = f"`{mod['symbol']}`" if _is_non_empty_str(mod.get("symbol")) else "—"
        contracts = mod["contract_changes"].strip() or "None"
        lines.append(
            f"| `{mod['path']}` | {sym} | `{mod['change_type']}` | {mod['summary']} | {contracts} |"
        )

    lines.extend(
        [
            "",
            "### Data & Migration",
            "",
            td["data_and_migration"].strip(),
            "",
            "### Security & Rollout",
            "",
            td["security_and_rollout"].strip(),
            "",
            "</details>",
        ]
    )

    # Collapsible Block 2: Verification & Testing Seams
    lines.extend(
        [
            "",
            "<details>",
            "<summary>Verification & Testing Seams</summary>",
            "",
        ]
    )
    for seam in td["testing_seams"]:
        traces = ", ".join(seam["traces_to"])
        lines.append(
            f"- **{seam['id']}** (`{seam['test_type']}`, traces: {traces}): "
            f"{seam['description']}  \n"
            f"  Seam: {seam['seam']} · Command: `{seam['command']}`"
        )
    lines.extend(["", "</details>"])

    return "\n".join(lines)


def render_pr_body(
    payload: dict[str, Any],
    *,
    embed_json: bool = True,
    max_body_chars: int = DEFAULT_MAX_PR_BODY_CHARS,
) -> str:
    """Render a validated spec payload into a scannable GitHub Draft PR body."""
    base_body = _build_body_without_json(payload)
    if not embed_json:
        return base_body

    raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    fence = _fence_for(raw_json)
    summary_label = f"Machine Spec (JSON — spec-{payload['number']}.json)"
    with_json = "\n".join(
        [
            base_body,
            "",
            "<details>",
            f"<summary>{summary_label}</summary>",
            "",
            f"{fence}json",
            raw_json,
            fence,
            "",
            "</details>",
        ]
    )

    if len(with_json) <= max_body_chars:
        return with_json

    return "\n".join(
        [
            base_body,
            "",
            "<details>",
            f"<summary>{summary_label}</summary>",
            "",
            (
                f"Embedded JSON omitted because full PR body ({len(with_json)} chars) "
                f"exceeds the configured limit ({max_body_chars} chars). "
                f"Read `.factory/runs/spec-{payload['number']}.json` locally."
            ),
            "",
            "</details>",
        ]
    )


def _format_json_decode_error(raw_text: str, exc: json.JSONDecodeError) -> str:
    lines = raw_text.splitlines()
    snippet = lines[exc.lineno - 1].strip() if 1 <= exc.lineno <= len(lines) else ""
    hint = f" Offending line: `{snippet[:120]}`." if snippet else ""
    return (
        f"Invalid JSON input at line {exc.lineno}, column {exc.colno}: {exc.msg}.{hint} "
        "Hint: run with `--example` to print a minimal valid spec JSON skeleton."
    )


def example_spec_payload() -> dict[str, Any]:
    """Return a minimal valid compact spec JSON skeleton."""
    return {
        "schema_version": SCHEMA_VERSION,
        "repository": "owner/repo",
        "number": 1,
        "issue_number": "#1",
        "issue_title": "Add health check endpoint",
        "issue_url": "https://github.com/owner/repo/issues/1",
        "issue_type": "Feature",
        "sizing": "feature",
        "branch": "factory/issue-1",
        "verified_at_commit": "abc1234",
        "problem_statement": "Service lacks a lightweight /health endpoint.",
        "goals": ["Expose GET /health returning HTTP 200 with JSON ok=true."],
        "non_goals": ["No deep dependency probes."],
        "requirements": {
            "functional": [
                {
                    "id": "FR-1",
                    "ears": "When a client requests GET /health, the server SHALL return HTTP 200 with {\"ok\": true}.",
                    "rationale": "Supports lightweight readiness probes.",
                }
            ],
            "non_functional": [],
            "edge_cases": [],
        },
        "acceptance_criteria": [
            {
                "id": "AC-1",
                "traces_to": ["FR-1"],
                "given": "The server is running",
                "when": "A client sends GET /health",
                "then": "The server returns HTTP 200 with JSON {\"ok\": true}",
            }
        ],
        "technical_design": {
            "current_behavior": "GET /health returns 404.",
            "proposed_design": {
                "summary": "Register a GET /health route returning JSON {\"ok\": true}.",
                "mermaid_diagram": None,
            },
            "affected_modules": [
                {
                    "path": "src/server.py",
                    "symbol": "handle_health",
                    "change_type": "modify",
                    "summary": "Add /health route handler",
                    "contract_changes": "Adds GET /health",
                }
            ],
            "data_and_migration": "N/A",
            "security_and_rollout": "N/A",
            "decisions": [
                {
                    "id": "DEC-1",
                    "topic": "Response payload",
                    "chosen": "{\"ok\": true}",
                    "from_open_decision": False,
                    "rationale": "Matches existing JSON endpoints.",
                    "evidence": ["src/server.py existing JSON response helper"],
                    "alternatives": [
                        {
                            "option": "Plain text OK",
                            "rejected_reason": "Inconsistent with JSON API responses.",
                        }
                    ],
                }
            ],
            "testing_seams": [
                {
                    "id": "TEST-1",
                    "traces_to": ["AC-1"],
                    "test_type": "unit",
                    "seam": "GET /health handler",
                    "description": "Verify HTTP 200 and JSON body {\"ok\": true}.",
                    "command": "python3 -m unittest",
                }
            ],
        },
        "tasks": [
            {
                "id": "TASK-1",
                "title": "Add GET /health endpoint",
                "files": ["src/server.py", "tests/test_server.py"],
                "depends_on": [],
                "traces_to": ["FR-1", "AC-1", "TEST-1"],
                "tdd_mode": "strict",
                "verification": "python3 -m unittest",
            }
        ],
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and render software-factory spec-<N>.json and Draft PR body."
    )
    parser.add_argument(
        "--example",
        action="store_true",
        help="Print a minimal valid compact spec JSON skeleton and exit.",
    )
    parser.add_argument(
        "--input",
        default="-",
        help='Path to spec JSON file, or "-" to read from stdin (default: -).',
    )
    parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Stdout output format (default: markdown).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate spec JSON and print OK on success without rendering.",
    )
    parser.add_argument(
        "--spec-out",
        help="Optional path to write normalized canonical spec JSON (e.g. .factory/runs/spec-<N>.json).",
    )
    parser.add_argument(
        "--pr-body-out",
        help="Optional path to write rendered Draft PR body Markdown (e.g. .factory/runs/pr-body-<N>.md).",
    )
    parser.add_argument(
        "--no-embed-json",
        action="store_true",
        help="Omit the collapsible embedded JSON block from the rendered PR body.",
    )
    parser.add_argument(
        "--max-body-chars",
        type=int,
        default=DEFAULT_MAX_PR_BODY_CHARS,
        help=f"Maximum PR body length before omitting embedded JSON (default: {DEFAULT_MAX_PR_BODY_CHARS}).",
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
        print(json.dumps(example_spec_payload(), indent=2, ensure_ascii=False))
        return 0

    try:
        raw = _load_input(args.input)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    payload = normalize_spec_payload(raw) if isinstance(raw, dict) else raw
    errors = validate_spec_payload(payload)
    if errors:
        print("validation failed:", file=sys.stderr)
        for err in errors:
            print(f"- {err}", file=sys.stderr)
        return 1

    rendered_md = render_pr_body(
        payload,
        embed_json=not args.no_embed_json,
        max_body_chars=args.max_body_chars,
    )
    canonical_json = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    if args.spec_out:
        out_spec = pathlib.Path(args.spec_out)
        out_spec.parent.mkdir(parents=True, exist_ok=True)
        out_spec.write_text(canonical_json, encoding="utf-8")

    if args.pr_body_out:
        out_body = pathlib.Path(args.pr_body_out)
        out_body.parent.mkdir(parents=True, exist_ok=True)
        out_body.write_text(rendered_md + "\n", encoding="utf-8")

    if args.validate_only:
        print("OK")
        return 0

    if args.format == "json":
        print(canonical_json, end="")
    else:
        print(rendered_md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
