"""Declarative workload checks; commands and transfers stay on the reviewed CLI."""
import ast
import hashlib
import json
from pathlib import Path

from .storage import relative_output


COUNTS = {'samples','primary_samples','auxiliary_samples'}


def workload(value):
    if not isinstance(value,dict) or value.keys()-COUNTS or not value:
        raise ValueError('Use a workload object with samples or primary_samples and auxiliary_samples')
    if any(type(count)!=int or not 1<=count<=10**12 for count in value.values()):
        raise ValueError('Workload counts must be positive integers')
    if value.keys()-{'samples'}:
        if not {'primary_samples','auxiliary_samples'}<=value.keys():
            raise ValueError('Declare both primary_samples and auxiliary_samples')
        total = value['primary_samples']+value['auxiliary_samples']
        if value.get('samples',total)!=total:
            raise ValueError('Declared sample sum is inconsistent')
        return dict(value,samples=total)
    return value


def configure(root,args,spec):
    from .planning import current
    if args.spec:
        if (not isinstance(spec,dict) or spec.keys()-{'claim','plan','artifacts','workload','mve_metrics'}
                or args.claim or args.plan_id or args.artifact or args.setup or args.explore or args.probe or args.pilot_samples):
            raise ValueError('Use only claim, plan, artifacts, workload or mve_metrics in a standalone run spec')
        goal,outputs = spec.get('claim'),spec.get('artifacts')
        goals = goal if isinstance(goal,list) else [goal]
        if (not goals or not all(isinstance(item,str) and item for item in goals) or not isinstance(outputs,list) or not outputs
                or not all(isinstance(name,str) and name for name in outputs) or len(set(outputs))!=len(outputs)):
            raise ValueError('Run spec needs claim and unique artifact paths')
        args.claim,args.artifact = goals,outputs
        args.declared_workload = workload(spec['workload']) if 'workload' in spec else {}
        args.spec_digest = hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()
        if 'mve_metrics' in spec:
            metrics = spec['mve_metrics']
            if (len(goals)!=1 or 'plan' in spec or not isinstance(metrics,list) or not 1<=len(metrics)<=32
                    or not all(isinstance(name,str) and name.strip() and len(name)<=64 for name in metrics)
                    or len(set(metrics))!=len(metrics) or len(outputs)!=1 or not outputs[0].endswith('.json')
                    or args.declared_workload.keys()!={'samples'} or '@samples' not in args.command
                    or (root/relative_output(root,outputs[0])).exists()):
                raise ValueError('MVE needs fresh JSON output, metric names, samples and @samples, without a formal plan')
            args.explore = True
            args.mve_metrics = metrics
            args.timeout = min(args.timeout or 60,60)
            args.command = [str(args.declared_workload['samples']) if token=='@samples' else token for token in args.command]
        else:
            args.plan_id = spec.get('plan','current')
            if not isinstance(args.plan_id,str) or not args.plan_id:
                raise ValueError('Expected plan ID or current')
    if args.plan_id=='current':
        routes = current(root)
        if not args.claim or not routes.get(args.claim[0]) or len({routes.get(goal) for goal in args.claim}) != 1:
            raise ValueError('Select goals with the same current plan')
        args.plan_id = routes[args.claim[0]]


def preflight(root,args,plan,info):
    command = args.command[1:] if args.command[:1]==['--'] else args.command
    declarations = [getattr(args,'declared_workload',{})]
    if len(command)>1 and command[1].endswith('.py') and not Path(command[1]).is_absolute():
        path = root/command[1]
        if path.is_file() and path.resolve()==path and path.stat().st_size<=1024**2:
            content = path.read_bytes()
            if b'REPRO_WORKLOAD' in content:
                try:
                    for node in ast.parse(content).body:
                        if isinstance(node,ast.Assign) and any(isinstance(item,ast.Name) and item.id=='REPRO_WORKLOAD' for item in node.targets):
                            declarations.append(workload(ast.literal_eval(node.value)))
                except (SyntaxError,ValueError,RecursionError) as exc:
                    raise ValueError('Use a literal REPRO_WORKLOAD dictionary') from exc
    for declaration in filter(bool,declarations):
        if plan and (plan.get('work_unit')=='fixed' or plan.get('block_size')):
            raise ValueError('Do not declare sample counts for fixed or adaptive block workloads')
        expected = dict(plan,samples=plan['planned_samples']) if plan else args.declared_workload
        if any(expected.get(key)!=count for key,count in declaration.items()):
            raise ValueError('WORKLOAD_MISMATCH: align declared script and spec counts with the approved workload before execution')
        info.setdefault('declared_workload',{}).update(declaration)
