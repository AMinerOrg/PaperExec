"""Logical input views. File identities, permissions and hashes stay in the manifest."""
from pathlib import PurePosixPath
import re
from urllib.parse import unquote


GITHUB = re.compile(r'https://raw\.githubusercontent\.com/([\w.-]+/[\w.-]+)/([a-fA-F0-9]{40})/([^?#]+)')
HUB = re.compile(r'https://(?:huggingface\.co|hf-mirror\.com)/(datasets/)?([\w.-]+/[\w.-]+)/resolve/([^/?#]+)/([^?#]+)')
LOCAL = re.compile(r'(?:materials/)?(datasets|models)/([^/]+)/(.+)')


def assign(data, name, kind, version, paths):
    if not name or not name.strip() or len(name) > 160 or len(version) > 128 or not paths:
        raise ValueError('Specify a group name and one or more --group-file paths')
    files = {item['path']:item for item in data['items']}
    paths = list(dict.fromkeys(paths))
    if any(path not in files or files[path].get('kind') not in {kind, 'reference', 'config'} for path in paths):
        raise ValueError('Group only registered files of the same kind and their supporting files')
    revisions = {files[path]['version'] for path in paths if files[path].get('version')}
    if len(revisions)>1 or (version and revisions and version not in revisions):
        raise ValueError('Cannot merge distinct material versions')
    group = dict(name=name.strip(), kind=kind, version=version or next(iter(revisions), ''), files=paths)
    groups = data.setdefault('groups', [])
    for existing in groups:
        if all(existing.get(key)==group[key] for key in ('name','kind','version')):
            continue
        if set(paths).intersection(existing['files']):
            raise ValueError('A file already belongs to another material group')
    groups[:] = [existing for existing in groups if any(existing.get(key)!=group[key] for key in ('name','kind','version'))]
    groups.append(group)
    return group


def inferred(item):
    source = item.get('source') or ''
    kind = item.get('kind')
    match = GITHUB.fullmatch(source)
    if match and kind in ('reference','config'):
        repo, commit, label = match.groups()
        return ('repository', repo, commit.lower(), 'https://github.com/'+repo), unquote(label)
    match = HUB.fullmatch(source)
    if match and kind in ('model','dataset','reference','config'):
        prefix, repo, version, label = match.groups()
        family = 'dataset' if prefix else 'model'
        if kind in (family,'reference','config'):
            return (family,repo,version,'https://huggingface.co/'+(prefix or '')+repo), unquote(label)
    if source not in ('','local'):
        return None
    match = LOCAL.fullmatch(item['path'])
    if match:
        category, name, label = match.groups()
        family = 'dataset' if category=='datasets' else 'model'
        if kind in (family,'config','reference'):
            return (family,name,item.get('version',''),item['path'][:-len(label)]), label
    return None


def aggregate(identity, members):
    kind, name, version, source = identity
    needed = [row for row in members if row.get('required')] or members
    ready = sum(row.get('status')=='ready' for row in needed)
    status = 'ready' if ready == len(needed) else 'incomplete' if ready else 'missing'
    if not ready and len({row.get('status') for row in needed})==1:
        status = needed[0].get('status','missing')
    return dict(kind=kind, path=name, version=version, source=source if source.startswith('https://') else '',
                partial=kind=='repository', size=sum(row.get('size',0) for row in members), members=members,
                status=status, required_count=len(needed), ready_count=ready,
                expired=not ready and all(row.get('expired') for row in needed))


def project(items, groups=(), plans=()):
    paths = {item['path']:dict(item) for item in items}
    for plan in plans:
        required = plan.get('requirements') or {}
        for name in sorted(set(required).union(plan.get('missing_inputs') or [])):
            row = paths.setdefault(name, dict(path=name, kind=required.get(name), size=0, status='missing'))
            row['required'] = True
    explicit = {}
    for group in groups if isinstance(groups,list) else []:
        if (not isinstance(group,dict) or not isinstance(group.get('files'),list)
                or not all(isinstance(group.get(key,''),str) for key in ('kind','name','version')) or not group.get('name')):
            continue
        identity = (group.get('kind'),group['name'],group.get('version',''),'explicit')
        for path in group['files']:
            if isinstance(path,str) and path in paths:
                explicit[path] = identity, PurePosixPath(path).name
    rows, attempts, buckets = [], [], {}
    for item in paths.values():
        if item.get('status')=='failed' and not item.get('review') and not item.get('required'):
            attempts.append(item)
            continue
        group = explicit.get(item['path']) or inferred(item)
        if not group or item.get('members') or item.get('directory'):
            rows.append(item)
            continue
        identity, label = group
        if identity not in buckets:
            buckets[identity] = []
            rows.append(identity)
        buckets[identity].append(dict(item,label=label))
    result = []
    for row in rows:
        if isinstance(row,dict):
            result.append(row)
        else:
            members = buckets[row]
            if len(members)==1 and row[3]!='explicit' and row[0]!='repository':
                result.append(members[0])
            else:
                result.append(aggregate(row, members))
    return result, attempts
