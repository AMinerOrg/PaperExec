"""Workspace inputs, independent of the reproduction task and its output ledger."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from urllib.parse import quote, unquote
import zipfile

from paperexec.portable import directory_link
from . import downloads, material_groups
from .storage import config, lock, relative_output, write_json


MANIFEST = 'materials/manifest.json'
SCHEMA = 'paperexec.materials.v1'
FOLDERS = {'paper': 'papers', 'repository': 'repositories', 'dataset': 'datasets',
           'model': 'models', 'reference': 'references', 'config': 'references', 'predictions': 'references'}
MB = 1024 * 1024


def add_commands(sub):
    local = sub.add_parser('materials', help='Inspect, register or verify workspace inputs offline')
    local.add_argument('action', choices=['inspect', 'list', 'register', 'check', 'analyze', 'preview', 'require', 'group'])
    local.add_argument('--crop', nargs=4, type=float, metavar=('LEFT','TOP','RIGHT','BOTTOM'), help='Normalized preview rectangle, 0 to 1')
    local.add_argument('--image', type=int, help='Preview a 1-based embedded PDF image instead of the page')
    local.add_argument('--group-file', action='append', default=[], help='Registered file to include in this logical group')
    local.add_argument('--group-version', default='', help='Version shared by the selected inputs')
    local.add_argument('--member', help='Read one ZIP member in memory without extraction')
    local.add_argument('--field', help='Profile a named row field; never guess missing annotations')
    local.add_argument('--page', type=int, default=1)
    local.add_argument('--offset', type=int, default=0)
    local.add_argument('value', nargs='?', help='Existing workspace-relative file or repository directory')
    remote = sub.add_parser('acquire', help='Look up or retrieve selected public research materials')
    remote.add_argument('action', choices=['search', 'discover', 'paper', 'repository', 'file', 'tree', 'probe'])
    remote.add_argument('--prefix', default='', help='Repository subtree to list without downloading a snapshot')
    remote.add_argument('--subdir', default='', help='Acquire only this repository subtree')
    remote.add_argument('--include', action='append', default=[], help='Select a file relative to the requested subtree')
    remote.add_argument('--offset', type=int, default=0)
    remote.add_argument('value', help='Title, arXiv ID or public HTTPS URL')
    remote.add_argument('--provider', choices=['arxiv', 'crossref', 'github'], default='arxiv')
    remote.add_argument('--ref', help='GitHub branch, tag or full commit SHA')
    remote.add_argument('--name', help='Filename for acquire file')
    remote.add_argument('--location', choices=['auto','local','remote'], default='auto')
    remote.add_argument('--max-mb', type=int)
    remote.add_argument('--workspace-mb', type=int)
    remote.add_argument('--request-mb', type=int, help='Request a one-time Studio download ceiling before transfer')
    remote.add_argument('--allow-unknown-size', action='store_true')
    remote.add_argument('--allow-model', action='store_true')
    for command in (local, remote):
        command.add_argument('--workspace', default='.')
        command.add_argument('--kind', choices=FOLDERS, default='reference')
        command.add_argument('--claim', action='append', default=[])
        command.add_argument('--sha256', help='Expected file or downloaded archive SHA-256')
        command.set_defaults(handler=run)


def safe_path(root, name):
    path = Path(relative_output(root, name))
    current = root
    for part in path.parts:
        current /= part
        if part.startswith('.') or directory_link(current) or current.resolve() != current:
            raise ValueError('Material paths cannot be hidden or linked')
    return current


def load(root):
    path = safe_path(root, MANIFEST)
    if not path.exists():
        return {'schema': SCHEMA, 'items': []}
    data = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or data.get('schema') != SCHEMA or not isinstance(data.get('items'), list)
            or not all(isinstance(item, dict) and isinstance(item.get('path'), str)
                       and isinstance(item.get('size'), int) and item['size'] >= 0 for item in data['items'])):
        raise ValueError('Unrecognized materials/manifest.json; refusing to replace it')
    return data


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def fingerprint(path):
    if not path.exists():
        raise FileNotFoundError('Material not found')
    directory = path.is_dir()
    digest = hashlib.sha256()
    total = 0
    for current, folders, names in os.walk(path, onerror=raise_error) if directory else [(path.parent, [], [path.name])]:
        folders.sort()
        if '.git' in folders:
            folders.remove('.git')
        if any(directory_link(Path(current) / name) for name in folders):
            raise ValueError('Linked directories are not supported')
        for name in sorted(names):
            file = Path(current) / name
            if directory_link(file) or not file.is_file():
                raise ValueError('Expected a regular file')
            size = file.stat().st_size
            if directory:
                digest.update(file.relative_to(path).as_posix().encode() + b'\0' + str(size).encode() + b'\0')
            with file.open('rb') as content:
                for chunk in iter(lambda: content.read(65536), b''):
                    digest.update(chunk)
            total += size
    if not total:
        raise ValueError('Empty material')
    return {'size': total, 'sha256': digest.hexdigest(), 'directory': directory}


def raise_error(error):
    raise error


def local_object(root, expected, kind):
    folder = os.getenv('PAPEREXEC_OBJECT_DIR')
    if not folder or not expected or kind not in ('model','dataset'):
        return None
    if not re.fullmatch('[a-f0-9]{64}',expected) or not Path(folder).is_absolute():
        raise ValueError('Object storage requires an absolute directory and a pinned SHA-256')
    base = Path(folder).resolve()
    if base.is_relative_to(root) or root.is_relative_to(base):
        raise ValueError('Object storage must be outside the task')
    target = base / expected
    if target.resolve() != target:
        raise ValueError('Invalid cached object')
    return target


def publish_object(source, target):
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder)/'object'
        shutil.copyfile(source,staged)
        if fingerprint(staged)['sha256'] != target.name:
            raise ValueError('Object changed before publication')
        try:
            os.link(staged,target)
        except FileExistsError:
            if fingerprint(target)['sha256'] != target.name:
                raise ValueError('Corrupt object; restore the cache before retrying')


def check(root, item):
    if item.get('location') == 'remote':
        if not Path(__file__).with_name('routing.py').is_file():
            return 'missing'
        from . import routing
        return 'ready' if routing.available(root,item) else 'missing'
    try:
        found = fingerprint(safe_path(root, item['path']))
        return 'ready' if all(item.get(key) == value for key, value in found.items()) else 'changed'
    except FileNotFoundError:
        return 'missing'
    except (OSError, ValueError):
        return 'unreadable'


def valid_name(name):
    if (not name or name in ('.', '..') or name.endswith(('.', ' ')) or PureWindowsPath(name).is_reserved()
            or re.search(r'[\x00-\x1f<>:"/\\|?*]', name) or name.casefold() == '.git'):
        raise ValueError('Unsafe or unsupported filename')
    return name


def extract(archive, folder, limit):
    folder.mkdir()
    with zipfile.ZipFile(archive) as package:
        if len(package.filelist) > 20000:
            raise ValueError('Too many files in repository snapshot')
        prefix = None
        remaining = limit
        for entry in package.infolist():
            parts = [valid_name(part) for part in entry.filename.rstrip('/').split('/')]
            prefix = prefix or parts[0]
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (parts[0] != prefix or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or (len(parts) == 1 and not entry.is_dir()) or len(parts) > 64 or entry.flag_bits & 1):
                raise ValueError('Invalid repository entry or link')
            if entry.is_dir():
                continue
            remaining -= entry.file_size
            if remaining < 0:
                raise ValueError('Expanded repository exceeds limit')
            target = folder.joinpath(*parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(entry) as source, target.open('xb') as output:
                for chunk in iter(lambda: source.read(65536), b''):
                    output.write(chunk)


def selection(args):
    if args.action != 'repository' or args.sha256:
        raise ValueError('Use --subdir/--include for repository selections without an archive digest')
    for name in [*args.include, *([args.subdir] if args.subdir else [])]:
        if len(name.split('/')) > 60 or any(valid_name(part).startswith('.') for part in name.split('/')):
            raise ValueError('Use visible repository paths')
    return dict(subdir=args.subdir, include=sorted(set(args.include)))


def subset(root, args, item, target, limit, review):
    from . import sources
    request = item['selection']
    repo, commit = sources.repository_ref(item['source'], item['version'])
    prefix = request['subdir'] + '/' if request['subdir'] else ''
    names = {prefix + name for name in request['include']}
    listing = json.loads(sources.metadata(f'https://api.github.com/repos/{repo}/git/trees/{commit}?recursive=1'))
    files = [row for row in listing['tree'] if row.get('type') == 'blob' and row['path'].startswith(prefix)
             and (not names or row['path'] in names)]
    if (not 0 < len(files) <= 100 or listing.get('truncated') and not names
            or names and names != {row['path'] for row in files}):
        raise ValueError('Select 1-100 existing files from a complete tree or specify exact --include paths')
    for row in files:
        parts = row['path'].split('/')
        if (row.get('mode') not in ('100644', '100755') or type(row.get('size')) is not int or row['size'] < 0
                or len(parts) > 64 or any(valid_name(part).startswith('.') for part in parts)):
            raise ValueError('Unsupported repository entry, size or link')
        if row['path'].lower().endswith(('.pt','.pth','.bin','.ckpt','.safetensors','.gguf','.onnx','.h5','.pkl')):
            raise ValueError('Acquire weights separately as a model with explicit permission')
    total = sum(row['size'] for row in files)
    if total > limit:
        if args.review and not review:
            downloads.request(item, args.task_id, total)
            return item
        raise ValueError('Selected repository files exceed download limit')
    if total > shutil.disk_usage(root).free * .8:
        raise ValueError('Insufficient local space for repository selection')
    fetched = []
    with tempfile.TemporaryDirectory(dir=root / 'materials', prefix='.fetch-') as temporary:
        tree = Path(temporary) / 'tree'
        for row in files:
            path = tree / row['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            url = f'https://raw.githubusercontent.com/{repo}/{commit}/' + quote(row['path'])
            if row['size'] == 0:
                path.touch(exist_ok=False)
                digest = hashlib.sha256(b'').hexdigest()
            else:
                _, digest = sources.download(url, path, row['size'], True, False)
            if path.stat().st_size != row['size']:
                raise ValueError('Unexpected size in repository selection')
            fetched.append(dict(path=row['path'], size=row['size'], sha256=digest))
        result = fingerprint(tree)
        if item.get('sha256') and result['sha256'] != item['sha256']:
            raise ValueError('Repository checksum mismatch')
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_path(root, item['path'])
        if target.exists():
            raise ValueError('Repository destination already exists')
        tree.rename(target)
    item.update(result, files=fetched, partial=True, status='ready', acquired_at=timestamp(), reviewed_download=bool(review))
    item.pop('error', None)
    item.pop('failure_code', None)
    return item


def plan(args):
    from . import sources
    if args.action == 'paper':
        ident = sources.paper_version(sources.paper_id(args.value))
        return 'paper', ident.replace('/', '-') + '.pdf', 'https://arxiv.org/pdf/' + ident, ident
    if args.action == 'repository':
        repo, commit = sources.repository(args.value, args.ref)
        name = repo.replace('/', '-') + '-' + commit[:12]
        if args.subdir or args.include:
            key = hashlib.sha256(json.dumps(selection(args), sort_keys=True).encode()).hexdigest()[:12]
            return 'repository', name + '-' + key, f'https://github.com/{repo}/tree/{commit}', commit
        return 'repository', name, f'https://codeload.github.com/{repo}/zip/{commit}', commit
    args.value = sources.file_url(args.value)
    parsed = sources.public_url(args.value)
    if parsed.hostname == 'drive.google.com' and not args.name:
        raise ValueError('Specify --name for a public Drive file')
    name = valid_name(args.name or unquote(parsed.path.split('/')[-1]))
    if args.kind == 'repository' or name.startswith('.'):
        raise ValueError('Use acquire repository for code or choose a visible filename')
    weights = ('.pt', '.pth', '.ckpt', '.safetensors', '.gguf', '.onnx')
    if (args.kind == 'model' or name.lower().endswith(weights) or unquote(parsed.path).lower().endswith(weights)) and not args.allow_model:
        raise ValueError('Request explicit permission before using --allow-model')
    pinned = re.match(r'https://raw\.githubusercontent\.com/[^/]+/[^/]+/([0-9a-f]{40})/', args.value)
    return args.kind, name, args.value, pinned[1] if pinned else ''


def obtain(root, args, data):
    from . import sources
    if args.subcommand == 'materials':
        if not args.value:
            raise ValueError('Specify the local material path')
        target = safe_path(root, args.value)
        if target in (root / MANIFEST, root / 'materials') or target.is_dir() != (args.kind == 'repository'):
            raise ValueError('Register a file, or use --kind repository for a code directory')
        kind, url, version = args.kind, 'local', ''
    else:
        kind, name, url, version = plan(args)
        target = safe_path(root, f'materials/{FOLDERS[kind]}/{name}')
    path = target.relative_to(root).as_posix()
    items = data['items']
    old = next((item for item in items if os.path.normcase(item['path']) == os.path.normcase(path)), None)
    if old and old.get('required') and not old.get('source') and old['kind'] == kind:
        old.update(source=url, version=version)
    if old and (old.get('source') != url or old.get('kind') != kind):
        raise ValueError('Different source or kind already registered here; choose a distinct filename')
    expected = args.sha256 or (old or {}).get('expected_sha256')
    if (old and old.get('status') == 'failed' and old.get('attempts', 0) >= 2 and old.get('network_failure')
            and (datetime.now(timezone.utc) - datetime.fromisoformat(old['checked_at'])).total_seconds() < 300):
        raise ValueError('Repeated network failures: choose a different source or retry after five minutes')
    if old and old.get('sha256'):
        if expected and expected != old.get('archive_sha256', old['sha256']):
            raise ValueError('Expected SHA-256 conflicts with the recorded material')
        old['status'] = check(root, old)
        old['checked_at'] = timestamp()
        if old['status'] == 'ready':
            old['claims'] = sorted(set(old.get('claims', []) + args.claim))
            if expected:
                old['expected_sha256'] = expected
            return {**old, 'reused': True}
        if old['status'] != 'missing' or url == 'local':
            raise ValueError('Registered material missing or changed; restore it or use a different path')
        expected = old.get('archive_sha256', old['sha256'])
    if url != 'local' and target.exists():
        raise ValueError('Destination exists; register the local copy or choose another name')
    item = old or {'kind': kind, 'source': url, 'version': version, 'path': path, 'size': 0}
    if args.subcommand == 'acquire' and (args.subdir or args.include):
        item['selection'] = selection(args)
    if not old:
        items.append(item)
    item.update(claims=sorted(set(item.get('claims', []) + args.claim)), checked_at=timestamp(),
                attempts=item.get('attempts', 0) + 1, expected_sha256=expected)
    try:
        if url == 'local':
            result = fingerprint(target)
            if expected and expected != result['sha256']:
                raise ValueError('SHA-256 mismatch')
        else:
            used = downloads.used_bytes(items, item)
            limit = max(0, min(args.max_mb * MB, args.workspace_mb * MB - used))
            eligible = (args.task_id and Path(__file__).with_name('routing.py').is_file() and os.getenv('PAPEREXEC_EXECUTOR') == 'opensandbox'
                        and args.action == 'file' and kind in ('dataset','model'))
            if args.location == 'remote' and not eligible:
                raise ValueError('远程获取仅用于已登记的 OpenSandbox 任务的公开数据集和模型文件')
            if item.get('status') != 'pending':
                if eligible and args.location != 'local':
                    from . import routing
                    mode = 'remote' if expected and os.getenv('PAPEREXEC_CACHE_VOLUME') else args.location
                    route = routing.route(root,url,limit,mode)
                    item.update(location=route['location'],route=route)
                else:
                    item.update(location='local')
                    item.pop('route',None)
            if item.get('location') == 'remote' and (not eligible or args.location == 'local'):
                raise ValueError('材料下载目标已变化，请核对待处理的远程请求')
            review = downloads.preview(item, args.task_id) if args.review else None
            if item.get('status') == 'pending' and item.get('review') and not review:
                raise ValueError('Pending download belongs to another task or policy; review the original request first')
            if review:
                decision = json.loads(os.getenv('PAPEREXEC_DOWNLOAD_DECISIONS', '{}')).get(review['digest'])
                if decision is None:
                    return item
                item.pop('review')
                if decision is not True:
                    raise ValueError('Download declined. Stop and ask for local materials or another source.')
                limit = review['bytes']
                item.update(status='downloading')
                write_json(root / MANIFEST, data)
            elif args.request_mb is not None:
                if not args.review:
                    raise ValueError('One-time downloads require Studio automatic download settings')
                downloads.request(item, args.task_id, args.request_mb * MB)
                return item
            elif not limit and not args.review:
                raise ValueError('Download budget exhausted; request permission before increasing it')
            if not review and args.review and (item.get('route',{}).get('size') or 0) > limit:
                downloads.request(item,args.task_id,item['route']['size'])
                return item
            if item.get('selection'):
                return subset(root, args, item, target, limit, review)
            if item.get('location') == 'remote':
                from . import routing
                result = routing.fetch(root,item,limit,args.allow_unknown_size)
                if 'required' in result:
                    if not args.review or review:
                        raise ValueError('Remote file exceeds the approved download limit')
                    downloads.request(item,args.task_id,result['required'])
                    return item
                item.update(result,status='ready',acquired_at=timestamp(),reviewed_download=bool(review))
                item.pop('failure_code',None)
                item.pop('error',None)
                return item
            with tempfile.TemporaryDirectory(dir=root / 'materials', prefix='.fetch-') as temporary:
                file = Path(temporary) / 'download'
                cached = local_object(root,expected,kind)
                try:
                    if cached and cached.is_file():
                        if cached.stat().st_size > limit:
                            raise sources.DownloadLimit(cached.stat().st_size,limit)
                        shutil.copyfile(cached,file)
                        resolved, digest = url, fingerprint(file)['sha256']
                        item['cache_hit'] = True
                    elif item.get('route', {}).get('relay'):
                        from . import routing
                        resolved, digest = routing.relay(root, url, file, limit, args.allow_unknown_size, False)
                    else:
                        try:
                            resolved, digest = sources.download(url, file, limit, args.allow_unknown_size, kind == 'paper')
                        except ValueError as exc:
                            if (not args.task_id or args.location != 'auto' or eligible or not isinstance(exc.__cause__, OSError)
                                    or os.getenv('PAPEREXEC_EXECUTOR') != 'opensandbox' or not Path(__file__).with_name('routing.py').exists()):
                                raise
                            from . import routing
                            file = Path(temporary) / 'relay'
                            resolved, digest = routing.relay(root, url, file, limit, args.allow_unknown_size, kind == 'paper')
                            item['route'] = dict(via='opensandbox', location='local')
                        if cached and digest == expected:
                            publish_object(file,cached)
                            item['cache_hit'] = False
                except sources.DownloadLimit as error:
                    if not args.review:
                        raise
                    downloads.request(item, args.task_id, error.size)
                    return item
                if expected and digest != expected:
                    raise ValueError('SHA-256 mismatch')
                result = {'size': file.stat().st_size, 'sha256': digest, 'directory': False}
                if kind == 'repository':
                    tree = Path(temporary) / 'tree'
                    extract(file, tree, min(limit, int(shutil.disk_usage(root).free * .8)))
                    result = {**fingerprint(tree), 'archive_sha256': digest}
                target.parent.mkdir(parents=True, exist_ok=True)
                safe_path(root, path)
                if kind == 'repository':
                    if target.exists():
                        raise ValueError('Repository destination already exists')
                    tree.rename(target)
                else:
                    os.link(file, target)
                    if args.task_id and os.getenv('PAPEREXEC_STUDIO_ORIGIN') and Path(__file__).with_name('executor.py').exists():
                        from . import executor
                        executor.remember_input(root, path, digest)
                item.update(resolved_url=resolved, reviewed_download=bool(review))
                item.pop('review', None)
        item.update(result, status='ready', acquired_at=timestamp())
        item.pop('failure_code', None)
        item.pop('error', None)
        return item
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        code = sources.diagnosis(error)
        item.update(status='failed', error=message, failure_code=code, network_failure=code in ('timeout', 'connection_failed', 'rate_limited'))
        raise ValueError(message) from error


def inspect(root):
    candidates = []
    for path in root.iterdir():
        if path.name.startswith('.') or path.name in ('materials', 'outputs', 'node_modules') or directory_link(path):
            continue
        if path.is_dir() or path.is_file():
            candidates.append(path.name + ('/' if path.is_dir() else ''))
        if len(candidates) >= 100:
            break
    return sorted(candidates)


def execute(args):
    root = Path(args.workspace).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Select a workspace directory')
    args.task_id = config(root)['task_id'] if (root / '.reprostate').exists() else None
    if args.sha256 and not re.fullmatch('[0-9a-f]{64}', args.sha256):
        raise ValueError('Use a lowercase SHA-256 digest')
    if args.subcommand == 'acquire' and os.environ.get('PAPEREXEC_PLUGIN_HOST_PHASE') == 'recovery':
        raise ValueError('Remote acquisition is disabled during recovery')
    if args.subcommand == 'acquire':
        if args.subdir or args.include:
            selection(args)
        studio_limit = os.getenv('PAPEREXEC_MAX_MB')
        automatic_limit = downloads.allowance(root)
        if args.workspace_mb is None:
            args.workspace_mb = int(studio_limit or automatic_limit)
        if downloads.dynamic():
            args.workspace_mb = min(args.workspace_mb, automatic_limit)
        if studio_limit:
            args.workspace_mb = min(args.workspace_mb, int(studio_limit))
        if args.max_mb is None:
            args.max_mb = args.workspace_mb if studio_limit or downloads.dynamic() else 100
        args.review = downloads.automatic() and args.workspace_mb == args.max_mb == automatic_limit and not getattr(args, 'hard_limit', False)
        if min(args.workspace_mb, args.max_mb) <= 0:
            raise ValueError('Download limits must be positive')
    if args.action == 'preview':
        from .preview import preview
        if not args.value or args.field or args.member:
            raise ValueError('Specify a workspace file for preview, without --field or --member')
        return preview(root, safe_path(root, args.value), args)
    if args.action == 'analyze':
        from .inspection import analyze
        from .preview import preview
        if not args.value:
            raise ValueError('Specify the workspace input to analyze')
        path = safe_path(root,args.value)
        visual = not (args.field or args.member or args.offset)
        if visual and path.suffix.lower() in ('.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'):
            return dict(preview(root,path,args),next_action='read_preview_and_check_caption')
        try:
            result = analyze(path, args.member, args.field, args.offset, args.page)
        except ValueError as error:
            if visual and path.suffix.lower()=='.pdf' and str(error).startswith(('Cannot extract PDF page','Install pypdf')):
                return dict(preview(root,path,args),next_action='read_preview_and_check_caption',text_extraction='unavailable')
            raise
        except (zipfile.BadZipFile, RuntimeError) as exc:
            raise ValueError('Invalid or unsupported material') from exc
        if visual and result.get('needs_ocr'):
            try:
                result.update(preview=preview(root,path,args),next_action='read_preview_and_check_caption')
            except ValueError as error:
                result.update(preview_error=str(error),next_action='request_readable_source')
        return result
    if getattr(args, 'ref', None) and args.action not in ('repository', 'discover', 'tree'):
        raise ValueError('--ref is only for GitHub repositories')
    if getattr(args, 'name', None) and args.action != 'file':
        raise ValueError('--name is only for direct files')
    if args.action in ('tree', 'probe'):
        from . import sources
        use_remote = (args.task_id and args.location != 'local' and os.getenv('PAPEREXEC_EXECUTOR') == 'opensandbox'
                      and Path(__file__).with_name('routing.py').exists())
        if args.location == 'remote' and not use_remote:
            raise ValueError('Remote inspection needs a registered OpenSandbox task')
        if use_remote:
            from . import routing
            return routing.inspect_source(root, args)
        return sources.inspect_source(args.action, args.value, args.ref, args.prefix, args.offset)
    if args.action in ('search', 'discover'):
        from . import sources
        if args.action == 'search':
            return {'provider': args.provider, 'candidates': sources.search(args.value, args.provider)}
        return sources.discover(args.value, args.ref)
    data = load(root)
    if args.action in ('inspect','list'):
        rows, attempts = material_groups.project(data['items'],data.get('groups'))
        data['logical_inputs'] = [dict(kind=row['kind'], name=row['path'], status=row['status'],
                                      files=[member['path'] for member in row.get('members',[row])]) for row in rows]
        if args.action == 'inspect':
            return {**data, 'local_candidates': inspect(root)}
    if args.action == 'list' or (args.action == 'check' and not data['items']):
        return data
    mutex = root / 'materials/.acquire.lock'
    if directory_link(mutex):
        raise ValueError('Invalid acquisition lock')
    with lock(mutex):
        data = load(root)
        if args.action == 'group':
            names = [safe_path(root, name).relative_to(root).as_posix() for name in args.group_file]
            group = material_groups.assign(data, args.value, args.kind, args.group_version, names)
            write_json(root / MANIFEST, data)
            return group
        if args.action == 'require':
            if not args.value:
                raise ValueError('Specify the expected workspace path')
            name = safe_path(root, args.value).relative_to(root).as_posix()
            item = next((row for row in data['items'] if row['path'] == name), None)
            if not item:
                item = dict(kind=args.kind, path=name, status='missing', size=0, claims=[])
                data['items'].append(item)
            if item.get('kind') != args.kind:
                raise ValueError('Required input conflicts with the registered type')
            item.update(required=True, claims=sorted(set(item.get('claims', []) + args.claim)))
            write_json(root / MANIFEST, data)
            return item
        if args.action == 'check':
            for item in data['items']:
                if item.get('sha256'):
                    item.update(status=check(root, item), checked_at=timestamp())
            write_json(root / MANIFEST, data)
            return data
        try:
            return obtain(root, args, data)
        finally:
            if data['items']:
                write_json(root / MANIFEST, data)


def run(args):
    from xml.etree.ElementTree import ParseError
    try:
        result = execute(args)
    except (KeyError, TypeError, AttributeError, ParseError, json.JSONDecodeError) as error:
        raise ValueError('Malformed material manifest or provider response') from error
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.action == 'check' and any(item.get('status') != 'ready' and (item.get('required') or item.get('status') != 'failed') for item in result['items']):
        return 1
    return 0
