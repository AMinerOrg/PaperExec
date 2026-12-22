"""Bound Studio acquisition work separately from experimental compute."""
import hashlib
import os
from pathlib import Path
import time

from .storage import config, lock, read_json, write_json


def run(args):
    root = Path(args.workspace).resolve()
    origin = os.getenv('PAPEREXEC_STUDIO_ORIGIN')
    if not origin or not (root / '.reprostate/plugin/task.json').is_file():
        return args.handler(args)
    task = config(root)['task_id']
    path = root / '.reprostate/plugin/preparation.json'
    with lock(path.with_suffix('.lock'), timeout=1):
        ledger = read_json(path, {})
        if ledger.get('task') != task:
            ledger = dict(task=task, activities=[])
        if ledger.get('origin') != origin:
            ledger.update(origin=origin, spent=0, waiting=None)
        previous = os.getenv('PAPEREXEC_DEADLINE')
        if args.subcommand == 'acquire':
            remaining = 900 - ledger['spent']
            if remaining < 1:
                ledger['waiting'] = 'waiting_budget'
                write_json(path,ledger)
                raise ValueError('waiting_budget: acquisition paused until the next user turn. Do not block the task or retry this turn.')
            key = hashlib.sha256(repr(sorted((key,value) for key,value in vars(args).items() if key != 'handler')).encode()).hexdigest()
            recent = [row for row in ledger['activities'] if row.get('key') == key and time.time()-row['started_at'] < 180]
            if len(recent) >= 2 and not any(row['success'] for row in recent[:2]) and not args.request_mb:
                raise ValueError('Repeated acquisition failure: change source or location, or retry after three minutes')
            deadline = time.time() + min(remaining, 200)
            os.environ['PAPEREXEC_DEADLINE'] = str(min(float(previous or 'inf'),deadline))
        started = time.monotonic()
        entry = dict(action=args.action, started_at=time.time(), success=False)
        if args.subcommand == 'acquire':
            entry['key'] = key
        try:
            result = args.handler(args)
            entry['success'] = result == 0
            return result
        finally:
            if previous is None:
                os.environ.pop('PAPEREXEC_DEADLINE', None)
            else:
                os.environ['PAPEREXEC_DEADLINE'] = previous
            entry['seconds'] = round(time.monotonic()-started, 3)
            if args.subcommand == 'acquire':
                ledger['spent'] += entry['seconds']
                if ledger['spent'] >= 899:
                    ledger['waiting'] = 'waiting_budget'
            ledger['activities'] = [entry, *ledger['activities'][:499]]
            write_json(path, ledger)
