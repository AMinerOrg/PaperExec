"""Task-scoped entry point used by both packaged hosts and the optional CLI."""
from __future__ import annotations

from .runtime_check import require_runtime, runtime_facts

if __name__ == "__main__":
    require_runtime("cli")

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import uuid

from . import __version__
from . import policy
from .storage import CONFIG, TASK_SCHEMA, config, lock, read_json, relative_output, task_root, write_json


def issue_activation(root, cfg):
    token = "paperexec-activate:" + uuid.uuid4().hex
    pending = root / ".reprostate/plugin/activations.json"
    values = read_json(pending, {})
    values = {k: v for k, v in values.items() if time.time() - v["time"] < 3600}
    values[token] = {"task_id": cfg["task_id"], "time": time.time()}
    write_json(pending, values)
    return token


def initialize(args):
    from paperexec import cli as core
    from .delivery import initial_contract, ENV
    root = Path(args.workspace).resolve()
    if not root.is_dir():
        raise ValueError("Workspace must already exist")
    existing = config(root) if (root / CONFIG).is_file() else None
    if (root / ".reprostate").exists() and not (existing and existing.get("registration_only")):
        raise ValueError("Existing .reprostate preserved; use resume for a plugin task or a fresh workspace")
    delivery = initial_contract(root,args.benchmark,args.delivery_contract)
    if args.benchmark == 'generic' and args.output and not args.delivery_contract and not os.environ.get(ENV):
        delivery['required_outputs'] = list(args.output)
    baseline = delivery['required_outputs']
    outputs = baseline + (args.output or (["reproduction-report.md"] if not baseline else []))
    outputs = list(dict.fromkeys(relative_output(root, x) for x in outputs))
    cfg = {"schema": TASK_SCHEMA, "task_id": existing["task_id"] if existing else uuid.uuid4().hex, "root": str(root),
           "enabled": True, "benchmark": delivery['benchmark'], "required_outputs": outputs,
           "delivery_contract": delivery,
           "profile": "m-interactive-v1", "plugin_version": __version__, "created_at": time.time()}
    # Exclusive mkdir also makes concurrent init fail rather than overwrite a task.
    if not existing:
        (root / ".reprostate").mkdir()
    write_json(root / CONFIG, cfg)
    if not existing:
        from .registration import register
        register(root, source="interactive_init", recovery_authorized=False)
    policy.apply(root)
    with lock(root / ".reprostate/plugin/command.lock"):
        with contextlib.redirect_stdout(io.StringIO()):
            core.command_init(args)
        contract = read_json(root / ".reprostate/contract.json")
        contract["objective_source"] = "user_request"
        contract["objective"] = args.objective
        write_json(root / ".reprostate/contract.json", contract)
        with lock(root / ".reprostate/plugin/activation.lock"):
            token = issue_activation(root, cfg)
    print(json.dumps({"task_id": cfg["task_id"], "workspace": str(root),
                      "required_outputs": outputs, "activation": token,
                      "next": "Complete the task contract and claims. The host's next PostToolUse binds only this session."}))
    return 0


def resume(args):
    root = Path(args.workspace).resolve()
    found = task_root(root)
    if found is None:
        raise ValueError("No plugin task found")
    root = found
    config(root, relocate=args.relocate)
    with lock(root / ".reprostate/plugin/command.lock"):
        cfg = config(root, relocate=args.relocate)
        if args.relocate:
            from paperexec.control import active_job_observations
            if active_job_observations(root):
                raise ValueError("Cannot relocate a task with pending jobs; settle them on the original host first")
            cfg["root"] = str(root)
            cfg["task_id"] = uuid.uuid4().hex
        cfg["enabled"] = True
        write_json(root / CONFIG, cfg)
        with lock(root / ".reprostate/plugin/activation.lock"):
            token = issue_activation(root, cfg)
    print(json.dumps({"task_id": cfg["task_id"], "workspace": str(root), "activation": token,
                      "note": "Resumes plugin feedback in this host session; does not restart experiments or clear blockers."}))
    return 0


def pause(args):
    cfg = config(Path(args.workspace))
    cfg["enabled"] = False
    write_json(Path(args.workspace) / CONFIG, cfg)
    print(json.dumps({"enabled": False, "jobs_terminated": False}))
    return 0


def recovery_control(args):
    from .recovery import CONTROL, load_policy
    root = Path(args.workspace)
    if args.mode is not None:
        write_json(root / CONTROL, {"mode": args.mode})
    print(json.dumps({"control": read_json(root / CONTROL, {"mode": "auto"}),
                      "limits": load_policy(),
                      "note": "Requires an opted-in host launcher. Task settings can veto recovery, never extend its budget."}))
    return 0


def register_task(args):
    from .registration import register
    root = Path(args.workspace).resolve()
    value = register(root, source="interactive_activation", benchmark=args.benchmark,
                     delivery_contract=args.delivery_contract, recovery_authorized=False)
    with lock(root / ".reprostate/plugin/activation.lock"):
        value["activation"] = issue_activation(root, config(root))
    print(json.dumps(value))
    return 0


def block_task(args):
    from paperexec.cli import command_block
    if args.scope == "experiment" and not args.claim:
        raise ValueError("An experiment blocker needs at least one --claim")
    code = command_block(args)
    path = Path(args.workspace) / ".reprostate/blocked.json"
    value = read_json(path, {})
    value.update(scope=args.scope, claims=args.claim)
    write_json(path, value)
    return code


def contract(args):
    root = Path(args.workspace)
    path = root / ".reprostate/contract.json"
    value = read_json(path, {})
    if args.objective is not None:
        value["objective"] = args.objective
    for flag, key in [("success", "success_conditions"), ("constraint", "constraints"), ("document", "authoritative_documents")]:
        if getattr(args, flag):
            value[key] = list(dict.fromkeys(value.get(key, []) + getattr(args, flag)))
    if args.ready:
        if not value.get("success_conditions"):
            raise ValueError("Record observable --success conditions before marking the contract ready")
        value["status"] = "ready"
    write_json(path, value)
    print(json.dumps(value, ensure_ascii=False))
    return 0


def claim(args):
    from paperexec.cli import _read_jsonl, _append_jsonl
    path = Path(args.workspace) / ".reprostate/claims.jsonl"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id):
        raise ValueError("Invalid claim ID")
    if any(c.get("id") == args.id for c in _read_jsonl(path)):
        raise ValueError("Claim already exists; preserve its history and edit its scope deliberately")
    value = {"id": args.id, "description": args.description, "type": args.type,
             "importance": args.importance, "status": "pending"}
    _append_jsonl(path, value)
    print(json.dumps(value))
    return 0


def mapping(args):
    from paperexec.cli import _append_jsonl
    from .features import require_claim
    root = Path(args.workspace)
    require_claim(root, args.claim)
    value = {"claim_id": args.claim, "code": args.code, "configs": args.config,
             "data": args.data, "expected_artifacts": args.artifact,
             "command_candidates": args.command_candidate, "open_questions": []}
    _append_jsonl(root / ".reprostate/mappings.jsonl", value)
    print(json.dumps(value))
    return 0


def doctor(args):
    facts = {**runtime_facts(),
             "cli": {host: shutil.which(host) for host in ["claude", "codex"]},
             "capabilities": json.loads(Path(__file__).with_name("m.json").read_text())["capabilities"],
             "host_hook_trust": "Must be checked in the host; not inferred from a manifest", "model_calls": 0}
    if os.name == 'nt':
        facts['capabilities']['optional_host_recovery'] = False
    root = task_root(args.workspace)
    if root:
        facts["task"] = config(root)
        facts["sessions"] = [read_json(p) for p in sorted((root / ".reprostate/plugin/sessions").glob("*.json"))]
    print(json.dumps(facts, indent=2))
    return 0 if facts["runtime_supported"] else 1


def parser():
    from paperexec.cli import build_parser
    p = build_parser()
    sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
    init = sub.choices["init"]
    init.add_argument("--objective", default="")
    init.add_argument("--output", action="append", default=[])
    init.add_argument("--benchmark", default="generic")
    init.add_argument("--delivery-contract", help="Public JSON requirements supplied by the task owner")
    init.set_defaults(handler=initialize)
    block = sub.choices["block"]
    block.add_argument("--scope", choices=("task", "experiment"), default="task")
    block.add_argument("--claim", action="append", default=[])
    block.set_defaults(handler=block_task)
    q = sub.add_parser("register")
    q.add_argument("--workspace", default=".")
    q.add_argument("--benchmark", default="generic")
    q.add_argument("--delivery-contract")
    q.set_defaults(handler=register_task)
    for name, handler in [("resume", resume), ("pause", pause), ("contract", contract),
                          ("claim", claim), ("map", mapping), ("doctor", doctor), ("recovery", recovery_control)]:
        q = sub.add_parser(name)
        q.add_argument("--workspace", default=".")
        q.set_defaults(handler=handler)
        if name == "resume":
            q.add_argument("--relocate", action="store_true")
        elif name == "recovery":
            q.add_argument("--mode", choices=("auto", "continue", "landing", "off"))
        elif name == "contract":
            q.add_argument("--objective")
            for flag in ["success", "constraint", "document"]:
                q.add_argument("--" + flag, action="append", default=[])
            q.add_argument("--ready", action="store_true")
        elif name == "claim":
            q.add_argument("--id", required=True)
            q.add_argument("--description", required=True)
            q.add_argument("--type", choices=["scalar", "range", "table", "figure", "qualitative", "execution"], default="execution")
            q.add_argument("--importance", choices=["headline", "supporting"], default="headline")
        elif name == "map":
            q.add_argument("--claim", required=True)
            for flag in ["code", "config", "data", "artifact", "command-candidate"]:
                q.add_argument("--" + flag, action="append", default=[])
    from .features import add_commands
    add_commands(sub)
    from .materials import add_commands as add_materials
    add_materials(sub)
    from .improvements import enabled
    if enabled("wait"):
        from .native_jobs import jobs_command
        listing = sub.add_parser('jobs', help='List registered plugin runs and observed native host tasks')
        listing.add_argument('--workspace', default='.')
        listing.set_defaults(handler=jobs_command)
        for command in ('run', 'attach'):
            sub.choices[command].set_defaults(use_local_wait=True)
        from .waiting import wait_command
        q = sub.add_parser("wait", help="Bounded local wait with incremental logs; no model calls")
        q.add_argument("run_id")
        q.add_argument("--workspace", default=".")
        q.add_argument("--seconds", type=float, default=60)
        q.set_defaults(handler=wait_command)
    if enabled("skills"):
        from .workflow import route_command, protocol_check
        q = sub.add_parser("route")
        q.add_argument("--workspace", default=".")
        q.add_argument("--stage", choices=("auto", "evaluation", "materials"), default="auto")
        q.add_argument("--input", action="append", default=[])
        q.add_argument('--claim', help='Scope evaluation checks to an already registered claim')
        q.set_defaults(handler=route_command)
        from .features import enabled as has_feature
        if has_feature("protocol_audit"):
            q = sub.add_parser("protocol-check")
            q.add_argument("--workspace", default=".")
            for flag in ("claim", "run", "cases", "source", "locator"):
                q.add_argument("--" + flag, required=True)
            q.add_argument("--implementation", action="append", required=True)
            q.add_argument('--submission', help='Optional final flat JSON metric file to check against a public submission_unit note')
            q.add_argument('--metric-key', help='Top-level numeric key in --submission')
            q.set_defaults(handler=protocol_check)
        if "diagnose" in sub.choices:
            sub.choices["diagnose"].add_argument("--implementation", action="append", default=[])
        for name in ('smoke-check', 'diagnose', 'repair', 'protocol-check'):
            if name in sub.choices:
                sub.choices[name].add_argument('--route-id', help='Link this operation to a current workflow recommendation')
    return p


def main(argv=None):
    if os.name == 'nt' and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    args = parser().parse_args(argv)
    try:
        if args.subcommand in {'register', 'materials', 'acquire'}:
            root = Path(args.workspace).resolve()
            if (root / CONFIG).is_file():
                config(root)
        if args.subcommand in {"init", "register", "resume", "doctor", "materials", "acquire"}:
            return args.handler(args)
        root = task_root(args.workspace)
        if root is None:
            raise ValueError("No plugin task here. Initialize the requested task, or pass --workspace explicitly")
        config(root)
        args.workspace = str(root)
        policy.apply(root)
        if args.subcommand == 'wait':
            return args.handler(args)
        if args.subcommand == "run":
            if os.environ.get("PAPEREXEC_PLUGIN_HOST_PHASE") == "recovery":
                raise ValueError("Recovery is a landing phase; new registered experiments are disabled")
            blocker = read_json(root / ".reprostate/blocked.json", {})
            if blocker.get("reason") and (blocker.get("scope", "task") == "task" or
                                          set(args.claim) & set(blocker.get("claims", []))):
                raise ValueError("This experiment is blocked; preserve other results and report the limitation")
            if args.timeout < 0:
                raise ValueError("Timeout must be nonnegative")
            args.artifact = [relative_output(root, x) for x in args.artifact]
        if args.subcommand == "attach" and not 0 <= args.wait <= 300:
            raise ValueError("Use a bounded --wait between 0 and 300 seconds")
        # Mutating CLI operations are serialized. Hooks read atomically saved
        # state independently; use background jobs for parallel/long experiments.
        with lock(root / ".reprostate/plugin/command.lock", timeout=5):
            from .features import after_command, begin_probe, finish_probe
            ticket = None
            if getattr(args, 'route_id', None):
                from .workflow import validate_ticket
                ticket = validate_ticket(root, args)
            reservation = begin_probe(root, args) if args.subcommand == "run" else None
            try:
                result = int(args.handler(args))
            finally:
                finish_probe(root, reservation)
            if ticket:
                from .workflow import record_operation
                record_operation(root, ticket, args, result)
            try:
                after_command(root, args.subcommand)
            except (OSError, ValueError, TimeoutError) as exc:
                # Preservation failures never erase the recorded experiment outcome.
                print(json.dumps({"preservation_error": str(exc)}), file=sys.stderr)
            return result
    except (OSError, ValueError, TimeoutError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
