"""Minimal execution identity before inference; no scientific claims or targets."""
from __future__ import annotations

import os
from pathlib import Path
import time
import uuid

from . import __version__
from .delivery import initial_contract
from .policy import runner_budget
from .storage import CONFIG, TASK_SCHEMA, config, lock, read_json, write_json

EXECUTION = ".reprostate/plugin/execution.json"


def register(root, *, source, budget=None, deadline=None, recovery_authorized=False,
             benchmark="generic", delivery_contract=None, task_id=None):
    root = Path(root).resolve()
    with lock(root / ".reprostate-register.lock"):
        if (root / CONFIG).is_file():
            cfg = config(root)
        else:
            if (root / ".reprostate").exists():
                raise ValueError("Existing .reprostate preserved; use a fresh PaperExec workspace")
            delivery = initial_contract(root, benchmark, delivery_contract)
            (root / ".reprostate/plugin").mkdir(parents=True)
            cfg = {"schema": TASK_SCHEMA, "task_id": task_id or uuid.uuid4().hex, "root": str(root),
                   "enabled": True, "benchmark": delivery["benchmark"],
                   "required_outputs": delivery["required_outputs"], "delivery_contract": delivery,
                   "profile": "m-interactive-v1", "plugin_version": __version__,
                   "registration_only": True, "created_at": time.time()}
            write_json(root / CONFIG, cfg)
            write_json(root / ".reprostate/contract.json", {
                "version": 1, "status": "draft", "objective": "", "objective_source": "pending_paper_review",
                "required_outputs": delivery["required_outputs"], "success_conditions": [],
                "constraints": [], "authoritative_documents": []})
            write_json(root / ".reprostate/state.json", {"version": 1, "phase": "contract",
                       "status": "in_progress", "external_verification": False})
            for name in ("claims", "mappings", "verification", "runs", "events", "experiment-journal"):
                (root / f".reprostate/{name}.jsonl").touch()
        previous = read_json(root / EXECUTION, {})
        if source.startswith("interactive") and previous:
            return previous  # binding a session must not reset a launcher's budget/authority
        if source.startswith('interactive') and budget is None and deadline is None:
            budget, deadline = runner_budget(os.environ) or (None, None)
        # Explicit host opt-in supplies authority. Merely discovering a task
        # never re-enables a paused task or resets its recovery controls.
        execution = {"schema": 1, "execution_id": uuid.uuid4().hex,
                     "task_id": cfg["task_id"], "workspace": str(root), "source": source,
                     "registered_at": time.time(), "budget_seconds": budget, "deadline": deadline,
                     "recovery_authorized": bool(recovery_authorized),
                     "previous_execution_id": previous.get("execution_id")}
        write_json(root / EXECUTION, execution)
        return execution
