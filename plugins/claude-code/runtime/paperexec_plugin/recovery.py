"""Plugin-owned recovery decisions; the optional host owns processes and clocks."""
from __future__ import annotations

import json
import math
from pathlib import Path

from .storage import CONFIG, config, read_json

CONTROL = ".reprostate/plugin/recovery-control.json"


def load_policy():
    return json.loads(Path(__file__).with_name("recovery.json").read_text(encoding='utf-8'))


def validate_policy(value):
    if (value.get("schema"), value.get("id")) not in {(2, "bounded-landing-v2"), (3, "continue-then-land-v3")}:
        raise ValueError("Unsupported plugin recovery contract")
    t, s = value["transport"], value["session"]
    for key, lo, hi in (("retries", 0, 2),):
        if type(t.get(key)) is not int or not lo <= t[key] <= hi:
            raise ValueError("Invalid recovery transport " + key)
    for key in ("backoff_seconds", "max_backoff_seconds"):
        if type(t.get(key)) not in (int, float) or not math.isfinite(t[key]) or not 0 < t[key] <= 30:
            raise ValueError("Invalid recovery transport " + key)
    if t.get("respect_retry_after") is not True:
        raise ValueError("Recovery must respect Retry-After")
    for key, hi in (("max_attempts", 1), ("max_seconds", 600), ("max_model_turns", 16), ("max_upstream_attempts", 16)):
        if type(s.get(key)) is not int or not 1 <= s[key] <= hi:
            raise ValueError("Invalid recovery session " + key)
    if type(s.get("reserve_fraction")) not in (int, float) or not 0 < s["reserve_fraction"] <= .1:
        raise ValueError("Invalid recovery reserve")
    if value["schema"] == 3:
        c = value["continuation"]
        for key, hi in (("max_attempts", 1), ("max_seconds", 43200), ("max_model_turns", 128),
                        ("max_upstream_attempts", 256), ("min_seconds", 120)):
            if type(c.get(key)) is not int or not 1 <= c[key] <= hi:
                raise ValueError("Invalid continuation " + key)
    return value


def task_allows_recovery(root):
    root = Path(root).resolve()
    if not (root / CONFIG).is_file():
        return False, "task_not_initialized"
    try:
        cfg = config(root)
    except ValueError:
        return False, "task_identity_invalid"
    if not cfg.get("enabled"):
        return False, "plugin_paused"
    execution = read_json(root / ".reprostate/plugin/execution.json", {})
    if execution and not execution.get("recovery_authorized"):
        return False, "host_recovery_not_authorized"
    control = read_json(root / CONTROL, {})
    if not isinstance(control, dict) or control.get("mode", "auto") not in {"auto", "continue", "landing"}:
        return False, "task_recovery_disabled"
    return True, "enabled"


def delivery_gaps(root):
    from . import policy
    from .hooks import delivery_gaps as check
    policy.apply(Path(root))
    return check(Path(root))


def decide(root, primary, remaining, attempts, policy, cancelled=False, continuation_attempts=0, reserve=None):
    """No score or reference answers enter this decision."""
    if cancelled:
        return {"recover": False, "reason": "user_interrupted"}
    if remaining <= 0:
        return {"recover": False, "reason": "total_budget_exhausted"}
    if attempts >= policy["session"]["max_attempts"]:
        return {"recover": False, "reason": "recovery_limit"}
    allowed, reason = task_allows_recovery(root)
    if not allowed:
        return {"recover": False, "reason": reason}
    gaps = primary.get("delivery_gaps_at_exit")
    if gaps is None:
        gaps = delivery_gaps(root)
    if primary["exit_code"] == 0 and primary["terminal_ok"] and not primary["timed_out"] and not gaps:
        return {"recover": False, "reason": "primary_completed"}
    mode = "landing"
    seconds = min(remaining, policy["session"]["max_seconds"])
    turns = policy["session"]["max_model_turns"]
    c = policy.get("continuation")
    control = read_json(Path(root) / CONTROL, {}).get("mode", "auto")
    blocker = read_json(Path(root) / ".reprostate/blocked.json", {})
    whole_task_blocked = blocker.get("reason") and blocker.get("scope", "task") == "task"
    reserve = policy["session"]["max_seconds"] if reserve is None else reserve
    if (c and not primary["timed_out"] and not whole_task_blocked and control != "landing"
            and continuation_attempts < c["max_attempts"] and remaining - reserve >= c["min_seconds"]):
        mode = "continuation"
        seconds = min(remaining - reserve, c["max_seconds"])
        turns = c["max_model_turns"]
    return {"recover": True, "mode": mode, "reason": "primary_timeout" if primary["timed_out"] else
            "abnormal_primary" if primary["exit_code"] != 0 or not primary["terminal_ok"] else "delivery_incomplete",
            "seconds": seconds, "max_model_turns": turns, "delivery_gaps": gaps,
            "blocker_scope": blocker.get("scope", "task") if blocker.get("reason") else None}


def landing_prompt():
    return Path(__file__).with_name("recovery.txt").read_text(encoding='utf-8')


def continuation_prompt():
    return Path(__file__).with_name("continuation.txt").read_text(encoding='utf-8')
