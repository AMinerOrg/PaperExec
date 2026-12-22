"""Optional scientific execution tools. No model calls, advice engine or new clocks.

Selection is immutable package data: disabled skills are also omitted at build time.
Evidence observations and agent assertions are distinct from scientific validation.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
from paperexec.portable import format_command, quote_arg
import statistics
import time

from .storage import config, lock, read_json, relative_output, write_json

NAMES = ("budget_facts", "execution_smoke", "protocol_audit", "experiment_diagnosis", "evidence_preservation")
STATE = ".reprostate/plugin"


def policy():
    value = json.loads(Path(__file__).with_name("features.json").read_text(encoding='utf-8'))
    if value.get("schema") != 1 or set(value.get("features", {})) != set(NAMES):
        raise ValueError("Invalid scientific feature policy")
    if any(type(v) is not bool for v in value["features"].values()):
        raise ValueError("Feature switches must be booleans")
    return value


def enabled(name):
    return policy()["features"][name]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def records(path):
    if not path.is_file():
        return []
    result = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                result.append(item)
        except ValueError:
            pass
    return result


def event(root, feature, action, **values):
    path = root / STATE / "feature-events.jsonl"
    with lock(path.with_suffix(".lock")):
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), "feature": feature, "action": action,
                                "phase": os.environ.get("PAPEREXEC_PLUGIN_HOST_PHASE", "interactive"),
                                **values}, ensure_ascii=False) + "\n")


def emit(root, feature, action, value, started):
    text = json.dumps(value, ensure_ascii=False)
    event(root, feature, action, helper_seconds=time.monotonic() - started, output_chars=len(text))
    print(text)
    return 0


def file_fact(root, name, limit=16 * 1024 * 1024):
    name = relative_output(root, name)
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular task file: " + name)
    before = path.stat()
    value = {"path": name, "size": before.st_size, "mtime_ns": before.st_mtime_ns, "sha256": None}
    if before.st_size <= limit:
        data = path.read_bytes()
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("File changed during inspection: " + name)
        value["sha256"] = hashlib.sha256(data).hexdigest()
    return value


def inputs(root, names):
    result = [file_fact(root, n) for n in sorted(set(names))]
    if any(not f["sha256"] for f in result):
        raise ValueError("Version inputs must be bounded code/config files; identify large data by a small manifest")
    return [{"path": f["path"], "sha256": f["sha256"]} for f in result]


def run_record(root, run_id, allow_active=False):
    if not re.fullmatch(r"run-[0-9]+", run_id):
        raise ValueError("Expected a registered run ID")
    directory = root / ".reprostate/runs" / run_id
    value = read_json(directory / "manifest.json")
    if value is None and allow_active:
        value = read_json(directory / "job.json")
    if not value:
        raise ValueError("Unknown or unfinished run: " + run_id)
    return value


def budgets(root, now=None):
    now = time.time() if now is None else now
    execution = read_json(root / STATE / "execution.json", {})
    phase = read_json(root / STATE / "phase.json", {})
    if phase.get("execution_id") != execution.get("execution_id"):
        phase = {}
    def remaining(deadline):
        return round(max(0., deadline - now), 1) if type(deadline) in (float, int) and math.isfinite(deadline) else None
    from .planning import constraints
    deadline, _ = constraints(root)
    return {"total_remaining_seconds": remaining(deadline),
            "phase": phase.get("phase", "interactive"),
            "phase_remaining_seconds": remaining(phase.get("deadline") or deadline),
            "landing_reserve_seconds": phase.get("landing_reserve_seconds"),
            "source": "existing launcher deadlines; no additional allowance"}


def facts(root, now=None):
    """Observe explicit progress; log byte growth is never interpreted as work."""
    from .phases import allocation
    from paperexec.control import active_job_observations
    from paperexec.module_screen import progress_from_log, tail
    now = time.time() if now is None else now
    state_path = root / STATE / "progress-observations.json"
    jobs = []
    with lock(state_path.with_suffix(".lock")):
        history = read_json(state_path, {})
        changed = False
        observations = active_job_observations(root)
        for observation in observations[-8:]:
            rid = observation["run_id"]
            job = read_json(root / ".reprostate/runs" / rid / "job.json", {})
            name = job.get("stdout")
            path = (root / name).resolve() if isinstance(name, str) else None
            progress = None
            samples = history.get(rid, [])
            if path and path.is_relative_to(root) and path.is_file():
                progress = progress_from_log(tail(path), job.get("command", []))
                if progress:
                    current = {"at": min(now, path.stat().st_mtime), **progress}
                    if samples and (current["observed"] < samples[-1]["observed"] or
                                    current["total"] != samples[-1]["total"] or current["unit"] != samples[-1]["unit"]):
                        samples = []
                    if not samples or (current["observed"] > samples[-1]["observed"] and current["at"] > samples[-1]["at"]):
                        samples = (samples + [current])[-6:]
                        history[rid] = samples
                        changed = True
            rates = [(b["at"] - a["at"]) / (b["observed"] - a["observed"])
                     for a, b in zip(samples, samples[1:])
                     if b["observed"] > a["observed"] and b["at"] > a["at"]]
            per_unit = statistics.median(rates) if rates else None
            fresh = bool(samples and now - samples[-1]["at"] <= 600)
            eta = round(per_unit * (progress["total"] - progress["observed"]), 1) if per_unit and progress and fresh else None
            jobs.append({"run_id": rid, "health": observation["health"], "progress": progress,
                         'allocation': allocation(root / '.reprostate/runs' / rid, job, now),
                         "seconds_per_unit": round(per_unit, 4) if per_unit else None,
                         "training_remaining_seconds": eta, "observed_intervals": len(rates),
                         "last_progress_at": samples[-1]["at"] if samples else None,
                         "progress_source": name, "recent_progress": fresh})
        if changed:
            live = {o["run_id"] for o in observations}
            write_json(state_path, {k: v for k, v in history.items() if k in live})
    from . import planning, compute, portfolio
    selected = planning.current(root)
    unique = {ident:planning.load_plan(root,ident) for ident in dict.fromkeys(selected.values())}
    routes = {goal:unique[ident] for goal,ident in selected.items()}
    history = records(root / '.reprostate/runs.jsonl')
    active = {read_json(root/'.reprostate/runs'/job['run_id']/'execution-info.json',{}).get('plan_id') for job in jobs}
    plans = []
    for plan in unique.values():
        waiting = portfolio.prerequisites(plan,routes,history,root)
        latest = next((row for row in reversed(history) if row.get('plan_id')==plan['plan_id']),{})
        action = 'verify_existing' if portfolio.completed(latest) else 'wait_for_dependency' if waiting else {
            'ready':'inspect_failure' if latest else 'run_current','needs_approval':'wait_for_owner',
            'waiting_reservation':'wait_for_jobs','needs_pilot':'calibrate','needs_download':'prepare_materials',
        }.get(plan['status'],'inspect_blocker')
        if plan['plan_id'] in active:
            action = 'wait_for_jobs'
        plans.append(dict(claim=plan['claim'],claim_ids=portfolio.goals(plan),goal_outputs=plan.get('goal_outputs',{}),plan_id=plan['plan_id'],status=plan['status'],executor=plan['executor'],
                          waiting_for=waiting,background=plan.get('background_recommended',False),
                          last_run=latest.get('run_id'),request_id=latest.get('request_id'),next_action=action))
    unplanned = [row['id'] for row in records(root/'.reprostate/claims.jsonl') if not row.get('parent_claim')
                 and row['id'] not in routes and (row.get('type')!='qualitative' or row.get('metrics'))]
    registered = {row['id'] for row in records(root/'.reprostate/claims.jsonl')}
    drafts = read_json(root/'.reprostate/plugin/claim-drafts.json',{})
    return {"budget": budgets(root, now), "jobs": jobs, 'probe_budget': probe_budget(root), 'plans':plans, 'unplanned_claims':unplanned,
            'draft_claims':[rows[-1] for goal,rows in drafts.items() if rows and goal not in registered],
            'execution_summary':compute.execution_summary(root,history),
            'compute_remaining':compute.remaining(root),'pilot_budget':compute.pilot_budget(root),
            "coverage": "registered jobs only; unknown without repeated explicit progress",
            "eta_scope": "recent observed rate extrapolation, not a confidence bound; future evaluation/save/setup excluded",
            "evaluation_seconds": None, "evaluation_note": "not inferred from purpose text; use recorded run durations"}


def facts_key(value):
    b = value["budget"]
    def bucket(seconds):
        return None if seconds is None else int(seconds // 300)
    return digest({"phase": b["phase"], "remaining_band": bucket(b["phase_remaining_seconds"]),
                   "jobs": [{"id": j["run_id"], "health": j["health"],
                             "progress_band": int(10 * j["progress"]["observed"] / j["progress"]["total"]) if j["progress"] else None,
                             "eta_band": bucket(j["training_remaining_seconds"]), "recent": j["recent_progress"]}
                            for j in value["jobs"]]})


def command_facts(args):
    started = time.monotonic()
    root = Path(args.workspace)
    return emit(root, "budget_facts", "observed", facts(root), started)


def smoke_check(args):
    started = time.monotonic()
    root = Path(args.workspace)
    versions = inputs(root, args.input)
    key = digest({"inputs": versions, "covers": sorted(args.covers)})
    path = root / STATE / "smoke-checks.json"
    cache = read_json(path, {})
    old = cache.get(key)
    reusable = bool(old)
    if old:
        try:
            reusable = inputs(root, [v["path"] for v in old["artifacts"]]) == old["artifacts"]
        except (OSError, ValueError):
            reusable = False
    if not args.run:
        result = {"reusable": reusable, "record": old if reusable else None,
                  "scope": "same declared inputs/artifacts; coverage is agent-declared, not scientific certification"}
    else:
        run = run_record(root, args.run)
        ok = (run.get("returncode") == 0 and not run.get("timed_out")
              and all(a.get("exists") for a in run.get("artifacts", [])))
        artifact_names = [a["path"] for a in run.get("artifacts", []) if a.get("exists") and a.get("path")]
        artifact_facts = [file_fact(root, name) for name in artifact_names]
        cacheable = all(f["sha256"] for f in artifact_facts)
        if cacheable:
            produced = {a.get('path'): a.get('sha256') for a in run.get('artifacts', [])}
            cacheable = all(produced.get(f['path']) == f['sha256'] for f in artifact_facts)
        artifact_versions = [{"path": f["path"], "sha256": f["sha256"]} for f in artifact_facts]
        result = {"run_id": args.run, "inputs": versions, "covers": sorted(args.covers),
                  "execution_passed": ok, "cacheable": cacheable, "artifacts": artifact_versions,
                  "coverage_source": "agent assertion; inspect the actual command and outputs",
                  "scientific_validity": "unassessed"}
        if ok and cacheable:
            cache[key] = result
            write_json(path, cache)
        elif key in cache:
            del cache[key]
            write_json(path, cache)
    return emit(root, "execution_smoke", "recorded" if args.run else "cache_lookup", result, started)


def require_claim(root, claim):
    known = [v['id'] for v in records(root / '.reprostate/claims.jsonl') if v.get('id')]
    if claim not in known:
        raise ValueError(f'Unknown claim {claim!r}. Registered IDs: {", ".join(known) or "none"}. '
                         f'Use an existing --claim or register first: claim --id ID --description DESCRIPTION --workspace {quote_arg(str(root))}')


def protocol_note(args):
    root = Path(args.workspace)
    started = time.monotonic()
    require_claim(root, args.claim)
    if getattr(args, 'note', None) is not None or (not args.field and any([args.value, args.source, args.implementation, args.locator])):
        raise ValueError('Free-form --note is not supported. Use protocol-note --claim ' + quote_arg(args.claim) +
                         ' --field unit --value VALUE --source FILE --locator LOCATION --implementation CODE --workspace ' + quote_arg(str(root)))
    path = root / STATE / "protocol-notes.json"
    notes = read_json(path, [])
    if args.field:
        if not args.source or not args.locator or args.value is None or not args.implementation:
            raise ValueError("A protocol note needs source, locator, value and implementation")
        note = {"claim": args.claim, "field": args.field, "value": args.value,
                "source": args.source, "locator": args.locator,
                "inputs": inputs(root, [args.source, *args.implementation]),
                "evidence_kind": "agent_asserted_protocol_with_source", "at": time.time()}
        notes.append(note)
        write_json(path, notes)
    selected = {}
    for n in notes:
        if n["claim"] == args.claim:
            selected[n["field"]] = n
    result = []
    for note in selected.values():
        try:
            current = inputs(root, [v["path"] for v in note["inputs"]]) == note["inputs"]
        except (ValueError, OSError):
            current = False
        result.append({**note, "inputs_unchanged": current})
    return emit(root, "protocol_audit", "recorded" if args.field else "inspected",
                {"notes": result, "scientific_validity": "unassessed; check units, formulas and actual evidence"}, started)


def diagnose(args):
    root = Path(args.workspace)
    started = time.monotonic()
    run = run_record(root, args.run)
    if run.get("returncode") == 0 and not run.get("timed_out"):
        raise ValueError("This command diagnoses execution failures; use protocol checks for numerical disagreements")
    path = root / STATE / "diagnoses.json"
    episodes = read_json(path, {})
    # A retry belongs to its original episode even if the error text changes.
    eid = next((k for k, v in episodes.items() if args.run in [v["initial_run"], *v["retry_runs"]]), args.run)
    if eid not in episodes:
        episodes[eid] = {"initial_run": args.run, "claim_ids": run.get("claim_ids", []),
                         "retry_runs": [], "attempts": [], "created_at": time.time()}
        from .improvements import enabled as improved
        if improved("skills"):
            from .workflow import implementation_versions
            episodes[eid]["implementation_before"] = implementation_versions(root, run, getattr(args, "implementation", []))
        write_json(path, episodes)
    from paperexec.module_screen import tail
    evidence = {}
    for key in ("stdout", "stderr"):
        name = run.get(key)
        p = (root / name).resolve() if isinstance(name, str) else None
        if p and p.is_relative_to(root) and p.is_file():
            evidence[key] = {"path": name, "tail": tail(p, 4096)}
    value = {"episode": eid, **episodes[eid], "error_type": run.get("error_type"), "evidence": evidence,
             "remaining_repair_attempts": max(0, policy()["limits"]["repair_attempts_per_episode"] - len(episodes[eid]["attempts"]))}
    return emit(root, "experiment_diagnosis", "diagnosed", value, started)


def allow_experiment(root, claims):
    if os.environ.get("PAPEREXEC_PLUGIN_HOST_PHASE") == "recovery":
        raise ValueError("Landing cannot start experiments")
    blocker = read_json(root / ".reprostate/blocked.json", {})
    if blocker.get("reason") and (blocker.get("scope", "task") == "task" or set(claims) & set(blocker.get("claims", []))):
        raise ValueError("The affected experiment is blocked")


def repair(args):
    from paperexec import cli as core
    root = Path(args.workspace)
    path = root / STATE / "diagnoses.json"
    episodes = read_json(path, {})
    episode = episodes.get(args.episode)
    if not episode:
        raise ValueError("Inspect a registered failure with diagnose first")
    allow_experiment(root, episode["claim_ids"])
    limits = policy()["limits"]
    if len(episode["attempts"]) >= limits["repair_attempts_per_episode"]:
        raise ValueError("Repair episode limit reached; preserve evidence and consider independent work")
    versions = inputs(root, args.changed)
    from .improvements import enabled as improved
    if improved("skills"):
        before = {v["path"]: v["sha256"] for v in episode.get("implementation_before", [])}
        if not versions or any(v["path"] not in before for v in versions):
            raise ValueError("diagnose --implementation must record the affected code/config BEFORE editing")
        if all(before[v["path"]] == v["sha256"] for v in versions):
            raise ValueError("No recorded implementation changed; do not validate an unchanged repair")
        if all(Path(v["path"]).suffix in {".md", ".rst"} for v in versions):
            raise ValueError("A prose-only change is not an implementation repair")
    if not args.hypothesis.strip() or any(a["hypothesis"] == args.hypothesis and a["changed"] == versions for a in episode["attempts"]):
        raise ValueError("A retry needs a new hypothesis or changed implementation")
    if not 0 < args.timeout <= limits["repair_seconds_per_attempt"]:
        raise ValueError("Repair validation timeout must be positive and at most 120 seconds")
    remaining = budgets(root)["phase_remaining_seconds"]
    if remaining is not None and remaining < 1:
        raise ValueError("No phase budget remains")
    timeout = min(args.timeout, int(remaining)) if remaining is not None else args.timeout
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise ValueError("Supply a bounded validation command after --")
    argv = ["run", "--workspace", str(root), "--purpose", "validate repair", "--parent-run", episode["initial_run"],
            "--hypothesis", args.hypothesis, "--timeout", str(timeout)]
    for cid in episode["claim_ids"]:
        argv += ["--claim", cid]
    for a in args.artifact:
        argv += ["--artifact", relative_output(root, a)]
    from .cli import parser
    parsed = parser().parse_args(argv + ["--", *command])
    from .executor import select
    original = run_record(root, episode['initial_run'])
    parsed.executor = original.get('executor', 'local')
    if parsed.executor == 'ssh' and original.get('ssh_target') != os.getenv('PAPEREXEC_SSH_TARGET'):
        raise ValueError('Select the original SSH destination before validating this repair')
    parsed.upload = args.upload
    parsed.keep_sandbox = False
    parsed.runner = select(root, parsed)
    parsed.execution_info = {'scope': 'repair'}
    if parsed.executor == 'ssh':
        from . import task_environment
        parsed.execution_info['ssh_target'] = parsed.runner.spec['target']
        task_environment.prepare(root, parsed, parsed.execution_info)
    if os.getenv('PAPEREXEC_COMPUTE_SECONDS') is not None:
        from . import compute
        left = compute.remaining(root)
        if left is not None and left < 1:
            raise ValueError('实验预算已用完，不能启动修复验证')
        os.environ['PAPEREXEC_METER'] = '1'
        parsed.execution_info['compute_remaining'] = left
    before = {r["run_id"] for r in records(root / ".reprostate/runs.jsonl")}
    episode["attempts"].append({"hypothesis": args.hypothesis, "changed": versions, "at": time.time()})
    write_json(path, episodes)  # reserve attempt before executing, including interrupted attempts
    started = time.monotonic()
    try:
        return core.command_run(parsed)
    finally:
        added = [r for r in records(root / ".reprostate/runs.jsonl") if r["run_id"] not in before]
        episode["retry_runs"] += [r["run_id"] for r in added]
        if added:
            episode["attempts"][-1]["execution_passed"] = added[-1]["returncode"] == 0 and not added[-1]["timed_out"]
            if improved("skills"):
                episode["attempts"][-1]["assessment"] = ("inconclusive_timeout" if added[-1]["timed_out"] else
                    "execution_passed_science_unassessed" if added[-1]["returncode"] == 0 else "validation_failed")
                episode["implementation_before"] = versions
        write_json(path, episodes)
        event(root, "experiment_diagnosis", "repair_validation", experiment_seconds=time.monotonic() - started,
              runs=[r["run_id"] for r in added])


def preserve(root, run, names, version_names=(), note="", next_command=None):
    limits = policy()["limits"]
    path = root / STATE / "preserved.json"
    index = read_json(path, [])
    versions = inputs(root, version_names)
    files = []
    remaining = limits["preserve_batch_bytes"]
    for name in sorted(set(names)):
        fact = file_fact(root, name, min(limits["preserve_file_bytes"], remaining))
        original = next((a for a in run.get("artifacts", []) if isinstance(a, dict) and a.get("path") == name), {})
        fact["matches_finalized_run_artifact"] = (fact["sha256"] == original["sha256"]
                                                  if fact["sha256"] and original.get("sha256") else None)
        fact["retained_copy"] = None
        if fact["sha256"]:
            data = (root / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != fact["sha256"]:
                raise ValueError("Artifact changed during preservation: " + name)
            dest = root / STATE / "preserved" / fact["sha256"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                # Immutable content address; an incomplete write never becomes an indexed copy.
                import tempfile
                fd, tmp = tempfile.mkstemp(dir=dest.parent)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, dest)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            fact["retained_copy"] = dest.relative_to(root).as_posix()
            remaining -= fact["size"]
        files.append(fact)
    row = {"run_id": run["run_id"], "producer_finished": "returncode" in run,
           "returncode": run.get("returncode"), "timed_out": run.get("timed_out"),
           "inputs": versions, "files": files, "note": note, "next_command": next_command,
           "scientific_validity": "unassessed", "large_file_policy": "reference only; no durability or content identity guarantee"}
    key = digest(row)
    if not any(v["key"] == key for v in index):
        index.append({"key": key, "at": time.time(), **row})
        write_json(path, index)
        event(root, "evidence_preservation", "preserved", run_id=run["run_id"], files=len(files),
              copied_bytes=limits["preserve_batch_bytes"] - remaining)
    return row


def preserve_command(args):
    root = Path(args.workspace)
    started = time.monotonic()
    value = preserve(root, run_record(root, args.run, allow_active=True), args.artifact, args.input, args.note, args.next_command)
    return emit(root, "evidence_preservation", "inspected", value, started)


def after_command(root, subcommand, *, archive=True):
    if subcommand in ('run','attach','wait','repair','check'):
        from . import compute
        summary = compute.execution_summary(root,records(root/'.reprostate/runs.jsonl'))
        write_json(root/STATE/'execution-summary.json',summary)
    if archive:
        from .stage_records import archive_milestone
        archive_milestone(root,subcommand)
    if not enabled("evidence_preservation") or subcommand not in {"run", "attach", "repair", "wait"}:
        return
    path = root / STATE / "preservation-cursor.json"
    seen = read_json(path, [])
    for run in records(root / ".reprostate/runs.jsonl"):
        rid = run.get("run_id")
        if not rid or rid in seen:
            continue
        names = [a["path"] for a in run.get("artifacts", []) if a.get("exists") and a.get("path")]
        if names:
            preserve(root, run, names, note="automatic registered-run snapshot; inspect provenance before claiming validity")
        seen.append(rid)
    write_json(path, seen)
    from .improvements import enabled as improved
    if improved("resume"):
        from .continuity import preserve_pending
        preserve_pending(root)


def reuse_probe(root, args):
    if not getattr(args, 'probe_input', None):
        return False
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if (not args.probe or args.background or args.artifact or args.claim or args.timeout <= 0
            or len(command) < 2 or command[1] not in args.probe_input or not command[1].endswith('.py')):
        raise ValueError('Reuse only bounded foreground --probe scripts without outputs; declare the script and inputs via --probe-input')
    info = args.execution_info
    if args.runner.name == 'local':
        executable = shutil.which(command[0])
        if not executable:
            raise ValueError('Probe interpreter not found')
        interpreter = Path(executable).resolve()
        environment = [str(interpreter), interpreter.stat().st_mtime_ns, os.getenv('VIRTUAL_ENV'), os.getenv('PYTHONPATH')]
    else:
        environment = args.runner.spec
        if not environment.get('environment_instance') or not set(args.probe_input).issubset(environment['inputs']):
            raise ValueError('Remote probe reuse requires a bound task environment and uploaded inputs')
    key = digest([config(root)['task_id'], command, args.timeout, args.runner.name, environment,
                  info.get('environment_sha256'), inputs(root, args.probe_input)])
    info.update(probe_key=key, probe_started=time.time())
    for run in reversed(records(root / '.reprostate/runs.jsonl')):
        if run.get('scope') == 'setup':
            break
        if run.get('probe_key') != key:
            continue
        if (run.get('returncode') == 0 and not run.get('timed_out') and not run.get('cancelled')
                and 0 <= time.time() - run['probe_started'] <= 900):
            print(json.dumps(dict(run_id=run['run_id'], scope='probe', reused=True, returncode=0)))
            return True
        break
    return False


def probe_state(root):
    execution = read_json(root / STATE / "execution.json", {})
    total = int(os.getenv('PAPEREXEC_COMPUTE_SECONDS', '0')) or execution.get("budget_seconds") or int(os.getenv('PAPEREXEC_SECONDS', '0')) or read_json(root / STATE / 'planning-limits.json', {}).get('seconds')
    allowance = min(300., total * .02) if type(total) in (int, float) and total > 0 else 300.
    path = root / STATE / "probe-budget.json"
    data = read_json(path, {"execution_id": execution.get("execution_id"), "charges": []})
    if data.get("execution_id") != execution.get("execution_id"):
        data = {"execution_id": execution.get("execution_id"), "charges": []}
    available = allowance - sum(v["seconds"] for v in data["charges"])
    if len(data['charges']) >= 30 or sum(row.get('wall_seconds',row['seconds']) for row in data['charges']) >= 900:
        available = 0
    phase_remaining = budgets(root)["phase_remaining_seconds"]
    if phase_remaining is not None:
        available = min(available, phase_remaining)
    return path, data, max(0, int(available))


def probe_budget(root):
    return dict(remaining=probe_state(root)[2], default=10, maximum=30)


def begin_probe(root, args):
    if not getattr(args, 'probe', False):
        return None
    if args.background or args.claim:
        raise ValueError('Optional probes are bounded foreground validations; normal background run is unchanged')
    path, data, available = probe_state(root)
    if available < 1:
        raise ValueError('PROBE_EXHAUSTED: 快速诊断剩余不足 1 秒；方法探索请用 run --explore --claim ID，计入实验预算')
    requested = min(args.timeout or 10, 30)
    if available < requested and available < 5:
        raise ValueError(f'PROBE_TOO_SHORT: 剩余 {int(available)} 秒；请显式缩短 --timeout 或用 --explore --claim ID')
    args.timeout = min(requested, int(available))
    import uuid
    ticket = uuid.uuid4().hex
    args.execution_info['probe_budget'] = dict(remaining=int(available), cap=args.timeout, ticket=ticket)
    data["charges"].append({"seconds": args.timeout, "state": "reserved"})
    write_json(path, data)
    return (path, data, time.monotonic(), ticket)


def finish_probe(root, reservation):
    if reservation is None:
        return
    path, data, started, ticket = reservation
    wall = spent = time.monotonic() - started
    run = next((row for row in reversed(records(root/'.reprostate/runs.jsonl'))
                if (row.get('probe_budget') or {}).get('ticket')==ticket),{})
    remote = run.get('remote') or {}
    elapsed = remote.get('elapsed')
    if run.get('executor')=='ssh' and remote.get('state')=='finished' and type(elapsed) in (float,int) and 0<=elapsed<=wall:
        spent = elapsed
    data["charges"][-1] = {"seconds": spent, "wall_seconds":wall, "state": "finished"}
    write_json(path, data)
    event(root, "execution_smoke", "probe", experiment_seconds=spent)


def handoff(root, cli, remaining=None, turns=None):
    from paperexec.control import active_job_observations
    runs = records(root / ".reprostate/runs.jsonl")
    value = {"workspace": str(root), "cli": cli, "remaining_phase_seconds": remaining,
            "max_model_turns_this_session": turns, "active_jobs": active_job_observations(root)[-5:],
            "recent_runs": [{k: r.get(k) for k in ("run_id", "purpose", "returncode", "stdout", "stderr")} for r in runs[-4:]],
            "preserved": [{k: r.get(k) for k in ("run_id", "note", "next_command")} for r in read_json(root / STATE / "preserved.json", [])[-4:]],
            "index": STATE + "/preserved.json", "validity": "unassessed; preservation is not scientific verification"}
    from .improvements import enabled as improved
    if improved("resume"):
        from .continuity import evidence_handoff
        value.update(evidence_handoff(root))
    return value


def handoff_command(args):
    import sys
    root = Path(args.workspace)
    cli = format_command([sys.executable, str(Path(__file__).resolve().parents[2] / "scripts/paperexec.py")])
    return emit(root, "evidence_preservation", "handoff", handoff(root, cli), time.monotonic())


def add_commands(sub):
    if enabled("execution_smoke"):
        sub.choices['run'].add_argument('--probe-input', action='append', default=[], help='Opt in to reuse of read-only probe; list script and all inputs')
        sub.choices["run"].add_argument("--probe", action="store_true", help="Charge an optional foreground check to its shared probe allowance")
    handlers = [("budget_facts", "facts", command_facts), ("execution_smoke", "smoke-check", smoke_check),
                ("protocol_audit", "protocol-note", protocol_note), ("experiment_diagnosis", "diagnose", diagnose),
                ("experiment_diagnosis", "repair", repair), ("evidence_preservation", "preserve", preserve_command),
                ("evidence_preservation", "handoff", handoff_command)]
    for feature, name, handler in handlers:
        if not enabled(feature):
            continue
        p = sub.add_parser(name)
        p.add_argument("--workspace", default=".")
        p.set_defaults(handler=handler)
        if name in {"smoke-check", "diagnose", "preserve"}:
            p.add_argument("--run", required=name != "smoke-check")
        if name == "smoke-check":
            p.add_argument("--input", action="append", required=True)
            p.add_argument("--covers", nargs="+", choices=("data", "forward", "backward", "save", "load", "evaluate", "output"), required=True)
        if name == "protocol-note":
            p.add_argument("--claim", required=True)
            import argparse
            p.add_argument('--note', help=argparse.SUPPRESS)
            p.add_argument("--field", choices=("data_split", "preprocessing", "method", "training", "unit", "metric_formula", "metric_space", "original_control", "submission_unit", "reduction", "sampling", "checkpoint"))
            for field in ("source", "locator", "value"):
                p.add_argument("--" + field)
            p.add_argument("--implementation", action="append", default=[])
        if name == "repair":
            p.add_argument("--episode", required=True)
            p.add_argument("--hypothesis", required=True)
            p.add_argument("--changed", action="append", required=True)
            p.add_argument("--timeout", type=int, default=120)
            p.add_argument("--artifact", action="append", default=[])
            import argparse
            p.add_argument("command", nargs=argparse.REMAINDER)
        if name == "preserve":
            p.add_argument("--artifact", action="append", required=True)
            p.add_argument("--input", action="append", default=[])
            p.add_argument("--note", default="")
            p.add_argument("--next-command")
