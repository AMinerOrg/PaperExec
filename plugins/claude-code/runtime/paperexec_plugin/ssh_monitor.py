import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


BASE_CHECK = '''import importlib, importlib.metadata, json, platform, sys
expected = json.loads(sys.argv[1])
if platform.python_version()!=expected['python'] or sys.executable!=expected['python_path']:
    raise SystemExit('SSH interpreter changed')
for name, version in expected['packages'].items():
    if importlib.metadata.version(name)!=version:
        raise SystemExit('SSH package changed: '+name)
for module in expected['checks']:
    importlib.import_module(module)
'''


def task_cache(root):
    cache = root/'.paperexec-cache'
    env = {}
    for folder,keys in [('tmp',('TMPDIR','TMP','TEMP')),('pip',('PIP_CACHE_DIR',)),('torch',('TORCH_HOME',)),
                        ('hub',('HF_HUB_CACHE','HUGGINGFACE_HUB_CACHE')),('datasets',('HF_DATASETS_CACHE',)),
                        ('assets',('HF_ASSETS_CACHE',)),('xet',('HF_XET_CACHE',)),('xdg',('XDG_CACHE_HOME',))]:
        path = cache/folder
        if path.resolve()!=path:
            raise OSError('Invalid task cache directory')
        path.mkdir(mode=0o700,parents=True,exist_ok=True)
        env.update({key:str(path) for key in keys})
    return env


def monitor(job):
    launch = json.loads((job/'launch.json').read_bytes())
    start = time.monotonic()
    result = dict(code=127,cancelled=False,timed_out=False)
    with (job/'stdout').open('xb') as output, (job/'stderr').open('xb') as error:
        try:
            env = dict(os.environ,**launch['timing'],PYTHONUNBUFFERED='1')
            env.update(task_cache(job.parents[1]))
            if launch.get('base_guard'):
                env.pop('PYTHONPATH',None)
                env.update(PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1',PIP_REQUIRE_VIRTUALENV='1')
                subprocess.run([launch['command'][0],'-I','-B','-c',BASE_CHECK,json.dumps(launch['base_guard'])],
                               check=True,env=env,stdout=output,stderr=error,timeout=min(60,launch['timeout']))
            process = subprocess.Popen(launch['command'],stdout=output,stderr=error,env=env,start_new_session=True)
            while process.poll() is None:
                cancelled = (job/'cancel').exists()
                if cancelled or time.monotonic()-start >= launch['timeout']:
                    result.update(code=143 if cancelled else 124,cancelled=cancelled,timed_out=not cancelled)
                    if os.name=='nt':
                        process.kill()
                    else:
                        os.killpg(process.pid,signal.SIGTERM)
                        time.sleep(1)
                        try:
                            os.killpg(process.pid,signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    process.wait()
                    break
                time.sleep(.2)
            else:
                result['code'] = process.returncode
        except subprocess.SubprocessError:
            error.write(b'ENVIRONMENT_DRIFT: verify SSH interpreter and imports before retrying\n')
        except OSError as exc:
            error.write(str(exc).encode())
    result['elapsed'] = time.monotonic()-start
    temporary = job/'result.tmp'
    temporary.write_text(json.dumps(result))
    temporary.replace(job/'result.json')


if __name__ == '__main__':
    monitor(Path(sys.argv[1]))
