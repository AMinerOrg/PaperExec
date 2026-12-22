"""A frozen M profile shared by CLI and hooks, independent of shell leftovers."""
from __future__ import annotations

import json
import copy
from functools import lru_cache
import math
import os
from pathlib import Path


@lru_cache(maxsize=1)
def load_profile():
    return json.loads(Path(__file__).with_name("m.json").read_text())


def runner_budget(env):
    keys = ('PAPEREXEC_PLUGIN_BUDGET_SECONDS', 'PAPEREXEC_PLUGIN_BUDGET_DEADLINE')
    if not any(key in env for key in keys):
        return None
    if not all(key in env for key in keys):
        raise ValueError('Portable task budget needs both seconds and deadline')
    values = tuple(float(env[key]) for key in keys)
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise ValueError('Portable task budget values must be finite and positive')
    return values


def apply(root: Path):
    profile = copy.deepcopy(load_profile())
    # Explicit portable-runner inputs, separate from historical feature flags.
    # They supply facts only: the outside runner owns deadline enforcement.
    portable = {key: os.environ[key] for key in (
        "PAPEREXEC_PLUGIN_BUDGET_SECONDS", "PAPEREXEC_PLUGIN_BUDGET_DEADLINE", "PAPEREXEC_PLUGIN_STATUS_MODE",
        "PAPEREXEC_PLUGIN_HOST_ENABLED", "PAPEREXEC_PLUGIN_HOST_PHASE", "PAPEREXEC_PLUGIN_DELIVERY_CONTRACT",
        "PAPEREXEC_PLUGIN_EXECUTION_ID", "PAPEREXEC_STUDIO_ORIGIN", "PAPEREXEC_REQUIRE_ORIGIN"
    ) if key in os.environ}
    mode = portable.get("PAPEREXEC_PLUGIN_STATUS_MODE", "material")
    if mode not in {"material", "off"}:
        raise ValueError("PAPEREXEC_PLUGIN_STATUS_MODE must be material or off")
    if portable.get("PAPEREXEC_PLUGIN_HOST_PHASE", "primary") not in {"primary", "continuation", "recovery"}:
        raise ValueError("Invalid optional host phase")
    budget = runner_budget(portable)
    # Never change model/provider/permission variables. Remove only this
    # harness's historical feature settings and caller-supplied bench identity.
    for key in list(os.environ):
        if key.startswith("PAPEREXEC_CONTEXT_") or key in profile["environment"] or key in {
            "PAPEREXEC_MAX_STATE_BYTES", "PAPEREXEC_STATE_DIR",
            "REPRO_BENCH", "REPRO_WORKSPACE", "REPRO_BUDGET_DEADLINE",
            "REPRO_BUDGET_SECONDS", "REPRO_FINALIZE_RESERVE_SECONDS",
            "REPRO_TASK_DEADLINE", "REPRO_PRIMARY_DEADLINE", "REPRO_PHASE",
        }:
            del os.environ[key]
    os.environ.update(profile["environment"])
    os.environ.update(portable)
    if budget:
        os.environ["REPRO_BUDGET_SECONDS"] = str(budget[0])
        os.environ["REPRO_BUDGET_DEADLINE"] = str(budget[1])
    profile["status_mode"] = mode
    os.environ["PAPEREXEC_STATE_DIR"] = str(root / ".reprostate")
    os.environ["REPRO_WORKSPACE"] = str(root)
    return profile
