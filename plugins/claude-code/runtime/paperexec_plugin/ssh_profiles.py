import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time

from . import resources, ssh_paths
from .storage import read_json, write_json


HOME = Path.home() / '.paperexec' / 'ssh'
NAME = r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}'
FIELDS = ('alias','host','user','port','python','identity','work_root')


def profile(alias, host, user='', port=22, python='python3', identity='', auth='key', work_root=ssh_paths.DEFAULT_ROOT):
    if (not re.fullmatch(NAME, alias) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}',host)
            or user and not re.fullmatch(NAME,user) or not 1<=int(port)<=65535):
        raise ValueError('请检查 SSH 别名、主机、用户名和端口')
    if python != 'python3' and (not re.fullmatch(r'/[A-Za-z0-9_./+-]+/python(?:3(?:\.\d+)?)?',python) or '..' in python.split('/')):
        raise ValueError('请使用 python3 或远程 Conda/venv 中 Python 的绝对路径')
    if identity:
        path = Path(identity).expanduser()
        folder = Path.home()/'.ssh'
        if not path.is_absolute() or not path.resolve().is_relative_to(folder.resolve()) or '%' in identity or '$' in identity:
            raise ValueError('仅支持 ~/.ssh 下的 IdentityFile；也可使用本机 SSH agent')
        identity = str(path)
    value = dict(alias=alias,host=host,user=user,port=int(port),python=python,identity=identity)
    value['work_root'] = ssh_paths.normalize(work_root)
    if auth=='password':
        if not user:
            raise ValueError('密码认证需要 SSH 用户名')
        value.update(auth=auth,identity='')
    elif auth!='key':
        raise ValueError('不支持的 SSH 认证方式')
    return value


def identifier(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def aliases(path=None):
    path = path or Path.home()/'.ssh/config'
    if not path.is_file() or path.stat().st_size>1048576:
        return {}
    names = []
    settings = {}
    invalid = set()
    for line in path.read_text(encoding='utf-8-sig',errors='replace').splitlines():
        try:
            words = shlex.split(line.replace('\\','/').replace('=', ' ', 1),comments=True)
        except ValueError:
            invalid.update(names)
            continue
        if not words:
            continue
        key = words[0].lower()
        if key in ('host','match'):
            names = [name for name in words[1:] if re.fullmatch(NAME,name)] if key=='host' else []
            for name in names:
                settings.setdefault(name,{})
        elif key in ('proxycommand','proxyjump','hostkeyalias','include'):
            invalid.update(names)
        elif len(words)==2 and key in ('hostname','user','port','identityfile'):
            for name in names:
                settings[name].setdefault(key,words[1])
    result = {}
    for name,values in settings.items():
        if name not in invalid:
            try:
                result[name] = profile(name,values.get('hostname',name),values.get('user',''),values.get('port',22),identity=values.get('identityfile',''))
            except (ValueError,RuntimeError):
                continue
    return result


def load(target=None, fresh=False):
    target = target or os.getenv('PAPEREXEC_SSH_TARGET','')
    if not re.fullmatch('[0-9a-f]{64}',target):
        raise ValueError('请先在工作台测试并选择 SSH 服务器')
    record = read_json(HOME/(target+'.json'),{})
    value = record.get('profile',{})
    if (set(value)-{'auth'}!=set(FIELDS) or identifier(value)!=target
            or identifier(profile(**value))!=target):
        raise ValueError('SSH 配置不存在或已改变，请重新测试')
    if fresh and time.time()-record['checked_at']>600:
        raise ValueError('SSH 资源检测已过期，请重新测试')
    return record


def choices():
    result = {'config:'+name:value for name,value in aliases().items()}
    for path in HOME.glob('*.json'):
        try:
            value = load(path.stem)['profile']
        except (OSError,ValueError):
            continue
        alias = 'config:'+value['alias']
        if result.get(alias)==value:
            del result[alias]
        result[path.stem] = value
    return result


def public(value):
    return {key:item for key,item in value.items() if key!='identity'}


def server_key(value):
    return identifier({key:item for key,item in value.items() if key!='work_root'})


def suggestions(current=None):
    available = choices()
    groups = {}
    for selection,value in available.items():
        groups.setdefault(server_key(value),{})[selection] = value
    result = {}
    for key,group in groups.items():
        default = read_json(HOME/'defaults'/(key+'.json'),{}).get('target',key)
        selected = default if default in group else next((name for name,item in group.items()
                                                          if item['work_root'] == ssh_paths.DEFAULT_ROOT),None)
        if selected:
            result[selected] = group[selected]
        else:
            result['default:'+key] = dict(next(iter(group.values())), work_root=ssh_paths.DEFAULT_ROOT)
        if current in group:
            result[current] = group[current]
    return result


def server_choices(current=None):
    profiles = suggestions(current)
    defaults = {}
    for value in profiles.values():
        defaults.setdefault(server_key(value), value['work_root'])
    return [dict(public(value), selection=key, default_root=defaults[server_key(value)])
            for key,value in profiles.items()]


def observations(target=None, *, refresh=False, endpoint=''):
    record = load(target)
    if refresh or time.time()-record['checked_at'] > 600:
        if endpoint and record['profile'].get('auth') == 'password':
            facts = response(bridge(identifier(record['profile']), 'probe', endpoint=endpoint))
            record = dict(profile=record['profile'], resources=facts, checked_at=time.time())
        else:
            record = probe(record['profile'])
        save(record)
    return dict(record['resources'], executor='ssh', checked_at=record['checked_at'])


def client(value, command):
    binary = shutil.which('ssh',path=os.pathsep.join(part for part in os.get_exec_path() if Path(part).is_absolute() and Path(part).resolve()!=Path.cwd().resolve()))
    if binary and Path(binary).resolve().parent==Path.cwd().resolve():
        raise ValueError('请从系统 PATH 使用可信的 OpenSSH 客户端')
    if not binary:
        raise ValueError('找不到本机 OpenSSH 客户端')
    options = [binary,'-F','none','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UpdateHostKeys=no',
               '-o','ForwardAgent=no','-o','ClearAllForwardings=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=10',
               '-o','ServerAliveCountMax=2','-p',str(value['port'])]
    if value['identity']:
        options.extend(['-o','IdentitiesOnly=yes','-i',value['identity']])
    if value['user']:
        options.extend(['-l',value['user']])
    return [*options, value['host'], command]


def command(python, script):
    import base64
    import zlib
    source = base64.b64encode(zlib.compress(script.encode())).decode()
    expression = f"import base64,zlib;exec(zlib.decompress(base64.b64decode('{source}')))"
    return shlex.join([python,'-I','-c',expression])


def bridge(target, operation, payload=b'', timeout=45, *, endpoint=''):
    import socket
    endpoint = endpoint or os.getenv('PAPEREXEC_SSH_BRIDGE','')
    if not re.fullmatch(r'\d{1,5}:[0-9a-f]{64}',endpoint):
        raise ConnectionError('请在工作台执行环境中重新认证 SSH')
    port, ticket = endpoint.split(':')
    header = json.dumps([ticket,target,operation,len(payload)]).encode()+b'\n'
    try:
        with socket.create_connection(('127.0.0.1',int(port)),timeout=timeout+3) as stream:
            stream.sendall(header+payload)
            with stream.makefile('rb') as reply:
                status = reply.readline(32)
                if status==b'OK\n':
                    return reply.read(8*1024**2)
                if status==b'ERROR\n':
                    raise ValueError('SSH 远端操作失败，请检查目录、输入和输出文件')
    except OSError:
        pass
    raise ConnectionError('SSH_DISCONNECTED: 请在执行环境中重新认证 SSH，不要重复启动实验')


def call(value, script, payload=b'', timeout=30):
    if value.get('auth')=='password':
        return bridge(identifier(value),'probe',timeout=timeout)
    try:
        result = subprocess.run(client(value,command(value['python'],script)),input=payload,capture_output=True,timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ConnectionError('SSH_DISCONNECTED: SSH 响应超时') from exc
    if result.returncode==255:
        message = result.stderr.lower()
        if b'host key' in message or b'identification has changed' in message:
            raise ValueError('SSH 主机密钥未知或已变化。请先在终端通过可信渠道核对指纹和 known_hosts')
        if b'permission denied' in message:
            raise ValueError('SSH 认证失败，请检查用户名、本机密钥或 SSH agent')
        if b'timed out' in message:
            raise ConnectionError('SSH_DISCONNECTED: SSH 连接超时，请检查服务器是否在线、网络或 VPN 是否可达，再测试连接')
        raise ConnectionError('SSH_DISCONNECTED: 请检查网络、SSH 主机和端口')
    if result.returncode:
        raise ValueError('SSH 远端操作失败，请检查 Python、目录权限、输入文件和输出重名')
    return result.stdout


def resolve(selection='', edit=False, **settings):
    if selection:
        item = (suggestions() if selection.startswith('default:') else choices()).get(selection)
        if not item:
            raise ValueError('SSH 配置已变更，请重新选择')
        if not edit and any(settings.get(key,item[key])!=item[key] for key in ('alias','host','user','port')):
            raise ValueError('SSH 配置已变更，请重新选择')
        if all(settings.get(key,item[key])==item[key] for key in ('host','user','port')):
            settings['identity'] = item['identity']
    return profile(**settings)


def path_script(value, *, inspect_only=False):
    source = Path(ssh_paths.__file__).read_text(encoding='utf-8')
    if inspect_only:
        source = source.split('def browse(')[0]
    return source+'\nWORK_ROOT = '+ascii(value['work_root'])+'\n'


def agent_script(value):
    return path_script(value)+Path(__file__).with_name('ssh_agent.py').read_text(encoding='utf-8')


def browse_script(value, path, create='', nearest=False):
    arguments = ascii((ssh_paths.normalize(path),create,nearest))
    return path_script(value)+f'''
import json
try:
    result = browse(*{arguments})
except (ValueError, OSError, RuntimeError) as error:
    result = dict(path_error=str(error) if isinstance(error,ValueError) else '无法读取或创建目录，请检查权限')
print(json.dumps(result))
'''


def probe_script(value):
    script = path_script(value, inspect_only=True)+Path(resources.__file__).read_text(encoding='utf-8').split("if __name__ == '__main__':")[0]
    script += '\n'+Path(__file__).with_name('ssh_science.py').read_text(encoding='utf-8').split('def verify_shared(')[0]
    script += '''
if sys.version_info < (3,9) or platform.system() != 'Linux':
    raise SystemExit(2)
try:
    root,existing = inspect_root(WORK_ROOT)
except (ValueError, OSError, RuntimeError) as error:
    print(json.dumps(dict(path_error=str(error) if isinstance(error,ValueError) else '无法访问远程工作目录')))
    raise SystemExit(0)
facts = observe(existing,check_gpu=True)
facts['science_packages'] = available_science(root)
import importlib.metadata
facts['packages'] = {item.metadata['Name'].lower():item.version for item in importlib.metadata.distributions()
                     if (item.metadata.get('Name') or '').lower() in ('numpy','scipy','pandas','pip','packaging','torch')}
facts['bootstrap'] = 'unavailable'
facts['existing_python'] = True
facts['agent_stream'] = 1
if facts['venv'] and facts['ensurepip']:
    try:
        with tempfile.TemporaryDirectory(dir=existing,prefix='.paperexec-venv-') as directory:
            subprocess.run([sys.executable,'-I','-m','venv',directory],check=True,capture_output=True,timeout=15)
            subprocess.run([directory+'/bin/python','-I','-m','pip','--version'], check=True, capture_output=True, timeout=10)
        facts['bootstrap'] = 'verified'
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        facts['bootstrap'] = 'unavailable'
if facts['bootstrap']=='unavailable' and find_spec('virtualenv'):
    try:
        with tempfile.TemporaryDirectory(dir=existing,prefix='.paperexec-venv-') as directory:
            subprocess.run([sys.executable,'-I','-m','virtualenv','--no-download','--no-periodic-update',directory],check=True,capture_output=True,timeout=12)
            subprocess.run([directory+'/bin/python','-I','-m','pip','--version'],check=True,capture_output=True,timeout=5)
        facts['bootstrap'] = 'virtualenv'
    except (OSError,subprocess.SubprocessError):
        pass
facts['can_isolate'] = facts['bootstrap']!='unavailable'
facts.update(work_root=str(root),root_exists=existing==root)
facts['python_path'] = sys.executable
try:
    facts['system_controller'] = query(['python3','-I','-c','import sys;print(sys.version_info >= (3,9))']) == 'True'
except (OSError, subprocess.SubprocessError):
    facts['system_controller'] = False
print(json.dumps(facts))
'''
    return script


def response(output):
    facts = json.loads(output)
    if not isinstance(facts,dict):
        raise ValueError('SSH 资源检测失败')
    if facts.get('path_error'):
        raise ValueError(str(facts['path_error'])[:200])
    return facts


def probe(value):
    facts = response(call(value,probe_script(value),timeout=45))
    return dict(profile=value,resources=facts,checked_at=time.time())


def save(record, make_default=False):
    target = identifier(record['profile'])
    write_json(HOME/(target+'.json'),record)
    if make_default:
        write_json(HOME/'defaults'/(server_key(record['profile'])+'.json'),dict(target=target))
