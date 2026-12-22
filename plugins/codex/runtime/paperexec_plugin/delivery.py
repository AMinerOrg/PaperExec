"""Public task contracts and generic checks; no built-in dataset filenames or scoring."""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import subprocess

from .storage import read_json, relative_output

ENV = 'PAPEREXEC_PLUGIN_DELIVERY_CONTRACT'


def validate(root, value):
    if not isinstance(value,dict) or value.get('schema') != 1 or not isinstance(value.get('benchmark'),str):
        raise ValueError('Invalid public delivery contract')
    outputs = value.get('required_outputs')
    if not isinstance(outputs,list) or not outputs:
        raise ValueError('Delivery contract needs required_outputs')
    for path in outputs:
        relative_output(root,path)
    for check in value.get('checks',[]):
        relative_output(root,check['path'])
        if check.get('kind') not in {'json','bash_syntax','directory'}:
            raise ValueError('Unsupported public delivery check')
    return value


def initial_contract(root, benchmark, path=None):
    source = path or os.environ.get(ENV)
    if source:
        value = validate(root,json.loads(Path(source).read_text(encoding='utf-8')))
        if benchmark not in {'generic',value['benchmark']}:
            raise ValueError('Selected benchmark differs from public delivery contract')
        return value
    if benchmark != 'generic':
        raise ValueError('Named benchmark requires --delivery-contract or '+ENV+'; no filename inference')
    return {'schema':1,'benchmark':'generic','required_outputs':['reproduction-report.md'],'checks':[]}


def task_contract(root):
    cfg = read_json(root/'.reprostate/plugin/task.json',{})
    if cfg.get('benchmark','generic') != 'generic' and 'delivery_contract' not in cfg and not os.environ.get(ENV):
        raise ValueError('Legacy named task requires an explicit public delivery contract')
    saved = cfg.get('delivery_contract',{'schema':1,'benchmark':cfg.get('benchmark','generic'),
                                        'required_outputs':cfg.get('required_outputs',['reproduction-report.md']),'checks':[]})
    if os.environ.get(ENV):
        external = validate(root,json.loads(Path(os.environ[ENV]).read_text(encoding='utf-8')))
        if external['benchmark'] != saved['benchmark']:
            raise ValueError('Task and external delivery contracts differ')
        # External requirements cannot be weakened by edits to task-local state.
        return external
    return validate(root,saved)


def json_issue(value, schema):
    kind = schema.get('type')
    valid = {'object':isinstance(value,dict),'array':isinstance(value,list),'string':isinstance(value,str),
             'number':type(value) in (int,float) and math.isfinite(value), 'integer':type(value) is int,
             'boolean':type(value) is bool,'null':value is None}
    if kind and not valid.get(kind,False):
        return 'expected '+str(kind)
    if isinstance(value,dict):
        missing = [k for k in schema.get('required',[]) if k not in value]
        if missing:
            return 'missing keys: '+', '.join(missing)
        if len(value)<schema.get('minProperties',0):
            return 'object has too few properties'
        for name,rule in schema.get('properties',{}).items():
            if name in value:
                issue = json_issue(value[name],rule)
                if issue:
                    return name+': '+issue
    if type(value) in (int,float):
        if not math.isfinite(value) or value<schema.get('minimum',-math.inf) or value>schema.get('maximum',math.inf):
            return 'number outside allowed range'
    return None


def check_schema(root):
    checks = []
    for rule in task_contract(root).get('checks',[]):
        path = (root/rule['path']).resolve()
        issue = None
        if not path.is_relative_to(root.resolve()):
            issue = 'outside workspace'
        elif rule['kind']=='directory':
            issue = None if path.is_dir() else 'required directory missing'
        elif not path.is_file():
            issue = 'required file missing'
        else:
            try:
                if rule['kind']=='json':
                    issue = json_issue(json.loads(path.read_text(encoding='utf-8')),rule.get('schema',{}))
                else:
                    p = subprocess.run(['bash','-n',str(path)],text=True,capture_output=True,timeout=10)
                    issue = p.stderr[:1000] if p.returncode else None
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                issue = type(exc).__name__
        checks.append({'path':rule['path'],'passed':issue is None,'issue':issue})
    return {'passed':all(c['passed'] for c in checks),'checks':checks}
