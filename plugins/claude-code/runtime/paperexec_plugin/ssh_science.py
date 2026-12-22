"""Private, versioned SSH environments shared within one remote user's working root."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import uuid


SCIENCE = {'numpy':'2.2.6', 'scipy':'1.15.3', 'pandas':'2.3.3', 'matplotlib':'3.10.7',
           'scikit-learn':'1.7.2', 'sympy':'1.14.0', 'statsmodels':'0.14.5', 'seaborn':'0.13.2'}
MODULES = {'scikit-learn':'sklearn', 'statsmodels':'statsmodels.api'}


def shared_root(parent):
    return parent / ('.paperexec-'+str(os.getuid()))


def private_dir(path):
    if path.resolve() != path:
        raise SystemExit('Invalid SSH shared environment path')
    path.mkdir(mode=0o700, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise SystemExit('SSH cache must be private to the current remote user')
    return path


def science_key(pins, wheels=None):
    identity = [sys.executable, platform.python_version(), platform.machine(), pins, sorted((wheels or {}).values())]
    prefix = 'science' if pins else 'bootstrap'
    return prefix+'-'+hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]


def cached_python(home, pins, wheels=None):
    marker = home / (science_key(pins,wheels)+'.json')
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 4096:
        return None
    try:
        record = json.loads(marker.read_bytes())
        ident = uuid.UUID(hex=record['id']).hex
        folder = home / ident
        python = folder / 'bin/python'
        if (folder.resolve() == folder and python.is_file() and record['pins'] == pins
                and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077):
            return python
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return None


def available_science(parent):
    if not hasattr(os,'getuid'):
        return []
    home = shared_root(parent)
    if not home.is_dir() or home.resolve()!=home or home.stat().st_uid!=os.getuid() or home.stat().st_mode & 0o077:
        return []
    packages = set()
    for marker in home.glob('science-*.json'):
        if marker.is_symlink() or marker.stat().st_size > 4096:
            continue
        try:
            record = json.loads(marker.read_bytes())
            pins = record['pins']
            if isinstance(pins,dict) and cached_python(home,pins,record.get('wheels')):
                packages.update(name for name in pins if name in SCIENCE and pins[name]==SCIENCE[name])
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return sorted(packages)


def verify_shared(python, pins):
    code = '''import importlib, importlib.metadata, json, sys
for name,version,module in json.loads(sys.argv[1]):
    if importlib.metadata.version(name)!=version:
        raise SystemExit(1)
    importlib.import_module(module)
import pip'''
    checks = [[name,version,MODULES.get(name,name)] for name,version in pins.items()]
    try:
        return subprocess.run([str(python),'-I','-c',code,json.dumps(checks)],capture_output=True,timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def shared_python(home, pins, offline, create, wheels=None):
    import fcntl
    key = science_key(pins,wheels)
    handle = os.open(home/(key+'.lock'),os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,0o600)
    with os.fdopen(handle,'r+') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        python = cached_python(home,pins,wheels)
        if python and verify_shared(python,pins):
            print('Verified cache hit:',key,flush=True)
            return python
        if offline and pins and not wheels:
            return None
        ident = uuid.uuid4().hex
        folder = private_dir(home/ident)
        python = create(folder)
        if pins:
            command = [str(python),'-I','-m','pip','--disable-pip-version-check','--no-input','install',
                       '--only-binary=:all:','--timeout','15','--retries','1']
            if offline:
                command.extend(['--no-index','--find-links',os.environ['PAPEREXEC_WHEELHOUSE']])
            subprocess.run([*command,*(name+'=='+version for name,version in pins.items())],check=True)
        if not verify_shared(python,pins):
            raise SystemExit('SSH shared environment did not pass import and version checks')
        temporary = home/(ident+'.tmp')
        with temporary.open('x',encoding='utf-8') as output:
            json.dump(dict(id=ident,pins=pins,wheels=wheels),output)
        temporary.replace(home/(key+'.json'))
        print('Verified new environment:',key,flush=True)
        return python


def science_pins(requested, wheels=None):
    if not (3,10) <= sys.version_info[:2] <= (3,12):
        return {}
    pins = {}
    for item in requested:
        name = item.name.lower().replace('_','-')
        if name in SCIENCE:
            if SCIENCE[name] not in item.specifier or item.extras:
                return {}
            if wheels and not any(Path(path).name.lower().startswith(name.replace('-','_')+'-'+SCIENCE[name]+'-') for path in wheels):
                return {}
            pins[name] = SCIENCE[name]
    return pins


def stage_wheels(files, folder):
    for name,expected in files.items():
        path = Path(name).absolute()
        if path.resolve()!=path or not path.is_relative_to(Path.cwd()) or path.suffix!='.whl':
            raise SystemExit('Invalid wheel path')
        digest = hashlib.sha256()
        with path.open('rb') as stream, (folder/path.name).open('xb') as output:
            for chunk in iter(lambda:stream.read(1048576), b''):
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest()!=expected:
            raise SystemExit('Wheel changed after review')
    for key in list(os.environ):
        if key.upper().startswith('PIP_'):
            del os.environ[key]
    os.environ.update(PAPEREXEC_WHEELHOUSE=str(folder),PIP_CONFIG_FILE=os.devnull,PIP_NO_INDEX='1')
