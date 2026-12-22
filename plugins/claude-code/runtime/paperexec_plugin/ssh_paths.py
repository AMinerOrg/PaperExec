import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile


DEFAULT_ROOT = '~/paperexec/tasks'


def normalize(value):
    if (not isinstance(value,str) or not value or len(value)>2048 or value!=value.strip()
            or not (value=='~' or value.startswith(('~/','/'))) or value.startswith('//')
            or '..' in value.split('/') or '\\' in value or any(not char.isprintable() for char in value)):
        raise ValueError('请使用远程绝对路径或 ~/ 开头的路径，不可使用 ..')
    return str(PurePosixPath(value))


def location(value):
    path = Path(normalize(value)).expanduser()
    if not path.is_absolute() or path.resolve()!=path:
        raise ValueError('目录包含符号链接，请使用实际路径')
    return path


def inspect_root(value):
    root = location(value)
    parent = root
    while not parent.exists():
        if parent==parent.parent:
            raise ValueError('找不到可访问的上级目录')
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError('工作路径或上级路径不是目录')
    try:
        with tempfile.TemporaryDirectory(dir=parent,prefix='.paperexec-check-') as temporary:
            sample = Path(temporary)/'check'
            sample.write_bytes(b'check')
            sample.chmod(0o700)
            if not os.access(sample,os.X_OK) or (hasattr(os,'statvfs') and os.statvfs(parent).f_flag & getattr(os,'ST_NOEXEC',0)):
                raise ValueError('该文件系统禁止执行程序，请更换远程工作目录')
    except OSError:
        raise ValueError('无法在远程工作目录创建文件，请检查权限与磁盘空间') from None
    return root,parent


def browse(value, create='', nearest=False):
    path = location(value)
    while nearest and not create and not path.exists() and path!=path.parent:
        path = path.parent
    if not path.is_dir():
        raise ValueError('远程目录不存在或无法访问')
    if create:
        if (create in ('.','..') or create!=create.strip() or '/' in create or '\\' in create
                or not create.isprintable() or len(create.encode('utf-8'))>255):
            raise ValueError('请填写单个合法文件夹名称')
        path = path/create
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError('该名称已存在，请直接选择或更换名称') from None
    children = []
    with os.scandir(path) as entries:
        for entry in entries:
            if not entry.name.startswith('.') and entry.name.isprintable() and entry.is_dir(follow_symlinks=False):
                children.append(entry.name)
                if len(children)>300:
                    break
    return dict(path=str(path),parent=str(path.parent),children=sorted(children[:300],key=str.casefold),
                truncated=len(children)>300,disk_free=shutil.disk_usage(path).free)


def task_folder(name, task):
    slug = re.sub(r'[^\w.-]+','-',name)[:40].strip('._-') or 'task'
    return slug+'-'+task[:16]


def task_path(value, request):
    base = location(value)
    task = request['task']
    folder = task_folder(request['workspace_name'],task)
    if request['action']=='prepare':
        base.mkdir(mode=0o700,parents=True,exist_ok=True)
    path = base/folder
    if path.resolve()!=path or (request['action']!='prepare' and str(path)!=request.get('workdir')):
        raise ValueError('SSH task directory changed')
    marker = path/'.paperexec-task'
    if request['action']=='prepare' and not path.exists():
        path.mkdir(mode=0o700)
        with marker.open('x',encoding='ascii') as output:
            output.write(task)
    if (not path.is_dir() or marker.is_symlink() or not marker.is_file()
            or marker.stat().st_size!=len(task) or marker.read_text(encoding='ascii')!=task):
        raise ValueError('SSH task directory ownership mismatch')
    return path
