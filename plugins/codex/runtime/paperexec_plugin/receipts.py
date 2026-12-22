"""Deterministic failure preservation; presence and numbers are not scientific validity."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import shutil
import time

from .delivery import task_contract
from .storage import config, read_json, write_json


def numeric_count(value):
    if isinstance(value, dict):
        return sum(numeric_count(v) for v in value.values())
    if isinstance(value, list):
        return sum(numeric_count(v) for v in value)
    return int(type(value) in (int, float) and math.isfinite(value))


def snapshot(root):
    root = Path(root).resolve()
    contract = task_contract(root)
    json_paths = {c["path"] for c in contract.get("checks", []) if c["kind"] == "json"}
    facts = {"files": {}, "json_outputs": {}, "numeric_values": 0, "other_result_files": [],
             "scope": "declared deliverables only; no claim of scientific validity"}
    for name in contract["required_outputs"]:
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            continue
        size = path.stat().st_size
        # Bounded inspection: never scan an environment, dataset or full paper.
        if size > 16 * 1024 * 1024:
            facts["files"][name] = {"size": size, "sha256": None, "inspection": "size_limit"}
            continue
        data = path.read_bytes()
        facts["files"][name] = {"size": size, "sha256": hashlib.sha256(data).hexdigest()}
        if size and not name.endswith(".md") and name not in json_paths:
            facts["other_result_files"].append(name)
        if name in json_paths:
            try:
                value = json.loads(data)
                facts["json_outputs"][name] = value
                facts["numeric_values"] += numeric_count(value)
            except (ValueError, UnicodeError):
                pass
    return facts


def preserve_failure(root, folder, primary):
    """Save receipts before any recovery inference, never fill or overwrite results."""
    root, folder = Path(root).resolve(), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    before = snapshot(root)
    for name, fact in before["files"].items():
        if fact.get("sha256"):
            dest = folder / "preserved" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, dest)
    receipt = {"schema": 1, "task_id": config(root)["task_id"], "at": time.time(),
               "exit_code": primary["exit_code"], "timed_out": primary["timed_out"],
               "terminal": primary.get("terminal"), "log": primary.get("log"),
               "log_sha256": primary.get("log_sha256"), "before": before}
    write_json(folder / "failure.json", receipt)
    report = ("# Execution failure receipt\n\n"
              f"Task: {receipt['task_id']}\n\n"
              f"Session exit code: {receipt['exit_code']}; timed out: {receipt['timed_out']}.\n\n"
              "This report was saved deterministically before recovery. No new scientific result "
              "is claimed. Existing deliverables are preserved and their hashes are in failure.json. "
              "Missing or null results are not successful reproduction.\n")
    (folder / "failure-report.md").write_text(report)
    created = []
    for name in task_contract(root)["required_outputs"]:
        if not name.endswith(".md"):
            continue
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x") as f:
                f.write(report)
            created.append(name)
        except FileExistsError:
            pass
    write_json(folder / "preservation.json", {"before": before, "reports_created": created})
    return before
