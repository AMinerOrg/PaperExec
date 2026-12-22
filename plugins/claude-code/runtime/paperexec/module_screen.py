"""Opt-in, deterministic Budget and Journal candidates for module screening.

No model calls, task-name heuristics, scheduler changes, or hard action gates.
Unobserved scientific progress and metric comparability remain unknown.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import time


def configuration() -> dict:
    return {
        "version": "module-screen.v1",
        "budget": os.environ.get("PAPEREXEC_BUDGET_DESIGN", "off"),
        "journal": os.environ.get("PAPEREXEC_JOURNAL_RETRIEVAL", "off"),
        "context": os.environ.get("PAPEREXEC_CONTEXT_CLEARING", "off"),
        "context_keep": int(os.environ.get("PAPEREXEC_CONTEXT_KEEP_TOOL_RESULTS", "8")),
        "context_batch_chars": int(os.environ.get("PAPEREXEC_CONTEXT_CLEAR_AT_LEAST_CHARS", "16384")),
        "context_min_result_chars": 512,
    }


def read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def records(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    result = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            result.append(item)
    return result


def inside(workspace: Path, name: str) -> Path:
    path = (workspace / name).resolve()
    if not path.is_relative_to(workspace.resolve()):
        raise ValueError("artifact must be inside the workspace")
    return path


def tail(path: Path, size: int = 32768) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - size))
            return stream.read(size).decode("utf-8", "replace")
    except OSError:
        return ""


def _epoch_seconds(value) -> float | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError):
        return None


def progress_from_log(text: str, command: list[str]) -> dict | None:
    """Only explicit units/counts; never infer progress from growing log bytes."""
    matches = list(re.finditer(
        r"\b(epoch|iter(?:ation)?|step)s?\s*[:=#]?\s*\[?\s*(\d+)\s*/\s*(\d+)",
        text, re.I,
    ))
    if matches:
        match = matches[-1]
        unit, done, total = match.group(1).lower(), int(match.group(2)), int(match.group(3))
    else:
        # A declared command-line total can resolve logs like 'Epoch 12 loss=...'.
        args = list(command)
        if len(args) >= 3 and args[0] in {"bash", "sh"} and args[1] in {"-c", "-lc"}:
            try:
                args = shlex.split(args[2])
            except ValueError:
                return None
        totals = {}
        for index, value in enumerate(args):
            pair = value.split("=", 1)
            key = pair[0]
            if key in {"--epochs", "--iters", "--iterations", "--steps", "--max-steps", "--max_steps"}:
                number = pair[1] if len(pair) == 2 else args[index + 1] if index + 1 < len(args) else ""
                if number.isdigit():
                    totals["epoch" if key == "--epochs" else "iter" if "iter" in key else "step"] = int(number)
        matches = list(re.finditer(r"\b(epoch|iter(?:ation)?|step)s?\s*[:=#]?\s*(\d+)\b", text, re.I))
        if not matches:
            return None
        match = matches[-1]
        unit, done = match.group(1).lower(), int(match.group(2))
        total = totals.get("iter" if unit.startswith("iter") else unit, 0)
    if total <= 0 or done < 0 or done > total:
        return None
    return {"unit": "iter" if unit.startswith("iter") else unit, "observed": done, "total": total}


def budget_facts(workspace: Path, wall: dict) -> dict:
    from .control import active_job_observations

    now = time.time()
    state_dir = workspace / ".reprostate"
    jobs = []
    for observation in active_job_observations(workspace):
        run_id = observation["run_id"]
        job = read(state_dir / "runs" / run_id / "job.json", {})
        log_ref = job.get("stdout")
        progress = None
        elapsed = None
        eta = None
        if isinstance(log_ref, str):
            try:
                path = inside(workspace, log_ref)
                progress = progress_from_log(tail(path), job.get("command", []))
                started = _epoch_seconds(job.get("started_at"))
                # Use last log write, not now: silent jobs must not inflate progress.
                if started is not None and path.is_file():
                    elapsed = max(0.0, min(now, path.stat().st_mtime) - started)
                if progress and progress["observed"] >= 2 and elapsed and elapsed > 0:
                    estimate = elapsed / progress["observed"] * (progress["total"] - progress["observed"])
                    eta = [round(estimate * .5, 1), round(estimate * 1.5, 1)]
            except (OSError, ValueError):
                pass
        remaining = max(0.0, float(wall["remaining_seconds"]))
        feasibility = "unknown" if eta is None else "fits" if eta[1] <= remaining else "exceeds" if eta[0] > remaining else "uncertain"
        jobs.append({
            "run_id": run_id, "health": observation["health"], "resource": job.get("resource", "auto"),
            "progress": progress, "progress_source": log_ref if progress else None,
            "eta_seconds_range": eta, "fits_primary_window": feasibility,
        })
    usage = read(state_dir / "usage.json", {}).get("tokens", {})
    token_fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens", "reasoning_output_tokens")
    observed_usage = {key: int(usage.get(key, 0) or 0) for key in token_fields}
    observed_usage["total_tokens"] = sum(observed_usage.values())
    runs = records(state_dir / "runs.jsonl")
    recent_errors = [r.get("error_signature") for r in runs[-3:] if r.get("returncode") not in (None, 0)]
    same_error = len(recent_errors) >= 2 and bool(recent_errors[-1]) and recent_errors[-1] == recent_errors[-2]
    metric = read(workspace / "metric.json", {})
    value = metric.get("value") if isinstance(metric, dict) else None
    candidate = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return {
        "jobs": jobs, "observed_usage": observed_usage,
        "repeated_failure": same_error, "candidate_metric_exists": candidate,
        "eta_method": "elapsed_per_observed_unit_x_remaining; 0.5x..1.5x heuristic range, not confidence bounds; startup/eval included; unknown without explicit progress",
        "coverage": "registered jobs only; file presence does not establish final training or scientific correctness",
    }


def budget_advice(facts: dict, wall: dict) -> dict:
    jobs = facts["jobs"]
    if any(j["health"] != "running" for j in jobs):
        action, reason = "inspect_or_attach", "A registered job is lost or has an uncollected exit. Inspect its log/exit before restarting."
    elif any(j["fits_primary_window"] == "exceeds" for j in jobs):
        action, reason = "review_feasibility", "Observed throughput suggests unfinished work exceeds the primary window. Check lawful implementation efficiencies and preserve verification time; do not silently shorten the paper protocol."
    elif jobs:
        action, reason = "wait_in_session", "A registered job is active. Follow the bounded wait command in its run receipt when needed. End-turn does not promise a later harness wake-up."
    elif facts["repeated_failure"]:
        action, reason = "diagnose_before_retry", "Recent runs repeat an error. Identify changed evidence or a testable correction before another costly run."
    elif facts["candidate_metric_exists"] and float(wall["remaining_fraction"]) <= .2:
        action, reason = "verify_and_package", "A candidate metric exists and the primary budget is low. Check its run/stage and package actual evidence; an intermediate metric is not full reproduction."
    else:
        action, reason = "estimate_before_launch", "Use a small validity/throughput check before committing to an expensive new experiment; reserve time for the required final evaluation."
    return {"action": action, "reason": reason, "hard": False}


def budget_material(value: dict) -> dict:
    """Same trigger facts in B-facts/B-decision; exclude advice and ticking totals."""
    result = {key: {"bucket": value[key].get("bucket")} for key in ("wall", "tokens", "gpu_seconds") if isinstance(value.get(key), dict)}
    facts = value.get("planning", {})
    jobs = []
    for job in facts.get("jobs", []):
        progress = job.get("progress")
        fraction = progress["observed"] / progress["total"] if progress else None
        band = sum(fraction >= boundary for boundary in (.25, .5, .75, .9, 1.)) if fraction is not None else None
        jobs.append({"run_id": job["run_id"], "health": job["health"], "progress_band": band, "fits_primary_window": job["fits_primary_window"]})
    result["planning"] = {"jobs": jobs, "repeated_failure": facts.get("repeated_failure"), "candidate_metric_exists": facts.get("candidate_metric_exists")}
    return result


def enrich_journal(workspace: Path, record: dict, execution: dict | None = None) -> dict:
    run_id = record["run_id"]
    folder = workspace / ".reprostate/runs" / run_id
    source = execution or read(folder / "manifest.json", {}) or read(folder / "job.json", {})
    if not source:
        source = next((r for r in reversed(records(workspace / ".reprostate/runs.jsonl")) if r.get("run_id") == run_id), {})
    command = source.get("command", [])
    files = {}
    # Bounded script/config identity, not recursive dataset/checkpoint hashing.
    script_args = list(command) if isinstance(command, list) else []
    if len(script_args) >= 3 and script_args[0] in {"bash", "sh"} and script_args[1] in {"-c", "-lc"}:
        try:
            script_args = shlex.split(script_args[2])
        except ValueError:
            script_args = []
    for name in script_args:
        if isinstance(name, str) and Path(name).suffix in {".py", ".sh", ".yaml", ".yml", ".json", ".toml"}:
            try:
                path = inside(workspace, name)
                if path.is_file() and path.stat().st_size <= 1_000_000:
                    files[path.relative_to(workspace.resolve()).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            except (OSError, ValueError):
                pass
        if len(files) >= 8:
            break
    started = next((r for r in reversed(records(workspace / ".reprostate/experiment-journal.jsonl")) if r.get("run_id") == run_id and r.get("stage") == "started"), {})
    record.update({
        "command_sha256": hashlib.sha256(json.dumps(command, sort_keys=True).encode()).hexdigest() if command else None,
        "code_at_observation": files, "code_at_launch": started.get("code_at_observation", files),
        "error_signature": source.get("error_signature", ""),
        "evidence": {k: source.get(k) for k in ("stdout", "stderr", "artifacts") if source.get(k)},
        "trust": "execution ledger plus agent-authored hypothesis; not independent scientific verification",
    })
    if record.get("stage") == "completed":
        for artifact in source.get("artifacts", []):
            if not isinstance(artifact, dict) or Path(str(artifact.get("path", ""))).name != "metric.json":
                continue
            try:
                path = inside(workspace, artifact["path"])
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                metric = json.loads(raw)
                value = metric.get("value") if isinstance(metric, dict) else None
                if (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
                        or (artifact.get("sha256") and artifact["sha256"] != digest)):
                    continue
                record["metric"] = {key: metric.get(key) for key in ("task", "metric", "value")}
                record["metric"].update(source=artifact["path"], sha256=digest, trust="agent_reported_run_artifact")
            except (OSError, ValueError, KeyError):
                continue
    return record


def journal_memory(workspace: Path, query: str = "", limit: int = 3) -> dict:
    ledger = records(workspace / ".reprostate/experiment-journal.jsonl")
    latest_by_run = {}
    for record in ledger:
        latest_by_run.pop(record.get("run_id"), None)
        latest_by_run[record.get("run_id")] = record
    items = list(latest_by_run.values())
    if not items:
        return {"latest": None, "related": [], "latest_successful_candidate": None}
    current = items[-1]
    terms = set(re.findall(r"[a-zA-Z_][\w.-]{2,}", query.lower()))
    ranked = []
    for index, item in enumerate(items[:-1]):
        reasons = []
        score = 0
        if current.get("parent_run") == item.get("run_id"):
            score += 100; reasons.append("parent_branch")
        if current.get("error_signature") and current.get("error_signature") == item.get("error_signature"):
            score += 40; reasons.append("same_error_signature")
        if set(current.get("code_at_observation", {})) & set(item.get("code_at_observation", {})):
            score += 10; reasons.append("shared_code_path_check_versions")
        overlap = terms & set(re.findall(r"[a-zA-Z_][\w.-]{2,}", json.dumps(item, sort_keys=True).lower()))
        if overlap:
            score += min(20, len(overlap)); reasons.append("query_terms")
        if score:
            ranked.append((score, index, item, reasons))

    def compact(item, reasons=None):
        result = {k: item.get(k) for k in ("run_id", "parent_run", "stage", "decision", "metric", "error_signature", "code_at_launch", "code_at_observation", "evidence") if item.get(k) not in (None, "", {})}
        for key in ("hypothesis", "stop_condition"):
            if item.get(key): result[key] = str(item[key])[:600]
        outcome = item.get("outcome") or {}
        result["outcome"] = {k: outcome.get(k) for k in ("returncode", "timed_out", "duration_seconds", "error_type") if k in outcome}
        result["record_ref"] = ".reprostate/experiment-journal.jsonl"
        if reasons: result["selection_reasons"] = reasons
        return result

    successful = next((item for item in reversed(items) if item.get("stage") == "completed" and (item.get("outcome") or {}).get("returncode") == 0), None)
    return {
        "latest": compact(current),
        "related": [compact(item, reasons) for _, _, item, reasons in sorted(ranked, key=lambda x: (x[0], x[1]), reverse=True)[:max(1, min(limit, 5))]],
        "latest_successful_candidate": compact(successful) if successful else None,
        "candidate_note": "Process success only; metric direction/protocol may differ, so no ungrounded global-best ranking. Preserve and inspect the referenced artifacts.",
        "retrieve": "python3 -m paperexec.cli journal --query '<failure, file or hypothesis>'",
    }


def prompt_addition() -> str:
    config = configuration()
    parts = []
    if config["budget"] in {"facts-v1", "decision-v1"}:
        parts.append("Budget planning facts in Status describe registered jobs and heuristic ETA ranges, not completion guarantees. Missing progress is unknown. Keep the paper's training/evaluation requirements. The finalization reserve is already excluded from the primary deadline.")
    if config["context"] == "working-set-v1":
        parts.append("Older tool observations may be replaced by exact archive pointers. Recover needed evidence with python3 -m paperexec.cli context-read <id> --offset N --max-chars 6000. Full originals remain on disk; do not guess omitted values.")
    if config["journal"] == "related-v1":
        parts.append("Status includes related experiment records. Before a repeat or new branch, inspect applicable prior outcomes, code versions and hypotheses; use python3 -m paperexec.cli journal --query '<error/file/hypothesis>' for related history. Record your hypothesis and --parent-run on paperexec run. Failed trials are evidence only under their recorded conditions; process success does not establish faithful reproduction.")
    return "\n\n" + "\n".join(parts) if parts else ""
