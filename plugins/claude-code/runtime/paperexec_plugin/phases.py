"""Accounting for sequential stages; a checkpoint is not a scientific result."""
import json
import math
import re
import time

from .storage import read_json


def allocation(directory, run, now=None):
    estimates = run.get('phase_seconds') or {}
    if not (estimates or run.get('adaptive_max')):
        return None
    path = directory / 'stdout.log'
    if path.resolve() != path or not path.is_file():
        return None
    try:
        with path.open('rb') as stream:
            stream.seek(max(0, stream.seek(0, 2) - 65536))
            lines = stream.read(65536).splitlines()
        finished = set()
        current = None
        for line in lines:
            if line.startswith(b'PAPEREXEC_PHASE '):
                finished.add(json.loads(line.partition(b' ')[2])['name'])
                current = None
            elif line.startswith(b'PAPEREXEC_PROGRESS '):
                current = json.loads(line.partition(b' ')[2])
        if not current:
            return None
        done = current['completed']
        if type(done) is not int or done < 0:
            return None
        if run.get('adaptive_max'):
            target = current['projected']
            if type(target) is int and done <= target <= run['adaptive_max']:
                return dict(completed=done, projected=target)
            return None
        meter = read_json(directory / 'compute.json', {})
        if not meter or 'elapsed' in meter or not meter.get('cap'):
            return None
        name, total, seconds = current['phase'], current['total'], current['seconds']
        if (name not in estimates or name in finished or type(total) is not int or not 0 < done <= total <= 10**12
                or type(seconds) not in (int,float) or not 0 < seconds <= meter['cap']):
            return None
        now = time.time() if now is None else now
        left = max(0, meter['cap'] - max(0, now - meter['start']))
        reserve = sum(value for key,value in estimates.items() if key != name and key not in finished)
        available = max(0, left - reserve - min(120, meter['cap'] * .1))
        eta = (total - done) * seconds / done
        if not math.isfinite(eta):
            return None
        return dict(phase=name, completed=done, total=total, available_seconds=int(available),
                    reserve_seconds=math.ceil(reserve), eta_seconds=math.ceil(eta), at_risk=eta > available)
    except (OSError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def record(run, value):
    if not isinstance(value, dict):
        raise ValueError('Expected a phase object')
    name = value.get('name')
    seconds = value.get('seconds')
    units = value.get('units', 0)
    phases = run.setdefault('phases', {})
    if (not isinstance(name, str) or not re.fullmatch('[a-z][a-z0-9_-]{0,39}', name)
            or name in phases or len(phases) >= 32 or type(seconds) not in (float, int)
            or not 0 < seconds <= 604800 or type(units) is not int or not 0 <= units <= 10**12):
        raise ValueError('Invalid sequential phase')
    stage = dict(seconds=seconds, units=units)
    if 'artifact' in value:
        name_on_disk = value['artifact']
        artifact = next((item for item in run['artifacts'] if item['path'] == name_on_disk
                         and item.get('size_bytes') and item.get('sha256')), None)
        if artifact:
            stage.update(artifact=name_on_disk, sha256=artifact['sha256'])
        elif isinstance(name_on_disk, str) and run.get('returncode'):
            partial = f"outputs/{run['run_id']}/partial/{name_on_disk}"
            checksum = run.get('remote', {}).get('partial', {}).get(partial)
            if not checksum:
                raise ValueError('Missing remote phase output')
            stage.update(artifact=partial, sha256=checksum, partial=True)
        else:
            raise ValueError('Missing phase output')
    phases[name] = stage


def settle(root, run):
    try:
        with (root / run['stdout']).open('rb') as stream:
            for line in iter(lambda:stream.readline(65536), b''):
                if line.startswith(b'PAPEREXEC_PHASE '):
                    try:
                        value = json.loads(line.partition(b' ')[2])
                        name = value.get('artifact') if isinstance(value, dict) else None
                        if isinstance(name, str) and name in run['sample_tracking']['previous']:
                            stat = (root / name).stat()
                            if run['sample_tracking']['previous'][name] == [stat.st_size, stat.st_mtime_ns]:
                                raise ValueError('Unchanged phase output')
                        record(run, value)
                    except (OSError, ValueError, RecursionError):
                        run['phases_invalid'] = True
    except (OSError, ValueError, RecursionError):
        run['phases_invalid'] = True


def costs(run, elapsed, count):
    stages = run.get('phases', {})
    variable = [name for name, stage in stages.items() if stage['units']]
    total = sum(stage['seconds'] for stage in stages.values())
    if (run.get('phases_invalid') or (stages and len(variable) != 1) or total > elapsed + .01
            or (variable and stages[variable[0]]['units'] != count)):
        raise ValueError('Invalid phase timings or mixed work units; measure one scalable stage and its actual count')
    fixed = {name:stage['seconds'] for name, stage in stages.items() if not stage['units']}
    if variable:
        scalable = stages[variable[0]]['seconds']
        overhead = max(0, elapsed - total)
    else:
        scalable = elapsed
        overhead = 0
    if scalable <= 0 or count <= 0:
        raise ValueError('No measurable work')
    return dict(fixed=fixed, overhead=overhead, fixed_seconds=sum(fixed.values()) + overhead,
                variable=variable[0] if variable else None, seconds_per_unit=scalable / count)


def calibration(root, pilot):
    measured = read_json(root / '.reprostate/runs' / pilot['run_id'] / 'compute.json', {})
    elapsed = measured.get('elapsed') or pilot.get('measured_seconds') or pilot['duration_seconds']
    completion = pilot.get('completion', {})
    if completion.get('status') in (None, 'unknown') and not pilot.get('phases'):
        if measured or pilot.get('compute_remaining') is not None:
            raise ValueError('Pilot missing actual counts; provide --predictions, valid_samples or PAPEREXEC_COUNTS')
        return dict(costs(pilot, elapsed, pilot['pilot_samples']), source='declared', count=pilot['pilot_samples'])
    if completion.get('status') != 'complete' or completion.get('valid') != pilot['pilot_samples']:
        raise ValueError('Pilot counts incomplete, conflicting or outside the declared scope; do not extrapolate')
    return dict(costs(pilot, elapsed, completion['valid']), source=completion['source'], count=completion['valid'])
