"""Read project metadata without importing or building the project."""
import configparser
import re
from pathlib import Path


def declaration(path):
    name = path.name.lower()
    if name.startswith('requirements') and name.endswith(('.txt', '.in')):
        return 'pip'
    if name in ('pyproject.toml', 'setup.cfg'):
        return 'python'
    if name in ('environment.yml', 'environment.yaml', 'conda.yml', 'conda.yaml'):
        return 'conda'
    if name in ('poetry.lock', 'uv.lock', 'pipfile.lock', 'pdm.lock', 'conda-lock.yml'):
        return 'lock'
    if name in ('setup.py', 'pipfile'):
        return 'manual'


def profile(files):
    names = {name for row in files for name in row.get('packages', [])}
    if names.intersection({'torch', 'torchvision', 'torchaudio', 'torchmetrics', 'pytorch-lightning'}):
        return 'torch-cpu'
    return 'science'


def requirements(text, name):
    if name == 'pyproject.toml':
        try:
            import tomllib
        except ImportError:
            from pip._vendor import tomli as tomllib
        project = tomllib.loads(text).get('project', {})
        return project.get('dependencies'), project.get('requires-python')
    if name == 'setup.cfg':
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        options = parser['options']
        return options.get('install_requires', '').splitlines(), options.get('python_requires')
    return text.splitlines(), None


def discover(root, directory='.'):
    folder = root / directory
    if not folder.is_dir() or folder.resolve() != folder or not folder.is_relative_to(root):
        raise ValueError('Inspect a project directory inside the workspace, not a link')
    files = []
    for path in folder.iterdir():
        kind = declaration(path)
        if not kind or path.resolve() != path or not path.is_file():
            continue
        row = dict(path=path.relative_to(root).as_posix(), kind=kind, review=True)
        files.append(row)
        if len(files) > 48:
            raise ValueError('Too many dependency files; select a smaller project')
        if kind not in ('python', 'pip') or path.stat().st_size > 256 * 1024:
            continue
        try:
            items, version = requirements(path.read_text(encoding='utf-8-sig'), path.name.lower())
            if not isinstance(items, list):
                continue
            packages = set()
            review = False
            for item in items:
                line = item.strip()
                if line and not line.startswith('#'):
                    match = re.match(r'([A-Za-z0-9][\w.-]*)(?=\[|[<>=~!;\s]|$)', line)
                    if not match or '@' in line or '://' in line:
                        review = True
                    else:
                        packages.add(re.sub('[-_.]+', '-', match[1]).lower())
            row.update(packages=sorted(packages)[:256], review=review or len(packages)>256,
                       python=version if isinstance(version, str) and re.fullmatch(r'[\d.,<>!=~* ]{1,80}', version) else None)
        except (AttributeError, ImportError, KeyError, ValueError, configparser.Error):
            continue
    return sorted(files, key=lambda row:row['path'])
