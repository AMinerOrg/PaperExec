from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
from .portable import directory_link, format_command, format_args, pid_alive as _pid_alive
import signal
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .control import (
    append_event,
    budget_state as control_budget_state,
    record_journal,
    reduce_state,
)
from .validation import (
    check_output_schema,
    check_required_outputs,
    check_state_hygiene,
    required_outputs,
    task_profile,
)


STATE_DIR_NAME = ".reprostate"


def _cli_invocation() -> str:
    """Use the actual relocatable plugin entry point in next-step advice."""
    return format_command([sys.executable, str(Path(sys.argv[0]).resolve())])


def _wait_advice(args, workspace, run_id):
    operation = ['wait', run_id, '--seconds', '60'] if getattr(args, 'use_local_wait', False) else ['attach', run_id, '--wait', '120']
    return _cli_invocation() + ' ' + format_args([*operation, '--workspace', str(workspace)])


IGNORED_DIRECTORIES = {
    ".git",
    STATE_DIR_NAME,
    ".venv",
    "venv",
    "node_modules",
    "target",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "mamba",
    ".mamba",
    "rlib",
    "rlibs",
}
KEY_FILE_NAMES = {
    "readme",
    "readme.md",
    "readme.txt",
    "task.txt",
    "task_spec.txt",
    "should_reproduce.txt",
    "reproduction_task.md",
    "paper.pdf",
    "requirements.txt",
    "pyproject.toml",
    "environment.yml",
    "environment.yaml",
    "package.json",
    "cargo.toml",
    "go.mod",
    "dockerfile",
    "makefile",
}
SENSITIVE_ARGUMENT = re.compile(
    r"(?i)(api[-_]?key|access[-_]?token|auth[-_]?token|password|secret)"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace(value: str) -> Path:
    # PaperBench code lives in a nested repository, but the evidence ledger
    # belongs to the original task. Explicit --workspace still takes priority.
    if value == "." and os.environ.get("REPRO_BENCH") == "paperbench":
        value = os.environ.get("REPRO_WORKSPACE", value)
    result = Path(value).resolve()
    if not result.is_dir():
        raise ValueError(f"workspace is not a directory: {result}")
    return result


def _state_dir(workspace: Path) -> Path:
    return workspace / STATE_DIR_NAME


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, sort_keys=True) + "\n")


def _inside(workspace: Path, value: str) -> Path:
    path = (workspace / value).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError(f"path escapes workspace: {value}")
    return path


def _profile(workspace: Path) -> tuple[str, list[str]]:
    return task_profile(workspace, include_replication=True)


def _repo_index(workspace: Path, max_files: int) -> dict[str, Any]:
    extensions: Counter[str] = Counter()
    key_files: list[str] = []
    sample_files: list[str] = []
    total_files = 0
    total_bytes = 0
    truncated = False

    for root, directories, files in os.walk(workspace, followlinks=False):
        base = Path(root)
        directories[:] = sorted(name for name in directories if name not in IGNORED_DIRECTORIES
                                and not directory_link(base / name))
        for name in sorted(files):
            path = base / name
            if path.is_symlink():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            relative = path.relative_to(workspace).as_posix()
            total_files += 1
            total_bytes += size
            suffix = path.suffix.lower() or "<none>"
            extensions[suffix] += 1
            if name.lower() in KEY_FILE_NAMES or name.lower().endswith(
                (".lock", ".yml", ".yaml")
            ):
                if len(key_files) < 200:
                    key_files.append(relative)
            if len(sample_files) < 250:
                sample_files.append(relative)
            if total_files >= max_files:
                truncated = True
                break
        if truncated:
            break

    profile, required_outputs = _profile(workspace)
    return {
        "version": 1,
        "generated_at": _now(),
        "profile": profile,
        "required_outputs": required_outputs,
        "file_count_scanned": total_files,
        "bytes_scanned": total_bytes,
        "truncated": truncated,
        "extension_counts": dict(extensions.most_common(30)),
        "key_files": key_files,
        "sample_files": sample_files,
    }


def command_init(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    state_dir = _state_dir(workspace)
    (state_dir / "runs").mkdir(parents=True, exist_ok=True)
    index = _repo_index(workspace, args.max_files)
    _write_json(state_dir / "repo-index.json", index)

    contract_path = state_dir / "contract.json"
    if not contract_path.exists():
        _write_json(
            contract_path,
            {
                "version": 1,
                "status": "draft",
                "profile": index["profile"],
                "objective_source": ".repro-agent-prompt.md",
                "authoritative_documents": index["key_files"],
                "required_outputs": index["required_outputs"],
                "constraints": [],
                "success_conditions": [],
            },
        )
    for name in (
        "claims.jsonl",
        "mappings.jsonl",
        "verification.jsonl",
        "runs.jsonl",
        "events.jsonl",
        "experiment-journal.jsonl",
    ):
        (state_dir / name).touch(exist_ok=True)
    state_path = state_dir / "state.json"
    if not state_path.exists():
        _write_json(
            state_path,
            {
                "version": 1,
                "phase": "contract",
                "status": "in_progress",
                "last_error_signature": None,
                "unchanged_error_count": 0,
                "external_verification": False,
                "updated_at": _now(),
            },
        )
    append_event(
        workspace,
        "task_initialized",
        source="cli:init",
        data={"profile": index["profile"], "required_outputs": index["required_outputs"]},
    )
    print(
        json.dumps(
            {
                "state_dir": str(state_dir.relative_to(workspace)),
                "profile": index["profile"],
                "required_outputs": index["required_outputs"],
                "files_scanned": index["file_count_scanned"],
                "key_files": index["key_files"][:30],
                "next": "Load paperexec-task-contract and complete contract.json/claims.jsonl.",
            },
            indent=2,
        )
    )
    return 0


def _redact_command(command: list[str]) -> list[str]:
    result: list[str] = []
    redact_next = False
    for value in command:
        if redact_next:
            result.append("<redacted>")
            redact_next = False
            continue
        if "=" in value:
            key, _, _raw = value.partition("=")
            if SENSITIVE_ARGUMENT.search(key):
                result.append(f"{key}=<redacted>")
                continue
        result.append(value)
        if value.startswith("-") and SENSITIVE_ARGUMENT.search(value):
            redact_next = True
    return result


def _tail(path: Path, *, max_bytes: int = 32768, max_lines: int = 12) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - max_bytes))
            text = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()[-max_lines:]
    return "\n".join(lines)[-2000:]


def _error_type(returncode: int, timed_out: bool, stdout_tail: str, stderr_tail: str) -> str:
    if timed_out:
        return "timeout"
    if returncode == 0:
        return "none"
    text = f"{stdout_tail}\n{stderr_tail}".lower()
    if "out of memory" in text or "cuda out of memory" in text or "oom-kill" in text:
        return "oom"
    if "modulenotfounderror" in text or "no module named" in text or "command not found" in text:
        return "dependency_error"
    if "no such file or directory" in text or "filenotfounderror" in text:
        return "data_or_path_missing"
    if "permission denied" in text:
        return "permission_error"
    if "syntaxerror" in text or "parse error" in text:
        return "parse_error"
    if "traceback (most recent call last)" in text or "error:" in text or "exception" in text:
        return "runtime_error"
    return "nonzero_exit"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_record(workspace: Path, value: str) -> dict[str, Any]:
    path = _inside(workspace, value)
    record: dict[str, Any] = {"path": path.relative_to(workspace).as_posix(), "exists": path.exists()}
    if path.is_file():
        record.update({"kind": "file", "size_bytes": path.stat().st_size, "sha256": _sha256(path)})
    elif path.is_dir():
        record.update({"kind": "directory"})
    return record


def _next_run_id(state_dir: Path) -> str:
    existing = list((state_dir / "runs").glob("run-*"))
    return f"run-{len(existing) + 1:04d}"


def _check_run_conflicts(workspace: Path, args: argparse.Namespace) -> None:
    """Reject only concrete lease/output conflicts; parallel trials are valid."""

    namespace = str(args.artifact_namespace or "").strip().strip("/")
    if namespace:
        for artifact in args.artifact:
            relative = Path(artifact).as_posix().lstrip("./")
            if relative != namespace and not relative.startswith(namespace + "/"):
                raise ValueError(
                    f"declared artifact {artifact!r} is outside --artifact-namespace {namespace!r}"
                )
    requested_artifacts = {Path(item).as_posix() for item in args.artifact}
    for job_path in sorted((_state_dir(workspace) / "runs").glob("run-*/job.json")):
        job = _read_json(job_path, {})
        if not isinstance(job, dict) or job.get("status") != "running":
            continue
        overlap = requested_artifacts & {
            Path(str(item)).as_posix() for item in job.get("artifacts", []) if isinstance(item, str)
        }
        if overlap:
            raise ValueError(
                f"artifact conflict with active {job.get('run_id')}: {sorted(overlap)}; "
                "use isolated --artifact-namespace values for parallel trials"
            )
        if (
            args.resource == "gpu"
            and args.resource_id
            and job.get("resource") == "gpu"
            and job.get("resource_id") == args.resource_id
        ):
            raise ValueError(
                f"resource lease gpu:{args.resource_id} is held by {job.get('run_id')}; "
                "choose another idle GPU or attach to the existing run"
            )


# --- minimal budget outer loop (2026-09-16 design) -------------------------
# Gated by PAPEREXEC_BUDGET_LOOP=1 (v5 extra arm). The harness states durable
# facts (wall-clock deadline, delivered/total subtasks) and a deterministic
# wrap_up signal — stall-pivot pattern: it only says "land what is proven",
# never "good enough", and the agent decides. The wall clock stays the only
# hard stop. The one poka-yoke edge: a sync command that cannot fit the
# remaining budget is refused at launch (never killed mid-flight), and an
# unbounded sync command is auto-capped to the remainder.

WRAP_UP_FACTOR = 1.5  # remaining < 1.5 x average cost of a delivered subtask
WRAP_UP_FLOOR_FRACTION = 0.2  # nothing delivered and < 20% budget left


def _budget_enabled() -> bool:
    return os.environ.get("PAPEREXEC_BUDGET_LOOP", "0") == "1"


def _budget_clock() -> tuple[float, float] | None:
    """(remaining_seconds, total_seconds) from the runner-injected deadline."""

    if not _budget_enabled():
        return None
    try:
        deadline = float(os.environ.get("REPRO_BUDGET_DEADLINE", ""))
        total = float(os.environ.get("REPRO_BUDGET_SECONDS", ""))
    except ValueError:
        return None
    if total <= 0:
        return None
    return deadline - time.time(), total


def _budget_state(workspace: Path) -> dict[str, Any] | None:
    state = control_budget_state(workspace)
    if state is None:
        return None
    # Keep the S6 flat progress fields readable by archived consumers while
    # the new provider remains generic for tasks without tasks.json.
    subtasks = state.get("progress", {}).get("subtasks")
    if isinstance(subtasks, dict):
        state["delivered_subtasks"] = subtasks.get("done", 0)
        state["total_subtasks"] = subtasks.get("total", 0)
    return state


def _record_budget_snapshot(state_dir: Path, budget: dict[str, Any]) -> None:
    """Persist the latest budget snapshot for feature-incidence readout."""

    state_path = state_dir / "state.json"
    state = _read_json(state_path, {})
    snapshot = dict(budget)
    snapshot["updated_at"] = _now()
    state["last_budget"] = snapshot
    _write_json(state_path, state)


def _budget_guard(timeout: int, *, background: bool) -> tuple[int, dict[str, Any] | None]:
    """Refuse-at-launch poka-yoke for sync/background commands.

    Returns (effective_timeout, budget_note). Raises ValueError when the
    declared timeout cannot fit the remaining budget — refusing before launch
    (a doomed run would burn the remainder and die mid-flight) instead of
    killing mid-run. Unbounded sync commands are capped to the remainder.
    """

    clock = _budget_clock()
    if clock is None:
        return timeout, None
    remaining, _total = clock
    note: dict[str, Any] = {"remaining_seconds": round(remaining, 1)}
    if os.environ.get("PAPEREXEC_BUDGET_GUARD", "1") != "1":
        note["guard_enabled"] = False
        return timeout, note
    if background:
        if remaining < 60:
            raise ValueError(
                f"remaining wall-clock budget is {remaining:.0f}s — too short to "
                "start a background job; verify and deliver what already exists "
                "(`status`, `deliver`) instead"
            )
        return timeout, note
    if timeout > 0:
        if timeout > remaining + 1:
            raise ValueError(
                f"--timeout {timeout}s exceeds the remaining wall-clock budget "
                f"({remaining:.0f}s). Shrink the scope, split the work, or skip "
                "the run — the wall clock will not extend for it."
            )
        return timeout, note
    effective = max(1, int(remaining))
    note["budget_capped"] = True
    return effective, note


def _run_origin():
    parts = os.environ.get('PAPEREXEC_STUDIO_ORIGIN', '').split(':')
    if len(parts) == 3 and all(re.fullmatch('[0-9a-f]{32}', part) for part in parts):
        return dict(source='studio', workspace_id=parts[0], session_id=parts[1], turn_id=parts[2])
    return {'source': 'cli'}


def _commit_run(
    workspace: Path,
    *,
    run_id: str,
    claim_ids: list[str],
    purpose: str,
    redacted_command: list[str],
    started_at: str,
    started_monotonic: float,
    returncode: int,
    timed_out: bool,
    stdout_path: Path,
    stderr_path: Path,
    launch_error: str,
    declared_artifacts: list[str],
    background: bool = False,
    origin: dict | None = None,
    cancelled: bool = False,
    budget_note: dict[str, Any] | None = None,
    hypothesis: str = "",
    parent_run: str = "",
    stop_condition: str = "",
    resource: str = "auto",
    resource_id: str = "",
    artifact_namespace: str = "",
) -> dict[str, Any]:
    """Durably record a finished run: manifest, ledgers, stall state.

    Shared by the synchronous ``run`` path, the ``attach`` finalizer for
    background jobs, and harness-side finalization of orphaned jobs — one
    record shape, one ledger, one stall-pivot computation.
    """

    state_dir = _state_dir(workspace)
    run_dir = state_dir / "runs" / run_id
    duration = round(time.monotonic() - started_monotonic, 3)
    if duration < 0:  # cross-process monotonic mismatch fallback
        duration = 0.0
    stdout_tail = _tail(stdout_path)
    stderr_tail = _tail(stderr_path)
    error_type = _error_type(returncode, timed_out, stdout_tail, stderr_tail)
    error_signature = ""
    if cancelled:
        error_type = 'cancelled'
    elif error_type != "none":
        source = stderr_tail or stdout_tail or launch_error
        error_signature = source.splitlines()[-1][-500:] if source else error_type
    artifacts = [_artifact_record(workspace, value) for value in declared_artifacts]
    record = {
        "version": 1,
        "run_id": run_id,
        "claim_ids": claim_ids,
        "purpose": purpose,
        "hypothesis": hypothesis,
        "parent_run": parent_run or None,
        "stop_condition": stop_condition,
        "resource": resource,
        "resource_id": resource_id or None,
        "artifact_namespace": artifact_namespace or None,
        "command": redacted_command,
        "command_display": format_command(redacted_command),
        "started_at": started_at,
        "finished_at": _now(),
        "duration_seconds": duration,
        "returncode": returncode,
        "timed_out": timed_out,
        "error_type": error_type,
        "error_signature": error_signature,
        "stdout": stdout_path.relative_to(workspace).as_posix(),
        "stderr": stderr_path.relative_to(workspace).as_posix(),
        "artifacts": artifacts,
        "background": background,
        "origin": origin if background else _run_origin(),
        "cancelled": cancelled,
        "budget": budget_note,
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        },
    }
    record.update(_read_json(run_dir / 'execution-info.json', {}))
    remote = _read_json(run_dir / 'remote.json', None)
    if remote:
        record['remote'] = remote
        record['artifacts'] = [item for item in artifacts if item['path'] in remote.get('downloaded', {})]
        artifacts = record['artifacts']
    if record.get('goal_outputs') or record.get('scope')=='explore' or record.get('sample_tracking'):
        from paperexec_plugin.outcomes import assess_outputs
        assess_outputs(workspace, record)
    if record.get('sample_tracking'):
        from paperexec_plugin.outcomes import measure
        record['completion'] = measure(workspace, record)
        measured = duration
        if background:
            exitfile = run_dir / 'exitcode'
            measured = exitfile.stat().st_mtime - record['sample_tracking']['started'] if exitfile.is_file() else 0
        record['measured_seconds'] = max(0, _read_json(run_dir / 'compute.json', {}).get('elapsed', measured))
    if record.get('result_error'):
        status = 'partial' if record['result_error']['reason']=='partial_results' else 'invalid'
        record['completion'] = dict(record.get('completion',{}),status=status,**record['result_error'])
    if record.get('compute_remaining') and (timed_out or record['compute_remaining'] - _read_json(run_dir / 'compute.json', {}).get('elapsed', 0) < 1):
        record['stage_result'] = dict(reason='timeout' if timed_out else 'budget',
            planned=record.get('planned_samples'), observed=record.get('completion', {}).get('valid'),
            artifacts=[item['path'] for item in artifacts if item.get('exists')], verified=False)
    _write_json(run_dir / "manifest.json", record)

    # --- zero-new-findings stall ledger (ARIS iteration_log adaptation) ---
    # A "finding" is a concrete new artifact hash, not a subjective judgement.
    # Consecutive runs with zero new findings raise stale_count; the pivot
    # ladder (structural at 2, escalate at 4) is deterministic Type-A signal:
    # it only says "change direction / stop", never "good enough".
    # NOTE: computed BEFORE appending this run to runs.jsonl, so the current
    # record's own artifact hashes count as new.
    seen_hashes: set[str] = set()
    for prior in _read_jsonl(state_dir / "runs.jsonl"):
        for prior_artifact in prior.get("artifacts", []):
            if isinstance(prior_artifact, dict) and prior_artifact.get("sha256"):
                seen_hashes.add(prior_artifact["sha256"])
    new_findings = sum(
        1
        for artifact in artifacts
        if isinstance(artifact, dict) and artifact.get("sha256") and artifact["sha256"] not in seen_hashes
    )
    _append_jsonl(state_dir / "runs.jsonl", record)
    _append_jsonl(
        state_dir / "iterations.jsonl",
        {
            "recorded_at": _now(),
            "run_id": run_id,
            "new_findings": new_findings,
            "returncode": returncode,
        },
    )

    state_path = state_dir / "state.json"
    state = _read_json(state_path, {})
    previous_signature = state.get("last_error_signature")
    unchanged = int(state.get("unchanged_error_count", 0) or 0)
    if error_signature and error_signature == previous_signature:
        unchanged += 1
    else:
        unchanged = 0
    stall_enabled = os.environ.get("PAPEREXEC_DISABLE_STALL_PIVOT", "0") != "1"
    if stall_enabled and not cancelled:
        stale_count = int(state.get("stale_count", 0) or 0)
        stale_count = 0 if new_findings > 0 else stale_count + 1
        pivot = None
        if stale_count >= 4:
            pivot = "escalate"  # record blocker (cli block) and stop this direction
        elif stale_count >= 2:
            pivot = "structural"  # change frame/objective/data — not parameters
    else:
        stale_count = int(state.get("stale_count", 0) or 0)
        pivot = None
    state.update(
        {
            "phase": "experiment",
            "last_run_id": run_id,
            "last_error_signature": error_signature or None,
            "unchanged_error_count": unchanged,
            "stale_count": stale_count,
            "pivot_directive": pivot,
            "updated_at": _now(),
        }
    )
    _write_json(state_path, state)
    journal = record_journal(
        workspace,
        run_id=run_id,
        stage="completed",
        hypothesis=hypothesis,
        parent_run=parent_run,
        stop_condition=stop_condition,
        decision=(
            "user_cancelled" if cancelled else "process_succeeded_pending_validation"
            if returncode == 0
            else "debug_or_pivot"
        ),
        outcome={
            "returncode": returncode,
            "timed_out": timed_out,
            "error_type": error_type,
            "duration_seconds": duration,
            "new_findings": new_findings,
            "artifacts": [item.get("path") for item in artifacts if item.get("exists")],
        },
    )
    append_event(
        workspace,
        "job_completed",
        source="cli:run",
        data={
            "run_id": run_id,
            "returncode": returncode,
            "timed_out": timed_out,
            "duration_seconds": duration,
            "error_type": error_type,
            "new_findings": new_findings,
            "resource": resource,
            "resource_id": resource_id or None,
            "journal_stage": journal["stage"],
        },
        artifact_ref=(run_dir / "manifest.json").relative_to(workspace).as_posix(),
    )
    return {
        "run_id": run_id,
        "returncode": returncode,
        "timed_out": timed_out,
        "duration_seconds": duration,
        "error_type": error_type,
        "error_signature": error_signature,
        "unchanged_error_count": unchanged,
        "new_findings": new_findings,
        "stale_count": stale_count,
        "pivot_directive": pivot,
        "artifacts": artifacts,
        "stdout": record["stdout"],
        "stderr": record["stderr"],
        "stderr_tail": stderr_tail,
        "executor": record.get('executor', 'local'),
        "claim_ids": claim_ids,
        **{key: record[key] for key in ('plan_id', 'scope', 'planned_samples', 'completion', 'measured_seconds', 'stage_result',
                                        'reported_settings', 'settings_mismatch', 'settings_invalid') if key in record},
        **{key: record[key] for key in ('task_python', 'bound_environment', 'environment_snapshot') if key in record},
        **({'sandbox_state': remote.get('state', 'unknown')} if remote else {}),
        **({"budget": budget_note} if budget_note else {}),
    }


_JOB_EXIT_FILE = "exitcode"


def _start_background_run(
    workspace: Path,
    state_dir: Path,
    run_id: str,
    run_dir: Path,
    command: list[str],
    redacted_command: list[str],
    args: argparse.Namespace,
) -> int:
    """Detach a long-running job; a later ``attach`` finalizes it.

    v4 forensics (2026-09-15, gw_nsbh): on the hardest paper every agent
    bypassed ``paperexec run`` for its hour-long MCMC batch and fell back to
    ``nohup … & sleep N; grep log`` polling — because the synchronous wrapper
    blocks the whole call. The ledger stayed empty, so stall-pivot, evidence
    capture, and the delivery backstop all lost their input exactly where
    they mattered most. Background jobs keep the agent's natural
    launch-and-poll workflow INSIDE the ledger: the Python worker records the
    exit status durably (a reparented child's status is otherwise lost), and
    ``attach``/the harness-side finalizer commit the run record later.
    """

    stdout_path = run_dir / "stdout.log"
    stderr_path = run_dir / "stderr.log"
    exitcode_path = run_dir / _JOB_EXIT_FILE
    worker = getattr(args, 'runner', None)
    argv = worker.worker(run_dir, command, args.timeout) if worker else [
        sys.executable, str(Path(__file__).with_name('job_worker.py')), str(exitcode_path), str(args.timeout), *command]
    try:
        with stdout_path.open("wb") as stdout_stream, stderr_path.open("wb") as stderr_stream:
            process = subprocess.Popen(
                argv,
                cwd=workspace,
                env=dict(os.environ),
                stdout=stdout_stream,
                stderr=stderr_stream,
                stdin=subprocess.DEVNULL,
                **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
                   if os.name == "nt" else {"start_new_session": True}),
            )
    except OSError as exc:
        raise ValueError(f"failed to launch background job: {exc}") from exc
    from .job_worker import process_identity
    job = {
        "version": 1,
        "run_id": run_id,
        "status": "running",
        "pid": process.pid,
        "process_identity": process_identity(process.pid),
        "origin": _run_origin(),
        "command": redacted_command,
        "claim_ids": list(args.claim),
        "purpose": args.purpose,
        "hypothesis": args.hypothesis,
        "parent_run": args.parent_run,
        "stop_condition": args.stop_condition,
        "resource": args.resource,
        "resource_id": args.resource_id or None,
        "artifact_namespace": args.artifact_namespace or None,
        "artifacts": list(args.artifact),
        "started_at": _now(),
        "started_monotonic": time.monotonic(),
        "stdout": stdout_path.relative_to(workspace).as_posix(),
        "stderr": stderr_path.relative_to(workspace).as_posix(),
        "exitcode_file": exitcode_path.relative_to(workspace).as_posix(),
    }
    job.update(_read_json(run_dir / 'execution-info.json', {}))
    _write_json(run_dir / "job.json", job)
    record_journal(
        workspace,
        run_id=run_id,
        stage="started",
        hypothesis=args.hypothesis,
        parent_run=args.parent_run,
        stop_condition=args.stop_condition,
        decision="run",
        execution={"command": redacted_command},
    )
    append_event(
        workspace,
        "job_started",
        source="cli:run",
        data={"run_id": run_id, "background": True, "resource": args.resource},
        artifact_ref=(run_dir / "job.json").relative_to(workspace).as_posix(),
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "job": "background",
                "executor": job.get('executor', 'local'),
                "claim_ids": job['claim_ids'],
                **{key: job[key] for key in ('plan_id', 'scope', 'planned_samples') if key in job},
                "pid": process.pid,
                "logs": job["stdout"],
                "next": _wait_advice(args, workspace, run_id),
            },
            indent=2,
        )
    )
    return 0


def _read_job(run_dir: Path) -> dict[str, Any] | None:
    job = _read_json(run_dir / "job.json", None)
    return job if isinstance(job, dict) else None


def _job_returncode(job: dict[str, Any], workspace: Path) -> int | None:
    if not job.get("exitcode_file"):
        return None
    try:
        raw = (workspace / str(job["exitcode_file"])).read_text(
            encoding="utf-8", errors="replace"
        ).strip()
    except OSError:
        return None  # job still running (or wrapper died before recording)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _finalize_job(workspace: Path, job: dict[str, Any], *, returncode: int, timed_out: bool) -> dict[str, Any]:
    termination = _read_json(_state_dir(workspace) / "runs" / str(job["run_id"]) / "termination.json", {})
    timed_out = timed_out or bool(termination.get("timed_out"))
    cancelled = returncode == 143 and not timed_out and termination.get('timed_out') is False
    summary = _commit_run(
        workspace,
        run_id=str(job["run_id"]),
        claim_ids=[c for c in job.get("claim_ids", []) if isinstance(c, str)],
        purpose=str(job.get("purpose", "")),
        redacted_command=list(job.get("command", [])),
        started_at=str(job.get("started_at", _now())),
        started_monotonic=float(job.get("started_monotonic", time.monotonic())),
        returncode=returncode,
        timed_out=timed_out,
        stdout_path=workspace / str(job.get("stdout", "")),
        stderr_path=workspace / str(job.get("stderr", "")),
        launch_error="",
        declared_artifacts=[a for a in job.get("artifacts", []) if isinstance(a, str)],
        background=True,
        origin=job.get('origin'),
        cancelled=cancelled,
        hypothesis=str(job.get("hypothesis", "")),
        parent_run=str(job.get("parent_run", "")),
        stop_condition=str(job.get("stop_condition", "")),
        resource=str(job.get("resource", "auto")),
        resource_id=str(job.get("resource_id") or ""),
        artifact_namespace=str(job.get("artifact_namespace") or ""),
    )
    run_dir = _state_dir(workspace) / "runs" / str(job["run_id"])
    job = dict(job)
    job.update(
        {
            "status": "done",
            "cancelled": cancelled,
            "finished_at": _now(),
            "returncode": returncode,
            "timed_out": timed_out,
        }
    )
    _write_json(run_dir / "job.json", job)
    summary["background"] = True
    return summary


def finalize_pending_jobs(workspace: Path) -> list[str]:
    """Harness-side harvest: commit background jobs whose process is gone.

    Called by the runner before every completion-gate evaluation — a session
    that dies (wall-clock kill, provider error) with a background job still
    marked ``running`` still gets its run committed to the ledger, so the
    delivery backstop has material. Returns the finalized run ids.
    """

    state_dir = _state_dir(workspace)
    finalized: list[str] = []
    for run_dir in sorted((state_dir / "runs").glob("run-*")):
        job = _read_job(run_dir)
        if not job or job.get("status") != "running":
            continue
        pid = int(job.get("pid", 0) or 0)
        returncode = _job_returncode(job, workspace)
        if pid and _pid_alive(pid) and returncode is None:
            continue  # genuinely still running
        if returncode is None:
            if job.get('executor') in ('opensandbox','ssh'):
                continue
            returncode = 255  # wrapper died before recording a status
        _finalize_job(workspace, job, returncode=returncode, timed_out=False)
        finalized.append(str(job.get("run_id", run_dir.name)))
    return finalized


def command_run(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    state_dir = _state_dir(workspace)
    if not state_dir.is_dir():
        raise ValueError(f".reprostate is missing; run `{_cli_invocation()} init` first")
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ValueError("missing command after --")
    _check_run_conflicts(workspace, args)

    run_id = _next_run_id(state_dir)
    run_dir = state_dir / "runs" / run_id
    run_dir.mkdir(parents=True)
    runner = getattr(args, 'runner', None)
    _write_json(run_dir / 'execution-info.json', dict(executor=runner.name if runner else 'local',
                                                      **getattr(args, 'execution_info', {})))
    redacted_command = _redact_command(command)
    append_event(
        workspace,
        "job_requested",
        source="cli:run",
        trust="agent_asserted",
        data={
            "run_id": run_id,
            "purpose": args.purpose,
            "hypothesis": args.hypothesis,
            "parent_run": args.parent_run or None,
            "stop_condition": args.stop_condition,
            "resource": args.resource,
            "resource_id": args.resource_id or None,
            "artifact_namespace": args.artifact_namespace or None,
            "background": bool(args.background),
        },
    )

    if args.background:
        _budget_guard(0, background=True)  # refuses when < 60s of budget remain
        return _start_background_run(
            workspace, state_dir, run_id, run_dir, command, redacted_command, args
        )

    effective_timeout, budget_note = _budget_guard(args.timeout, background=False)
    stdout_path = run_dir / "stdout.log"
    stderr_path = run_dir / "stderr.log"
    started_at = _now()
    started = time.monotonic()
    record_journal(
        workspace,
        run_id=run_id,
        stage="started",
        hypothesis=args.hypothesis,
        parent_run=args.parent_run,
        stop_condition=args.stop_condition,
        decision="run",
        execution={"command": redacted_command},
    )
    append_event(
        workspace,
        "job_started",
        source="cli:run",
        data={"run_id": run_id, "background": False, "resource": args.resource},
    )
    timed_out = False
    returncode = 127
    launch_error = ""

    from contextlib import nullcontext
    meter = nullcontext(effective_timeout)
    if runner and runner.name == 'local' and os.getenv('PAPEREXEC_METER'):
        from paperexec_plugin.compute import measure
        meter = measure(run_dir, effective_timeout)
    try:
        with stdout_path.open("wb") as stdout_stream, stderr_path.open("wb") as stderr_stream, meter as effective_timeout:
            if runner and runner.name in ('opensandbox','ssh'):
                from paperexec_plugin.executor import run_remote
                _write_json(run_dir / 'remote.json', runner.spec)
                returncode = run_remote(run_dir, command, effective_timeout, stdout_stream, stderr_stream)
                timed_out = bool(_read_json(run_dir / 'termination.json', {}).get('timed_out'))
            elif os.name == 'nt':
                from .windows import experiment
                with experiment(command, cwd=workspace, stdout=stdout_stream, stderr=stderr_stream) as (process, terminate):
                    try:
                        returncode = process.wait(timeout=effective_timeout if effective_timeout > 0 else None)
                    except subprocess.TimeoutExpired:
                        terminate()
                        process.wait()
                        timed_out, returncode = True, 124
            else:
                process = subprocess.Popen(
                    command,
                    cwd=workspace,
                    env=dict(os.environ),
                    stdout=stdout_stream,
                    stderr=stderr_stream,
                    start_new_session=True,
                )
                try:
                    returncode = process.wait(timeout=effective_timeout if effective_timeout > 0 else None)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        returncode = process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        returncode = process.wait()
    except OSError as exc:
        launch_error = f"{type(exc).__name__}: {exc}"
        stderr_path.write_text(launch_error + "\n", encoding="utf-8")

    summary = _commit_run(
        workspace,
        run_id=run_id,
        claim_ids=list(args.claim),
        purpose=args.purpose,
        redacted_command=redacted_command,
        started_at=started_at,
        started_monotonic=started,
        returncode=returncode,
        timed_out=timed_out,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        launch_error=launch_error,
        declared_artifacts=list(args.artifact),
        budget_note=budget_note,
        hypothesis=args.hypothesis,
        parent_run=args.parent_run,
        stop_condition=args.stop_condition,
        resource=args.resource,
        resource_id=args.resource_id,
        artifact_namespace=args.artifact_namespace,
    )
    print(json.dumps(summary, indent=2))
    return summary["returncode"] if args.propagate_exit else 0


def command_attach(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    run_id = args.run_id
    if not re.fullmatch(r"run-\d+", run_id):
        raise ValueError(f"invalid run id: {run_id}")
    run_dir = _state_dir(workspace) / "runs" / run_id
    job = _read_job(run_dir)
    if job is None:
        raise ValueError(
            f"no background job for {run_id} (only runs started with "
            "`run --background` can be attached)"
        )
    if job.get("status") == "done":
        print(json.dumps({"run_id": run_id, "status": "already_finalized",
                          "returncode": job.get("returncode")}, indent=2))
        return 0 if not args.propagate_exit else int(job.get("returncode", 0) or 0)

    pid = int(job.get("pid", 0) or 0)

    if args.kill:
        from .job_worker import process_identity
        if os.environ.get('PAPEREXEC_REQUIRE_ORIGIN') == '1':
            expected = _run_origin()
            if expected['source'] != 'studio' or job.get('origin') != expected:
                raise ValueError('Background job does not belong to this Studio turn')
        expected_identity = job.get("process_identity")
        if pid and _pid_alive(pid) and (
            not expected_identity or expected_identity != process_identity(pid)
        ):
            raise ValueError("Refusing to signal a process whose recorded identity no longer matches")
        timed_out = False
        if pid and _pid_alive(pid):
            try:
                if os.name == "nt" or job.get('executor') in ('opensandbox','ssh'):
                    (run_dir / "cancel.request").touch()
                else:
                    os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        remote = job.get('executor') in ('opensandbox','ssh')
        deadline = time.monotonic() + (18 if remote else 5)
        while time.monotonic() < deadline and _job_returncode(job, workspace) is None:
            if pid and not _pid_alive(pid) and not _job_returncode(job, workspace):
                break
            time.sleep(0.2)
        returncode = _job_returncode(job, workspace)
        if returncode is None:
            if os.name == 'nt' or remote:
                raise ValueError('Worker did not confirm cancellation; inspect the job before retrying attach')
            if pid and _pid_alive(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            # The wrapper is gone without recording a status (killed); record
            # the harness-side verdict so finalize is deterministic.
            exitcode_path = workspace / str(job.get("exitcode_file", ""))
            try:
                exitcode_path.write_text("143\n", encoding="utf-8")
            except OSError:
                pass
            returncode = 143
        summary = _finalize_job(workspace, job, returncode=returncode, timed_out=timed_out)
        print(json.dumps(summary, indent=2))
        return summary["returncode"] if args.propagate_exit else 0

    if args.wait > 0:
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline:
            if _job_returncode(job, workspace) is not None:
                break
            if pid and not _pid_alive(pid):
                break
            time.sleep(min(2, max(0.2, deadline - time.monotonic())))

    returncode = _job_returncode(job, workspace)
    if returncode is not None:
        summary = _finalize_job(workspace, job, returncode=returncode, timed_out=False)
        print(json.dumps(summary, indent=2))
        return summary["returncode"] if args.propagate_exit else 0

    alive = bool(pid and _pid_alive(pid))
    if not alive and job.get('executor') == 'ssh':
        raise ValueError('SSH worker unavailable; verify remote status before retrying. No local fallback.')
    if not alive and job.get('executor') == 'opensandbox':
        raise ValueError('Remote status unknown: use sandbox release to reconcile the owned lease before retrying')
    stdout_tail = _tail(workspace / str(job.get("stdout", "")), max_lines=15)
    stderr_tail = _tail(workspace / str(job.get("stderr", "")), max_lines=15)
    budget = _budget_state(workspace)
    print(
        json.dumps(
            {
                "run_id": run_id,
                "status": "running" if alive else "dead_without_status",
                "pid": pid,
                "elapsed_seconds": round(max(0.0, time.monotonic() - float(job.get("started_monotonic", time.monotonic()))), 1),
                "stdout_tail": stdout_tail,
                "stderr_tail": stderr_tail,
                "next": _wait_advice(args, workspace, run_id),
                **({"budget": budget} if budget is not None else {}),
            },
            indent=2,
        )
    )
    if not alive:
        # Process gone but no recorded status; finalize now so the ledger is
        # never left waiting for an attach that will not come.
        summary = _finalize_job(workspace, job, returncode=255, timed_out=False)
        return summary["returncode"] if args.propagate_exit else 0
    return 0


def _verification_record(args: argparse.Namespace, passed: bool, details: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": 1,
        "verification_id": f"verify-{time.time_ns()}",
        **getattr(args, 'plan_evidence', {}),
        "claim_id": args.claim,
        "kind": args.verify_kind,
        "passed": passed,
        "details": details,
        "external": False,
        "created_at": _now(),
    }


def _deliver_incrementally(workspace: Path, key: str, value: float) -> dict[str, Any]:
    """Merge one verified value into outputs.json right away (B2).

    v4 forensics: sessions that died at the wall-clock kill kept whatever
    values they had already written by hand — the "write outputs.json once at
    the end" habit turns every early death into zero delivery. Recording each
    verified value at verify time makes partial delivery automatic.
    """

    profile, _ = _profile(workspace)
    if profile != "replicationbench":
        return {
            "written": False,
            "reason": f"profile '{profile}' has no flat incremental deliverable; use `deliver`",
        }
    target = workspace / "outputs.json"
    payload: dict[str, Any] = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "written": False,
                "reason": f"outputs.json exists but is unreadable ({exc}); fix or remove it first",
            }
        if not isinstance(loaded, dict):
            return {
                "written": False,
                "reason": "outputs.json exists but is not a JSON object; fix or remove it first",
            }
        payload = loaded
    payload[key] = value
    _write_json(target, payload)
    return {
        "written": True,
        "path": "outputs.json",
        "key": key,
        "total_keys": len(payload),
    }


def command_verify_number(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    try:
        actual = float(args.actual)
        expected = float(args.expected)
    except ValueError as exc:
        raise ValueError('verify-number requires one scalar each for --actual and --expected; compare one corresponding pair at a time, not comma-separated arrays') from exc
    if not math.isfinite(actual) or not math.isfinite(expected):
        passed = False
        tolerance = None
        difference = None
    else:
        difference = abs(actual - expected)
        tolerance = max(args.abs_tol, args.rel_tol * abs(expected))
        passed = difference <= tolerance
    details = {
        "actual": actual,
        "expected": expected,
        "absolute_difference": difference,
        "absolute_tolerance": args.abs_tol,
        "relative_tolerance": args.rel_tol,
        "effective_tolerance": tolerance,
        "evidence": args.evidence,
    }
    # Deterministic evidence pre-check (ARIS adaptation): before this value
    # enters the delivery ledger, confirm the cited source actually contains
    # it. "verified" means the evidence exists, never that the claim holds;
    # wrong-but-real stays with the tolerance comparison above.
    if args.evidence and os.environ.get(
        "PAPEREXEC_DISABLE_EVIDENCE_PRECHECK", "0"
    ) != "1":
        from .validation import evidence_precheck

        precheck = evidence_precheck(actual, args.evidence, workspace)
        details["evidence_precheck"] = precheck["status"]
        # Poka-yoke feedback: v4 ledgers showed agents passing prose
        # ("code/analyze.py; some description") as --evidence, so precheck
        # almost never said verified. Surface an actionable reason instead of
        # a bare path_missing/value_not_found.
        extra = {
            name: precheck[name]
            for name in ("parsed_path", "hint", "numeric_lines")
            if name in precheck
        }
        if extra:
            details["evidence_precheck_detail"] = extra
        if precheck["status"] != "verified":
            hint = precheck.get("hint") or "pass --evidence <relative/file/path>[:<line>]"
            print(
                f"evidence NOT verified ({precheck['status']}): {hint}",
                file=sys.stderr,
            )
    if args.deliver_key:
        # Record the value even when the tolerance fails: partial scores beat
        # zero delivery, and the official checker judges the number anyway.
        incremental = _deliver_incrementally(workspace, args.deliver_key, actual)
        budget = _budget_state(workspace)
        if budget is not None:
            incremental["budget"] = budget
        details["incremental_delivery"] = incremental
    record = _verification_record(args, passed, details)
    _append_jsonl(_state_dir(workspace) / "verification.jsonl", record)
    append_event(
        workspace,
        "metric_validated" if passed else "metric_rejected",
        source="cli:verify-number",
        data={
            "claim_id": args.claim,
            "passed": passed,
            "actual": actual,
            "expected": expected,
            "evidence": args.evidence,
        },
        artifact_ref=re.sub(r":\d+$", "", args.evidence) if args.evidence else None,
    )
    print(json.dumps(record, indent=2))
    return 0 if passed else 1


def command_verify_file(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    path = _inside(workspace, args.path)
    exists = path.is_file()
    size = path.stat().st_size if exists else 0
    actual_hash = _sha256(path) if exists else None
    passed = exists and (not args.nonempty or size > 0)
    if args.sha256:
        passed = passed and actual_hash == args.sha256.lower()
    details = {
        "path": path.relative_to(workspace).as_posix(),
        "exists": exists,
        "size_bytes": size,
        "sha256": actual_hash,
        "expected_sha256": args.sha256,
        "nonempty_required": args.nonempty,
    }
    record = _verification_record(args, passed, details)
    _append_jsonl(_state_dir(workspace) / "verification.jsonl", record)
    append_event(
        workspace,
        "metric_validated" if passed else "metric_rejected",
        source="cli:verify-file",
        data={"claim_id": args.claim, "passed": passed, "path": details["path"]},
        artifact_ref=details["path"],
    )
    print(json.dumps(record, indent=2))
    return 0 if passed else 1


WORKFLOW_PHASES = ("contract", "map", "experiment", "verify", "package")


def _phase_acceptance(workspace: Path, state_dir: Path, coverage=None) -> list[dict[str, Any]]:
    """Deterministic done/accepted evaluation for each workflow phase.

    ARIS run_state adaptation without model juries: every phase gate here is
    Type-A (disk evidence decides). ``accepted`` requires the phase's durable
    evidence to exist; a phase the agent merely claims is ``pending``. The
    resume pointer is the first non-accepted phase — done-but-unproven work is
    re-audited, never silently carried forward.
    """

    claims = _read_jsonl(state_dir / "claims.jsonl")
    mappings = _read_jsonl(state_dir / "mappings.jsonl")
    runs = _read_jsonl(state_dir / "runs.jsonl")
    verifications = _read_jsonl(state_dir / "verification.jsonl")
    contract = _read_json(state_dir / "contract.json", {})
    contract_ready = contract.get("status") == "ready"
    gates = {
        "contract": bool(claims or contract_ready),
        "map": bool(mappings),
        "experiment": any(item.get('claim_ids') and item.get('returncode') == 0 and not item.get('cancelled')
                          and not item.get('timed_out') and item.get('scope', 'full') == 'full' for item in runs),
        "verify": any(item.get('claim_id') not in {row['id'] for row in claims if row.get('parent_claim')}
                      for item in verifications),
    }
    profile, _ = task_profile(workspace, include_replication=True)
    artifact_ok = check_required_outputs(workspace, required_outputs(workspace, (), include_replication=True))
    gates["package"] = bool(artifact_ok["passed"])
    required = [row for row in (coverage or {}).values() if row['required']]
    if required:
        gates['experiment'] = all(row['complete'] for row in required)
        gates['verify'] = all(row['checked'] for row in required)
        gates['package'] &= gates['verify']
    return [
        {"phase": name, "status": "accepted" if gates[name] else "pending"}
        for name in WORKFLOW_PHASES
    ]


def command_check(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    state_dir = _state_dir(workspace)
    contract = _read_json(state_dir / "contract.json", {})
    contract_required = contract.get("required_outputs")
    contract_required = contract_required if isinstance(contract_required, list) else []
    # Agent-side check must use the paperexec-line profile (include_replication
    # + explicit REPRO_BENCH identity): the generic sniff misprofiles RPLB
    # tasks (task_spec.txt wins) and demanded metric.json on replication tasks.
    profile, _ = _profile(workspace)
    artifact_check = check_required_outputs(
        workspace,
        required_outputs(workspace, contract_required, include_replication=True),
    )
    schema_check = check_output_schema(workspace, profile)
    hygiene = check_state_hygiene(workspace)
    blocked = _read_json(state_dir / "blocked.json", {})
    blocked_reason = blocked.get("reason") if isinstance(blocked, dict) else None
    claim_ids = {item['id'] for item in _read_jsonl(state_dir / 'claims.jsonl') if not item.get('parent_claim')}
    blocks_delivery = bool(blocked_reason and (blocked.get('scope', 'task') != 'experiment'
                            or not claim_ids.difference(blocked.get('claims', []))))
    planned = _read_json(state_dir / 'plans/current.json', {})
    from .goal_coverage import summarize
    coverage = {}
    if planned or getattr(args,'require_plans',False):
        coverage = summarize(workspace, _read_jsonl(state_dir / 'claims.jsonl'), planned,
                             _read_jsonl(state_dir / 'runs.jsonl'), _read_jsonl(state_dir / 'verification.jsonl'), _sha256)
    metric_gaps = {goal:row['missing_metrics'] for goal,row in coverage.items() if row['missing_metrics']}
    pending_full = sorted(goal for goal,row in coverage.items() if row['required'] and not row['checked'])
    passed = bool(
        artifact_check["passed"]
        and not pending_full
        and schema_check["passed"]
        and hygiene["passed"]
        and not blocks_delivery
    )
    phases = _phase_acceptance(workspace, state_dir, coverage)
    resume_phase = next(
        (item["phase"] for item in phases if item["status"] != "accepted"), None
    )
    state_path = state_dir / "state.json"
    state = _read_json(state_path, {})
    state.update(
        {
            "phase": "package" if passed else "incomplete",
            "status": "candidate_complete" if passed else "in_progress",
            "phases": phases,
            "resume_phase": resume_phase,
            "blocked_reason": blocked_reason,
            "external_verification": False,
            "updated_at": _now(),
        }
    )
    _write_json(state_path, state)
    result = {
        "passed": passed,
        "required_outputs": artifact_check["required_outputs"],
        "pending_full_claims": pending_full,
        "goal_coverage": coverage,
        "pending_metrics": metric_gaps,
        "artifacts_complete": bool(artifact_check['passed'] and schema_check['passed']),
        "experiment_blocked": bool(blocked_reason and blocked.get('scope') == 'experiment'),
        "output_schema": schema_check,
        "state_hygiene": hygiene,
        "phases": phases,
        "resume_phase": resume_phase,
        "blocked": bool(blocked_reason),
        "blocked_reason": blocked_reason,
        "blocked_scope": blocked.get("scope", "task") if blocked_reason else None,
        "external_verification": False,
        "note": "This is an Agent-side package check, not independent verification.",
    }
    if not passed:
        result["next"] = (
            "fix the gaps above at their profile-defined paths; "
            f"`{_cli_invocation()} deliver --scaffold` writes skeleton "
            f"files/templates, and `{_cli_invocation()} deliver` packages "
            "the verification ledger"
        )
    append_event(
        workspace,
        "package_checked",
        source="cli:check",
        data={"passed": passed, "resume_phase": resume_phase, "blocked": bool(blocked_reason)},
    )
    print(json.dumps(result, indent=2))
    return 0 if passed else 1


def command_block(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    record = {
        "reason": args.reason,
        "recorded_at": _now(),
        "note": "Agent-declared blocker: external condition prevents further "
        "progress. Distinct from failure — the harness records it as blocked, "
        "not wrong.",
    }
    _write_json(_state_dir(workspace) / "blocked.json", record)
    state_path = _state_dir(workspace) / "state.json"
    state = _read_json(state_path, {})
    state.update({"blocked_reason": args.reason, "updated_at": _now()})
    _write_json(state_path, state)
    append_event(
        workspace,
        "blocked",
        source="cli:block",
        trust="agent_asserted",
        data={"reason": args.reason},
        artifact_ref=".reprostate/blocked.json",
    )
    print(json.dumps(record, indent=2))
    return 0


def _numeric_leaves(obj: Any, prefix: str = ""):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield prefix, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _numeric_leaves(value, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _numeric_leaves(value, f"{prefix}[{index}]")


def _values_from_run_artifacts(workspace: Path) -> dict[str, Any]:
    """Fallback raw material when the agent never ran verify.

    ``paperexec.cli run`` manifests already bind claim IDs to declared
    artifacts; parse the newest parseable numeric artifact per claim so the
    delivery backstop has material even when verification.jsonl is empty
    (the observed "agent died before any verify" mode).
    """

    latest: dict[str, Any] = {}
    for record in _read_jsonl(_state_dir(workspace) / "runs.jsonl"):
        if (record.get('scope', 'full') != 'full' or record.get('settings_mismatch') or record.get('settings_invalid')
                or (record.get('completion') and record['completion']['status'] != 'complete')):
            continue
        claims = [c for c in record.get("claim_ids", []) if isinstance(c, str) and c]
        if not claims:
            continue
        for artifact in record.get("artifacts", []):
            if not isinstance(artifact, dict) or not artifact.get("exists"):
                continue
            rel = artifact.get("path")
            if not isinstance(rel, str):
                continue
            try:
                payload = json.loads((workspace / rel).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            leaves = list(_numeric_leaves(payload))
            if len(leaves) == 1:
                value = leaves[0][1]
            elif isinstance(payload, dict):
                value = payload.get("value")
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
            else:
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                for claim in claims:
                    latest[claim] = value
    return latest


def assemble_deliverable(workspace: Path, *, force: bool = False) -> dict[str, Any]:
    """Incrementally assemble the profile deliverable from the evidence ledgers.

    Harness-side salvage net for the "timeout means zero delivery" failure mode.
    Primary source: ``verify-number`` records in ``verification.jsonl`` (agent
    asserted values). Fallback when that ledger is empty (agent died before any
    verify): the newest parseable numeric artifact per claim from ``runs.jsonl``
    manifests — harness-side raw material that does not depend on agent
    discipline. Values are provenance-marked for auditability.
    """

    profile, _ = task_profile(workspace, include_replication=True)
    target_name = {
        "reproducebench": "metric.json",
        "replicationbench": "outputs.json",
    }.get(profile)
    if target_name is None:
        return {"profile": profile, "written": False, "reason": "profile_has_no_ledger_deliverable"}

    verifications = _read_jsonl(_state_dir(workspace) / "verification.jsonl")
    latest: dict[str, Any] = {}
    verified: dict[str, Any] = {}
    reduced = {row['id'] for row in _read_jsonl(_state_dir(workspace) / 'claims.jsonl') if row.get('parent_claim')}
    for record in verifications:
        if record.get('claim_id') in reduced:
            continue
        details = record.get("details")
        if not isinstance(details, dict):
            continue
        actual = details.get("actual")
        claim = record.get("claim_id")
        if isinstance(claim, str) and claim and isinstance(actual, (int, float)):
            latest[claim] = actual
            if details.get("evidence_precheck") == "verified":
                verified[claim] = actual
    provenance = "assembled_from_ledger"
    if verified and os.environ.get(
        "PAPEREXEC_DISABLE_EVIDENCE_PRECHECK", "0"
    ) != "1":
        # Prefer values whose cited source deterministically contains them.
        latest = verified
        provenance = "assembled_from_evidence_verified_ledger"
    if not latest:
        latest = _values_from_run_artifacts(workspace)
        provenance = "assembled_from_run_artifacts"
    target = workspace / target_name
    if target.exists() and not force:
        return {"profile": profile, "written": False, "reason": "deliverable_already_exists", "path": target_name}
    if not latest:
        return {"profile": profile, "written": False, "reason": "no_numeric_evidence_in_ledgers", "path": target_name}
    payload: dict[str, Any]
    if profile == "reproducebench":
        spec = _read_json(workspace / "task_spec.json", {})
        value = next(iter(latest.values()))
        payload = {
            "task": spec.get("task", workspace.name),
            "metric": "value",
            "value": value,
            provenance: True,
            "claims": latest,
        }
    else:
        # outputs.json must map task_id -> value only: the official checker
        # iterates every top-level key against the withheld reference.
        payload = dict(latest)
    _write_json(target, payload)
    state_path = _state_dir(workspace) / "state.json"
    state = _read_json(state_path, {})
    state["last_deliver_assembly"] = {
        "path": target_name,
        "claims": len(latest),
        "provenance": provenance,
        "updated_at": _now(),
    }
    _write_json(state_path, state)
    return {"profile": profile, "written": True, "path": target_name, "claims": latest}


_SCAFFOLD_REPORT = """# Reproduction Report

## Objective
<!-- one paragraph: what this task reproduces and from which source -->

## Claims
<!-- list each claim ID from claims.jsonl with its status -->

## What was run
<!-- run IDs from .reprostate/runs.jsonl, one line each: command + outcome -->

## Verified results
<!-- claim ID -> value, with the evidence path for each (verified != correct) -->

## Deviations and blockers
<!-- what could not be reproduced and why; use `paperexec block` for external blockers -->
"""


def _scaffold_deliverable(workspace: Path) -> dict[str, Any]:
    """Write skeleton deliverables — as templates, never as passing fakes.

    v4 forensics: asked for a deliverable whose shape they did not know,
    agents guessed (7 runs flunked the gate on metric.json shape). The
    skeletons are deliberately unparsable-as-final values (string
    placeholders) or live beside the real target under a different name, so
    scaffolding can never satisfy the schema gate by accident.
    """

    profile, required = _profile(workspace)
    written: list[str] = []
    report = workspace / "reproduction-report.md"
    if not report.exists():
        report.write_text(_SCAFFOLD_REPORT, encoding="utf-8")
        written.append("reproduction-report.md")
    template: dict[str, str] | None = None
    if profile == "replicationbench" and not (workspace / "outputs.json").exists():
        template = {
            "_note": "copy to outputs.json as {task_id: number} pairs — this template must not be delivered as-is",
            "<task_id>": "<number>",
        }
        name = "outputs.template.json"
    elif profile == "reproducebench" and not (workspace / "metric.json").exists():
        template = {
            "_note": "copy to metric.json and replace ALL values — string placeholders fail the schema gate on purpose",
            "task": "<task id>",
            "metric": "<metric name>",
            "value": "<number>",
        }
        name = "metric.template.json"
    if template is not None:
        (workspace / name).write_text(
            json.dumps(template, indent=2) + "\n", encoding="utf-8"
        )
        written.append(name)
    return {
        "profile": profile,
        "required_outputs": required,
        "written": written,
        "note": "skeletons are templates, not deliverables — placeholders must be replaced with real values",
    }


def command_deliver(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    if args.scaffold:
        result = _scaffold_deliverable(workspace)
        print(json.dumps(result, indent=2))
        return 0
    result = assemble_deliverable(workspace, force=args.force)
    if result.get("written"):
        append_event(
            workspace,
            "deliverable_written",
            source="cli:deliver",
            data={"profile": result.get("profile"), "claims": result.get("claims")},
            artifact_ref=str(result.get("path", "")) or None,
        )
    print(json.dumps(result, indent=2))
    return 0 if result.get("written") else 1


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    result = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            result.append(value)
    return result


def command_status(args: argparse.Namespace) -> int:
    workspace = _workspace(args.workspace)
    state_dir = _state_dir(workspace)
    state = _read_json(state_dir / "state.json", {})
    budget = _budget_state(workspace)
    if budget is not None:
        # snapshot persists the signal for feature-incidence readout even if
        # the agent never calls status again before dying
        _record_budget_snapshot(state_dir, budget)
        if budget.get("budget_directive") == "wrap_up":
            print(
                "budget_directive=wrap_up: stop opening new subtasks — verify, "
                "deliver, and package what is already proven (the wall clock is "
                "the only hard stop and it will not extend)",
                file=sys.stderr,
            )
    runs = _read_jsonl(state_dir / "runs.jsonl")
    verifications = _read_jsonl(state_dir / "verification.jsonl")
    iterations = _read_jsonl(state_dir / "iterations.jsonl")
    errors = Counter(str(item.get("error_type", "unknown")) for item in runs)
    phases = state.get("phases") or _phase_acceptance(workspace, state_dir)
    resume_phase = next(
        (item["phase"] for item in phases if item.get("status") != "accepted"),
        None,
    )
    print(
        json.dumps(
            {
                "state": state,
                "phases": phases,
                "resume_phase": resume_phase,
                "stale_count": state.get("stale_count", 0),
                "pivot_directive": state.get("pivot_directive"),
                "blocked_reason": state.get("blocked_reason"),
                "iteration_count": len(iterations),
                "run_count": len(runs),
                "run_error_types": dict(errors),
                "verification_count": len(verifications),
                "verification_passed": sum(bool(item.get("passed")) for item in verifications),
                "last_run": runs[-1] if runs else None,
                "control": reduce_state(workspace, include_budget=False),
                **({"budget": budget} if budget is not None else {}),
            },
            indent=2,
        )
    )
    return 0


def command_journal(args: argparse.Namespace) -> int:
    from .module_screen import journal_memory
    workspace = _workspace(args.workspace)
    if os.environ.get("PAPEREXEC_JOURNAL_RETRIEVAL", "off") != "related-v1":
        raise ValueError("journal retrieval is not enabled")
    memory = journal_memory(workspace, args.query, args.limit)
    _append_jsonl(_state_dir(workspace) / "journal-retrievals.jsonl", {
        "query": args.query, "returned_runs": [r["run_id"] for r in memory["related"]], "recorded_at": _now(),
    })
    print(json.dumps(memory, indent=2))
    return 0


def command_context_read(args: argparse.Namespace) -> int:
    from .context_working_set import retrieve
    print(json.dumps(retrieve(_workspace(args.workspace), args.object_id,
                             offset=args.offset, maximum=args.max_chars), ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="paperexec", description="Compact scientific reproduction state and evidence tools")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    init = subparsers.add_parser("init", help="initialize .reprostate and a compact repository index")
    init.add_argument("--workspace", default=".")
    init.add_argument("--max-files", type=int, default=5000)
    init.set_defaults(handler=command_init)

    run = subparsers.add_parser("run", help="run a command while saving durable logs and a compact result")
    run.add_argument("--workspace", default=".")
    run.add_argument("--claim", action="append", default=[])
    run.add_argument("--purpose", default="")
    run.add_argument(
        "--hypothesis",
        default="",
        help="scientific reason this branch may improve or diagnose the result",
    )
    run.add_argument(
        "--parent-run",
        default="",
        help="run id this experiment branches from (AIDE-style journal edge)",
    )
    run.add_argument(
        "--stop-condition",
        default="",
        help="observable condition for accepting, stopping, or pivoting this run",
    )
    run.add_argument(
        "--resource",
        choices=("auto", "cpu", "gpu"),
        default="auto",
        help="resource intent; multiple isolated trials remain allowed",
    )
    run.add_argument(
        "--resource-id",
        default="",
        help="optional concrete lease id, e.g. GPU index; only identical active ids conflict",
    )
    run.add_argument(
        "--artifact-namespace",
        default="",
        help="optional output directory that all declared artifacts must stay under",
    )
    run.add_argument("--artifact", action="append", default=[])
    run.add_argument("--timeout", type=int, default=0)
    run.add_argument("--propagate-exit", action="store_true")
    run.add_argument(
        "--background",
        action="store_true",
        help="detach long-running jobs; poll/finalize later with `attach` (never `sleep N; tail`)",
    )
    run.add_argument("command", nargs=argparse.REMAINDER)
    run.set_defaults(handler=command_run)

    attach = subparsers.add_parser(
        "attach",
        help="check a background run, bounded-wait for it, or kill+finalize it",
    )
    attach.add_argument("run_id")
    attach.add_argument("--workspace", default=".")
    attach.add_argument(
        "--wait",
        type=int,
        default=0,
        help="poll up to this many seconds for completion instead of returning immediately",
    )
    attach.add_argument(
        "--kill",
        action="store_true",
        help="stop the registered job and finalize its ledger record",
    )
    attach.add_argument("--propagate-exit", action="store_true")
    attach.set_defaults(handler=command_attach)

    number = subparsers.add_parser("verify-number", help="record a deterministic numeric self-check")
    number.add_argument("--workspace", default=".")
    number.add_argument("--claim", required=True)
    number.add_argument("--actual", required=True)
    number.add_argument("--expected", required=True)
    number.add_argument("--abs-tol", type=float, default=0.0)
    number.add_argument("--rel-tol", type=float, default=0.0)
    number.add_argument(
        "--evidence",
        default="",
        help="file that contains the actual value, as <relative/path>[:<line>] — not a description",
    )
    number.add_argument(
        "--deliver-key",
        default="",
        help="merge this value into outputs.json immediately (incremental delivery; survives early exit)",
    )
    number.set_defaults(handler=command_verify_number, verify_kind="number")

    file_check = subparsers.add_parser("verify-file", help="record a deterministic file self-check")
    file_check.add_argument("--workspace", default=".")
    file_check.add_argument("--claim", required=True)
    file_check.add_argument("--path", required=True)
    file_check.add_argument("--nonempty", action="store_true")
    file_check.add_argument("--sha256")
    file_check.set_defaults(handler=command_verify_file, verify_kind="file")

    check = subparsers.add_parser("check", help="check task-required deliverables without claiming external verification")
    check.add_argument("--workspace", default=".")
    check.set_defaults(handler=command_check)

    deliver = subparsers.add_parser(
        "deliver",
        help="assemble the profile deliverable (metric.json/outputs.json) from the verification ledger",
    )
    deliver.add_argument("--workspace", default=".")
    deliver.add_argument("--force", action="store_true", help="overwrite an existing deliverable")
    deliver.add_argument(
        "--scaffold",
        action="store_true",
        help="write skeleton deliverables/templates instead of assembling from the ledger",
    )
    deliver.set_defaults(handler=command_deliver)

    block = subparsers.add_parser(
        "block",
        help="declare an external blocker (distinct from failure); harness records blocked, not wrong",
    )
    block.add_argument("--workspace", default=".")
    block.add_argument("--reason", required=True)
    block.set_defaults(handler=command_block)

    status = subparsers.add_parser("status", help="print compact progress and failure statistics")
    status.add_argument("--workspace", default=".")
    status.set_defaults(handler=command_status)
    journal = subparsers.add_parser("journal", help="retrieve related experiment records (opt-in)")
    journal.add_argument("--workspace", default=".")
    journal.add_argument("--query", default="")
    journal.add_argument("--limit", type=int, choices=range(1, 6), default=3)
    journal.set_defaults(handler=command_journal)
    context_read = subparsers.add_parser("context-read", help="recover an exact archived tool observation")
    context_read.add_argument("object_id")
    context_read.add_argument("--workspace", default=".")
    context_read.add_argument("--offset", type=int, default=0)
    context_read.add_argument("--max-chars", type=int, default=6000)
    context_read.set_defaults(handler=command_context_read)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.handler(args))
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
