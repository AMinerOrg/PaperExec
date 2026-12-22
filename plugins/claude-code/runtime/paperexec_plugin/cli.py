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


def workspace_json(root, name):
    path = root / relative_output(root, name)
    if not path.is_file() or path.resolve()!=path or path.stat().st_size>262144:
        raise ValueError('Use a regular workspace JSON file up to 256 KiB')
    return json.loads(path.read_bytes())


def initialize(args):
    from paperexec import cli as core
    from .delivery import initial_contract, ENV
    root = Path(args.workspace).resolve()
    if not root.is_dir():
        raise ValueError("Workspace must already exist")
    if args.spec:
        spec = workspace_json(root,args.spec)
        if (not isinstance(spec,dict) or set(spec) != {'objective','outputs'} or args.objective or args.output
                or not isinstance(spec['objective'],str) or not spec['objective'].strip()
                or not isinstance(spec['outputs'],list) or not spec['outputs']
                or not all(isinstance(name,str) for name in spec['outputs'])):
            raise ValueError('Use --spec with {"objective":"...","outputs":["..."]} instead of --objective and --output')
        args.objective,args.output = spec['objective'],spec['outputs']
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


def host_interruption(root, cfg):
    path = root / '.reprostate/plugin/host-interruption.json'
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 16384:
        return None
    data = read_json(path, {})
    if isinstance(data, dict) and data.get('task_id') == cfg['task_id'] and data.get('state') == 'paused':
        return {key: data.get(key) for key in ('category', 'time', 'last_success', 'pending', 'review_runs')}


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
    result = dict(task_id=cfg['task_id'], workspace=str(root), activation=token,
                  note='Resumes plugin feedback in this host session; does not restart experiments or clear blockers.')
    if interruption := host_interruption(root, cfg):
        result.update(host_interruption=interruption, next_action='Check files and jobs before continuing; never replay unconfirmed actions.')
    print(json.dumps(result))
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
    if os.getenv('PAPEREXEC_STUDIO_ORIGIN'):
        folder = Path(args.workspace)/'.reprostate'
        if read_json(folder/'blocked.json',{}).get('reason'):
            raise ValueError('A blocker is already recorded. Only the owner can confirm recovery in chat.')
        current = read_json(folder/'plans/current.json',{})
        from .planning import load_plan
        pending = [load_plan(Path(args.workspace),ident) for claim,ident in current.items()
                   if args.scope=='task' or claim in args.claim]
        if pending and all(plan['status'] in ('needs_approval','needs_download') for plan in pending):
            raise ValueError('Wait for materials or owner approval instead of recording a permanent blocker')
    ledger = read_json(Path(args.workspace)/'.reprostate/plugin/preparation.json', {})
    if ledger.get('waiting') == 'waiting_budget' and ledger.get('origin') == os.getenv('PAPEREXEC_STUDIO_ORIGIN'):
        raise ValueError('Acquisition is waiting for a new turn, not a task blocker. Report progress and stop.')
    if args.scope == "experiment" and not args.claim:
        raise ValueError("An experiment blocker needs at least one --claim")
    code = command_block(args)
    path = Path(args.workspace) / ".reprostate/blocked.json"
    value = read_json(path, {})
    value.update(scope=args.scope, claims=args.claim)
    write_json(path, value)
    return code


def unblock_task(args):
    from .features import digest
    if os.getenv('PAPEREXEC_STUDIO_ORIGIN') or os.getenv('PAPEREXEC_PLUGIN_HOST_PHASE') or not args.confirm or not args.reason.strip():
        raise ValueError('Only the owner can release a recorded blocker after review; use Studio or --confirm outside the agent')
    folder = Path(args.workspace)/'.reprostate'
    block = read_json(folder/'blocked.json', {})
    if not block.get('reason') or (args.expected_sha256 and digest(block) != args.expected_sha256):
        raise ValueError('Blocker absent or changed; refresh before confirming')
    state = read_json(folder/'state.json', {})
    record = dict(previous=block, resolution=args.reason, resolved_at=time.time())
    write_json(folder/'plugin/resolutions'/(uuid.uuid4().hex+'.json'),record)
    state['blocked_reason'] = None
    write_json(folder/'state.json',state)
    write_json(folder/'blocked.json',dict(resolved_at=record['resolved_at']))
    print(json.dumps(dict(released=True, next='Recheck inputs and replan; no permissions or budget were changed')))
    return 0


def contract(args):
    root = Path(args.workspace)
    path = root / ".reprostate/contract.json"
    value = read_json(path, {})
    if args.objective is not None:
        value["objective"] = args.objective
    if args.output:
        additions = [relative_output(root, path) for path in args.output]
        cfg = config(root)
        outputs = list(dict.fromkeys(cfg.get('required_outputs', []) + value.get('required_outputs', []) + additions))
        cfg['required_outputs'] = value['required_outputs'] = outputs
        if cfg.get('delivery_contract'):
            cfg['delivery_contract']['required_outputs'] = outputs
        write_json(root / CONFIG, cfg)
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
    from .experiment_settings import pairs
    path = Path(args.workspace) / ".reprostate/claims.jsonl"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id):
        raise ValueError("Invalid claim ID")
    originals = [row['id'] for row in _read_jsonl(path) if not row.get('parent_claim')]
    existing = next((row for row in _read_jsonl(path) if row.get('id')==args.id),None)
    value = {"id": args.id, "description": args.description, "type": args.type,
             "importance": args.importance, "status": "pending"}
    from .experiment_settings import label
    for field in ('definition','unit','reference','uncertainty'):
        if getattr(args,field):
            value[field] = label(getattr(args,field),500)
    if args.metric:
        value['metrics'] = pairs(args.metric, metrics=True)
    if args.tolerance or args.relative_tolerance:
        from .experiment_settings import tolerances
        value['tolerances'] = tolerances(args)
    if args.title:
        from .experiment_settings import label
        value['title'] = label(args.title, 72)
    if args.bind_result:
        bindings = {}
        for binding in args.bind_result:
            name,separator,source = binding.partition('=')
            fields = source.split(':')
            if (not separator or not re.fullmatch(r'[a-zA-Z][\w-]*',name) or name in bindings or len(fields)!=3
                    or not fields[1].endswith('.json') or not fields[2] or fields[0]==args.id):
                raise ValueError('Use --bind-result NAME=CLAIM:result.json:key')
            relative_output(Path(args.workspace),fields[1])
            bindings[name] = '@result:'+source
            args.depends_on.append(fields[0])
        value['result_bindings'] = bindings
    if args.depends_on:
        if set(args.depends_on) - set(originals):
            raise ValueError('Register prerequisite original goals first')
        value['depends_on'] = list(dict.fromkeys(args.depends_on))
    drafts = path.parent/'plugin/claim-drafts.json'
    if args.draft:
        if existing:
            raise ValueError('Registered goals cannot return to draft state')
        revisions = read_json(drafts,{})
        history = revisions.setdefault(args.id,[])
        if not history or history[-1]['goal'] != value:
            history.append(dict(goal=value,at=time.time()))
            write_json(drafts,revisions)
        print(json.dumps(dict(value,status='draft',revision=len(history),next_action='review_then_register_without_draft')))
        return 0
    if existing:
        if any(existing.get(key)!=value.get(key) for key in (set(existing)|set(value))-{'order','status'}):
            raise ValueError('Claim already exists with a different definition; preserve its history')
        print(json.dumps(dict(existing,reused=True)))
        return 0
    value['order'] = len(originals) + 1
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
        if interruption := host_interruption(root, facts['task']):
            facts['host_interruption'] = interruption
        facts["sessions"] = [read_json(p) for p in sorted((root / ".reprostate/plugin/sessions").glob("*.json"))]
    print(json.dumps(facts, indent=2))
    return 0 if facts["runtime_supported"] else 1


def structured_row(item):
    if not isinstance(item,dict):
        return item
    command = item.get('command')
    if not isinstance(command,str):
        raise ValueError('Expected command')
    row = [command]
    for key,value in item.items():
        if key == 'command':
            continue
        if not re.fullmatch('[a-z][a-z0-9_]*',key):
            raise ValueError('Use option names in snake_case')
        flag = '--'+key.replace('_','-')
        if isinstance(value,bool):
            if value:
                row.append(flag)
            continue
        if isinstance(value,dict) and key in ('setting','original_setting','metric','tolerance','relative_tolerance'):
            if not all(type(entry) in (str,int,float,bool) for entry in value.values()):
                raise ValueError('Parameter values must be scalars')
            if any('=' in name for name in value):
                raise ValueError('Parameter names must not contain =')
            value = [name+'='+str(entry) for name,entry in value.items()]
        for entry in value if isinstance(value,list) else [value]:
            if type(entry) not in (str,int,float):
                raise ValueError('Use a scalar or list for '+key)
            row.append(flag+'='+str(entry))
    return row


def batch(args):
    from contextlib import redirect_stdout, redirect_stderr
    from io import StringIO
    root = Path(args.workspace)
    rows = workspace_json(root,args.file)
    if not isinstance(rows,list) or not 1<=len(rows)<=64:
        raise ValueError('Provide 1 to 64 argument arrays')
    commands = parser()
    issues = []
    from .experiment_settings import pairs
    for index,item in enumerate(rows):
        errors = StringIO()
        try:
            row = structured_row(item)
            if (not isinstance(row,list) or not row or not all(isinstance(token,str) for token in row)
                    or row[0] not in ('claim','map','plan','verify-number','verify-file') or '--' in row):
                raise ValueError('Batch accepts only claim, map, plan and verification')
            with redirect_stdout(StringIO()), redirect_stderr(errors):
                parsed = commands.parse_args(row)
            if parsed.workspace!='.' or any(getattr(parsed,key,None) for key in ('new_budget','budget_seconds','max_download_mb','deliver_key','route_id')):
                raise ValueError('Batch cannot change workspace, budgets, workflow tickets or delivery')
            if row[0]=='claim':
                from .experiment_settings import tolerances
                tolerances(parsed)
            if row[0]=='plan':
                planned, original = pairs(parsed.setting),pairs(parsed.original_setting)
                if parsed.alignment!='unspecified' and original.keys()-planned.keys()-{'epochs','batch_size'}:
                    raise ValueError('Match original_setting keys with setting values')
            rows[index] = row
        except SystemExit:
            issues.append(dict(index=index,error=(errors.getvalue().strip().splitlines() or ['Invalid arguments'])[-1][:280]))
        except ValueError as error:
            issues.append(dict(index=index,error=str(error)))
    if issues or args.validate:
        print(json.dumps(dict(valid=not issues,issues=issues,executed=0),ensure_ascii=False),file=sys.stderr if issues else sys.stdout)
        return 2 if issues else 0
    results = []
    for index,row in enumerate(rows):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main([*row,'--workspace',str(root)])
        payload = (output.getvalue() or errors.getvalue()).strip()
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = payload[:2000]
        results.append(dict(index=index,command=row[0],status=code,result=payload))
        if code:
            break
    print(json.dumps(dict(results=results, remaining=len(rows)-len(results)),ensure_ascii=False), file=sys.stderr if code==2 else sys.stdout)
    return code


def parser():
    from paperexec.cli import build_parser
    p = build_parser()
    sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
    sub.choices['check'].set_defaults(require_plans=True)
    sub.choices['verify-number'].add_argument('--metric',help='Name of the verified metric, matching the registered target')
    sub.choices['verify-number'].set_defaults(abs_tol=None,rel_tol=None)
    for action in ('verify-number','verify-file'):
        sub.choices[action].add_argument('--basis', help='Source and rationale for the validation criterion')
    group = sub.add_parser('batch', help='Sequential JSON argument arrays, stop at first failure, keep completed records')
    group.add_argument('file')
    group.add_argument('--validate',action='store_true',help='Check the format of all rows without executing any')
    group.add_argument('--workspace', default='.')
    group.set_defaults(handler=batch)
    init = sub.choices["init"]
    init.add_argument("--objective", default="")
    init.add_argument('--spec',help='Workspace JSON with objective and outputs')
    init.add_argument("--output", action="append", default=[])
    init.add_argument("--benchmark", default="generic")
    init.add_argument("--delivery-contract", help="Public JSON requirements supplied by the task owner")
    init.set_defaults(handler=initialize)
    block = sub.choices["block"]
    block.add_argument("--scope", choices=("task", "experiment"), default="task")
    block.add_argument("--claim", action="append", default=[])
    block.set_defaults(handler=block_task)
    unblock = sub.add_parser('unblock', help='Owner review of a declared blocker; never grants execution permission')
    unblock.add_argument('--workspace', default='.')
    unblock.add_argument('--reason', required=True)
    unblock.add_argument('--expected-sha256')
    unblock.add_argument('--confirm', action='store_true')
    unblock.set_defaults(handler=unblock_task)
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
            q.add_argument('--output', action='append', help='Add a required workspace deliverable without reinitializing')
            for flag in ["success", "constraint", "document"]:
                q.add_argument("--" + flag, action="append", default=[])
            q.add_argument("--ready", action="store_true")
        elif name == "claim":
            q.add_argument("--id", required=True)
            q.add_argument('--draft',action='store_true',help='Save a revision without registering; reissue the full definition without --draft to freeze')
            for field in ('definition','unit','reference','uncertainty'):
                q.add_argument('--'+field)
            q.add_argument("--description", required=True)
            q.add_argument('--metric',action='append',default=[],help='Paper metric NAME=VALUE, repeat for each reference value')
            q.add_argument('--tolerance',action='append',default=[],help='Preregister absolute tolerance NAME=VALUE')
            q.add_argument('--relative-tolerance',action='append',default=[],help='Preregister relative tolerance NAME=FRACTION')
            q.add_argument('--title', help='Short display title in the conversation language')
            q.add_argument('--depends-on', action='append', default=[], help='Previously registered prerequisite goal')
            q.add_argument('--bind-result',action='append',default=[],help='NAME=CLAIM:file.json:key; pass @input:NAME in downstream commands')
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
    from .executor import sandbox_command
    sandbox = sub.add_parser('sandbox', help='Check local resources or the OpenSandbox 99 connection')
    sandbox.add_argument('action', choices=('local', 'status', 'health', 'probe', 'acceptance', 'release', 'finish'))
    sandbox.add_argument('--workspace', default='.')
    sandbox.set_defaults(handler=sandbox_command)
    from . import sandbox_snapshots
    templates = sub.add_parser('templates', help='Operator-managed OpenSandbox environment snapshots')
    templates.add_argument('action', choices=('acceptance','cleanup','list','build','verify','delete'))
    templates.add_argument('--profile', choices=('science','torch-cpu'))
    templates.add_argument('--snapshot', help='ID from templates list, for verify/delete only')
    templates.add_argument('--replace', action='store_true', help='Activate a validated replacement and retain the former template')
    templates.add_argument('--local-download', action='store_true', help='Fetch science Linux wheels on this computer for remote installation')
    templates.add_argument('--confirm', action='store_true')
    templates.set_defaults(handler=sandbox_snapshots.command)
    from .task_environment import inspect_environment
    environment = sub.add_parser('environment', help='Inspect project declarations and task environment without installing')
    environment.add_argument('directory', nargs='?', default='.')
    environment.add_argument('--workspace', default='.')
    environment.add_argument('--executor', choices=('local', 'opensandbox', 'ssh'))
    environment.add_argument('--diagnose', action='store_true', help='Refresh built-in SSH checks independently of the task environment')
    environment.add_argument('--resolve', action='store_true',help='Bind existing Python or prepare missing requirements using one approved --upload FILE on SSH')
    environment.add_argument('--upload',action='append',default=[])
    environment.add_argument('--check-import',action='append',default=[])
    environment.add_argument('--select', choices=('auto','science','torch-cpu'), help='Remember an operator-configured image profile for this task')
    environment.set_defaults(handler=inspect_environment)
    run = sub.choices['run']
    run.add_argument('--spec',help='Validated workspace JSON for a formal run or minimal verifiable experiment')
    run.add_argument('--setup', action='store_true', help='Bounded dependency installation only; not experimental evidence')
    run.add_argument('--explore', action='store_true', help='Metered method exploration, not verification evidence or calibration')
    run.add_argument('--rebuild-env', action='store_true', help='Explicitly replace, rather than extend, the verified package set')
    run.add_argument('--task-env', action='store_true', help='Use a task Python venv (create with --setup and pip install)')
    run.add_argument('--env-mode', choices=('auto', 'isolated', 'inherit', 'base'), help='Python setup strategy')
    run.add_argument('--check-import', action='append', default=[], help='Verify a Python module during setup')
    run.add_argument('--restore-env', action='store_true', help='Restore the last verified package snapshot during setup')
    run.add_argument('--offline', action='store_true', help='Use only available packages and local wheels during setup')
    run.add_argument('--executor', choices=('local', 'opensandbox', 'ssh'))
    run.add_argument('--request-id',help='Stable task-local submission ID; duplicate submissions are refused even after a restart')
    run.add_argument('--upload', action='append', default=[])
    run.add_argument('--upload-list', help='Review a JSON array of task input paths; upload all or the selected slice')
    run.add_argument('--upload-slice', help='Transfer only START:END (zero-based, exclusive end); --upload is always included')
    run.add_argument('--material', action='append', default=[], help='Registered remote material path, verified before execution')
    run.add_argument('--keep-sandbox', action='store_true')
    from .planning import add_commands as add_planning
    add_planning(sub)
    from .scheduler import schedule
    dispatch = sub.add_parser('schedule',help='Owner-only preview and dispatch of independent local and OpenSandbox jobs')
    dispatch.add_argument('file')
    dispatch.add_argument('--confirm')
    dispatch.add_argument('--workspace',default='.')
    dispatch.set_defaults(handler=schedule)
    if 'repair' in sub.choices:
        sub.choices['repair'].add_argument('--upload', action='append', default=[])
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
        if args.subcommand in {'register', 'materials', 'acquire', 'sandbox'}:
            root = Path(args.workspace).resolve()
            if (root / CONFIG).is_file():
                config(root)
        if args.subcommand=='environment' and (args.resolve or args.upload or args.check_import):
            if (not args.resolve or args.select or args.diagnose or len(args.upload)!=1 or args.directory!='.'
                    or (os.getenv('PAPEREXEC_EXECUTOR') or args.executor)!='ssh' or not args.check_import):
                raise ValueError('Use SSH environment --resolve --upload requirements.txt --check-import MODULE')
            filename = args.upload[0]
            imports = [item for name in args.check_import for item in ('--check-import',name)]
            return main(['run','--workspace',args.workspace,'--executor','ssh','--setup','--task-env','--upload',filename,
                         *imports,'--','python3','-m','pip','install','-r',filename])
        if args.subcommand=='materials' and args.action=='register' and args.kind=='repository' and args.value:
            from . import executor, materials
            root = Path(args.workspace).resolve()
            if (root/CONFIG).is_file():
                source = materials.safe_path(root,args.value)
                known = read_json(executor.HOME/'provenance'/executor.lease_path(root).name,{})
                if any((root/name).is_relative_to(source) and (root/name).suffix.lower() in ('.py','.r','.jl','.sh')
                       and (root/name).is_file() and executor.generated_script(root,name,entry) for name,entry in known.items()):
                    raise ValueError('EDITABLE_IMPLEMENTATION: use plan --entry and run --pilot-input/--upload for task code, not immutable materials')
        if args.subcommand == 'acquire':
            from .planning import constraints
            root = Path(args.workspace).resolve()
            deadline, limit = constraints(root)
            if (os.getenv('PAPEREXEC_STUDIO_ORIGIN') and (root / '.reprostate/plugin/task.json').exists()
                    and (args.action == 'repository' or args.action == 'file' and (args.kind == 'model' or (args.request_mb or 0) >= 50))):
                preview = read_json(root / '.reprostate/plans/preflight.json', {})
                if not preview or preview.get('executor') != os.getenv('PAPEREXEC_EXECUTOR', 'local') or preview.get('status') == 'blocked':
                    raise ValueError('Inspect metadata first and run plan --preflight for the selected environment; resolve fixed blockers before bulk acquisition')
            if deadline:
                os.environ['PAPEREXEC_DEADLINE'] = str(deadline)
            if (root / '.reprostate/plugin/planning-limits.json').is_file() or os.getenv('PAPEREXEC_MAX_MB'):
                args.hard_limit = bool(read_json(root / '.reprostate/plugin/planning-limits.json', {}).get('max_mb'))
                args.workspace_mb = min(args.workspace_mb if args.workspace_mb is not None else limit, limit)
        if args.subcommand == 'acquire' or (args.subcommand == 'materials' and args.action in ('analyze', 'preview')):
            from . import preparation
            return preparation.run(args)
        if os.getenv('PAPEREXEC_EXECUTOR')=='ssh' and args.subcommand in ('schedule','sandbox','templates'):
            raise ValueError('SSH does not use sandbox images or mixed dispatch. Use environment --diagnose or run --setup.')
        if args.subcommand in {"init", "register", "resume", "doctor", "materials", "sandbox", "templates"}:
            return args.handler(args)
        root = task_root(args.workspace)
        if root is None:
            raise ValueError("No plugin task here. Initialize the requested task, or pass --workspace explicitly")
        config(root)
        args.workspace = str(root)
        policy.apply(root)
        if args.subcommand in ('wait','schedule','batch'):
            return args.handler(args)
        if args.subcommand == "run":
            if os.environ.get("PAPEREXEC_PLUGIN_HOST_PHASE") == "recovery":
                raise ValueError("Recovery is a landing phase; new registered experiments are disabled")
            if args.timeout < 0:
                raise ValueError("Timeout must be nonnegative")
            from .experiment_spec import configure
            configure(root,args,workspace_json(root,args.spec) if args.spec else None)
            from .executor import upload_selection
            args.upload, _ = upload_selection(root,args.upload,args.upload_list,args.upload_slice)
            args.artifact = [relative_output(root, x) for x in args.artifact]
        if args.subcommand == "attach" and not 0 <= args.wait <= 300:
            raise ValueError("Use a bounded --wait between 0 and 300 seconds")
        # Mutating CLI operations are serialized. Hooks read atomically saved
        # state independently; use background jobs for parallel/long experiments.
        with lock(root / ".reprostate/plugin/command.lock", timeout=5):
            from .features import after_command, begin_probe, finish_probe, reuse_probe
            from .planning import prepare_run, guard_evidence
            if args.subcommand == 'run':
                from .executor import check_request, select
                check_request(root, args.request_id)
                blocker = read_json(root / '.reprostate/blocked.json', {})
                if blocker.get('reason') and (blocker.get('scope','task') == 'task' or set(args.claim) & set(blocker.get('claims', []))):
                    raise ValueError('This experiment is blocked; request owner review in Studio. Do not retry run or rewrite the blocker.')
                args.runner = select(root, args)
                prepare_run(root, args)
                if args.request_id:
                    args.execution_info['request_id'] = args.request_id
                if reuse_probe(root, args):
                    return 0
            elif args.subcommand in ('verify-file', 'verify-number'):
                guard_evidence(root, args)
                if args.basis:
                    from .experiment_settings import label
                    args.plan_evidence = dict(getattr(args,'plan_evidence',{}),basis=label(args.basis,500))
                if getattr(args,'metric',None):
                    from .experiment_settings import label
                    args.plan_evidence = dict(getattr(args,'plan_evidence',{}),metric=label(args.metric,64))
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
                after_command(root, args.subcommand, archive=not getattr(args,'preflight',False) and not (args.subcommand=='run' and args.background))
            except (OSError, ValueError, TimeoutError) as exc:
                # Preservation failures never erase the recorded experiment outcome.
                print(json.dumps({"preservation_error": str(exc)}), file=sys.stderr)
            return result
    except (OSError, ValueError, TimeoutError) as exc:
        actions = {'WORKLOAD_MISMATCH':'review_workload','PILOT_STALE':'recalibrate','WAITING_DEPENDENCY':'inspect_task_plan','PROBE_TOO_SHORT':'inspect_probe_budget',
                   'SETUP_UNCHANGED':'diagnose_environment','BOOTSTRAP_UNAVAILABLE':'check_remote_python',
                   'PROBE_EXHAUSTED':'use_metered_exploration','SSH_DISCONNECTED':'inspect_remote_job',
                   'REQUEST_REGISTERED':'inspect_existing_run'}
        code = str(exc).partition(':')[0]
        print(json.dumps({'error':f'{type(exc).__name__}: {exc}', 'code':code if code in actions else type(exc).__name__,
                          'next_action':actions.get(code,'review_inputs'), 'retry_unchanged':False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
