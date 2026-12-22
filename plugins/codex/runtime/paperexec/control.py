"""Deterministic control-plane primitives for the paperexec harness.

The module deliberately keeps *facts* separate from model-written prose:

* ``events.jsonl`` is an append-only index of important state changes;
* ``reduce_state`` derives the same compact snapshot for hooks and the CLI;
* context observations record lifecycle metadata and pointers, never delete
  the Claude transcript or experiment artifacts;
* compaction uses a prepare/commit receipt so interrupted compaction is
  visible and recoverable;
* the experiment journal is a small, branch-aware ledger rather than an LLM
  search tree.

All functions are fail-open at Agent-interaction boundaries.  Correctness
gates remain in :mod:`paperexec.validation` and are not weakened here.
"""
from __future__ import annotations

from .portable import file_lock, pid_alive
import hashlib
import json
import os
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


STATE_DIR_NAME = ".reprostate"
STATUS_PROTOCOL_VERSION = 2
STATUS_PROJECTION_SCHEMA = "paperexec.status-projection.v4"
# This list documents the decision-relevant field families represented by the
# material hash.  Exact budget values and high-frequency counts are bucketed
# by ``material_status_projection`` before hashing.
MATERIAL_FIELD_FAMILIES_V1 = (
    "task",
    "delivery.required",
    "delivery.subtasks",
    "execution.active_jobs",
    "execution.runs",
    "verification",
    "errors",
    "blocker",
    "budget.*.bucket",
    "context.*.count_bucket",
    "experiment",
)
MATERIAL_FIELD_FAMILIES_V2 = (
    "task.phase/status/resume",
    "delivery.required/subtasks",
    "execution.active-job lifecycle",
    "execution.run outcomes",
    "verification progression/latest result",
    "package-check state",
    "errors.count bands",
    "blocker",
    "budget.*.bucket",
    "experiment.latest",
)

# Status delivery used to be encoded in one coupled mode such as
# ``delta-stale``. Keep those names as a compatibility surface, but expose
# orthogonal axes so experiments can vary the trigger independently from the
# wire format. In particular this makes ``stale-only + full`` representable.
_LEGACY_STATUS_CONFIGS: dict[str, dict[str, Any]] = {
    "off": {"startup": "off", "material": "off", "stale": "off", "format": "full", "every_tool": False},
    "snapshot": {"startup": "snapshot", "material": "off", "stale": "off", "format": "full", "every_tool": False},
    "delta": {"startup": "snapshot", "material": "projection", "stale": "off", "format": "delta", "every_tool": False},
    "delta-stale": {"startup": "snapshot", "material": "projection", "stale": "legacy", "format": "delta", "every_tool": False},
    "material-full": {"startup": "snapshot", "material": "projection", "stale": "off", "format": "full", "every_tool": False},
    "turn-full": {"startup": "snapshot", "material": "projection", "stale": "off", "format": "full", "every_tool": True},
}


def status_push_configuration() -> dict[str, Any]:
    """Resolve independent status trigger and wire-format axes.

    Explicit axis variables override the legacy aggregate mode. Invalid
    values fall back conservatively to the legacy value rather than silently
    enabling a new injection path. Phase B adds refined material detection and
    adaptive staleness while preserving the phase-A names.
    """

    raw_mode = os.environ.get("PAPEREXEC_STATUS_PUSH_MODE", "").strip().lower()
    raw_mode = {
        "delta_stale": "delta-stale",
        "material_full": "material-full",
        "turn_full": "turn-full",
    }.get(raw_mode, raw_mode)
    if raw_mode not in _LEGACY_STATUS_CONFIGS:
        raw_mode = "delta" if os.environ.get("PAPEREXEC_STATUS_CAPSULE", "0") == "1" else "off"
    result = dict(_LEGACY_STATUS_CONFIGS[raw_mode])
    axis_names = {
        "startup": "PAPEREXEC_STATUS_STARTUP",
        "material": "PAPEREXEC_STATUS_MATERIAL_POLICY",
        "stale": "PAPEREXEC_STATUS_STALE_POLICY",
        "format": "PAPEREXEC_STATUS_PAYLOAD_FORMAT",
    }
    allowed = {
        "startup": {"off", "snapshot"},
        "material": {"off", "projection", "projection-v1", "projection-v2"},
        "stale": {"off", "legacy", "adaptive"},
        "format": {"delta", "full"},
    }
    explicit: list[str] = []
    for key, env_name in axis_names.items():
        if env_name not in os.environ:
            continue
        value = os.environ[env_name].strip().lower()
        if value in allowed[key]:
            if key == "material" and value == "projection-v1":
                value = "projection"
            result[key] = value
            explicit.append(key)
    if "PAPEREXEC_STATUS_EVERY_TOOL" in os.environ:
        result["every_tool"] = os.environ["PAPEREXEC_STATUS_EVERY_TOOL"] == "1"
        explicit.append("every_tool")
    try:
        result["periodic_tools"] = max(0, int(os.environ.get("PAPEREXEC_STATUS_PERIODIC_TOOLS", "0")))
    except ValueError:
        result["periodic_tools"] = 0
    if "PAPEREXEC_STATUS_PERIODIC_TOOLS" in os.environ:
        explicit.append("periodic_tools")
    result["payload_diagnostics"] = os.environ.get("PAPEREXEC_STATUS_PAYLOAD_DIAGNOSTICS", "1") != "0"
    result["session_reminder"] = os.environ.get("PAPEREXEC_STATUS_SESSION_REMINDER", "1") != "0"
    result.update(
        {
            "source": "orthogonal-v1" if explicit else "legacy-mode",
            "legacy_mode": raw_mode,
            "explicit_axes": sorted(explicit),
        }
    )
    result["runtime"] = bool(
        result["material"] != "off"
        or result["stale"] != "off"
        or result["every_tool"]
        or result["periodic_tools"] > 0
    )
    # Stale-only arms still need a private definition of genuine progress.
    # It advances the marker baseline without exposing a material push.
    result["progress_projection"] = (
        result["material"]
        if result["material"] != "off"
        else ("projection-v2" if result["stale"] == "adaptive" else "projection")
    )
    result["enabled"] = bool(result["startup"] != "off" or result["runtime"])
    return result
SIGNIFICANT_EVENTS = frozenset(
    {
        "task_initialized",
        "job_requested",
        "job_started",
        "job_completed",
        "metric_validated",
        "metric_rejected",
        "package_checked",
        "deliverable_written",
        "blocked",
        "budget_crossed",
        "compact_committed",
        "finalize_started",
        "finalize_completed",
    }
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_dir(workspace: Path) -> Path:
    return workspace.resolve() / STATE_DIR_NAME


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    result: list[dict[str, Any]] = []
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            result.append(item)
    return result


def append_event(
    workspace: Path,
    event_type: str,
    *,
    source: str,
    data: dict[str, Any] | None = None,
    trust: str = "observed",
    artifact_ref: str | None = None,
) -> dict[str, Any]:
    """Atomically append an event and assign a monotonic per-task sequence."""

    state_dir = _state_dir(workspace)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "events.jsonl"
    with file_lock(path.with_suffix(".lock")), path.open("a+", encoding="utf-8") as stream:
        stream.seek(0)
        last_seq = 0
        for line in stream:
            try:
                last_seq = max(last_seq, int(json.loads(line).get("seq", 0)))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
        event: dict[str, Any] = {
            "version": 1,
            "seq": last_seq + 1,
            "event_id": uuid.uuid4().hex,
            "time": _now(),
            "type": event_type,
            "source": source,
            "trust": trust,
            "data": data or {},
        }
        if artifact_ref:
            event["artifact_ref"] = artifact_ref
        stream.seek(0, os.SEEK_END)
        stream.write(json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return event


def events(workspace: Path) -> list[dict[str, Any]]:
    return read_jsonl(_state_dir(workspace) / "events.jsonl")


def last_significant_seq(workspace: Path) -> int:
    return max(
        (
            int(item.get("seq", 0) or 0)
            for item in events(workspace)
            if item.get("type") in SIGNIFICANT_EVENTS
        ),
        default=0,
    )


def active_job_observations(workspace: Path) -> list[dict[str, Any]]:
    """Observe generic process and output-heartbeat facts for pending jobs.

    Output size/mtime are kept out of the Agent-facing projection and material
    hash.  Hooks compare consecutive observations to distinguish useful long
    compute from a silent or lost process without injecting every log write.
    """

    result: list[dict[str, Any]] = []
    for path in sorted((_state_dir(workspace) / "runs").glob("run-*/job.json")):
        job = _read_json(path, {})
        if isinstance(job, dict) and job.get("status") == "running":
            pid = int(job.get("pid", 0) or 0)
            exit_ref = job.get("exitcode_file")
            exit_ready = bool(
                isinstance(exit_ref, str) and (workspace / exit_ref).is_file()
            )
            alive = bool(pid and not exit_ready and pid_alive(pid))
            output_bytes = 0
            output_mtime_ns = 0
            for key in ("stdout", "stderr"):
                output_ref = job.get(key)
                if not isinstance(output_ref, str):
                    continue
                try:
                    stat = (workspace / output_ref).stat()
                except OSError:
                    continue
                output_bytes += int(stat.st_size)
                output_mtime_ns = max(output_mtime_ns, int(stat.st_mtime_ns))
            result.append(
                {
                    "run_id": job.get("run_id"),
                    "pid": pid or None,
                    "purpose": job.get("purpose", ""),
                    "resource": job.get("resource", "auto"),
                    "health": (
                        "running"
                        if alive
                        else ("finished_unattached" if exit_ready else "lost")
                    ),
                    "output_bytes": output_bytes,
                    "output_mtime_ns": output_mtime_ns,
                }
            )
    return result


def _active_jobs(workspace: Path) -> list[dict[str, Any]]:
    return [
        {
            key: item.get(key)
            for key in ("run_id", "pid", "purpose", "resource", "health")
        }
        for item in active_job_observations(workspace)
    ]


def progress_state(workspace: Path) -> dict[str, Any]:
    """Generic progress providers; no benchmark-specific file is required."""

    from .validation import required_outputs, task_profile

    state_dir = _state_dir(workspace)
    profile, _ = task_profile(workspace, include_replication=True)
    required = required_outputs(workspace, (), include_replication=True)
    existing = [
        name
        for name in required
        if (workspace / name).is_file() and (workspace / name).stat().st_size > 0
    ]
    runs = read_jsonl(state_dir / "runs.jsonl")
    verifications = read_jsonl(state_dir / "verification.jsonl")
    progress: dict[str, Any] = {
        "provider": "generic",
        "profile": profile,
        "required_outputs": {"done": len(existing), "total": len(required), "missing": [n for n in required if n not in existing]},
        "runs": {"completed": len(runs), "successful": sum(item.get("returncode") == 0 for item in runs)},
        "verifications": {"total": len(verifications), "passed": sum(bool(item.get("passed")) for item in verifications)},
        "active_jobs": len(_active_jobs(workspace)),
    }
    tasks = _read_json(workspace / "tasks.json", None)
    if isinstance(tasks, list) and tasks:
        outputs = _read_json(workspace / "outputs.json", {})
        task_ids = {
            str(item.get("task_id"))
            for item in tasks
            if isinstance(item, dict) and item.get("task_id") is not None
        }

        def has_value(value: Any) -> bool:
            # False and numeric zero are valid scientific results.  Null,
            # blank strings and containers containing no usable leaf are not.
            if value is None:
                return False
            if isinstance(value, str):
                return bool(value.strip())
            if isinstance(value, dict):
                return any(has_value(item) for item in value.values())
            if isinstance(value, (list, tuple)):
                return any(has_value(item) for item in value)
            return True

        delivered = 0
        if isinstance(outputs, dict):
            candidates = (
                (outputs.get(task_id) for task_id in task_ids)
                if task_ids
                else outputs.values()
            )
            delivered = sum(has_value(value) for value in candidates)
        progress["subtasks"] = {"done": delivered, "total": len(tasks)}
        progress["provider"] = "replication_subtasks+generic"
    return progress


def budget_state(workspace: Path) -> dict[str, Any] | None:
    """Return wall/token/GPU/finalization clocks plus generic progress.

    Missing dimensions remain explicitly unavailable.  This is preferable to
    guessing them and lets the same provider work on ReproduceBench (which has
    no ``tasks.json``) and ReplicationBench.
    """

    if os.environ.get("PAPEREXEC_BUDGET_LOOP", "0") != "1":
        return None
    try:
        deadline = float(os.environ.get("REPRO_BUDGET_DEADLINE", ""))
        total = float(os.environ.get("REPRO_BUDGET_SECONDS", ""))
    except ValueError:
        return None
    if total <= 0:
        return None
    remaining = deadline - time.time()
    elapsed = total - remaining
    try:
        reserve = max(0.0, float(os.environ.get("REPRO_FINALIZE_RESERVE_SECONDS", "0")))
    except ValueError:
        reserve = 0.0
    # The runner-injected deadline already ends at the beginning of the
    # separately reserved finalization window; do not subtract it twice.
    usable = remaining
    result: dict[str, Any] = {
        "wall": {
            "total_seconds": round(total, 1),
            "elapsed_seconds": round(elapsed, 1),
            "remaining_seconds": round(remaining, 1),
            "remaining_fraction": round(remaining / total, 3),
            "finalize_reserve_seconds": round(reserve, 1),
            "exploration_seconds": round(max(0.0, usable), 1),
        },
        # Backward-compatible flat fields for archived analysis and callers.
        "total_seconds": round(total, 1),
        "elapsed_seconds": round(elapsed, 1),
        "remaining_seconds": round(remaining, 1),
        "remaining_fraction": round(remaining / total, 3),
        "progress": progress_state(workspace),
    }
    live_usage = _read_json(_state_dir(workspace) / "usage.json", {})
    usage_tokens = live_usage.get("tokens") if isinstance(live_usage, dict) else {}
    observed_token_use = sum(
        int(usage_tokens.get(name, 0) or 0)
        for name in (
            "input_tokens",
            "cache_creation_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        )
    ) if isinstance(usage_tokens, dict) else 0
    run_records = read_jsonl(_state_dir(workspace) / "runs.jsonl")
    observed_gpu_seconds = sum(
        float(item.get("duration_seconds", 0) or 0)
        for item in run_records
        if item.get("resource") == "gpu"
        or "CUDA_VISIBLE_DEVICES" in str(item.get("command_display", ""))
    )
    for name, used_name, key, observed in (
        ("REPRO_TOKEN_BUDGET", "REPRO_TOKEN_USED", "tokens", observed_token_use),
        ("REPRO_GPU_SECOND_BUDGET", "REPRO_GPU_SECONDS_USED", "gpu_seconds", observed_gpu_seconds),
    ):
        try:
            limit = float(os.environ.get(name, ""))
            used = float(os.environ.get(used_name, str(observed)))
        except ValueError:
            limit = 0.0
            used = 0.0
        result[key] = (
            {"limit": round(limit, 1), "used": round(used, 1), "remaining": round(limit - used, 1)}
            if limit > 0
            else {"limit": None, "used": round(used, 1), "remaining": None}
        )

    progress = result["progress"]
    directive: str | None = None
    reasons: list[str] = []
    subtasks = progress.get("subtasks")
    if isinstance(subtasks, dict) and subtasks.get("total", 0) > subtasks.get("done", 0):
        delivered = int(subtasks.get("done", 0))
        if delivered == 0 and remaining < 0.2 * total:
            directive, reasons = "finalize", ["under_20_percent_wall_with_no_subtask_delivered"]
        elif delivered:
            average = elapsed / delivered
            if remaining < 1.5 * average:
                directive, reasons = "finalize", ["remaining_below_1_5x_average_delivered_subtask"]
    missing = progress["required_outputs"]["missing"]
    if usable <= 0 or (not isinstance(subtasks, dict) and remaining < 60.0 and missing):
        directive = "finalize"
        reasons.append("finalize_reserve_reached_or_delivery_missing_near_deadline")
    if os.environ.get("PAPEREXEC_BUDGET_POLICY", "1") != "1":
        result["policy"] = {"action": "observe", "reasons": [], "hard": False}
    elif directive:
        result["budget_directive"] = "wrap_up"  # compatibility
        result["policy"] = {"action": directive, "reasons": reasons, "hard": False}
    else:
        result["policy"] = {"action": "continue", "reasons": [], "hard": False}
    if os.environ.get("PAPEREXEC_BUDGET_DESIGN", "off") in {"facts-v1", "decision-v1"}:
        from .module_screen import budget_advice, budget_facts
        result["planning"] = budget_facts(workspace, result["wall"])
        if os.environ.get("PAPEREXEC_BUDGET_DESIGN") == "decision-v1":
            result["advice"] = budget_advice(result["planning"], result["wall"])
    return result


def reduce_state(workspace: Path, *, include_budget: bool = True) -> dict[str, Any]:
    """Derive a compact snapshot from durable ledgers and events."""

    state_dir = _state_dir(workspace)
    legacy = _read_json(state_dir / "state.json", {})
    all_events = events(workspace)
    event_counts = Counter(str(item.get("type", "unknown")) for item in all_events)
    runs = read_jsonl(state_dir / "runs.jsonl")
    verifications = read_jsonl(state_dir / "verification.jsonl")
    contexts = read_jsonl(state_dir / "context" / "objects.jsonl")
    journal = read_jsonl(state_dir / "experiment-journal.jsonl")
    package_events = [item for item in all_events if item.get("type") == "package_checked"]
    latest_run = runs[-1] if runs else None
    latest_verification = verifications[-1] if verifications else None
    snapshot: dict[str, Any] = {
        "version": 1,
        "generated_at": _now(),
        "event_seq": max((int(item.get("seq", 0) or 0) for item in all_events), default=0),
        "phase": legacy.get("phase", "contract"),
        "resume_phase": legacy.get("resume_phase"),
        "status": legacy.get("status", "in_progress"),
        "active_jobs": _active_jobs(workspace),
        "runs": {
            "total": len(runs),
            "successful": sum(item.get("returncode") == 0 for item in runs),
            "latest": latest_run,
        },
        "verification": {
            "total": len(verifications),
            "passed": sum(bool(item.get("passed")) for item in verifications),
            "latest": latest_verification,
        },
        "package": package_events[-1].get("data") if package_events else None,
        "errors": {
            "unchanged": int(legacy.get("unchanged_error_count", 0) or 0),
            "stale_runs": int(legacy.get("stale_count", 0) or 0),
            "pivot": legacy.get("pivot_directive"),
        },
        "blocker": legacy.get("blocked_reason"),
        "progress": progress_state(workspace),
        "context": {
            "observations": len(contexts),
            "large_payloads": sum(bool(item.get("large")) for item in contexts),
            "superseded_windows": sum(bool(item.get("supersedes")) for item in contexts),
            "archived_bytes": sum(int(item.get("chars", 0) or 0) for item in contexts if item.get("archive_ref")),
        },
        "journal": {"entries": len(journal), "latest": journal[-1] if journal else None},
        "event_counts": dict(event_counts),
    }
    if include_budget:
        budget = budget_state(workspace)
        if budget is not None:
            snapshot["budget"] = budget
    if os.environ.get("PAPEREXEC_JOURNAL_RETRIEVAL", "off") == "related-v1":
        from .module_screen import journal_memory
        snapshot["experiment_memory"] = journal_memory(workspace)
    return snapshot


def _budget_bucket(fraction: float) -> str:
    if fraction <= 0:
        return "expired"
    if fraction <= 0.1:
        return "critical"
    if fraction <= 0.2:
        return "low"
    if fraction <= 0.5:
        return "constrained"
    return "ample"


def _compact_budget(value: dict[str, Any]) -> dict[str, Any]:
    """Project the verbose compatibility budget into Agent-facing facts."""

    result: dict[str, Any] = {}
    wall = value.get("wall")
    if isinstance(wall, dict):
        fraction = float(wall.get("remaining_fraction", 0) or 0)
        result["wall"] = {
            "remaining_min": round(float(wall.get("remaining_seconds", 0) or 0) / 60, 1),
            "total_min": round(float(wall.get("total_seconds", 0) or 0) / 60, 1),
            "reserve_min": round(float(wall.get("finalize_reserve_seconds", 0) or 0) / 60, 1),
            "bucket": _budget_bucket(fraction),
        }
    for name in ("tokens", "gpu_seconds"):
        dimension = value.get(name)
        if not isinstance(dimension, dict) or dimension.get("limit") is None:
            continue
        limit = float(dimension.get("limit", 0) or 0)
        remaining = float(dimension.get("remaining", 0) or 0)
        result[name] = {
            "used": round(float(dimension.get("used", 0) or 0), 1),
            "limit": round(limit, 1),
            "bucket": _budget_bucket(remaining / limit if limit else 0),
        }
    if os.environ.get("PAPEREXEC_BUDGET_POLICY", "0") == "1":
        policy = value.get("policy")
        if isinstance(policy, dict):
            result["policy"] = {
                "action": policy.get("action"),
                "reasons": policy.get("reasons", []),
                "hard": bool(policy.get("hard", False)),
            }
    for key in ("planning", "advice"):
        if key in value:
            result[key] = value[key]
    return result


def _latest_experiment(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    selected = {
        key: value.get(key)
        for key in (
            "run_id",
            "parent_run",
            "stage",
            "hypothesis",
            "stop_condition",
            "metric",
            "outcome",
            "decision",
        )
        if value.get(key) not in (None, "", [], {})
    }
    return selected or None


def _projection_from_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build the small, stable Agent-facing projection from reducer output."""

    progress = snapshot["progress"]
    required = progress["required_outputs"]
    delivery: dict[str, Any] = {
        "required": {
            "present": required.get("done", 0),
            "total": required.get("total", 0),
            "missing": required.get("missing", []),
        }
    }
    if "subtasks" in progress:
        subtasks = progress["subtasks"]
        delivery["subtasks"] = {
            "reported": subtasks.get("done", 0),
            "total": subtasks.get("total", 0),
        }
    verifications = progress["verifications"]
    run_summary = snapshot.get("runs", {})
    latest_run = run_summary.get("latest") if isinstance(run_summary, dict) else None
    latest_verification = snapshot.get("verification", {}).get("latest")
    execution_runs = {
        "completed": progress["runs"].get("completed", 0),
        "successful": progress["runs"].get("successful", 0),
    }
    execution_runs["failed"] = max(
        0, execution_runs["completed"] - execution_runs["successful"]
    )
    if isinstance(latest_run, dict):
        execution_runs["latest"] = {
            key: latest_run.get(key)
            for key in ("run_id", "returncode", "timed_out", "error_type")
            if latest_run.get(key) not in (None, "")
        }
    projection: dict[str, Any] = {
        "task": {"phase": snapshot["phase"], "status": snapshot["status"]},
        "delivery": delivery,
        "execution": {
            "active_jobs": snapshot["active_jobs"],
            "runs": execution_runs,
        },
        # These are harness-recorded self-checks, not an external correctness
        # verdict.  The name deliberately avoids implying benchmark success.
        "verification": {
            "total": verifications.get("total", 0),
            "self_checks_passed": verifications.get("passed", 0),
            "self_checks_failed": max(
                0,
                int(verifications.get("total", 0) or 0)
                - int(verifications.get("passed", 0) or 0),
            ),
        },
        "provenance": {
            "source": "filesystem+durable-ledgers",
            "trust": {
                "observed": ["delivery", "execution"],
                "derived": ["task", "verification", "errors", "budget", "context"],
                "agent_asserted": ["blocker", "experiment"],
            },
        },
    }
    if isinstance(latest_verification, dict):
        projection["verification"]["latest"] = {
            key: latest_verification.get(key)
            for key in ("claim_id", "kind", "passed")
            if latest_verification.get(key) not in (None, "")
        }
    package = snapshot.get("package")
    if isinstance(package, dict):
        projection["package"] = {
            key: package.get(key)
            for key in ("passed", "blocked", "resume_phase")
            if package.get(key) is not None
        }
    if snapshot.get("resume_phase"):
        projection["task"]["resume"] = snapshot["resume_phase"]
    errors = {
        key: value
        for key, value in {
            "unchanged": snapshot["errors"].get("unchanged", 0),
            "stale_runs": snapshot["errors"].get("stale_runs", 0),
        }.items()
        if value
    }
    if errors:
        projection["errors"] = errors
    if snapshot.get("blocker"):
        projection["blocker"] = snapshot["blocker"]
    if snapshot.get("budget"):
        compact_budget = _compact_budget(snapshot["budget"])
        if compact_budget:
            projection["budget"] = compact_budget
    context = snapshot.get("context", {})
    if isinstance(context, dict) and any(context.values()):
        projection["context"] = {key: value for key, value in context.items() if value}
    if os.environ.get("PAPEREXEC_JOURNAL_EXPOSE", "0") == "1":
        latest = _latest_experiment(snapshot.get("journal", {}).get("latest"))
        if latest:
            projection["experiment"] = latest
        if snapshot.get("experiment_memory"):
            projection["experiment_memory"] = snapshot["experiment_memory"]
    return projection


def status_projection(workspace: Path) -> dict[str, Any]:
    """Return the current status protocol projection without volatile metadata."""

    return _projection_from_snapshot(reduce_state(workspace))


def _count_bucket(value: Any) -> str:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return "unknown"
    if number <= 0:
        return "0"
    if number == 1:
        return "1"
    if number == 2:
        return "2"
    if number <= 5:
        return "3-5"
    if number <= 12:
        return "6-12"
    return "13+"


def material_status_projection(
    projection: dict[str, Any], *, policy: str = "projection"
) -> dict[str, Any]:
    """Return a deterministic progress view for the selected detector.

    ``projection`` retains the phase-A behavior. ``projection-v2`` excludes
    context accounting and presentation-only provenance, normalizes active
    jobs, and keeps only durable execution/verification/package transitions.
    It is deliberately domain-neutral: benchmark-specific stage names and
    guessed semantic progress never enter the detector.
    """

    material = json.loads(json.dumps(projection, sort_keys=True))
    budget = material.get("budget")
    if isinstance(budget, dict) and "planning" in budget:
        from .module_screen import budget_material
        material["budget"] = budget_material(budget)
        budget = material["budget"]
    if isinstance(budget, dict):
        for name in ("wall", "tokens", "gpu_seconds"):
            dimension = budget.get(name)
            if isinstance(dimension, dict):
                budget[name] = {"bucket": dimension.get("bucket")}
    context = material.get("context")
    if isinstance(context, dict):
        material["context"] = {key: _count_bucket(value) for key, value in context.items()}
    errors = material.get("errors")
    if isinstance(errors, dict):
        material["errors"] = {key: _count_bucket(value) for key, value in errors.items()}
    if policy == "projection-v2":
        material.pop("context", None)
        material.pop("provenance", None)
        execution = material.get("execution")
        if isinstance(execution, dict):
            jobs = execution.get("active_jobs")
            if isinstance(jobs, list):
                execution["active_jobs"] = sorted(
                    (
                        {
                            key: job.get(key)
                            for key in ("run_id", "resource", "health")
                            if job.get(key) not in (None, "")
                        }
                        for job in jobs
                        if isinstance(job, dict)
                    ),
                    key=lambda item: (str(item.get("run_id", "")), str(item.get("resource", ""))),
                )
    return material


def status_projection_hash(
    projection: dict[str, Any],
    *,
    material: bool = False,
    material_policy: str = "projection",
) -> str:
    value = (
        material_status_projection(projection, policy=material_policy)
        if material
        else projection
    )
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _material_field_digest(policy: str = "projection") -> str:
    families = (
        MATERIAL_FIELD_FAMILIES_V2
        if policy == "projection-v2"
        else MATERIAL_FIELD_FAMILIES_V1
    )
    raw = json.dumps(families, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _status_mode_metadata() -> str:
    config = status_push_configuration()
    return config["legacy_mode"] if config["source"] == "legacy-mode" else "orthogonal-v1"


def _metadata_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _pointer_part(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def status_delta(
    previous: dict[str, Any], current: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Return a deterministic JSON-pointer field delta and tombstones."""

    changed: dict[str, Any] = {}
    removed: list[str] = []

    def walk(old: Any, new: Any, path: str) -> None:
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() - new.keys()):
                removed.append(f"{path}/{_pointer_part(str(key))}")
            for key in sorted(new):
                child = f"{path}/{_pointer_part(str(key))}"
                if key not in old:
                    changed[child] = new[key]
                else:
                    walk(old[key], new[key], child)
            return
        if old != new:
            changed[path or "/"] = new

    walk(previous, current, "")
    return changed, removed


def apply_status_delta(
    previous: dict[str, Any], changed: dict[str, Any], removed: list[str]
) -> dict[str, Any]:
    """Apply a status delta; used by recovery checks and protocol tests."""

    result = json.loads(json.dumps(previous, sort_keys=True))

    def parts(pointer: str) -> list[str]:
        if pointer == "/":
            return []
        return [item.replace("~1", "/").replace("~0", "~") for item in pointer.lstrip("/").split("/")]

    for pointer in sorted(removed, key=lambda value: value.count("/"), reverse=True):
        keys = parts(pointer)
        target = result
        for key in keys[:-1]:
            target = target.get(key, {}) if isinstance(target, dict) else {}
        if keys and isinstance(target, dict):
            target.pop(keys[-1], None)
    for pointer, value in sorted(changed.items()):
        keys = parts(pointer)
        if not keys:
            result = value
            continue
        target = result
        for key in keys[:-1]:
            child = target.get(key)
            if not isinstance(child, dict):
                child = {}
                target[key] = child
            target = child
        target[keys[-1]] = value
    return result


def prepare_status_update(
    workspace: Path,
    *,
    kind: str = "snapshot",
    previous: dict[str, Any] | None = None,
    staleness: dict[str, Any] | None = None,
    material_policy: str | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Render a snapshot or a reconstructable true field-level delta."""

    snapshot = reduce_state(workspace)
    projection = _projection_from_snapshot(snapshot)
    effective_config = status_push_configuration()
    material_policy = material_policy or str(effective_config["progress_projection"])
    current_hash = status_projection_hash(projection)
    material_hash = status_projection_hash(
        projection, material=True, material_policy=material_policy
    )
    payload: dict[str, Any] = {
        "v": STATUS_PROTOCOL_VERSION,
        "schema": STATUS_PROJECTION_SCHEMA,
        "kind": kind,
        "seq": snapshot["event_seq"],
        "hash": current_hash,
    }
    base_hash: str | None = None
    if kind == "delta" and isinstance(previous, dict):
        base_hash = status_projection_hash(previous)
        changed, removed = status_delta(previous, projection)
        payload.update({"base_hash": base_hash, "changed": changed})
        if removed:
            payload["removed"] = removed
    else:
        payload["kind"] = kind if kind in {"snapshot", "recovery"} else "snapshot"
        payload["state"] = projection
    if staleness and effective_config["payload_diagnostics"]:
        payload["staleness"] = staleness
    text = (
        '<agent_status source="paperexec-deterministic-reducer" trust="mixed">\n'
        + json.dumps(payload, sort_keys=True, separators=(",", ":"))
        + "\n</agent_status>"
    )
    metadata = {
        "protocol_version": STATUS_PROTOCOL_VERSION,
        "projection_schema": STATUS_PROJECTION_SCHEMA,
        "material_policy": material_policy,
        "material_fields_digest": _material_field_digest(material_policy),
        "status_mode": _status_mode_metadata(),
        "status_config": effective_config,
        "stale_thresholds": {
            "tool_calls": _metadata_int("PAPEREXEC_STATUS_STALE_TOOL_CALLS", 12),
            "seconds": _metadata_int("PAPEREXEC_STATUS_STALE_SECONDS", 600),
            "repeated_errors": _metadata_int(
                "PAPEREXEC_STATUS_REPEAT_ERROR_THRESHOLD", 3
            ),
            "repeated_tools": _metadata_int(
                "PAPEREXEC_STATUS_REPEAT_TOOL_THRESHOLD", 4
            ),
            "cooldown_calls": _metadata_int(
                "PAPEREXEC_STATUS_STALE_COOLDOWN_CALLS", 8
            ),
            "cooldown_seconds": _metadata_int(
                "PAPEREXEC_STATUS_STALE_COOLDOWN_SECONDS", 300
            ),
            "max_pushes_per_episode": _metadata_int(
                "PAPEREXEC_STATUS_STALE_MAX_PUSHES", 2
            ),
        },
        "image_digest": os.environ.get("REPRO_AGENT_IMAGE_DIGEST"),
        "kind": payload["kind"],
        "covered_seq": snapshot["event_seq"],
        "base_hash": base_hash,
        "projection_hash": current_hash,
        "material_hash": material_hash,
        "bytes": len(text.encode("utf-8")),
        "changed_fields": sorted(payload.get("changed", {})),
        "removed_fields": payload.get("removed", []),
    }
    if staleness:
        metadata["staleness"] = staleness
    return text, projection, metadata


def build_status_capsule(workspace: Path, *, kind: str = "snapshot") -> str:
    """Backward-compatible snapshot renderer used by CLI/tests."""

    text, _, _ = prepare_status_update(workspace, kind=kind)
    return text


def record_status_push(
    workspace: Path,
    *,
    reason: str,
    hook: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Persist an emission receipt without treating it as task progress."""

    receipt = {
        "version": 1,
        "emitted_at": _now(),
        "reason": reason,
        "hook": hook,
        "delivery": "hook_stdout_emitted",
        **metadata,
    }
    path = _state_dir(workspace) / "status-pushes.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")), path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    append_event(
        workspace,
        "capsule_pushed",
        source=f"hook:{hook}",
        data={
            key: receipt.get(key)
            for key in (
                "reason",
                "protocol_version",
                "projection_schema",
                "material_fields_digest",
                "status_mode",
                "status_config",
                "stale_thresholds",
                "image_digest",
                "kind",
                "covered_seq",
                "base_hash",
                "projection_hash",
                "material_hash",
                "bytes",
                "changed_fields",
                "removed_fields",
                "tool_calls_observed",
                "hook_compute_ms",
                "material_changes_observed",
                "pushes_emitted",
            )
        },
    )
    return receipt


def build_episode_summary(workspace: Path) -> dict[str, Any]:
    """Deterministic old-episode memory used alongside Claude's recent tail.

    It intentionally summarizes only facts that code can recover exactly.
    Scientific rationale stays in the agent-authored experiment journal and
    is quoted rather than regenerated by a weaker summarizer.
    """

    state_dir = _state_dir(workspace)
    runs = read_jsonl(state_dir / "runs.jsonl")
    journal = read_jsonl(state_dir / "experiment-journal.jsonl")
    verification = read_jsonl(state_dir / "verification.jsonl")
    failed = [
        {
            "run_id": item.get("run_id"),
            "error_type": item.get("error_type"),
            "error_signature": item.get("error_signature"),
        }
        for item in runs
        if item.get("returncode") not in (None, 0)
    ]
    return {
        "schema": "paperexec.episode-summary.v1",
        "generated_at": _now(),
        "event_seq": last_significant_seq(workspace),
        "progress": progress_state(workspace),
        "experiment_branches": journal[-12:],
        "recent_failures": failed[-8:],
        "verified_claims": [
            {
                "claim_id": item.get("claim_id"),
                "passed": item.get("passed"),
                "details": item.get("details"),
            }
            for item in verification[-12:]
        ],
        "retrieval": {
            "runs": ".reprostate/runs.jsonl",
            "journal": ".reprostate/experiment-journal.jsonl",
            "verification": ".reprostate/verification.jsonl",
            "raw_context": "Claude transcript and .reprostate/context/archive/",
        },
    }


def record_journal(
    workspace: Path,
    *,
    run_id: str,
    stage: str,
    hypothesis: str = "",
    parent_run: str = "",
    stop_condition: str = "",
    decision: str = "",
    metric: Any = None,
    outcome: dict[str, Any] | None = None,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record = {
        "recorded_at": _now(),
        "run_id": run_id,
        "parent_run": parent_run or None,
        "stage": stage,
        "hypothesis": hypothesis,
        "stop_condition": stop_condition,
        "decision": decision,
        "metric": metric,
        "outcome": outcome,
    }
    if os.environ.get("PAPEREXEC_EXPERIMENT_JOURNAL", "1") != "1":
        return record
    if os.environ.get("PAPEREXEC_JOURNAL_RETRIEVAL", "off") == "related-v1":
        from .module_screen import enrich_journal
        record = enrich_journal(workspace, record, execution=execution)
    path = _state_dir(workspace) / "experiment-journal.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def _tool_result_text(payload: dict[str, Any]) -> str:
    value = payload.get("tool_response", payload.get("tool_result", ""))
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True)
    except TypeError:
        return repr(value)


def observe_context(workspace: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Register a tool payload and archive only unusually large results.

    This is ingress accounting, not retroactive transcript mutation.  The
    latest-window relation is later consumed by replay/experimental clearing.
    """

    if os.environ.get("PAPEREXEC_CONTEXT_TRACKING", "0") != "1":
        return None
    tool = str(payload.get("tool_name", payload.get("tool", "unknown")))
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    path_value = tool_input.get("file_path") or tool_input.get("path")
    key = f"file:{path_value}" if isinstance(path_value, str) else f"tool:{tool}"
    text = _tool_result_text(payload)
    chars = len(text)
    try:
        threshold = max(1024, int(os.environ.get("PAPEREXEC_CONTEXT_ARCHIVE_CHARS", "12000")))
    except ValueError:
        threshold = 12000
    registry = _state_dir(workspace) / "context" / "objects.jsonl"
    previous = next((x for x in reversed(read_jsonl(registry)) if x.get("key") == key and x.get("active", True)), None)
    object_id = uuid.uuid4().hex
    archive_ref: str | None = None
    transcript_pointer = payload.get("transcript_path")
    duplicate_archive = os.environ.get("PAPEREXEC_CONTEXT_DUPLICATE_ARCHIVE", "0") == "1"
    if chars >= threshold and (not isinstance(transcript_pointer, str) or duplicate_archive):
        archive = _state_dir(workspace) / "context" / "archive" / f"{object_id}.txt"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(text, encoding="utf-8", errors="replace")
        archive_ref = archive.relative_to(workspace).as_posix()
    record: dict[str, Any] = {
        "id": object_id,
        "observed_at": _now(),
        "tool": tool,
        "key": key,
        "chars": chars,
        "large": chars >= threshold,
        "active": True,
        "archive_ref": archive_ref,
        "transcript_path": transcript_pointer,
    }
    if previous:
        record["supersedes"] = previous.get("id")
    registry.parent.mkdir(parents=True, exist_ok=True)
    with registry.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, sort_keys=True) + "\n")
    if archive_ref:
        append_event(
            workspace,
            "context_payload_archived",
            source="hook:PostToolUse",
            data={"tool": tool, "key": key, "chars": chars, "supersedes": record.get("supersedes")},
            artifact_ref=archive_ref,
        )
    return record


def prepare_compaction(workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    receipt_id = f"compact-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    transcript = payload.get("transcript_path")
    transcript_meta: dict[str, Any] = {"path": transcript}
    if isinstance(transcript, str):
        path = Path(transcript)
        try:
            raw = path.read_bytes()
            transcript_meta.update({"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        except OSError:
            transcript_meta["unavailable"] = True
    receipt = {
        "version": 1,
        "receipt_id": receipt_id,
        "status": "pending",
        "prepared_at": _now(),
        "trigger": payload.get("trigger"),
        "event_seq": last_significant_seq(workspace),
        "transcript": transcript_meta,
        "snapshot": reduce_state(workspace),
    }
    if os.environ.get("PAPEREXEC_EPISODE_SUMMARY", "0") == "1":
        receipt["episode_summary"] = build_episode_summary(workspace)
    path = _state_dir(workspace) / "compaction" / f"{receipt_id}.json"
    _write_json(path, receipt)
    append_event(
        workspace,
        "compact_prepared",
        source="hook:PreCompact",
        data={"receipt_id": receipt_id, "trigger": payload.get("trigger")},
        artifact_ref=path.relative_to(workspace).as_posix(),
    )
    return receipt


def commit_compaction(workspace: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
    receipts = sorted((_state_dir(workspace) / "compaction").glob("compact-*.json"))
    pending: tuple[Path, dict[str, Any]] | None = None
    for path in reversed(receipts):
        value = _read_json(path, {})
        if isinstance(value, dict) and value.get("status") == "pending":
            pending = path, value
            break
    if pending is None:
        return None
    path, receipt = pending
    receipt["status"] = "committed"
    receipt["committed_at"] = _now()
    receipt["resume_source"] = payload.get("source")
    receipt["post_event_seq"] = last_significant_seq(workspace)
    # Claude Code does not expose a stable PostCompact summary field in the
    # supported hook contract. Record that fact instead of fabricating one.
    receipt["summary_capture"] = "not_exposed_by_hook_api"
    _write_json(path, receipt)
    append_event(
        workspace,
        "compact_committed",
        source="hook:SessionStart",
        data={"receipt_id": receipt.get("receipt_id"), "source": payload.get("source")},
        artifact_ref=path.relative_to(workspace).as_posix(),
    )
    return receipt
