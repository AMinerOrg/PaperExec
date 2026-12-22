from __future__ import annotations

from .portable import directory_link

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable


STATE_DIR_NAME = ".reprostate"
DEFAULT_MAX_STATE_BYTES = 64 * 1024 * 1024
DEPENDENCY_DIRECTORY_NAMES = frozenset(
    {
        ".venv",
        "venv",
        "rlib",
        "rlibs",
        "node_modules",
        "mamba",
        ".mamba",
        "site-packages",
        "pixi",
        "__pypackages__",
    }
)


def task_profile(workspace: Path, *, bench: str | None = None, include_replication: bool = False) -> tuple[str, list[str]]:
    """Read the explicit public task contract; never infer datasets from filenames."""
    plugin_path = workspace / ".reprostate/plugin/task.json"
    if plugin_path.is_file():
        from paperexec_plugin.delivery import task_contract
        plugin = json.loads(plugin_path.read_text(encoding='utf-8'))
        delivery = task_contract(workspace)
        outputs = list(dict.fromkeys(delivery['required_outputs'] + plugin.get('required_outputs',[])))
        return delivery['benchmark'], outputs
    return "generic", ["reproduction-report.md"]


def required_outputs(
    workspace: Path,
    contract_outputs: Iterable[Any] = (),
    *,
    include_replication: bool = False,
) -> list[str]:
    """Merge immutable benchmark requirements with valid contract additions."""

    _, baseline = task_profile(workspace, include_replication=include_replication)
    result = list(baseline)
    for value in contract_outputs:
        if isinstance(value, str) and value and value not in result:
            result.append(value)
    return result


def check_required_outputs(workspace: Path, values: Iterable[Any]) -> dict[str, Any]:
    outputs: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, str) or not value:
            continue
        candidate = (workspace / value).resolve()
        inside = candidate.is_relative_to(workspace.resolve())
        exists = inside and candidate.is_file()
        outputs.append(
            {
                "path": value,
                "inside_workspace": inside,
                "exists": exists,
                "size_bytes": candidate.stat().st_size if exists else 0,
            }
        )
    passed = bool(outputs) and all(
        item["inside_workspace"] and item["exists"] and item["size_bytes"] > 0
        for item in outputs
    )
    return {"passed": passed, "required_outputs": outputs}


def check_output_schema(workspace: Path, profile: str) -> dict[str, Any]:
    from paperexec_plugin.delivery import check_schema
    return check_schema(workspace)


def _max_state_bytes() -> int:
    raw = os.getenv("PAPEREXEC_MAX_STATE_BYTES", str(DEFAULT_MAX_STATE_BYTES))
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_STATE_BYTES
    return value if value > 0 else DEFAULT_MAX_STATE_BYTES


def check_state_hygiene(
    workspace: Path,
    *,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Reject dependency trees and oversized durable state."""

    state_dir = workspace / STATE_DIR_NAME
    limit = max_bytes if max_bytes is not None else _max_state_bytes()
    violations: list[dict[str, str]] = []
    total_bytes = 0
    if not state_dir.is_dir():
        return {
            "passed": False,
            "state_dir_exists": False,
            "total_bytes": 0,
            "max_bytes": limit,
            "violations": [
                {"path": STATE_DIR_NAME, "reason": "missing_state_directory"}
            ],
        }

    for root, directories, files in os.walk(state_dir, followlinks=False):
        base = Path(root)
        for name in directories.copy():
            path = base / name
            relative = path.relative_to(workspace).as_posix()
            if name.casefold() in DEPENDENCY_DIRECTORY_NAMES:
                violations.append(
                    {"path": relative, "reason": "dependency_directory"}
                )
            if directory_link(path):
                directories.remove(name)
                violations.append({"path": relative, "reason": "directory_symlink"})
        for name in files:
            path = base / name
            relative = path.relative_to(workspace).as_posix()
            if path.is_symlink():
                violations.append({"path": relative, "reason": "file_symlink"})
                continue
            try:
                total_bytes += path.stat().st_size
            except OSError:
                violations.append({"path": relative, "reason": "unreadable_file"})

    if total_bytes > limit:
        violations.append(
            {"path": STATE_DIR_NAME, "reason": "state_size_limit_exceeded"}
        )
    return {
        "passed": not violations,
        "state_dir_exists": True,
        "total_bytes": total_bytes,
        "max_bytes": limit,
        "violations": violations,
    }


# ---------------------------------------------------------------------------
# Evidence pre-check (ARIS evidence_check.py adaptation, deterministic)
#
# The cheapest integrity failure is hallucinated evidence: a claim cites a
# (value, source file) pair and the file is missing or the number is not in
# it. This needs NO model to catch. "verified" means ONLY that the cited
# evidence exists — never that the claim holds; wrong-but-real stays with
# the tolerance checker. Conservative by design: prefer false-negative.
# ---------------------------------------------------------------------------

_NUMERIC_TOKEN = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def _numeric_tokens(text: str) -> list[float]:
    values: list[float] = []
    for token in _NUMERIC_TOKEN.findall(text):
        try:
            values.append(float(token))
        except ValueError:
            continue
    return values


def _normalised_substring(needle: str, haystack: str) -> bool:
    def norm(value: str) -> str:
        return " ".join(value.casefold().split())

    return norm(needle) in norm(haystack)


def evidence_precheck(value: Any, source: str, workspace: Path) -> dict[str, Any]:
    """Deterministically check that (value, source) evidence exists on disk.

    source may carry an optional ``path[:line]`` locator; the line part is
    advisory only (the whole file is scanned). Numeric values match by token
    equality (73.2 == 73.20, but 73 != 73.5); non-numeric values match by
    normalised substring. Never emits a false ``verified``.

    Failure results carry actionable context (parsed_path / hint /
    numeric_lines): the v4 ledgers showed agents passing prose descriptions
    as ``--evidence``, so a bare path_missing taught nothing.
    """

    raw_path = re.sub(r":\d+$", "", source)
    result: dict[str, Any] = {"source": source, "value": value, "parsed_path": raw_path}
    looks_like_prose = len(raw_path.split()) > 1 or ";" in raw_path
    if looks_like_prose:
        result["hint"] = (
            f"'{raw_path}' looks like a description, not a file path — pass "
            "--evidence <relative/file/path>[:<line>] pointing at the artifact "
            "that contains the value"
        )
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        candidate = candidate.resolve()
        inside = candidate.is_relative_to(workspace.resolve())
    except OSError:
        result["status"] = "path_missing"
        return result
    if not inside or not candidate.is_file():
        result["status"] = "path_missing"
        if "hint" not in result:
            result["hint"] = (
                f"no such file inside the workspace: '{raw_path}' — the path "
                "must be relative to the workspace root (or absolute)"
            )
        return result
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        result["status"] = "path_missing"
        return result

    def _numeric_candidates() -> list[int]:
        lines: list[int] = []
        for number, line in enumerate(text.splitlines(), start=1):
            if _NUMERIC_TOKEN.search(line):
                lines.append(number)
            if len(lines) >= 3:
                break
        return lines

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        result["status"] = (
            "verified" if _normalised_substring(str(value), text) else "value_not_found"
        )
        if result["status"] == "value_not_found":
            result["hint"] = "exact text not present in the cited file; check wording or cite the right artifact"
        return result
    target = float(value)
    result["status"] = (
        "verified"
        if any(token == target for token in _numeric_tokens(text))
        else "value_not_found"
    )
    if result["status"] == "value_not_found":
        result["numeric_lines"] = _numeric_candidates()
        result["hint"] = (
            f"{target} does not appear as an exact numeric token in the cited "
            "file (check unit/format/scaling, or cite the artifact that holds it)"
        )
    return result
