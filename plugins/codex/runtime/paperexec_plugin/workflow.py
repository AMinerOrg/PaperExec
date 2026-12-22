"""Small evidence-based skill routes and transparent metric sanity checks."""
import json
import math
import os
from pathlib import Path
from paperexec.portable import format_args, format_command, quote_arg
import sys

from .features import STATE, digest, enabled as feature_enabled, event, inputs, records, require_claim, run_record
from .storage import lock, read_json, write_json


TICKETS = 'workflow-routes.json'


def current(root, versions):
    try:
        return bool(versions) and inputs(root, [item['path'] for item in versions]) == sorted(versions, key=lambda item: item['path'])
    except (OSError, ValueError):
        return False


def check_inputs(check):
    files = {item['path']: item['sha256'] for item in [*check['inputs'], check['cases'], *check.get('delivery_inputs', [])]}
    return [{'path': path, 'sha256': version} for path, version in sorted(files.items())]


def latest_checks(root):
    checks = read_json(root / STATE / 'protocol-checks.json', [])
    seen, latest = set(), []
    for row in reversed(checks):
        delivery = row.get('delivery', {})
        key = (row['claim'], row['cases']['path'], tuple(item['path'] for item in row['inputs']), delivery.get('key'), (row.get('delivery_inputs') or [{}])[0].get('path'))
        if key not in seen:
            latest.append(row)
            seen.add(key)
    return list(reversed(latest))


def submission_note(root, claim):
    return next((row for row in reversed(read_json(root / STATE / 'protocol-notes.json', []))
                 if row['claim'] == claim and row['field'] == 'submission_unit'), {})


def check_observation(root, row):
    try:
        observed = inputs(root, [item['path'] for item in check_inputs(row)])
    except (OSError, ValueError):
        observed = None
    note = digest(submission_note(root, row['claim'])) if row.get('delivery') else None
    return [observed, note]


def route(root, stage="auto", names=()):
    if stage == "evaluation":
        return "paperexec-verify", "evaluation:" + digest(inputs(root, names)), (
            "Align the metric's source definition, units, split, preprocessing, reduction and checkpoint selection "
            "with its implementation and actual delivered units/metric space. Compare Original controls when applicable. Use protocol-note; resolve actual ambiguity with a tiny independent "
            "reference example and protocol-check. A closer paper number is not evidence of correct method.")
    runs = records(root / ".reprostate/runs.jsonl")
    if runs and not runs[-1].get('cancelled') and (runs[-1].get("returncode") != 0 or runs[-1].get("timed_out")) and feature_enabled("experiment_diagnosis"):
        rid = runs[-1]["run_id"]
        return "paperexec-diagnose", "failure:" + rid, (
            f"Run {rid} failed. Read its actual error, record implementation versions with diagnose "
            "BEFORE editing, then validate the changed link. A timed-out probe is inconclusive, not a disproved hypothesis.")
    notes = read_json(root / STATE / "protocol-notes.json", [])
    for check in reversed(latest_checks(root)[-12:]):
        observed = check_observation(root, check)
        if not check['passed'] or observed != [check_inputs(check), check.get('delivery_note')]:
            return 'paperexec-verify', 'check:' + digest([check, observed]), (
                f"The saved protocol check for {check['claim']} failed or its evidence changed. Inspect {check['cases']['path']} and recheck only the affected metric.")
    latest = {(n.get("claim"), n.get("field")): n for n in notes}
    for note in list(latest.values())[-12:]:
        try:
            observed = inputs(root, [v["path"] for v in note["inputs"]])
        except (ValueError, OSError):
            observed = None
        if observed != note["inputs"]:
            return "paperexec-verify", "stale:" + digest([note, observed]), (
                "A cited protocol source or implementation changed; the previous check is stale. "
                "Recheck only the affected definition and implementation.")
    mappings = records(root / ".reprostate/mappings.jsonl")
    if mappings and feature_enabled("execution_smoke"):
        mapping = mappings[-1]
        names = [n for k in ("code", "configs") for n in mapping.get(k, [])]
        versions = []
        for name in names:
            try:
                versions += inputs(root, [name])
            except (ValueError, OSError):
                pass
        return "paperexec-experiment", "path:" + digest([mapping, versions]), (
            "Before committing an untested expensive path, establish only uncertain data/save/load/evaluation links. "
            "Reuse an existing successful run with smoke-check when its declared inputs and artifacts match. "
            "Registration alone is not a check; an extra probe is optional and uses the existing allowance.")
    contract = read_json(root / ".reprostate/contract.json", {})
    if contract.get("status") == "ready":
        return "paperexec-repo-map", "contract:" + digest(contract), (
            "Map the current claim to its executable code, data, configuration and expected evidence; "
            "then load only the relevant experiment or verify workflow.")
    return None


def ticket_for(root, value, stage='auto', names=(), claim=None):
    skill, trigger, _ = value
    names = sorted(set(names))
    context = {}
    if trigger.startswith('path:'):
        mapping = records(root / '.reprostate/mappings.jsonl')[-1]
        claim = mapping['claim_id']
        names = sorted(set(mapping.get('code', []) + mapping.get('configs', [])))
    elif trigger.startswith(('check:', 'stale:')):
        entries = latest_checks(root) if trigger.startswith('check:') else read_json(root / STATE / 'protocol-notes.json', [])
        for entry in reversed(entries):
            if trigger.startswith('check:'):
                observed = check_observation(root, entry)
            else:
                try:
                    observed = inputs(root, [item['path'] for item in entry['inputs']])
                except (ValueError, OSError):
                    observed = None
            if trigger.split(':')[1] == digest([entry, observed]):
                claim, names = entry['claim'], [item['path'] for item in entry['inputs']]
                context.update(source=entry['source'], locator=entry['locator'])
                if entry.get('delivery'):
                    context.update(submission=entry['delivery_inputs'][0]['path'], metric_key=entry['delivery']['key'])
                if entry.get('cases'):
                    context['cases'] = entry['cases']['path']
                break
    if not claim and stage == 'evaluation':
        claims = records(root / '.reprostate/claims.jsonl')
        claim = claims[0]['id'] if len(claims) == 1 else None
    ident = digest([trigger, claim, names])[:20]
    path = root / STATE / TICKETS
    with lock(path.with_suffix('.lock')):
        rows = read_json(path, {})
        if ident in rows and rows[ident].get('skill') != skill:
            raise ValueError('Incompatible workflow ticket; use a fresh workspace')
        if ident not in rows:
            rows[ident] = {'id': ident, 'skill': skill, 'trigger': trigger, 'stage': stage, 'inputs': names, 'claim': claim, 'context': context}
            write_json(path, rows)
        return rows[ident]


def reusable(root, ticket):
    if ticket['skill'] == 'paperexec-experiment':
        for row in read_json(root / STATE / 'smoke-checks.json', {}).values():
            if (row.get('artifacts') and row.get('execution_passed') and row.get('covers') == ['output']
                    and set(ticket['inputs']) == {item['path'] for item in row['inputs']}
                    and ticket['claim'] in run_record(root, row['run_id']).get('claim_ids', [])
                    and current(root, row['inputs']) and current(root, row['artifacts'])):
                return {'status':'reused', 'record':'smoke-checks.json', 'run_id':row['run_id'], 'covers':row['covers']}
    if ticket['stage'] == 'evaluation' and ticket['claim'] and ticket['inputs']:
        for row in reversed(latest_checks(root)):
            if row['claim'] == ticket['claim'] and set(ticket['inputs']) == {item['path'] for item in row['inputs'] if item['path'] != row['source']}:
                if row['passed'] and check_observation(root, row) == [check_inputs(row), row.get('delivery_note')]:
                    return {'status': 'reused', 'record': 'protocol-checks.json', 'run_id': row['run_id'], 'cases': row['cases']['path'], 'delivery': row.get('delivery')}
                return None
    return None


def entrance(root, ticket, cli):
    from .codex_observations import body_path
    reader = 'Get-Content -Encoding UTF8 -LiteralPath' if os.name == 'nt' else 'cat'
    instruction = f"If needed, read the installed skill body: {reader} {quote_arg(str(body_path(ticket['skill'])))}"
    tail = ['--workspace', str(root), '--route-id', ticket['id']]
    if ticket['skill'] == 'paperexec-diagnose':
        action = ['diagnose', '--run', ticket['trigger'].split(':')[1], *tail]
    elif ticket['skill'] == 'paperexec-verify':
        ctx = ticket['context']
        action = ['protocol-check', '--claim', ticket['claim'] or 'REGISTERED_ID', '--run', 'PRODUCING_RUN', '--cases', ctx.get('cases', 'CASES_FILE'), '--source', ctx.get('source', 'SOURCE_FILE'), '--locator', ctx.get('locator', 'LOCATION')]
        for name in [item for item in ticket['inputs'] if item != ctx.get('source')] or ['IMPLEMENTATION_FILE']:
            action += ['--implementation', name]
        if ctx.get('submission'):
            action += ['--submission', ctx['submission'], '--metric-key', ctx['metric_key']]
        action += tail
    elif ticket['skill'] == 'paperexec-experiment':
        action = ['smoke-check', '--covers', 'output', *tail]
        for name in ticket['inputs'] or ['CODE_OR_CONFIG']:
            action += ['--input', name]
    else:
        return instruction
    return (f"{instruction}\n"
            f"Relevant operation (replace uppercase placeholders; select actual coverage): {cli} {format_args(action)}")


def validate_ticket(root, args):
    ticket = read_json(root / STATE / TICKETS, {}).get(args.route_id)
    skills = {'protocol-check': 'paperexec-verify', 'diagnose': 'paperexec-diagnose', 'repair': 'paperexec-diagnose', 'smoke-check': 'paperexec-experiment'}
    if not ticket or ticket['skill'] != skills.get(args.subcommand):
        raise ValueError('Unknown or mismatched --route-id; query route for the current operation')
    value = route(root, ticket['stage'], ticket['inputs'])
    if not value or value[1] != ticket['trigger']:
        raise ValueError('Stale route; query route again after relevant changes')
    if ticket['skill'] == 'paperexec-diagnose':
        run = ticket['trigger'].split(':')[1]
        if args.subcommand == 'diagnose' and args.run != run:
            raise ValueError('Diagnosis must inspect the failed run named by this route')
        if args.subcommand == 'repair':
            episode = read_json(root / STATE / 'diagnoses.json', {}).get(args.episode, {})
            if run not in [episode.get('initial_run'), *episode.get('retry_runs', [])]:
                raise ValueError('Repair episode does not contain the routed failure')
    else:
        names = args.input if args.subcommand == 'smoke-check' else [args.source, *args.implementation]
        if ticket['context'].get('submission') and (args.submission != ticket['context']['submission'] or args.metric_key != ticket['context']['metric_key']):
            raise ValueError('This route concerns the delivered metric: keep its --submission and --metric-key')
        if not set(ticket['inputs']).issubset(names) or (getattr(args, 'claim', None) and ticket['claim'] and args.claim != ticket['claim']):
            raise ValueError('Operation must cover the inputs and claim named by the route')
        if getattr(args, 'run', None) and ticket['claim'] and ticket['claim'] not in run_record(root, args.run).get('claim_ids', []):
            raise ValueError('Producing run does not cover the routed claim')
    event(root, 'skills', 'operation_attempted', route_id=ticket['id'], operation=args.subcommand)
    return ticket


def record_operation(root, ticket, args, result):
    status, versions, rid = 'no_evidence', [], getattr(args, 'run', None)
    if args.subcommand == 'protocol-check':
        record = 'protocol-checks.json'
        row = read_json(root / STATE / record)[-1]
        status, versions = ('checked' if row['passed'] and not result else 'check_failed'), check_inputs(row)
    elif args.subcommand == 'smoke-check':
        record = 'smoke-checks.json'
        key = digest({'inputs': inputs(root, args.input), 'covers': sorted(args.covers)})
        row = read_json(root / STATE / record, {}).get(key, {})
        if row.get('execution_passed') and row.get('artifacts') and current(root, row['artifacts']) and (not ticket['claim'] or ticket['claim'] in run_record(root, row['run_id']).get('claim_ids', [])):
            status, versions, rid = ('checked' if rid else 'reused'), row['inputs'] + row['artifacts'], row['run_id']
    else:
        record = 'diagnoses.json'
        episodes = read_json(root / STATE / record, {})
        if args.subcommand == 'diagnose':
            row = next(row for row in episodes.values() if rid in [row['initial_run'], *row['retry_runs']])
            status, versions = 'diagnosed', row.get('implementation_before', [])
        else:
            row = episodes[args.episode]
            status, versions = row['attempts'][-1].get('assessment', 'no_evidence'), row['attempts'][-1]['changed']
            rid = row['retry_runs'][-1] if row['retry_runs'] else None
    evidence = {'status': status, 'record': record, 'run_id': rid, 'versions': versions}
    path = root / STATE / TICKETS
    with lock(path.with_suffix('.lock')):
        rows = read_json(path, {})
        rows[ticket['id']]['evidence'] = evidence
        write_json(path, rows)
    event(root, 'skills', 'operation_result', route_id=ticket['id'], operation=args.subcommand, **evidence)


def observe_skill(root, marker, observation):
    from .codex_observations import body_path, receipt, route_query, shell_return
    words, stdout = shell_return(observation)
    if not words or not marker.get('active') or marker.get('session_id') != observation.session:
        return False
    query = route_query(words, root, observation.cwd)
    reading = words[:1] == ['cat'] and (len(words) == 2 or (len(words) == 3 and words[1] == '--'))
    if os.name == 'nt':
        reading = len(words) == 5 and words[:4] == ['Get-Content', '-Encoding', 'UTF8', '-LiteralPath']
        stdout = stdout.replace('\r\n', '\n')
    if not query and not reading:
        return False
    result = receipt(stdout) if query else {}
    if query and not {'route_id', 'skill', 'reason', 'coverage', 'evidence', 'next'} <= result.keys():
        return False
    ident = result.get('route_id') if query else marker.get('selected_route')
    ticket = read_json(root / STATE / TICKETS, {}).get(ident) if isinstance(ident, str) else None
    if not ticket or (query and (result.get('skill') != ticket['skill'] or query['--stage'] != ticket['stage']
            or (query['--claim'] and query['--claim'] != ticket['claim'])
            or (ticket['stage'] == 'evaluation' and sorted(set(query['--input'])) != ticket['inputs']))):
        return False
    path = body_path(ticket['skill'])
    if reading and words[-1] != str(path):
        return False
    try:
        value = route(root, ticket['stage'], ticket['inputs'])
    except (OSError, ValueError):
        return False
    if not value or value[:2] != (ticket['skill'], ticket['trigger']):
        return False
    if reading and stdout != path.read_text(encoding='utf-8'):
        return False
    metadata = dict(route_id=ident, skill=ticket['skill'], session=observation.session, tool_use_id=observation.tool_id)
    if query:
        if marker.get('explicit_route') != ident or marker.get('selected_route') != ident:
            event(root, 'skills', 'route_bound', **metadata)
        marker.update(explicit_route=ident, selected_route=ident)
    elif marker.get('observed_skill_route') != ident:
        event(root, 'skills', 'skill_body_observed', source='codex_installed_skill_read', **metadata)
        marker['observed_skill_route'] = ident
    return True


def hint(root, marker, entrypoint, startup=False):
    if startup:
        return ("Workflow index: task-contract after reading the relevant paper; repo-map for an unknown execution path; "
                "experiment before costly untested execution; verify when implementing/changing evaluation; "
                "diagnose for a recorded failure. Load the selected skill only. "
                f"Use {format_command([__import__('sys').executable, str(entrypoint)])} route --workspace {quote_arg(str(root))} "
                "for current evidence-based routing. Native unregistered work may need a manual route.")
    # Avoid rehashing paper/code on every tool event. Metadata is only a cheap
    # invalidation signal; a routed scientific check still hashes its inputs.
    names = [".reprostate/contract.json", ".reprostate/runs.jsonl", ".reprostate/mappings.jsonl",
             STATE + "/protocol-notes.json", STATE + '/protocol-checks.json', STATE + '/smoke-checks.json']
    for check in latest_checks(root)[-12:]:
        names += [item['path'] for item in check_inputs(check)]
    for note in read_json(root / STATE / "protocol-notes.json", [])[-12:]:
        names += [v["path"] for v in note.get("inputs", [])]
    for mapping in records(root / ".reprostate/mappings.jsonl")[-4:]:
        names += [n for k in ("code", "configs", "expected_artifacts") for n in mapping.get(k, [])]
    for row in list(read_json(root / STATE / 'smoke-checks.json', {}).values())[-8:]:
        names += [item['path'] for item in row.get('artifacts', [])]
    observations = []
    for name in sorted(set(names))[:64]:
        p = (root / name).resolve()
        try:
            st = p.stat() if p.is_relative_to(root) else None
            observations.append([name, st.st_mtime_ns if st else None, st.st_size if st else None])
        except OSError:
            observations.append([name, None, None])
    observed = digest(observations)
    if observed == marker.get("workflow_observation"):
        return ""
    marker["workflow_observation"] = observed
    value = route(root)
    if value is None:
        return ""
    skill, key, text = value
    ticket = ticket_for(root, value)
    available = bool(reusable(root, ticket))
    signal = [ticket['id'], available]
    if marker.get('workflow_signal') == signal:
        return ''
    marker['workflow_signal'] = signal
    if available:
        return ''
    marker['selected_route'] = ticket['id']
    event(root, "skills", "route_hint", skill=skill, trigger=key, route_id=ticket['id'])
    return text + ' ' + entrance(root, ticket, format_command([sys.executable, str(entrypoint)]))


def route_command(args):
    root = Path(args.workspace)
    if args.stage == "evaluation" and not args.input:
        raise ValueError("Evaluation routing needs at least one --input implementation/config file")
    if args.claim:
        require_claim(root, args.claim)
    if args.stage == 'materials':
        print(json.dumps({'skill': 'paperexec-acquire', 'next': 'materials inspect',
                          'reason': 'Reuse local inputs first. Resolve and acquire only missing authorized materials.'}))
        return 0
    value = route(root, args.stage, args.input)
    result = {"skill": value[0] if value else "paperexec-task-contract",
              "reason": value[2] if value else "Read relevant paper/task requirements, then complete the draft contract.",
              "coverage": "registered evidence and explicitly supplied inputs; no automatic inference about unseen work"}
    if value:
        ticket = ticket_for(root, value, args.stage, args.input, args.claim)
        evidence = reusable(root, ticket)
        result.update(route_id=ticket['id'], evidence=evidence, next='Reuse this check only for its recorded scope; no duplicate probe needed.' if evidence else entrance(root, ticket, format_command([sys.executable, str(Path(sys.argv[0]).resolve())])))
    event(root, "skills", "route_selected", skill=result["skill"], route_id=result.get('route_id'), reusable=bool(result.get('evidence')))
    print(json.dumps(result))
    return 0


def protocol_check(args):
    root = Path(args.workspace)
    require_claim(root, args.claim)
    run = run_record(root, args.run)
    if args.claim not in run.get('claim_ids', []):
        raise ValueError('Producing run must name the same registered claim')
    versions = inputs(root, [args.source, *args.implementation])
    p = (root / args.cases).resolve()
    if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size > 1024 * 1024:
        raise ValueError("Cases must be a bounded JSON file inside the workspace")
    from .features import file_fact
    fact = file_fact(root, args.cases)
    produced = next((a for a in run.get("artifacts", []) if a.get("path") == args.cases), {})
    if not fact["sha256"] or produced.get("sha256") != fact["sha256"]:
        raise ValueError("Cases must match a declared artifact of the producing run")
    cases = json.loads(p.read_text(encoding='utf-8'))
    if not isinstance(cases, list) or not 1 <= len(cases) <= 32:
        raise ValueError("Provide 1–32 hand-checkable cases")
    checks = []
    for case in cases:
        values = [case.get("actual"), case.get("expected"), case.get("abs_tol", 0)] if isinstance(case, dict) else []
        if len(values) != 3 or any(type(v) not in (int, float) or not math.isfinite(v) for v in values) or values[2] < 0:
            raise ValueError("Each case needs finite numeric actual/expected and a nonnegative abs_tol")
        if not isinstance(case.get("reference_reason"), str) or not case["reference_reason"].strip():
            raise ValueError("Explain the independently derived expectation in reference_reason")
        checks.append({**case, "passed": abs(values[0] - values[1]) <= values[2]})
    value = {"claim": args.claim, "source": args.source, "locator": args.locator,
             "inputs": versions, "run_id": args.run, "cases": fact, "checks": checks,
             "passed": run.get("returncode") == 0 and not run.get("timed_out") and all(c["passed"] for c in checks),
             "scope": "agent-supplied expectations; arithmetic and provenance checked, scientific correctness not certified"}
    if args.submission or args.metric_key:
        note = submission_note(root, args.claim)
        if not args.submission or not args.metric_key or note.get('value') not in ('fraction', 'percent') or not current(root, note['inputs']):
            raise ValueError('Use --submission FILE with --metric-key KEY and a current public submission_unit note (fraction or percent); never infer units from a benchmark score')
        versions = inputs(root, [args.submission])
        document = read_json(root / versions[0]['path'])
        metric = document.get(args.metric_key) if isinstance(document, dict) else None
        limit = 1 if note['value'] == 'fraction' else 100
        passed = type(metric) in (int, float) and math.isfinite(metric) and 0 <= metric <= limit
        value.update(delivery_inputs=versions + note['inputs'], delivery_note=digest(note), delivery={'unit': note['value'], 'key': args.metric_key, 'in_range': passed, 'scope': 'publicly declared range only'}, passed=value['passed'] and passed)
    path = root / STATE / "protocol-checks.json"
    history = read_json(path, [])
    history.append(value)
    write_json(path, history)
    event(root, "skills", "protocol_check", passed=value["passed"], cases=len(checks))
    print(json.dumps(value))
    return 0 if value["passed"] else 1


def implementation_versions(root, run, explicit=()):
    names = list(explicit)
    for mapping in records(root / ".reprostate/mappings.jsonl"):
        if mapping.get("claim_id") in run.get("claim_ids", []):
            names += [n for k in ("code", "configs") for n in mapping.get(k, [])]
    names += [n for n in run.get("command", []) if isinstance(n, str) and n.endswith((".py", ".sh", ".json", ".yaml", ".yml"))]
    result = []
    for name in sorted(set(names)):
        try:
            result += inputs(root, [name])
        except (ValueError, OSError):
            if name in explicit:
                raise
    return result
