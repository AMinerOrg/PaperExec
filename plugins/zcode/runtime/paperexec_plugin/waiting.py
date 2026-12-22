"""Wait in the local tool process and return bounded, incremental observations."""
import contextlib
import io
import json
from pathlib import Path
import re
import shlex
from paperexec.portable import quote_arg
import sys
import time

from .features import budgets, event
from .storage import lock, read_json, write_json


def wait_command(args):
    root = Path(args.workspace)
    if not re.fullmatch(r"run-\d+", args.run_id) or not 0 < args.seconds <= 300:
        raise ValueError("wait needs a registered run ID and 0 < --seconds <= 300")
    guard = lock(root / '.reprostate/plugin' / ('wait-' + args.run_id + '.lock'), timeout=0)
    try:
        with guard:
            return wait_once(args, root)
    except TimeoutError as exc:
        if 'Task is busy' not in str(exc):
            raise
        print(json.dumps({'run_id':args.run_id, 'status':'busy', 'note':'An observer or ledger operation is already active; do other work, do not start another timer.'}))
        return 0


def wait_once(args, root):
    from paperexec import cli as core
    from paperexec.job_worker import process_identity
    job = read_json(root / ".reprostate/runs" / args.run_id / "job.json", {})
    if not job:
        raise ValueError("Use run --background first; wait never starts or restarts jobs")
    clocks = budgets(root)
    bounds = [clocks[k] for k in ("phase_remaining_seconds", "total_remaining_seconds") if clocks[k] is not None]
    remaining = min(bounds) if bounds else None
    seconds = min(args.seconds, max(0, remaining)) if remaining is not None else args.seconds
    pid = job.get("pid")
    if job.get("status") == "running" and pid and core._pid_alive(pid):
        if not job.get("process_identity") or process_identity(pid) != job["process_identity"]:
            raise ValueError("Worker identity changed; inspect the job instead of waiting on a reused PID")
    started = time.monotonic()
    deadline = started + seconds
    while job.get("status") != "done" and time.monotonic() < deadline:
        if core._job_returncode(job, root) is not None or not (pid and core._pid_alive(pid)):
            break
        time.sleep(min(.5, max(0, deadline - time.monotonic())))
    # Finalize exactly once through the existing implementation, without its repeated tails.
    with lock(root / '.reprostate/plugin/command.lock'):
        return finish_wait(root, args, started, remaining)


def finish_wait(root, args, started, remaining):
    from paperexec import cli as core
    from .features import after_command
    parsed = core.build_parser().parse_args(["attach", args.run_id, "--workspace", str(root), "--wait", "0"])
    with contextlib.redirect_stdout(io.StringIO()):
        core.command_attach(parsed)
    job = read_json(root / ".reprostate/runs" / args.run_id / "job.json")
    path = root / ".reprostate/plugin/wait-cursors.json"
    cursors = read_json(path, {})
    cursor = cursors.setdefault(args.run_id, {})
    output = {}
    for key in ("stdout", "stderr"):
        name = job.get(key)
        p = (root / name).resolve() if isinstance(name, str) else None
        if p is None or not p.is_relative_to(root) or not p.is_file():
            continue
        st = p.stat()
        old = cursor.get(key, {})
        offset = old.get("offset", 0) if old.get("inode") == st.st_ino else 0
        if offset > st.st_size:
            offset = 0
        begin = max(offset, st.st_size - 4096)
        with p.open("rb") as stream:
            stream.seek(begin)
            data = stream.read(min(4096, max(0, st.st_size - begin)))
        output[key] = {"new_text": data.decode(errors="replace"), "omitted_bytes": begin - offset}
        cursor[key] = {"offset": begin + len(data), "inode": st.st_ino}
    write_json(path, cursors)
    try:
        after_command(root, 'wait')
    except (OSError, ValueError, TimeoutError) as exc:
        print(json.dumps({'preservation_error': str(exc)}), file=sys.stderr)
    value = {"run_id": args.run_id, "status": job.get("status"), "returncode": job.get("returncode"),
             "waited_seconds": round(time.monotonic() - started, 3), "logs": output,
             "phase_budget_exhausted": remaining is not None and time.monotonic() - started >= remaining,
             "note": "Local wait; no inference, restart, or scientific validity assertion."}
    event(root, "wait", "bounded_wait", run_id=args.run_id, wait_seconds=value["waited_seconds"],
          output_chars=sum(len(v["new_text"]) for v in output.values()))
    print(json.dumps(value))
    return 0


def hint(root, event_value, marker, cli):
    from paperexec.control import active_job_observations
    jobs = [j for j in active_job_observations(root) if j["health"] == "running"]
    if not jobs:
        marker.pop("idle_wait", None)
        return ""
    key = [[j["run_id"], j.get("output_bytes"), j.get('output_mtime_ns')] for j in jobs]
    old = marker.setdefault("idle_wait", {})
    command = event_value.command.strip()
    polling = bool(re.fullmatch(r"(?:true|:|echo\s+['\"]?\.?['\"]?|date(?:\s+.*)?)", command))
    # Also observe repeated, byte-identical read-only queries; never intercept the command.
    repeated = False
    query = re.fullmatch(r'(?:date\s*;\s*)?(?:tail|head|grep|rg|wc|stat)\s+([^;&|<>\n]+)(?:\s*;\s*date)?', command)
    if query or event_value.tool == 'Read':
        try:
            tokens = shlex.split(query[1]) if query else [(event_value.arguments or {}).get('file_path')]
            referenced = {(Path(event_value.cwd) / token).resolve() for token in tokens if isinstance(token, str)}
            for job in jobs:
                row = read_json(root / '.reprostate/runs' / job['run_id'] / 'job.json', {})
                if any((root / row[k]).resolve() in referenced for k in ('stdout', 'stderr') if row.get(k)):
                    repeated = True
                    break
        except (ValueError, OSError):
            pass
    count = old.get("count", 0) + 1 if (polling or repeated) and old.get("jobs") == key else 0
    old.update(jobs=key, count=count)
    now = time.time()
    if count < 3 or now - old.get("hint_at", 0) < 300:
        return ""
    old["hint_at"] = now
    event(root, "wait", "idle_hint", run_id=jobs[0]["run_id"], repeated_observations=count)
    if len(jobs) != 1:
        return f'Multiple registered jobs are running; use {cli} jobs --workspace {quote_arg(str(root))} to identify the relevant run before waiting.'
    return (f"Registered job {jobs[0]['run_id']} is still running; repeated queries with no observed job log progress. "
            f"If only waiting, use {cli} wait {jobs[0]['run_id']} --workspace {quote_arg(str(root))} --seconds 60 "
            "with a host tool timeout that accommodates the wait. It waits locally without model calls; "
            "silence does not establish training failure.")
