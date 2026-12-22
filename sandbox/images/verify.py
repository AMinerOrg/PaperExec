"""Build-time and deployment smoke check. Run as the non-root image user."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv


def verify():
    profile = os.environ['PAPEREXEC_IMAGE_PROFILE']
    wheels = Path(os.environ['PAPEREXEC_WHEELHOUSE'])
    if os.getuid() == 0 or not os.access('/workspace', os.W_OK) or os.access(wheels, os.W_OK):
        raise SystemExit('Expected non-root, writable workspace and read-only wheels')
    for name in ('scipy', 'pandas', 'pyarrow', 'statsmodels.api', 'matplotlib.pyplot', 'seaborn', 'PIL',
                 'pypdf', 'openpyxl', 'yaml', 'requests', 'httpx', 'tqdm', 'psutil', 'sympy', 'pytest'):
        importlib.import_module(name)
    from sklearn.linear_model import LinearRegression
    prediction = LinearRegression().fit([[0], [1]], [0, 2]).predict([[2]])[0]
    if abs(prediction - 4) > 1e-6:
        raise SystemExit('Numerical smoke check failed')
    if profile == 'torch-cpu':
        import torch
        if torch.version.cuda is not None or torch.arange(4).sum().item() != 6:
            raise SystemExit('Expected a working CPU-only torch wheel')
    with tempfile.TemporaryDirectory(dir='/workspace') as directory:
        venv.EnvBuilder(with_pip=True).create(directory)
        python = str(Path(directory) / 'bin/python')
        subprocess.run([python, '-I', '-m', 'pip', 'install', '--no-index', '--find-links', str(wheels), 'numpy'], check=True)
        subprocess.run([python, '-I', '-c', 'import numpy; print(numpy.__version__)'], check=True)
    print(json.dumps(dict(profile=profile, python=sys.version, wheel_count=len(list(wheels.glob('*.whl'))))))


if __name__ == '__main__':
    verify()
