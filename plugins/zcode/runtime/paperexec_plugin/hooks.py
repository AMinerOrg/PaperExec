"""Automatic M push at host event boundaries; no model/network calls here."""
from __future__ import annotations

if __name__ == "__main__":
    from .runtime_check import require_runtime
    require_runtime("hooks")

import json
import os
import re
from pathlib import Path, PureWindowsPath
import shlex
from paperexec.portable import format_command, quote_arg
import sys
import time

from .adapters import context_response, continue_response, normalize
from . import policy
from .storage import config, lock, read_json, session_path, task_root, write_json


def activation_stdout(event):
    if event.name != 'PostToolUse' or event.tool != 'Bash' or not event.tool_id or event.outcome != 'success':
        return None
    report = json.loads(event.response)
    if (not isinstance(report, dict) or type(report.get('exitCode')) is not int or report['exitCode'] != 0
            or report.get('stdoutTruncated') or report.get('stderrTruncated') or report.get('status', 'completed') != 'completed'):
        return None
    return report['stdout'].strip() if isinstance(report.get('stdout'), str) else None


def activate(event, root, cfg):
    report = activation_stdout(event)
    if not report:
        return False
    try:
        receipt = json.loads(report)
    except ValueError:
        return False
    if not isinstance(receipt, dict) or receipt.get('task_id') != cfg['task_id'] or receipt.get('workspace') != str(root):
        return False
    path = root / ".reprostate/plugin/activations.json"
    with lock(root / ".reprostate/plugin/activation.lock"):
        tokens = read_json(path, {})
        for token, value in list(tokens.items()):
            if value["task_id"] == cfg["task_id"] and time.time() - value["time"] < 3600 and token == receipt.get('activation'):
                del tokens[token]
                write_json(path, tokens)
                return True
    return False


def binding_hint(event, root, cfg, path, entrypoint):
    report = activation_stdout(event)
    if not report or len(event.command) > 8192:
        return {}
    try:
        words = [word.strip('"\'') for word in shlex.split(event.command, posix=False)]
    except ValueError:
        return {}
    if words[:1] == ['&']:
        words = words[1:]
    if not words or not re.fullmatch(r'python(?:3(?:\.\d+)?)?(?:\.exe)?', PureWindowsPath(words.pop(0)).name, re.I):
        return {}
    while words[:1] in (['-B'], ['-u']):
        words.pop(0)
    if (len(words) < 2 or PureWindowsPath(words[0]).name not in ('paperexec.py', 'bench-installed-cli')
            or words[1].rstrip(';') not in ('register', 'init', 'resume')):
        return {}
    try:
        first, end = json.JSONDecoder().raw_decode(report)
    except ValueError:
        return {}
    if not report[end:].strip() or not isinstance(first, dict) or first.get('workspace') != str(root) or first.get('task_id') != cfg['task_id']:
        return {}
    token = first.get('activation')
    pending = read_json(root/'.reprostate/plugin/activations.json', {})
    record = pending.get(token, {}) if isinstance(token, str) else {}
    if record.get('task_id') != cfg['task_id'] or not 0 <= time.time() - record['time'] < 3600:
        return {}
    notice = path.parent.parent/'binding-hints'/path.name
    if read_json(notice, {}).get('task_id') == cfg['task_id']:
        return {}
    write_json(notice, {'task_id': cfg['task_id']})
    command = format_command([sys.executable, str(entrypoint), 'resume', '--workspace', str(root)])
    return context_response(event, 'Task registered but this session is not bound: the activation receipt was mixed with other output. '
                            f'Run one standalone Bash call: {command}. Do not append echo, pipe or combine commands.')


def delivery_gaps(root):
    from paperexec.validation import check_output_schema, check_required_outputs, required_outputs, task_profile
    contract = read_json(root / ".reprostate/contract.json", {})
    outputs = required_outputs(root, contract.get("required_outputs", []), include_replication=True)
    checked = check_required_outputs(root, outputs)
    gaps = ["missing/empty or outside task: " + x["path"] for x in checked["required_outputs"]
            if not x["inside_workspace"] or not x["exists"] or x["size_bytes"] == 0]
    profile, _ = task_profile(root, include_replication=True)
    for item in check_output_schema(root, profile)["checks"]:
        if not item["passed"]:
            gaps.append("invalid " + item["path"] + ": " + item["issue"])
    return gaps


def process(event, root, cfg, marker, fresh, entrypoint):
    from paperexec.control import prepare_status_update, record_status_push, status_projection, status_projection_hash
    cli = format_command([sys.executable, str(entrypoint)])
    from .improvements import enabled as improved
    if event.kind == 'tool_proposed':
        if improved('wait') and os.environ.get('PAPEREXEC_PLUGIN_STATUS_MODE', 'material') != 'off':
            from .native_jobs import duplicate
            return duplicate(root, event)
        return {}
    marker["last_event"] = {"name": event.name, "at": time.time(), "outcome": event.outcome}
    if event.kind in {"interrupted", "host_failed"} or event.outcome == "interrupted":
        marker["active"] = False
        marker["paused_reason"] = event.kind
        return {}
    if event.kind == "session_ended":
        return {}
    if event.kind == "before_compaction":
        marker["compaction"] = {"status": "prepared", "at": time.time(), "snapshot": status_projection(root)}
        return {}
    if event.kind == "stop_requested":
        # A data blocker does not erase obligations to preserve/report other
        # results. The same bounded stop policy applies, without new research.
        gaps = delivery_gaps(root)
        if not gaps:
            marker["stop_blocks"] = 0
            marker["last_stop"] = "delivery_present_not_independently_verified"
            return {}
        if marker.get("stop_blocks", 0) >= 2 or event.stop_hook_active:
            marker["last_stop"] = "repair_limit"
            return {}
        marker["stop_blocks"] = marker.get("stop_blocks", 0) + 1
        marker["last_stop"] = "repair_requested"
        # A short continuation request, rather than a long copy of the ledger.
        reason = ("PaperExec task delivery is incomplete: " + "; ".join(gaps[:8]) + ". "
                  "Repair delivery from existing evidence, or record a concrete blocker. "
                  "Do not invent results or start new experiments solely to satisfy this hook. "
                  f"Use {cli} check --workspace {quote_arg(str(root))}. "
                  "A package check is not independent scientific verification.")
        return continue_response(reason)
    if event.kind not in {"session_started", "tool_finished", "user_prompt"}:
        return {}
    # Ablation disables only automatic M delivery. Skills, ledgers, explicit
    # status queries and bounded Stop feedback remain unchanged.
    if os.environ.get("PAPEREXEC_PLUGIN_STATUS_MODE", "material") == "off":
        return {}
    if event.kind == "tool_finished" and event.tool_id:
        seen = marker.get("seen_tools", [])
        if event.tool_id in seen and not fresh:
            return {}
        marker["seen_tools"] = (seen + [event.tool_id])[-256:]
    startup = fresh or event.kind == "session_started"
    if event.kind == "session_started" and event.source in {"compact", "resume"}:
        if marker.get("compaction", {}).get("status") == "prepared":
            marker["compaction"].update(status="committed", resumed_at=time.time())
    projection = status_projection(root)
    material_hash = status_projection_hash(projection, material=True, material_policy="projection-v2")
    from .features import enabled, facts, facts_key, event as feature_event
    observed = facts(root) if enabled("budget_facts") else None
    observed_key = facts_key(observed) if observed is not None else None
    guidance = []
    if improved("wait") and event.kind == "tool_finished":
        from .waiting import hint
        from .native_jobs import hook_receipt
        guidance.append(hook_receipt(root, event, marker))
        guidance.append(hint(root, event, marker, cli))
    if improved("skills") and event.kind != "user_prompt":
        from .workflow import hint, observe_skill
        observe_skill(root, marker, event)
        guidance.append(hint(root, marker, entrypoint, startup))
    guidance = "\n".join(t for t in guidance if t)
    # UserPromptSubmit resets no cursor and adds no new policy: only tool and
    # startup events are M observation opportunities.
    if event.kind == "user_prompt" or (not startup and material_hash == marker.get("material_hash")
                                     and observed_key == marker.get("facts_key")):
        return context_response(event, guidance) if guidance else {}
    kind = "recovery" if event.kind == "session_started" and event.source in {"compact", "resume"} else "snapshot"
    text, projection, metadata = prepare_status_update(root, kind=kind, material_policy="projection-v2")
    if observed is not None and (startup or observed_key != marker.get("facts_key")):
        extra = "\nObserved experiment facts (no action recommendation): " + json.dumps(observed)
        text += extra
        feature_event(root, "budget_facts", "material_context", output_chars=len(extra))
    marker["facts_key"] = observed_key
    if guidance:
        text += "\n" + guidance
    if startup:
        text += (f"\nActive PaperExec scientific task at {root}. "
                 f"Use {cli} <subcommand> --workspace {quote_arg(str(root))} for its ledger. "
                 "Use the installed task-contract, repo-map, experiment and verify skills as needed. "
                 + ("Use run --background then its returned wait command for reliable completion. Native ZCode jobs expose only their last observed state. "
                    if improved('wait') else "Run long experiments with run --background and bounded attach. ") +
                 "Verify raw artifacts before reporting results. "
                 "Self-checks are not independent evaluation. " +
                 ("The opted-in host may continue research or land existing evidence after failure within the same total deadline."
                  if os.environ.get("PAPEREXEC_PLUGIN_HOST_ENABLED") == "1" else
                  "This interactive plugin does not automatically restart model sessions."))
    metadata.update(host=event.host, session_id=event.session, task_id=cfg["task_id"],
                    tool_use_id=event.tool_id or None)
    # Persisted by main only after writing the JSON response successfully.
    marker["_receipt"] = {"reason": "session_snapshot" if startup else "material_state_changed", "metadata": metadata}
    marker["material_hash"] = metadata["material_hash"]
    marker["projection_hash"] = metadata["projection_hash"]
    marker["push_count"] = marker.get("push_count", 0) + 1
    return context_response(event, text)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        scoped = args == ['zcode', '--cli-workspaces']
        if not scoped and len(args) != 1:
            raise ValueError("Expected a host name")
        raw = sys.stdin.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Hook payload too large")
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            raise ValueError("Hook payload must be an object")
        event = normalize(args[0], payload)
        if scoped:
            from .cli_hooks import allowed_roots
            roots = allowed_roots()
            cwd = Path(event.cwd).resolve() if event else None
            if not cwd or not any(path in roots for path in (cwd, *cwd.parents)):
                print('{}')
                return 0
        if event and event.kind == 'tool_proposed' and not (event.tool == 'Monitor' or
                (event.tool == 'Bash' and event.arguments.get('run_in_background') is True)):
            print('{}')
            return 0
        root = task_root(event.cwd) if event else None
        if scoped and (root or cwd) not in roots:
            print('{}')
            return 0
        explicit = bool(event and event.kind == "user_prompt" and re.match(
            r"^\s*/(?:paperexec:)?paperexec-task-contract(?:\s|$)", str(payload.get("prompt", ""))))
        if explicit and root is None:
            from .registration import register
            root = Path(event.cwd).resolve()
            register(root, source="interactive_explicit_prompt", recovery_authorized=False)
        if not root:
            print("{}")
            return 0
        cfg = config(root)
        if not cfg["enabled"]:
            print("{}")
            return 0
        path = session_path(root, event.host, event.session)
        with lock(path.with_suffix(".lock"), timeout=2):
            marker = read_json(path, {})
            fresh = activate(event, root, cfg)
            execution = read_json(root / ".reprostate/plugin/execution.json", {})
            launched = bool(event.kind == "session_started" and os.environ.get("PAPEREXEC_PLUGIN_EXECUTION_ID")
                            and os.environ["PAPEREXEC_PLUGIN_EXECUTION_ID"] == execution.get("execution_id")
                            and execution.get("task_id") == cfg["task_id"])
            fresh = fresh or explicit or launched
            if fresh:
                marker = {"active": True, "host": event.host, "session_id": event.session,
                          "task_id": cfg["task_id"], "stop_blocks": 0}
            entrypoint = Path(sys.argv[0]).resolve().parent.parent / "scripts/paperexec.py"
            if not marker.get("active") or marker.get("task_id") != cfg["task_id"]:
                print(json.dumps(binding_hint(event, root, cfg, path, entrypoint)))
                return 0
            if event.kind == 'tool_proposed':
                print(json.dumps(process(event, root, cfg, marker, False, None)))
                return 0
            policy.apply(root)
            # hooks/paperexec_hook.py and scripts/paperexec.py share a plugin root.
            result = process(event, root, cfg, marker, fresh, entrypoint)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            receipt = marker.pop("_receipt", None)
            if receipt:
                from paperexec.control import record_status_push
                record_status_push(root, reason=receipt["reason"], hook=event.name, metadata=receipt["metadata"])
            write_json(path, marker)
        return 0
    except (OSError, ValueError, TypeError, KeyError, TimeoutError) as exc:
        # A broken hook must not trap a host session. Fail-open is observable
        # on stderr and must not be mistaken for a working automatic M path.
        print(f"paperexec hook failed open: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
