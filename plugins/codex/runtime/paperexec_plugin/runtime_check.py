"""Check the host interpreter before loading the plugin runtime."""
import json
import os
import sys

from . import __version__


MINIMUM_PYTHON = (3, 10)


def runtime_supported():
    return sys.version_info >= MINIMUM_PYTHON and os.name in {'posix', 'nt'}


def runtime_facts():
    return {'plugin_version': __version__, 'python': sys.version.split()[0],
            'python_executable': sys.executable, 'required_python': '%d.%d+' % MINIMUM_PYTHON,
            'platform': sys.platform, 'runtime_supported': runtime_supported()}


def require_runtime(entry):
    if runtime_supported():
        return
    if entry == 'hooks':
        print('{}')
        raise SystemExit(0)
    facts = runtime_facts()
    message = ('PaperExec requires Python {required_python} on Linux, macOS or Windows. '
               'The host is using Python {python} at {python_executable} ({platform}). '
               'Check python3 in the host session.').format(**facts)
    if entry == 'cli' and sys.argv[1:2] == ['doctor']:
        print(json.dumps(dict(facts, error=message)))
    else:
        print(message, file=sys.stderr)
    raise SystemExit(1)
