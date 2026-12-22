"""Standalone bootstrap sent to the selected Python, never to a shell installer."""
import hashlib
from contextlib import nullcontext
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile


def canonical(name):
    return re.sub('[-_.]+', '-', name).lower()


def inventory():
    result = {}
    for package in importlib.metadata.distributions():
        name = package.metadata.get('Name')
        if name:
            result.setdefault(canonical(name), package.version)
    return result


def requirement_parser():
    try:
        from packaging.requirements import Requirement
    except ImportError:
        from pip._vendor.packaging.requirements import Requirement
    return Requirement


def bootstrap(directory, inherit=False, backend='venv'):
    try:
        if backend=='virtualenv':
            flags = ['--system-site-packages'] if inherit else []
            subprocess.run([sys.executable,'-I','-m','virtualenv','--no-download','--no-periodic-update',*flags,str(directory)],check=True)
        else:
            import venv
            venv.EnvBuilder(with_pip=True, system_site_packages=inherit).create(directory)
        python = directory / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        subprocess.run([str(python), '-I', '-m', 'pip', '--version'], check=True, capture_output=True)
        return python
    except (ImportError, OSError, subprocess.CalledProcessError, ValueError, SystemExit) as error:
        raise SystemExit('BOOTSTRAP_UNAVAILABLE: cannot create a private venv with pip; check permissions, disk, venv/ensurepip or choose another Python') from error


def site_library(python):
    code = 'import sysconfig; print(sysconfig.get_path("purelib"))'
    return Path(subprocess.check_output([str(python), '-I', '-c', code], text=True).strip())


def parse(items):
    Requirement = requirement_parser()
    result = []
    for item in items:
        line = re.split(r'\s+#', item.strip(), 1)[0]
        if not line or line.startswith('#'):
            continue
        try:
            requirement = Requirement(line)
        except ValueError:
            raise SystemExit('Use a reviewed list of Python package specifiers, without paths or pip directives') from None
        if requirement.url:
            raise SystemExit('Direct URLs are not supported by managed setup')
        if not requirement.marker or requirement.marker.evaluate():
            result.append(requirement)
    return result


def compare(requested, packages):
    report = dict(missing=[], conflicts=[], satisfied=[])
    for requirement in requested:
        name = canonical(requirement.name)
        if name not in packages:
            report['missing'].append(name)
        elif packages[name] not in requirement.specifier:
            report['conflicts'].append(name)
        else:
            report['satisfied'].append(name)
    return report


def strategy(mode, profile, report, extras):
    if mode == 'auto':
        if profile not in ('science', 'torch-cpu') or report['conflicts']:
            return 'isolated'
        return 'inherit' if report['missing'] or extras else 'base'
    if mode == 'base' and (profile not in ('science', 'torch-cpu') or report['missing'] or report['conflicts'] or extras):
        raise SystemExit('Base reuse requires a compatible managed image; try auto or isolated')
    return mode


def setup(options, arguments):
    from functools import partial
    create = partial(bootstrap, backend=options.get('bootstrap','venv'))
    snapshot = Path(options['snapshot']).absolute()
    if snapshot.resolve() != snapshot or snapshot.exists():
        raise SystemExit('Invalid snapshot path')
    ssh = options.get('ssh', False)
    profile = os.getenv('PAPEREXEC_IMAGE_PROFILE', 'unmanaged') if options['remote'] and not ssh else 'unmanaged'
    shared = None
    host = dict(python=platform.python_version(), platform=platform.system(), architecture=platform.machine(), profile=profile)
    previous = None
    items = list(arguments)
    for filename, expected in options['files'].items():
        path = Path(filename).absolute()
        if path.resolve() != path or path.stat().st_size > 1024 * 1024:
            raise SystemExit('Invalid dependency file')
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise SystemExit('Dependency file changed after review')
        if options['restore']:
            previous = json.loads(content)
            if any(previous.get(key) != value for key, value in host.items() if not (ssh and key=='profile')):
                raise SystemExit('Snapshot platform or Python changed; review dependencies and perform fresh setup')
            items = [name+'=='+version for name, version in previous['packages'].items() if name != 'pip']
        else:
            items.extend(content.decode('utf-8-sig').splitlines())
    initial = inventory()
    items.extend(name+'=='+version for name,version in options.get('inherited', {}).items())
    try:
        requirement_parser()
    except ImportError:
        if ssh and (options['mode']=='base' or options.get('cannot_create')):
            raise SystemExit('BOOTSTRAP_UNAVAILABLE: package version checks require packaging or pip in the selected Python')
        if ssh:
            shared = private_dir(shared_root(Path.cwd().parent))
        with (nullcontext() if ssh else tempfile.TemporaryDirectory(prefix='.bootstrap-', dir=Path.cwd())) as temporary:
            python = shared_python(shared, {}, True, create) if ssh else create(Path(temporary))
            library = str(site_library(python))
            sys.path.insert(0, library)
            try:
                requested = parse(items)
            finally:
                sys.path.pop(0)
    else:
        requested = parse(items)
    report = compare(requested, initial)
    extras = any(item.extras for item in requested)
    if ssh and options['mode'] in ('auto','base') and not options.get('wheels') and not (report['missing'] or report['conflicts'] or extras):
        checks = options['checks']
        names = {canonical(item.name) for item in requested}
        packages = {name:initial[name] for name in sorted(names)}
        if previous and previous['packages'] != packages:
            raise SystemExit('Snapshot version drift; review a new setup before continuing')
        if checks:
            subprocess.run([sys.executable,'-I','-B','-c','import importlib,sys; [importlib.import_module(name) for name in sys.argv[1:]]',*checks],check=True)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        with snapshot.open('x',encoding='utf-8') as output:
            json.dump(dict(**host,schema=1,mode='base',packages=packages,checks=checks,base_comparison=report,
                           restored=bool(previous),offline=options['offline'],install_source='existing_python',
                           base_source='selected-python',python_path=sys.executable,
                           inputs=previous['inputs'] if previous else {**options.get('prior_inputs',{}),**options['files']}),output,indent=2)
        print('Verified existing Python; no installation:',sys.executable,flush=True)
        return
    if ssh:
        if options['mode']=='base' or options.get('cannot_create'):
            raise SystemExit('BOOTSTRAP_UNAVAILABLE: cannot satisfy requirements read-only; select a compatible Python or enable isolation: '+json.dumps(report))
        shared = private_dir(shared_root(Path.cwd().parent))
        os.environ['PIP_CACHE_DIR'] = str(private_dir(shared/'pip'))
    source = None
    extra_library = None
    if ssh and options['mode'] in ('auto','inherit') and requested:
        pins = science_pins(requested, options.get('wheels'))
        if report['satisfied'] and not report['conflicts'] and (sys.prefix != sys.base_prefix or (Path(sys.prefix)/'conda-meta').is_dir()):
            extra_library = site_library(sys.executable)
            source = 'selected-python'
        elif pins and (options.get('wheels') or not os.getenv('PAPEREXEC_WHEELHOUSE')):
            science = shared_python(shared, pins, options['offline'], create, options.get('wheels'))
            if science:
                extra_library = site_library(science)
                source = science_key(pins, options.get('wheels'))
                host['profile'] = 'science'
        if extra_library:
            options['mode'] = 'inherit'
    mode = strategy(options['mode'], profile, report, extras)
    print('Environment:', mode, 'Base comparison:', json.dumps(report), flush=True)
    python = sys.executable
    if mode != 'base':
        base = Path(options['folder']).absolute()
        if base.resolve() != base or base.exists():
            raise SystemExit('Environment path already exists or is a link')
        python = str(create(base, mode == 'inherit' and not extra_library))
        if extra_library:
            (site_library(python)/'paperexec-base.pth').write_text(str(extra_library)+'\n',encoding='utf-8')
            print('Task overlay:',source,flush=True)
    pip = [python, '-I', '-m', 'pip', '--disable-pip-version-check', '--no-input']
    cache = os.getenv('PAPEREXEC_WHEELHOUSE')
    if cache and (not Path(cache).is_absolute() or not Path(cache).is_dir()):
        raise SystemExit('PAPEREXEC_WHEELHOUSE must name an existing absolute directory on the executor')
    install_source = 'base' if mode == 'base' else 'empty'
    if requested and mode != 'base':
        install = [*pip, 'install', '--timeout', '15', '--retries', '1', *(str(item) for item in requested)]
        wheels = ['--find-links', cache] if cache else []
        if cache or options['offline']:
            clean = {key:value for key,value in os.environ.items() if not key.upper().startswith('PIP_')}
            clean['PIP_CONFIG_FILE'] = os.devnull
            offline = [*install, '--no-index', '--only-binary=:all:', *wheels]
            attempt = subprocess.run(offline, env=clean, check=options['offline'])
            if attempt.returncode == 0:
                install_source = 'offline'
        if install_source == 'empty':
            subprocess.run([*install, *wheels], check=True)
            install_source = 'index_allowed'
    subprocess.run([*pip, 'check'], check=True)
    packages = {canonical(row['name']):row['version'] for row in json.loads(subprocess.check_output([*pip, 'list', '--format=json']))}
    final = compare(requested, packages)
    if final['missing'] or final['conflicts']:
        raise SystemExit('Unsatisfied dependencies: '+json.dumps(final))
    if previous and previous['packages'] != packages:
        raise SystemExit('Snapshot version drift; review a new setup before continuing')
    checks = options['checks']
    if checks:
        subprocess.run([python, '-I', '-c', 'import importlib,sys; [importlib.import_module(name) for name in sys.argv[1:]]', *checks], check=True)
    accelerator = ['missing', []]
    if 'torch' in packages and options.get('torch_probe'):
        try:
            accelerator = json.loads(subprocess.check_output([python, '-I', '-c', options['torch_probe']], timeout=15))
        except (OSError, ValueError, subprocess.SubprocessError):
            accelerator = ['error', []]
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    with snapshot.open('x', encoding='utf-8') as output:
        json.dump(dict(**host, schema=1, mode=mode, packages=packages, checks=checks, base_comparison=report,
                       restored=bool(previous), offline=options['offline'], install_source=install_source, accelerator=accelerator, base_source=source,
                       inputs=previous['inputs'] if previous else {**options.get('prior_inputs',{}), **options['files']}), output, indent=2)
    print('Verified environment:', options['snapshot'])


if __name__ == '__main__':
    settings = json.loads(sys.argv[1])
    if settings.get('ssh') and settings.get('offline') and settings.get('wheels'):
        with tempfile.TemporaryDirectory(prefix='reviewed-wheels-') as directory:
            stage_wheels(settings['wheels'], Path(directory))
            setup(settings, sys.argv[2:])
    else:
        setup(settings, sys.argv[2:])
