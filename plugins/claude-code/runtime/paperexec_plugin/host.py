"""Optional POSIX host supervisor. No model SDK, credentials, or scientific grading."""
from __future__ import annotations

if __name__ == "__main__":
    from .runtime_check import require_runtime
    require_runtime("host")

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid
import urllib.request

from . import recovery
from .storage import lock, write_json


def terminal_event(line, host):
    try:
        value = json.loads(line)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    if host == "claude-code" and value.get("type") == "result":
        return {"ok": value.get("is_error") is not True and value.get("subtype") == "success",
                "type": "result", "subtype": value.get("subtype"), "is_error": value.get("is_error")}
    if host == "codex" and value.get("type") in {"turn.completed", "turn.failed", "error"}:
        return {"ok": value["type"] == "turn.completed", "type": value["type"]}
    return None


def _kill_group(process, deadline):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    until = min(deadline, time.monotonic() + .5)
    while process.poll() is None and time.monotonic() < until:
        time.sleep(.01)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def phase(command, root, env, host, deadline, cancelled, log):
    started = time.monotonic()
    terminal = [None]
    session = [None]
    observed_activity = [False]
    if cancelled.is_set() or started >= deadline:
        log.write_text("")
        return {"exit_code": 130 if cancelled.is_set() else 124, "timed_out": not cancelled.is_set(),
                "terminal": None, "terminal_ok": False, "seconds": 0, "skipped": True,
                "log": str(log), "log_sha256": hashlib.sha256(b"").hexdigest()}
    process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", bufsize=1, start_new_session=True)
    timed_out = False
    from .improvements import enabled
    observe_jobs = host == 'claude-code' and enabled('wait')
    with log.open("w") as stream:
        stderr_path = log.with_suffix(".stderr.log")
        def capture_stderr():
            with stderr_path.open("w") as errors:
                for line in process.stderr:
                    errors.write(line)
                    errors.flush()
                    print(line, end="", file=sys.stderr, flush=True)
        def capture():
            for line in process.stdout:
                stream.write(line)
                stream.flush()
                print(line, end="", flush=True)
                item = terminal_event(line, host)
                if item is not None:
                    terminal[0] = item
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                from .continuity import session_identity, activity
                if session[0] is None:
                    session[0] = session_identity(value, host)
                if observe_jobs:
                    from .native_jobs import stream_receipt
                    try:
                        stream_receipt(root, value, session[0], env.get('PAPEREXEC_PLUGIN_HOST_PHASE'))
                    except (OSError, ValueError, TimeoutError, TypeError) as exc:
                        print(f'native job receipt unavailable: {type(exc).__name__}', file=sys.stderr)
                observed_activity[0] = observed_activity[0] or activity(value, host)
        reader = threading.Thread(target=capture, daemon=True)
        error_reader = threading.Thread(target=capture_stderr, daemon=True)
        reader.start()
        error_reader.start()
        try:
            while process.poll() is None:
                if cancelled.is_set() or time.monotonic() >= deadline:
                    timed_out = not cancelled.is_set()
                    break
                cancelled.wait(min(.05, max(0, deadline - time.monotonic())))
        finally:
            # Also clean ordinary tool children after the CLI exits; do not
            # replay them in a new session. Registered detached jobs retain
            # their ledger and are inspected, never restarted by the launcher.
            _kill_group(process, deadline)
            code = process.wait(timeout=5)
            reader.join(timeout=2)
            error_reader.join(timeout=2)
            if reader.is_alive() or error_reader.is_alive():
                raise RuntimeError("Host output pipe did not close after process cleanup")
            process.stdout.close()
            process.stderr.close()
    with stderr_path.open("rb") as errors:
        errors.seek(max(0, stderr_path.stat().st_size - 4096))
        stderr_tail = errors.read(4096).decode(errors="replace")
    return {"exit_code": code, "timed_out": timed_out, "terminal": terminal[0],
            "terminal_ok": bool(terminal[0] and terminal[0]["ok"]),
            "seconds": time.monotonic() - started, "log": str(log),
            "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
            "session_id": session[0], "session_activity": observed_activity[0], "stderr_tail": stderr_tail}


def supervise(command, recovery_command, workspace, host, timeout, policy=None, env=None, emit=None,
              phase_control_url=None, phase_controller=None):
    if os.name == 'nt':
        raise ValueError('The optional recovery supervisor requires POSIX. Use the interactive plugin on Windows or run the supervisor in WSL.')
    if host not in {"claude-code", "codex"} or not 0 < timeout < float("inf"):
        raise ValueError("Expected supported host and positive finite total timeout")
    policy = recovery.validate_policy(policy or recovery.load_policy())
    for cmd in (command, *([recovery_command] if recovery_command is not None else [])):
        if not cmd or any(not isinstance(x, str) or not x for x in cmd):
            raise ValueError("Host commands must be nonempty argv lists")
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ValueError("Workspace must exist")
    env = dict(os.environ if env is None else env)
    cancelled = threading.Event()
    old_handlers = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    def stop(signum, frame):
        cancelled.set()
    for s in old_handlers:
        signal.signal(s, stop)
    receipt = None
    from .features import enabled as feature_enabled
    def record_phase(name, phase_deadline):
        if feature_enabled("budget_facts") or feature_enabled("evidence_preservation"):
            write_json(root / ".reprostate/plugin/phase.json", {
                "execution_id": registration["execution_id"], "phase": name,
                "deadline": time.time() + max(0, phase_deadline - time.monotonic()),
                "landing_reserve_seconds": reserve})
    def announce(name):
        from .transport import policy_hash
        ack = phase_controller(name) if phase_controller else None
        if phase_control_url:
            request = urllib.request.Request(phase_control_url, data=json.dumps({"phase": name}).encode(),
                                             headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=max(.01, min(5, deadline - time.monotonic()))) as response:
                ack = json.load(response)
        if ack is not None and (ack.get("phase") != name or ack.get("policy_sha256") != policy_hash(policy)):
            raise RuntimeError("Host transport did not acknowledge the same recovery contract")
    try:
        with lock(root / ".reprostate-host.lock", timeout=.1):
            started = time.monotonic()
            deadline = started + timeout
            reserve = min(policy["session"]["max_seconds"], timeout * policy["session"]["reserve_fraction"])
            folder = root / ".reprostate-host" / uuid.uuid4().hex
            folder.mkdir(parents=True)
            env.update(PAPEREXEC_PLUGIN_HOST_ENABLED="1", PAPEREXEC_PLUGIN_HOST_PHASE="primary",
                       PAPEREXEC_PLUGIN_BUDGET_SECONDS=str(timeout),
                       PAPEREXEC_PLUGIN_BUDGET_DEADLINE=str(time.time() + timeout))
            from .registration import register
            from .receipts import preserve_failure, snapshot
            registration = register(root, source="host_launcher", budget=timeout,
                                    deadline=time.time() + timeout, recovery_authorized=True,
                                    delivery_contract=env.get("PAPEREXEC_PLUGIN_DELIVERY_CONTRACT"))
            write_json(folder / "registration.json", registration)
            env["PAPEREXEC_PLUGIN_EXECUTION_ID"] = registration["execution_id"]
            from .policy import load_profile
            load_profile()  # immutable package data; avoid disk reads in the landing reserve
            recovery.delivery_gaps(root)  # warm bounded delivery checks before starting inference
            announce("primary")
            record_phase("primary", deadline - reserve)
            primary = phase(command, root, env, host, deadline - reserve, cancelled, folder / "primary.jsonl")
            primary["delivery_gaps_at_exit"] = recovery.delivery_gaps(root)
            # Keep the primary outcome even if an outer container deadline or
            # gateway failure prevents the final recovery receipt being emitted.
            write_json(folder / "primary-result.json", primary)
            failed = primary["exit_code"] != 0 or not primary["terminal_ok"] or primary["timed_out"] or primary["delivery_gaps_at_exit"]
            from .improvements import enabled as improved
            if failed and improved("resume"):
                from .continuity import preserve_pending
                try:
                    preserve_pending(root)
                except (OSError, ValueError, TimeoutError) as exc:
                    # In-flight artifacts can change during inspection. Keep the failure/recovery path alive.
                    primary["milestone_preservation_error"] = str(exc)
            before = preserve_failure(root, folder, primary) if failed else snapshot(root)
            landing = continuation = after_continuation = None
            decisions = []
            final = primary
            # One continuation, then at most one landing. No reset of total time.
            for _ in range(2):
                decision = recovery.decide(root, final, deadline - time.monotonic(), int(landing is not None),
                                           policy, cancelled.is_set(), int(continuation is not None), reserve)
                decisions.append(decision)
                write_json(folder / "decisions.json", decisions)
                if not decision["recover"] or cancelled.is_set() or time.monotonic() >= deadline:
                    break
                kind = decision.get("mode", "landing")
                phase_name = "continuation" if kind == "continuation" else "recovery"
                prompt = recovery.continuation_prompt() if kind == "continuation" else recovery.landing_prompt()
                prompt += "\nCurrent failure receipt: " + str(folder / "failure-report.md") + "\n"
                if recovery_command is None:
                    from .host_adapter import recovery_command as build_recovery
                    next_command = build_recovery(command, host, prompt, decision["max_model_turns"])
                else:
                    next_command = recovery_command  # explicit caller/test adapter
                env["PAPEREXEC_PLUGIN_HOST_PHASE"] = phase_name
                phase_deadline = min(deadline, time.monotonic() + decision["seconds"])
                if feature_enabled("evidence_preservation"):
                    import shlex
                    from .features import handoff, event as feature_event
                    cli = shlex.join([sys.executable, str(Path(__file__).resolve().parents[2] / "scripts/paperexec.py")])
                    capsule = handoff(root, cli, max(0, phase_deadline - time.monotonic()), decision["max_model_turns"])
                    write_json(folder / (phase_name + "-handoff.json"), capsule)
                    prompt += "\nExisting execution handoff: " + json.dumps(capsule) + "\n"
                    if recovery_command is None:
                        next_command = build_recovery(command, host, prompt, decision["max_model_turns"])
                    feature_event(root, "evidence_preservation", "session_handoff", output_chars=len(json.dumps(capsule)))
                from .improvements import enabled as improved
                resume_selected = False
                if improved("resume") and recovery_command is None and kind == "continuation":
                    from .continuity import resume_command
                    continued = resume_command(command, host, prompt, decision["max_model_turns"], final.get("session_id"))
                    if continued is not None:
                        next_command = continued
                        resume_selected = True
                announce(phase_name)
                record_phase(phase_name, phase_deadline)
                if cancelled.is_set() or time.monotonic() >= phase_deadline:
                    break
                final = phase(next_command, root, env, host, phase_deadline, cancelled, folder / (phase_name + ".jsonl"))
                final["continuity_mode"] = "native_resume" if resume_selected else "fresh_session"
                if resume_selected:
                    from .continuity import unavailable
                    from .features import event as feature_event
                    feature_event(root, "resume", "native_resume", session_id=final.get("session_id"))
                    if unavailable(final) and not cancelled.is_set() and time.monotonic() < phase_deadline:
                        rejected = final
                        # Same phase, same request/turn/time allowance. No phase announce/reset.
                        fallback = build_recovery(command, host, prompt, decision["max_model_turns"])
                        final = phase(fallback, root, env, host, phase_deadline, cancelled,
                                      folder / (phase_name + "-fresh.jsonl"))
                        final.update(continuity_mode="fresh_after_local_resume_rejection", resume_rejection=rejected)
                        feature_event(root, "resume", "local_rejection_fallback")
                final["delivery_gaps_at_exit"] = recovery.delivery_gaps(root)
                write_json(folder / (phase_name + "-result.json"), final)
                if kind == "continuation":
                    continuation = final
                    after_continuation = snapshot(root)
                    if final["exit_code"] != 0 or not final["terminal_ok"] or final["delivery_gaps_at_exit"]:
                        preserve_failure(root, folder / "continuation-failure", final)
                else:
                    landing = final
                    break
            decision = decisions[0]
            write_json(folder / "decision.json", decision)
            gaps = recovery.delivery_gaps(root) if (root / ".reprostate/plugin/task.json").is_file() else ["task_not_initialized"]
            success = (not cancelled.is_set() and time.monotonic() < deadline and final["exit_code"] == 0
                       and final["terminal_ok"] and not final["timed_out"] and not gaps)
            code = 130 if cancelled.is_set() else 0 if success else 1
            after = snapshot(root)
            assisted = bool(landing or continuation)
            receipt = {"schema": 2, "policy": policy, "host": host, "primary": primary,
                       "registration": registration, "decisions": decisions,
                       "decision": decision, "recovery": landing, "continuation": continuation,
                       "delivery_recovered": bool(assisted and success),
                       "recovered": bool(assisted and success and (after["numeric_values"] > 0 or after["other_result_files"])),
                       "recovery_assessment": {"scope": "delivery only; independent evaluator decides valid results",
                           "before": before, "after_continuation": after_continuation, "after": after,
                           "report_only": bool(failed and after["numeric_values"] == 0 and not after["other_result_files"] and any(
                               n.endswith(".md") and f["size"] > 0 for n, f in after["files"].items()))},
                       "success": success, "exit_code": code, "interrupted": cancelled.is_set(),
                       "total_seconds": time.monotonic() - started, "total_budget_seconds": timeout,
                       "final_delivery_gaps": gaps, "receipt": str(folder / "receipt.json")}
            write_json(folder / "receipt.json", receipt)
            if emit:
                emit(receipt)
            return code, receipt
    finally:
        for s, handler in old_handlers.items():
            signal.signal(s, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True,
                        help="Host adapter JSON: command, recovery_command, workspace, host, timeout; no secrets")
    args = parser.parse_args(argv)
    cfg = json.loads(args.config.read_text())
    emit = lambda r: print("PAPEREXEC_HOST_RESULT " + json.dumps(r), flush=True)
    if 'upstream_base_url' in cfg:
        from .proxy import NativeProxy
        from .host_adapter import native_command
        policy = recovery.validate_policy(cfg.get('policy') or recovery.load_policy())
        proxy = NativeProxy(cfg['host'],cfg['upstream_base_url'],os.environ.get(cfg['api_key_env']),
                            policy,cfg['timeout'],Path(cfg['workspace'])/'.reprostate-transport.json',cfg.get('max_requests'))
        try:
            url = proxy.start()
            prompt = Path(cfg['prompt_file']).read_text()
            command, connection_env = native_command(cfg['host'],cfg['model'],prompt,url,cfg.get('extra_args',[]))
            code, receipt = supervise(command,None,cfg['workspace'],cfg['host'],cfg['timeout'],policy=policy,
                env={**os.environ,**connection_env},emit=emit,phase_controller=proxy.transport.set_phase)
        finally:
            proxy.close()
    else:
        cfg.setdefault('recovery_command',None)
        code, receipt = supervise(**cfg,emit=emit)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
