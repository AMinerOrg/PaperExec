"""Deadline-bounded evaluation of disjoint independent prediction blocks."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from paperexec_plugin.features import digest, inputs
from paperexec_plugin.storage import lock, read_json, relative_output, write_json


LIMIT = 32 * 1024**2


def next_size(plan, offset, seconds, measured):
    per_sample = measured or plan['methods'] / plan['rate']
    affordable = int(max(0, seconds - 1) * .8 / per_sample)
    return min(affordable, plan['block_size'], plan['adaptive_max'] - offset)


def progress(plan, offset, seconds, measured, elapsed, size):
    latest = max(.001, elapsed) / size
    per_sample = max(latest, (latest + measured) / 2) if measured else latest
    remaining = max(0, seconds - 1)
    affordable = min(plan['adaptive_max'] - offset, int(remaining * .8 / per_sample))
    print('PAPEREXEC_PROGRESS', json.dumps(dict(completed=offset, projected=offset + affordable,
          remaining_seconds=round(remaining, 2), seconds_per_sample=per_sample)), flush=True)
    return per_sample


def run_remote_blocks(plan, output, command, seconds):
    deadline = time.monotonic() + seconds
    seen, data = set(), bytearray()
    measured = None
    target = Path(output)
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.resolve() != Path.cwd()/target or target.exists():
        raise ValueError('Expected a new prediction file')
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        for index in range(1000):
            size = next_size(plan,len(seen),deadline-time.monotonic(),measured)
            if not size:
                break
            path = Path(folder)/f'{index}.jsonl'
            values = {'@offset':str(len(seen)), '@samples':str(size), '@output':str(path)}
            start = time.monotonic()
            subprocess.run([values.get(token,token) for token in command],check=True)
            collect(path,size,seen,data)
            measured = progress(plan, len(seen), deadline-time.monotonic(), measured, time.monotonic()-start, size)
            staged = Path(folder)/'combined'
            staged.write_bytes(data)
            staged.replace(target)
            print(f'Completed {len(seen)} independent predictions',flush=True)
    if not plan['minimum'] <= len(seen) <= plan['adaptive_max']:
        raise ValueError('Partial prediction blocks are not formal evidence')


def remote_command(plan, output, command, seconds):
    from inspect import getsource
    script = 'import sys,json,time,hashlib,subprocess,tempfile\nfrom pathlib import Path\nLIMIT=33554432\n'
    script += '\n'.join(getsource(fn) for fn in (next_size,progress,collect,run_remote_blocks))
    script += '\nrun_remote_blocks(json.loads(sys.argv[1]),sys.argv[2],sys.argv[4:],float(sys.argv[3]))'
    return ['python3','-I','-c',script,json.dumps(plan),output,str(seconds),*command]


def collect(path, expected, seen, data):
    if path.is_symlink() or not path.is_file() or path.stat().st_size + len(data) > LIMIT:
        raise ValueError('Invalid or oversized prediction block')
    content = path.read_bytes()
    rows = content.splitlines()
    if len(rows) != expected:
        raise ValueError('Missing or extra prediction rows')
    for line in rows:
        row = json.loads(line)
        ident = row.get('sample_id') if isinstance(row, dict) else None
        if (type(ident) not in (str, int) or ident == '' or str(ident) in seen
                or row.get('prediction') is None or row.get('status', 'valid') != 'valid'):
            raise ValueError('Invalid or overlapping prediction IDs')
        seen.add(str(ident))
        data.extend(line + bytes([10]))
    if len(data) > LIMIT:
        raise ValueError('Combined predictions exceed 32 MiB')
    return hashlib.sha256(content).hexdigest()


def evaluate(root, plan, command, output, deadline, resume):
    folder = root / '.reprostate/plans' / (plan['plan_id'] + '.blocks')
    if folder.resolve() != folder:
        raise ValueError('Unexpected checkpoint location')
    folder.mkdir(exist_ok=True)
    index = folder / 'index.json'
    signature = digest([plan, command])
    with lock(folder / 'active.lock', timeout=1):
        if resume != index.is_file():
            raise ValueError('Use --resume-blocks only for an existing checkpoint, otherwise replan')
        state = read_json(index) if resume else dict(signature=signature, blocks=[])
        if not state or state.get('signature') != signature or state.get('published'):
            raise ValueError('Plan or command changed; cannot resume')
        seen, data = set(), bytearray()
        measured = None
        for block in state['blocks']:
            path = folder / block['file']
            if (path.resolve().parent != folder or block['offset'] != len(seen)
                    or collect(path, block['size'], seen, data) != block['sha256']):
                raise ValueError('Invalid checkpoint chain')
            measured = progress(plan, len(seen), deadline-time.time(), measured, block['seconds'], block['size'])
        while len(seen) < plan['adaptive_max'] and len(state['blocks']) < 1000:
            size = next_size(plan, len(seen), deadline - time.time(), measured)
            if not size:
                break
            if inputs(root, plan['cost_input']) != plan['block_inputs']:
                raise ValueError('Block inputs changed; replan')
            path = folder / (uuid.uuid4().hex + '.jsonl')
            values = {'@offset': str(len(seen)), '@samples': str(size), '@output': str(path)}
            started = time.monotonic()
            result = subprocess.run([values.get(token, token) for token in command], cwd=root)
            if result.returncode:
                return result.returncode
            offset = len(seen)
            checksum = collect(path, size, seen, data)
            elapsed = max(.001, time.monotonic() - started)
            measured = progress(plan, len(seen), deadline-time.time(), measured, elapsed, size)
            state['blocks'].append(dict(file=path.name, offset=offset, size=size, seconds=elapsed, sha256=checksum))
            write_json(index, state)
            print(f'Completed {len(seen)} / {plan["adaptive_max"]} independent predictions', flush=True)
        if inputs(root, plan['cost_input']) != plan['block_inputs']:
            raise ValueError('Block inputs changed; cannot publish results')
        if not plan['minimum'] <= len(seen) <= plan['adaptive_max']:
            raise ValueError('Outside authorized range; partial blocks retained, no formal output')
        target = root / relative_output(root, output)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)
        state['published'] = output
        write_json(index, state)
    return 0


if __name__ == '__main__':
    from paperexec_plugin.planning import load_plan
    ident, expected, destination, cutoff, restart, *argv = sys.argv[1:]
    workspace = Path.cwd().resolve()
    document = load_plan(workspace, ident)
    if document.get('status') != 'ready' or digest(document) != expected:
        raise ValueError('Plan changed before execution')
    raise SystemExit(evaluate(workspace, document, argv, destination, float(cutoff), restart == 'resume'))
