import asyncio
import json
from pathlib import Path
import secrets
import time

from .evidence import executor, ssh_profiles as profiles


async def authenticate(value, password, known=None):
    try:
        import asyncssh
    except ImportError:
        raise ValueError('请先安装 studio/requirements.txt 中的 SSH 组件') from None
    known = known or Path.home()/'.ssh/known_hosts'
    if not known.is_file():
        raise ValueError('请先在终端核对服务器指纹并加入 known_hosts')
    if not password:
        raise ValueError('请输入 SSH 密码')
    secret = [password]
    del password

    def once():
        return secret.pop() if secret else None

    try:
        return await asyncssh.connect(value['host'],port=value['port'],username=value['user'],password=once,
            known_hosts=str(known),config=None,client_keys=None,agent_path=None,preferred_auth='password',
            kbdint_auth=False,public_key_auth=False,connect_timeout=12,keepalive_interval=15,keepalive_count_max=2)
    except asyncssh.HostKeyNotVerifiable:
        raise ValueError('SSH 主机密钥未知或已变化，请先在终端核对服务器指纹和 known_hosts') from None
    except asyncssh.PermissionDenied:
        raise ValueError('SSH 密码认证失败，请核对用户名、密码及服务器认证方式') from None
    except (asyncssh.Error, OSError, ValueError):
        raise ValueError('SSH 连接失败，请检查网络、主机、端口和 known_hosts') from None
    finally:
        secret.clear()


async def execute(connection, python, source, payload=b'', timeout=45):
    try:
        result = await connection.run(profiles.command(python,source),input=payload,encoding=None,timeout=timeout)
    except Exception:
        raise ConnectionError('SSH 连接中断或超时，请重新认证并检查作业状态') from None
    if result.exit_status is None or (connection.is_closed() and (result.exit_status!=0 or not result.stdout)):
        raise ConnectionError('SSH 未收到远程退出状态，请重新认证并检查作业状态')
    if result.exit_status!=0:
        raise ValueError('SSH 远端操作失败，请检查 Linux、Python 3.9+ 和目录权限')
    return result.stdout


class Connections:
    def __init__(self):
        self.server = None
        self.links = {}
        self.pending = {}

    def discard(self, ticket):
        connection = self.pending.pop(ticket,None)
        if connection:
            connection.close()

    async def test(self, ticket, value, password, *, reuse='', browse_only=False):
        if reuse:
            connection = self.pending.pop(reuse,None)
            if not connection or connection.is_closed():
                raise ValueError('SSH 已断开，请重新认证')
        else:
            connection = await authenticate(value,password)
        try:
            facts = {}
            if not browse_only:
                output = await execute(connection,value['python'],profiles.probe_script(value))
                facts = profiles.response(output)
            if not self.server:
                self.server = await asyncio.start_server(self.request,'127.0.0.1',0,limit=1024)
            self.pending[ticket] = connection
            asyncio.get_running_loop().call_later(600,self.discard,ticket)
            return dict(profile=value,resources=facts,checked_at=time.time())
        finally:
            if ticket not in self.pending:
                connection.close()

    def bind(self, ticket, workspace, record):
        connection = self.pending.pop(ticket)
        target = profiles.identifier(record['profile'])
        key = workspace['id'],target
        previous = self.links.get(key)
        token = previous['token'] if previous else secrets.token_hex(32)
        if previous:
            previous['connection'].close()
        link = dict(token=token,connection=connection,record=record,root=Path(workspace['path']))
        self.links[key] = link
        self.touch(key,link)

    def touch(self,key,link):
        if link.get('timer'):
            link['timer'].cancel()
        link['timer'] = asyncio.get_running_loop().call_later(1800,link['connection'].close)

    def endpoint(self, workspace, target):
        link = self.links.get((workspace,target))
        if link and not link['connection'].is_closed():
            return str(self.server.sockets[0].getsockname()[1])+':'+link['token']
        return ''

    async def request(self, reader, writer):
        try:
            header = await asyncio.wait_for(reader.readline(),5)
            token,target,operation,size = json.loads(header)
            if not isinstance(token,str) or not isinstance(size,int) or not 0<=size<=5*1024**2:
                return
            for key,link in self.links.items():
                if target==key[1] and secrets.compare_digest(token,link['token']):
                    break
            else:
                return
            connection = link['connection']
            if connection.is_closed():
                return
            python = link['record']['profile']['python']
            payload = await asyncio.wait_for(reader.readexactly(size),10)
            if operation=='probe' and not payload:
                source,timeout = profiles.probe_script(link['record']['profile']),45
            elif operation=='agent':
                raw,_,body = payload.partition(b'\n')
                request = json.loads(raw)
                if not isinstance(request,dict) or request.get('task')!=executor.lease_path(link['root']).stem[:24]:
                    return
                action = request.get('action')
                if action not in ('prepare','upload','start','status','download') or request.get('workspace_name')!=link['root'].name:
                    return
                if action=='start':
                    body = Path(profiles.__file__).with_name('ssh_monitor.py').read_bytes()
                    payload = raw+b'\n'+body
                if link['record']['resources'].get('system_controller'):
                    python = 'python3'
                source = profiles.agent_script(link['record']['profile'])
                timeout = 15 if action=='status' else 120
            else:
                return
            self.touch(key,link)
            result = await execute(connection,python,source,payload,timeout)
            writer.write(b'OK\n'+result)
            await writer.drain()
        except (ValueError,TypeError,KeyError,asyncio.IncompleteReadError):
            writer.write(b'ERROR\n')
        except OSError:
            pass
        finally:
            writer.close()

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for link in self.links.values():
            link['timer'].cancel()
            link['connection'].close()
        for ticket in list(self.pending):
            self.discard(ticket)
        self.links.clear()
