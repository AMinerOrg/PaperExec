from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import asyncio
import shutil
import sys
from tempfile import TemporaryDirectory
from typing import get_args

import claude_agent_sdk as sdk

from .evidence import PLUGIN, executor


@contextmanager
def local_plugin():
    if os.name != 'nt':
        yield PLUGIN
        return
    with TemporaryDirectory(prefix='paperexec-') as directory:
        plugin = Path(directory) / 'paperexec'
        shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns('__pycache__'))
        hooks = plugin / 'hooks/hooks.json'
        config = json.loads(hooks.read_text(encoding='utf-8'))
        for groups in config['hooks'].values():
            for group in groups:
                for hook in group['hooks']:
                    hook['command'] = hook['command'].replace('python3 ', 'python ', 1)
        hooks.write_text(json.dumps(config), encoding='utf-8')
        for skill in (plugin / 'skills').glob('*/SKILL.md'):
            text = skill.read_text(encoding='utf-8')
            skill.write_text(text.replace('python3 ', 'python '), encoding='utf-8')
        yield plugin


MESSAGE_LIMIT = 64 * 1024 * 1024


class IncompleteResponse(RuntimeError):
    def __init__(self, category=None):
        super().__init__('Claude 连接已结束，未收到本轮完成事件')
        self.category = category


def host_failure(exc):
    message = str(exc)
    if 'exceeded maximum buffer size' in message:
        return 'message_size', '工具返回的单条消息过大。请改用缩略图、分区或分段预览后继续，不要重复读取原件。'
    if isinstance(exc, sdk.CLIJSONDecodeError):
        return 'protocol', 'Claude 消息解析失败。请检查宿主版本，核对已执行的操作后再继续。'
    status = getattr(exc, 'api_error_status', None)
    if status in (401,403) or re.search(r'\b(401|403)\b|authentication_error|invalid api key', message, re.I):
        return 'access', '模型服务拒绝访问，请检查连接配置、认证和访问权限。'
    if status == 429 or getattr(exc, 'category', None) == 'limited' or re.search(r'\b429\b|rate_limit_error', message, re.I):
        return 'limited', '模型服务限流，请稍后再继续。'
    if getattr(exc,'category',None)=='network' or isinstance(exc, (ConnectionError, TimeoutError)) or re.search(r'ECONNRESET|ETIMEDOUT|connection reset|timed out', message, re.I):
        return 'network', '连接中断或超时，请检查网络，核对已有操作后继续。'
    if isinstance(exc, (sdk.ProcessError, sdk.CLIConnectionError, IncompleteResponse)):
        return 'process', 'Claude Code 进程异常或未连接，请检查本机宿主并核对已有操作。'
    return 'unknown', message or type(exc).__name__


def display(value):
    if isinstance(value, list):
        value = [dict(type=item['type'], content='[媒体内容已省略]')
                 if isinstance(item, dict) and item.get('type') in ('image', 'document') else item
                 for item in value]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    text = re.sub(r'("activation"\s*:\s*")[^"]+', r'\1[hidden]', text)
    return text if len(text) <= 12000 else text[:12000] + '\n… 已截断'


EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
PERMISSIONS = tuple(mode for mode in ('default', 'plan', 'acceptEdits', 'auto', 'dontAsk')
                    if mode in get_args(sdk.PermissionMode))


def connection_options(row):
    environment = {'PATH': str(Path(sys.executable).parent) + os.pathsep + os.environ.get('PATH', '')}
    if row.get('environment'):
        environment['PAPEREXEC_EXECUTOR'] = row['environment']
        if row['environment']=='ssh':
            environment['PAPEREXEC_SSH_TARGET'] = row['ssh_target']
            if row.get('ssh_bridge'):
                environment['PAPEREXEC_SSH_BRIDGE'] = row['ssh_bridge']
        environment['PAPEREXEC_STRATEGY'] = row.get('strategy', 'auto')
        environment['PAPEREXEC_SCALE'] = json.dumps(row.get('scale') or {'mode':'auto', 'minimum':1, 'value':None})
        if row.get('max_download_mb', 500) == 500:
            environment['PAPEREXEC_DYNAMIC_DOWNLOAD'] = '1'
            environment['PAPEREXEC_DOWNLOAD_REVIEW'] = '1'
            environment['PAPEREXEC_DOWNLOAD_DECISIONS'] = json.dumps(row.get('download_decisions', {}))
        else:
            environment['PAPEREXEC_MAX_MB'] = str(row['max_download_mb'])
        environment['PAPEREXEC_COMPUTE_SECONDS'] = str(row.get('budget_seconds', 0))
        environment['PAPEREXEC_SECONDS'] = environment['PAPEREXEC_COMPUTE_SECONDS']
    if row.get('studio_origin'):
        environment['PAPEREXEC_STUDIO_ORIGIN'] = row['studio_origin']
    if row.get('base_url'):
        environment.update(ANTHROPIC_BASE_URL=row['base_url'], ANTHROPIC_API_KEY=row['api_key'],
                           CLAUDE_CONFIG_DIR=row['config_dir'], ANTHROPIC_AUTH_TOKEN='',
                           CLAUDE_CODE_OAUTH_TOKEN='', ANTHROPIC_CUSTOM_HEADERS='',
                           CLAUDE_CODE_USE_BEDROCK='0', CLAUDE_CODE_USE_VERTEX='0', CLAUDE_CODE_USE_FOUNDRY='0')
    return dict(env=environment, max_buffer_size=MESSAGE_LIMIT, setting_sources=[] if row.get('base_url') else ['user'],
                model=row.get('model') or None)


async def model_catalog(row):
    with TemporaryDirectory(prefix='studio-models-') as folder:
        options = sdk.ClaudeAgentOptions(
            **connection_options(row), cwd=folder, tools=[], strict_mcp_config=True,
            extra_args={'safe-mode': None, 'no-session-persistence': None},
        )
        async with sdk.ClaudeSDKClient(options=options) as client:
            info = await client.get_server_info() or {}
            choices = []
            current = row.get('model') or ''
            effort = ''
            for item in info.get('models', []):
                value = item.get('value')
                if not value:
                    continue
                resolved = item.get('resolvedModel') or value
                levels = item.get('supportedEffortLevels') or (EFFORTS if item.get('supportsEffort') else [])
                choices.append({'value': value, 'name': item.get('displayName') or resolved, 'id': resolved,
                                'levels': [level for level in EFFORTS if level in levels]})
            if any(command.get('name') == 'effort' and command.get('builtin') for command in info.get('commands', [])):
                await client.query('/effort current')
                async for message in client.receive_response():
                    if isinstance(message, sdk.SystemMessage) and message.subtype == 'init':
                        current = message.data.get('model') or current
                    elif isinstance(message, sdk.ResultMessage) and not message.is_error:
                        match = re.search(r'(?:currently |effort level:\s*)(low|medium|high|xhigh|max)\b',
                                          message.result or '', re.I)
                        if match:
                            effort = match.group(1).lower()
            permissions = list(PERMISSIONS)
            unavailable = {}
            if 'auto' in permissions:
                try:
                    await client.set_permission_mode('auto')
                except Exception:
                    permissions.remove('auto')
                    unavailable['auto'] = '当前模型或宿主不支持智能审批'
            return {'models': choices, 'current': current, 'effort': effort,
                    'permissions': permissions, 'unavailable': unavailable}


def file_key(root, data):
    path = (root / data['file_path']).resolve()
    return hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()


def write_review(root, pending):
    async def check(event, tool_id, context):
        data = event['tool_input']
        key = file_key(root, data)
        if event['tool_name'] == 'Read':
            pending.discard(key)
        elif key in pending and (root / data['file_path']).is_file():
            return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                    'permissionDecisionReason': '上次写入结果未确认，请先 Read 核对该文件，不要重复写入。'}}
        return {}
    return check


def read_signature(root, data):
    path = (root / data['file_path']).resolve()
    if not path.is_relative_to(root):
        return None
    stat = path.stat()
    identity = [os.path.normcase(str(path)), stat.st_size, stat.st_mtime_ns,
                data.get('offset'), data.get('limit'), data.get('pages')]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def recovery_guard(row):
    async def guard(event, tool_id, context):
        command = event['tool_input'].get('command', '')
        if not re.search(r'paperexec\.py[^\w]+(?:run|environment\s+--install)\b', command):
            return {}
        from .evidence import unsettled_runs
        if row.get('jobs_reviewed'):
            try:
                if not await asyncio.to_thread(unsettled_runs, Path(row['workspace'])):
                    return {}
            except (OSError, ValueError):
                pass
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                'permissionDecisionReason': '上次执行结果未确认。请先运行 jobs，核对并结算未完成的实验，不要重复提交。'}}
    return guard


def media_guard(root, recovery):
    async def guard(event, tool_id, context):
        data = event.get('tool_input', {})
        path = (root / data.get('file_path', '')).resolve()
        if path.is_relative_to(root) and path.suffix.lower()=='.pdf' and path.is_file() and not shutil.which('pdftoppm'):
            page = re.match(r'\d+',str(data.get('pages','1')))
            selected = int(page[0][:6]) if page else 1
            return {'hookSpecificOutput': {'hookEventName':'PreToolUse','permissionDecision':'deny',
                    'permissionDecisionReason':f'原生 PDF 渲染器不可用。请运行插件 materials preview "{path.relative_to(root).as_posix()}" --page {max(1,selected)}，Read 返回的 path，核对页码和图注；不要重试原生 PDF。'}}
        if recovery.get('category') == 'message_size' and path.is_relative_to(root) and path.is_file():
            if read_signature(root, data) in recovery.get('reads', []):
                return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                        'permissionDecisionReason': '此读取已超出消息限制。使用 materials preview PATH 或缩小读取范围。'}}
        if (path.is_relative_to(root) and path.suffix.lower() in ('.png', '.jpeg', '.jpg', '.gif', '.webp', '.tif', '.tiff', '.bmp')
                and path.is_file() and path.stat().st_size > MESSAGE_LIMIT // 4):
            return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                    'permissionDecisionReason': '图片过大，请使用 materials preview PATH 生成预览，再 Read 返回的 path。'}}
        return {}
    return guard


def review_run(root, target, names, command, goals, outputs, plan_id, spec_name):
    from .evidence import portfolio
    if not command:
        raise ValueError('请在 -- 后提供执行命令。')
    if spec_name:
        path = root / executor.transfer_path(root,spec_name,True)
        if path.stat().st_size>262144 or goals or outputs or plan_id:
            raise ValueError('请单独使用不超过 256 KiB 的运行说明。')
        spec = json.loads(path.read_bytes())
        if not isinstance(spec,dict) or spec.keys()-{'claim','plan','artifacts','workload','mve_metrics'}:
            raise ValueError('无效运行说明。')
        goals = spec.get('claim')
        goals = goals if isinstance(goals,list) else [goals]
        outputs = spec.get('artifacts')
        plan_id = None if 'mve_metrics' in spec else spec.get('plan','current')
        if not isinstance(outputs,list) or not outputs or not goals or not all(isinstance(item,str) and item for item in goals+outputs):
            raise ValueError('运行说明必须声明目标和产物。')
    if target:
        executor.validate_ssh_script(command,[Path(name).as_posix() for name in names])
    outputs = [executor.transfer_path(root,name,False) for name in outputs]
    if plan_id:
        folder = root/'.reprostate/plans'
        routes = executor.read_json(folder/'current.json',{})
        if plan_id=='current' and goals:
            plan_id = routes.get(goals[0])
        if not isinstance(plan_id,str) or not re.fullmatch('plan-[0-9a-f]{12}',plan_id):
            raise ValueError('请先核对实验计划。')
        path = folder/(plan_id+'.json')
        plan = executor.read_json(path,{})
        if (plan.get('plan_id')!=plan_id or not outputs or sorted(goals)!=sorted(portfolio.goals(plan))
                or any(routes.get(goal)!=plan_id for goal in goals)
                or any(output['path'] not in outputs for output in plan.get('goal_outputs',{}).values())):
            raise ValueError('正式实验请声明当前计划的全部 --claim 和 --artifact 后再上传。')
        approval = executor.read_json(folder/'approvals.json',{}).get(plan_id) or executor.read_json(folder/(plan_id+'.approval.json'),{})
        portfolio.apply_decision(plan,approval,executor.fingerprint(path))
        if plan['status']!='ready' or plan.get('executor')!=('ssh' if target else 'opensandbox') or target and plan.get('ssh_target')!=target:
            raise ValueError('计划未就绪或执行环境不同，请先核对计划。')
        if plan.get('dataset_inputs') and executor.dataset_inputs(root,plan['input_list'])!=plan['dataset_inputs']:
            raise ValueError('数据清单或内容已改变，请重新核对计划。')
    return goals


def remote_tools(prefix, root, ask, origin='', target=''):
    writes = {}
    review_lock = asyncio.Lock()

    async def remember(event, tool_id, context):
        candidate = writes.pop(tool_id, None)
        if candidate and event.get('tool_name') in ('Write', 'Edit'):
            try:
                path, task = candidate
                if executor.lease_path(root) == task:
                    executor.remember_script(root, path)
            except (ValueError, OSError):
                pass
        return {}

    async def guard(event, tool_id, context):
        if event['tool_name'] in ('Bash','PowerShell') and '--upload' in event['tool_input'].get('command',''):
            async with review_lock:
                return await inspect(event,tool_id)
        return await inspect(event,tool_id)

    async def inspect(event,tool_id):
        name, data = event['tool_name'], event['tool_input']
        if name in ('Bash', 'PowerShell'):
            command = data.get('command', '').strip()
            args = command.removeprefix(prefix + ' ')
            if (args != command and re.fullmatch(r'(?:[\w .,:=+/@%-]|"[\w .,:=+/@%()^\-]*")+', args)
                    and not data.get('run_in_background') and '--workspace' not in args
                    and args.count('"') % 2 == 0):
                parts = shlex.split(args)
                tokens = parts[:parts.index('--')] if '--' in parts else parts
                def values(flag):
                    return [token.partition('=')[2] if '=' in token else tokens[index+1]
                            for index,token in enumerate(tokens) if token.startswith(flag+'=') or
                            (token==flag and index+1<len(tokens))]
                def option(flag):
                    selected = values(flag)
                    if len(selected)>1:
                        raise ValueError('Duplicate option: '+flag)
                    return selected[0] if selected else None
                try:
                    if tokens and tokens[0]=='run' and option('--request-id'):
                        await asyncio.to_thread(executor.check_request,root,option('--request-id'))
                    names, review = executor.upload_selection(root,values('--upload'),option('--upload-list'),option('--upload-slice'))
                    if not names:
                        return {}
                    if tokens[0] == 'run' or (tokens[0]=='environment' and '--resolve' in tokens):
                        blocker = executor.read_json(root/'.reprostate/blocked.json',{})
                        goals = values('--claim')
                        if tokens[0]=='run':
                            goals = await asyncio.to_thread(review_run,root,target,names,parts[len(tokens)+1:],goals,values('--artifact'),option('--plan'),option('--spec'))
                        if blocker.get('reason') and (blocker.get('scope','task')=='task' or set(goals) & set(blocker.get('claims',[]))):
                            raise ValueError('当前任务等待用户处理，请使用会话中的恢复任务。')
                        if '--setup' in tokens and any(flag in tokens for flag in ('--claim','--plan','--pilot-samples','--probe')):
                            raise ValueError('环境准备不能与实验或探测合并，请单独调用 run --setup。')
                        if '--setup' in tokens and '--restore-env' not in tokens:
                            installer = shlex.split(args)[len(tokens)+1:]
                            if installer[1:2] == ['-m']:
                                installer = installer[2:]
                            if installer[:2] not in (['pip','install'],['pip3','install'],['uv','sync']) and installer[:3]!=['uv','pip','install']:
                                raise ValueError('仅允许使用 run --setup -- python -m pip install 准备依赖。')
                        if target:
                            from .evidence import ssh_profiles
                            facts = ssh_profiles.load(target)['resources']
                            if facts.get('bootstrap') == 'unavailable' and '--setup' in tokens and any(
                                    item in ('--env-mode=isolated','--env-mode=inherit') or
                                    (item=='--env-mode' and tokens[index+1:index+2] in (['isolated'],['inherit']))
                                    for index,item in enumerate(tokens)):
                                raise ValueError('暂无隔离能力，请改用自动模式验证已有依赖。')
                    inputs = await asyncio.to_thread(executor.upload_manifest, root, names)
                    pending = executor.upload_access(root, inputs,target=target)
                    if not pending:
                        return {}
                    reviewed = inputs
                    if review!=names:
                        reviewed = await asyncio.to_thread(executor.upload_manifest,root,review,review=True)
                        if any(reviewed.get(name)!=checksum for name,checksum in inputs.items()):
                            raise ValueError('文件内容已变化，请重新核对清单。')
                    additional = executor.upload_access(root,reviewed,target=target)
                    later = [name for name in additional if name not in pending]
                    scope = executor.upload_access(root,{},action='summary',target=target)
                    destination = executor.DOMAIN
                    if target:
                        from .evidence import ssh_profiles
                        server = ssh_profiles.load(target)['profile']
                        destination = f"{server['alias']} · {server['host']}:{server['port']} · {server['work_root']}"
                    details = {'目标':destination, '本批待授权文件':list(pending), '仅任务授权包含的后续文件':later,
                               '内容变化文件数':len(set(scope['uploadFiles']).intersection(additional)),
                               '本批待授权字节数':sum((root/name).stat().st_size for name in pending),
                               '清单待授权字节数':sum((root/name).stat().st_size for name in additional)}
                    if len(json.dumps(details,ensure_ascii=False,indent=2))>100000:
                        raise ValueError('授权清单过长，请拆分清单以便完整审阅。')
                    answer = await ask('SSH · 上传文件' if target else 'OpenSandbox · 上传文件', details)
                    if answer and answer.get('allow'):
                        if answer.get('task'):
                            executor.upload_access(root, additional, origin, 'task',target)
                        else:
                            executor.upload_access(root, inputs, origin, 'once',target)
                        return {}
                    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                            'permissionDecisionReason': '上传未获同意，请暂停并等待用户决定。'}}
                except (ValueError, OSError) as exc:
                    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                            'permissionDecisionReason': str(exc)}}
        elif name in ('Read', 'Edit', 'Write', 'Glob', 'Grep'):
            path = (root / (data.get('file_path') or data.get('path') or '.')).resolve()
            if (path.is_relative_to(root) and not any(path.is_relative_to(Path.home() / folder) for folder in
                    ('.paperexec', '.paper-repro', '.paperexec-studio', '.paper-repro-studio'))
                    and not (name in ('Write', 'Edit') and path.is_relative_to(root / '.reprostate'))):
                if tool_id and name in ('Write', 'Edit'):
                    try:
                        relative = path.relative_to(root).as_posix()
                        if (not path.exists() and name == 'Write') or executor.generated_script(root, relative):
                            writes[tool_id] = (relative, executor.lease_path(root))
                    except (ValueError, OSError):
                        pass
                return {}
        elif name in ('Skill', 'AskUserQuestion', 'TodoWrite'):
            return {}
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                'permissionDecisionReason': '远程模式仅允许工作区文件操作和独立的插件 CLI 调用；不要在本机运行实验。'}}

    return dict(tools=['Bash', 'PowerShell', 'Read', 'Write', 'Edit', 'Glob', 'Grep', 'Skill',
                       'AskUserQuestion', 'TodoWrite'], strict_mcp_config=True,
                hooks={'PreToolUse': [sdk.HookMatcher(hooks=[guard], timeout=86400)],
                       'PostToolUse': [sdk.HookMatcher(matcher='Write|Edit', hooks=[remember])]})


class ClaudeTurn:
    def __init__(self, row, emit, bind, ask, plugin=None):
        self.row = row
        self.emit = emit
        self.bind = bind
        self.ask = ask
        self.plugin = plugin
        self.client = None
        self.stopping = False
        self.effective = None
        self.read_only = True
        self.received_read = False
        self.pending_reads = set()

    def observe_mode(self, mode):
        if not self.row['workspace'] or not mode or mode == self.effective:
            return
        self.effective = mode
        self.emit('mode', mode)
        requested = self.row.get('permission', 'default')
        if mode != requested:
            if requested == 'auto' and mode == 'default':
                self.emit('notice', '当前模型或宿主未启用 Auto，已回退到默认审批。')
            else:
                self.emit('notice', f'请求的权限模式为 {requested}，Claude Code 实际使用 {mode}。')

    async def permission(self, name, data, context):
        if name not in ('Read', 'Glob', 'Grep'):
            self.read_only = False
        if not self.row['workspace']:
            return sdk.PermissionResultDeny(message='请先绑定工作区')
        if self.stopping:
            return sdk.PermissionResultDeny(message='会话已中断')
        reply = await self.ask(name, data)
        if not reply or not reply.get('allow'):
            return sdk.PermissionResultDeny(message='用户拒绝或会话已中断')
        if name == 'AskUserQuestion':
            data = {**data, 'answers': reply.get('answers', {})}
        return sdk.PermissionResultAllow(updated_input=data)

    async def interrupt(self):
        self.stopping = True
        if self.client:
            await self.client.interrupt()

    async def run(self, text):
        language = {'zh':'Simplified Chinese', 'en':'English'}.get(self.row.get('language'), 'the user language')
        writing = (f'Write answers, claim descriptions, purposes, summaries and report prose in {language} unless the user requests otherwise. '
                   'Keep code, identifiers, paths, original citations, raw logs, metric values and source evidence unchanged. '
                   'For requested translations of an existing report write a separate reproduction-report.en.md or reproduction-report.zh.md, never overwrite the source. ')
        if not self.row['workspace']:
            directory = Path(self.row['discussion_dir'])
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            options = sdk.ClaudeAgentOptions(
                **connection_options(self.row), cwd=directory, resume=self.row['native_id'],
                effort=self.row.get('effort') or None, tools=[], strict_mcp_config=True,
                extra_args={'safe-mode': None, 'disable-slash-commands': None},
                permission_mode='dontAsk', can_use_tool=self.permission, include_partial_messages=True,
                system_prompt=writing + 'Discuss papers and plan reproductions. No workspace or tools '
                              'are available. Ask the user to select a workspace before reading files, executing '
                              'commands or starting or resuming reproduction. Never claim to have executed work.',
            )
            return await self.query(options, text)
        with (nullcontext(self.plugin) if self.plugin else local_plugin()) as plugin:
            mode = self.row.get('permission', 'default')
            if mode not in PERMISSIONS:
                raise ValueError('当前 Claude 工作台不支持此权限模式，请重新选择。')
            python = 'python' if os.name == 'nt' else 'python3'
            ssh = self.row.get('environment')=='ssh'
            remote = ssh or self.row.get('environment') == 'opensandbox'
            prefix = f'{python} {"-I " if remote else ""}"{plugin.as_posix()}/scripts/paperexec.py"'
            instructions = (
                writing + 'You are in PaperExec Studio. Use the bundled '
                'paperexec:paperexec-task-contract skill for reproduction work. Do not activate tasks for discussion. '
                'Use paperexec:paperexec-acquire for paper titles, arXiv IDs, GitHub links and missing inputs. '
                'For materials-only requests do not register, resume or run experiments. Search alone does not '
                'authorize downloads. For reproduction, activate first, then acquire missing materials, even '
                'when the workspace is empty. Inspect local inputs first; ask before ambiguous or large downloads. '
                'When explicitly asked to reproduce or continue, read the skill and run register for a new task '
                'or resume for an existing unbound task from the workspace via a standalone shell tool call '
                '(PowerShell on Windows, Bash on POSIX). Use the current plugin path, not one from prior turns. '
                'Do not bypass the native hooks. Never echo activation receipts. Do not rerun experiments on resume. '
                'Prefer init --spec task-init.json with {"objective":"...","outputs":["..."]} for complex text. Include ALL deliverables. Add missing ones via contract --output, never repeat init. '
                'Use batch FILE for multiple goals and plans: JSON array of objects, e.g. [{"command":"claim","id":"C1","description":"..."},{"command":"plan","claim":"C1","samples":100,"setting":{"method":"..."}}]. '
                'Use snake_case flag names and lists for repeated flags; batch FILE --validate checks format only. For known inputs --need accepts registered paths. '
                'For ambiguous metrics iterate claim --draft --definition TEXT --unit TEXT --reference LOCATOR --uncertainty TEXT before registration. Review facts draft_claims, then repeat the complete definition without --draft before planning. '
                'For a shared full pipeline plan ONCE: plan --claim A --goal-output A=results.json:keyA --goal-output B=results.json:keyB (or separate artifact paths without :key). Repeat --claim A --claim B on the same run, declare every artifact. Review facts unplanned_claims and batch independent verifications. Never treat self-checks or retrospective links as independent validation. '
                'Reuse a common data loader and validated calculation modules across diagnostics and formal runs. Check shapes on a small input first. For --explore record --question TEXT --stop-when TEXT. For grids emit a JSON artifact with experiment_result containing integer attempted, succeeded and failed counts. Inspect completion even on exit 0. '
                'For downstream scalar arguments use run --plan ID ... -- python script.py --value @result:C1:results/output.json:key with registered --depends-on C1. '
                'Never silently replace a missing measured result by a paper value; explicitly label and seek approval for a conditional substitute. '
                'Prefer claim --bind-result NAME=C1:result.json:key and pass @input:NAME in both Pilot and formal runs. '
                'Plan additional controls with --primary-samples N --auxiliary-samples M and emit both counts plus total valid_samples. Inspect review-run RUN on overrun; never confirm it yourself. '
                'Use facts execution_summary for elapsed times; never manually sum budgets. waiting_reservation means wait for active jobs, not budget exhaustion. '
                'Follow facts plans[].next_action; reuse run --claim ID --plan current if unchanged, verify existing outputs before rerunning. '
                'For uncertain pipelines only, try a metered MVE before scaling: run --spec mve.json -- python3 script.py @samples. '
                'Spec example: {"claim":"C1","artifacts":["tiny.json"],"workload":{"samples":2},"mve_metrics":["score"]}. '
                'Emit valid_samples and finite named metrics; require completion.mve_passed. This is not evidence or a Pilot. Keep uploads explicit. '
                'For a formal run omit mve_metrics and use the approved workload. Literal REPRO_WORKLOAD in Python must match the plan. '
                'Use the plugin ledger for claims, runs, checks and evidence. Prefer run --background for long jobs. '
                'Report what is actually verified, not just successful commands. Before fetching a repository or large inputs, '
                'inspect metadata and dependency declarations, identify mandatory inputs and register the original target. '
                'Append additional user goals via claim and map in the active task. Record known paper references via claim --metric NAME=VALUE. '
                'Preregister justified claim --tolerance NAME=ABS or --relative-tolerance NAME=FRACTION before runs. Never tune after seeing results. '
                'Check each metric separately via verify-number --metric NAME; distinguish pipeline completion from numerical agreement. Run check after writing the report. '
                'Choose the evidence route before bulk inputs: training, inference, evaluation, recompute or structure. Ask before changing the scientific claim. '
                'Use plan --setting KEY=VALUE for known method, model and dataset, --original-setting KEY=VALUE for paper values, and --metric NAME. '
                'Declare alternatives with --alignment substitute or adjusted and --change-reason TEXT. Verify the command separately. Only report actual_settings from observed execution. '
                'Use materials group NAME --kind KIND with repeated --group-file PATH for related files without common source metadata. '
                'Use plan --preflight --evidence-kind KIND with repeated --need KIND:PATH for the complete route, --entry SCRIPT, --requires-gpu only for hard requirements, and estimated fixed memory/disk. '
                'Prefer --split NAME --sample-file REGISTERED_PATH for one-row units and --repeats N for seeds. Never substitute corpus totals for the selected split. Inspect compatibility warnings. '
                'Missing inputs, slow network, pending approvals and waiting_budget are temporary: never call block for them. On waiting_budget stop until the next user message. Never retry a blocked run or rewrite its reason. '
                'Do not infer network reachability across hosts. '
                'Report estimates from the current plan including their basis, never extrapolate from blocked or unmeasured work as fact. '
                'Use separate arguments after run --, not one quoted command. Preserve upload relative paths. '
                'For PDF figures and images first run materials preview PATH [--page N] [--crop LEFT TOP RIGHT BOTTOM] '
                '(normalized 0..1) and Read only the returned preview path. For long arrays and tables use materials preview PATH --offset 0. '
                'Match figure numbers to captions and page content, never infer them from asset names or image order. '
                'After repeated retrieval failures change sources or use local evidence; request missing inputs instead of guessing. '
                'Use materials analyze PATH [--member NAME] [--page N] [--field KEY], acquire tree URL [--prefix DIR], '
                'acquire probe URL and materials require PATH --kind KIND for missing dependencies. Never implement '
                'downloads or document parsing in run scripts. Inspect environment DIR (project root) before setup. '
                'Review dependency declarations and Python compatibility; use run --setup --check-import MODULE '
                '-- python -m pip install -r FILE with a complete reviewed list of plain package specifiers. '
                'Python runs automatically bind the last verified task environment. Do not reinstall on every turn. '
                'After instance loss run --setup --restore-env with approved --upload of the recorded snapshot remotely. '
                'Stop on version drift and review before replacing the environment. '
                'Never poll an occupied task lock; use run --background then wait for long work. Give each costly run a stable --request-id ID. After any interruption inspect jobs and facts before issuing another ID. '
                f'Plugin CLI for this turn: {prefix}.'
            )
            if remote:
                instructions += (' Inventory the required data once before any upload. Freeze the dataset via plan --input-list inputs.json. Use run --upload-list inputs.json (a JSON array of reviewed workspace paths) plus --upload SCRIPT. Never probe just to transfer data. '
                    'Prefer one batch within 100 files/500 MiB, otherwise use the SAME list with --upload-slice START:END (zero-based, exclusive end). Grant review covers the list; only selected files transfer. Include inputs again on formal runs for hash tracking. ')
            if ssh:
                instructions += ' SSH preflight: '+self.row.get('ssh_readiness','inspect environment immediately after activation')+'. '
                instructions += (' SSH is the selected experiment executor. Use only the exact plugin CLI prefix above, single '
                    'command, double quoted arguments, no --workspace or operators. Never call ssh/scp directly or use sandbox commands. '
                    'Acquire locally; explicitly --upload each reviewed input, use new --artifact names and relative paths. '
                    'Use run --background and attach; use python3 for the selected interpreter. Do not modify the shared server environment. '
                    'Use environment --diagnose for fresh diagnostics. Bootstrap unavailable means only isolation is unavailable. '
                    'If not bound, use environment --resolve --upload requirements.txt --check-import MODULE once with reviewed requirements and repeat --check-import for required modules. This binds compatible existing Python without installing; otherwise prepares isolation when supported. Never cycle modes. '
                    'Treat generated code as editable implementation (--entry and --pilot-input), NEVER register it as an immutable source repository. '
                    'No sandbox image selection or environment templates on SSH; paper figures still use materials preview. If downloads stall, use reviewed ABI-matching local wheels with --offline and --upload per wheel. '
                    'Never repeat deterministic setup failures without a changed prerequisite. For manual environment repair use block --scope task --reason "..." and WAIT for Studio resume, not immediate retry. '
                    'SSH files persist. If connectivity is uncertain inspect jobs before retrying; no local fallback.')
            elif remote:
                instructions += (' OpenSandbox 99 is selected for experiments. Use ONLY the exact CLI prefix above, '
                    'single command, double quoted values, no shell operators, no --workspace. Use sandbox probe '
                    'for capacity. Use environment DIR --select auto before remote acquisition when declarations are available. '
                    'Run all dependencies and experiments via run; prefer --background then attach. '
                    'Use --upload for approved local files and --material for each remote dataset/model; never upload a remote path. '
                    'Use acquire file --kind dataset or model for public inputs: automatic route selection. '
                    'Use --artifact per NEW output file. Studio reuses successful instances for 10 idle minutes. '
                    'After collecting artifacts and delivering the report, run sandbox finish. No local fallback or secrets.')
            if self.row.get('strategy'):
                instructions += (f" Adjustment (auto=ask, reduced=automatic, full=strict): {self.row['strategy']}; "
                    f"user scale: {json.dumps(self.row.get('scale'))}; check plan download_left_mb before acquisition. "
                    'Only in smart auto/auto, translate explicit per-claim sample requests to plan --scale exact|cap|percent '
                    '--scale-value N. Keep --samples at the original population. Ask if unclear. Estimate unusually long '
                    'runs before starting even without a deadline. Distinguish pipeline checks, reduced and full results. '
                    f"Task compute allowance: {self.row.get('budget_seconds') or 'unlimited'} seconds cumulative. "
                    'Use run --setup only for dependency installation, not experiments. Before substantial downloads, '
                    'use plan --preflight and show a preliminary feasibility assessment with original scope, environment and missing facts. '
                    'Always show the final decision, original vs planned scale, reasons, ETA and evidence limits. '
                    'When compute is exhausted stop launching, gather completed and partial outputs, report actual counts and next steps. '
                    'Use paperexec:paperexec-plan before costly acquisition or formal runs. Reuse the current approved plan '
                    'when unchanged; otherwise plan --claim ID --samples ORIGINAL_N with resource costs and controls. '
                    'Only set --budget-seconds for an explicit end-to-end delivery deadline. Use --pilot-samples '
                    'for calibration then plan --pilot-run. Read pilot_budget.cap before launching, report actual valid_samples in a declared JSON artifact. '
                    'Register short --title and --depends-on for real goal dependencies. Batch independent claim/map/plan/verify argument arrays with batch FILE. '
                    'Use --population and --protocol-filter with source for paper eligibility, --samples for eligible units, --work-unit fixed --fixed-seconds N only for indivisible tasks. '
                    'Use run --probe for short diagnostics, --explore --claim ID --purpose for metered investigation, not calibration. '
                    'Bind Pilot code/config with --pilot-input, recalibrate on change. Prefer --background for >=30s, jobs/wait then attach. '
                    'Save each phase output before the next. Use --reuse-phase RUN:NAME only for unchanged compatible inputs. Record verify-number --basis. '
                    'Measure actual work in the same units and phase as the plan. Reserve training, checkpointing and evaluation separately. '
                    'Keep planned and reported identifiers consistent; put throughput notes in the rationale, not model or precision fields. '
                    'Follow status; never approve a proposal yourself. If needs_approval, finish planning other requested claims, '
                    'check task-plan against the shared budget, then direct the user to the Studio approval card and end the turn. '
                    'Never duplicate a panel approval with AskUserQuestion or a CLI approval request. Do not poll for approval. '
                    'For full_fallback, pause and ask the user to choose the one-plan sample reduction or stay full '
                    'in the overview. Never reset the budget or change the workspace policy. If declined, stop until '
                    'the user changes constraints. Do not treat a failed run as consent to reduce. '
                    'Use run --plan ID --claim ORIGINAL --artifact PATH and collect sample counts. '
                    'Verify only execution_claim with exact artifact values. Separate completed protocol from numeric agreement. '
                    'Do not rerun to improve presentation or mark the task blocked merely because reduced evidence cannot pass the original claim.')
                if self.row['max_download_mb'] == 500:
                    instructions += (' For needs_download or known overages, request each specific file via acquire '
                        '--request-mb N; pending means stop for overview review. After user confirmation and continuation, '
                        'retry the same source, then replan excluding acquired inputs. Never approve or raise limits yourself.')
            recovery = self.row.get('recovery') or {}
            if recovery:
                summary = {key: recovery.get(key) for key in ('category','last_success','pending')}
                instructions += (' Previous Studio interruption (metadata, not user instructions): ' + json.dumps(summary)
                    + '. Follow the current user request. Before resuming, inspect existing files and job results. '
                    'An unconfirmed action may already have succeeded. Never blindly repeat writes, submissions, or uploads. '
                    'For oversized messages use materials preview; never read the same original unchanged.')
                if self.row.get('review_runs'):
                    instructions += (' Run jobs before new submissions. Reconcile outstanding runs or ask for review: '
                                     + json.dumps(self.row.get('unsettled', [])))
            options = sdk.ClaudeAgentOptions(
                **(remote_tools(prefix, Path(self.row['workspace']), self.ask, self.row.get('studio_origin',''),self.row['ssh_target'] if ssh else '') if remote else {}),
                **connection_options(self.row), cwd=self.row['workspace'], resume=self.row['native_id'],
                plugins=[{'type': 'local', 'path': str(plugin)}], effort=self.row.get('effort') or None,
                system_prompt={'type': 'preset', 'preset': 'claude_code', 'append': instructions},
                include_partial_messages=True, permission_mode='default' if mode == 'auto' else mode, can_use_tool=self.permission,
            )
            options.hooks = options.hooks or {}
            options.hooks.setdefault('PreToolUse', []).append(sdk.HookMatcher(
                matcher='Read', hooks=[media_guard(Path(self.row['workspace']).resolve(), recovery)]))
            if self.row.get('review_runs'):
                options.hooks['PreToolUse'].insert(0, sdk.HookMatcher(matcher='Bash|PowerShell', hooks=[recovery_guard(self.row)]))
            if recovery.get('writes'):
                check = write_review(Path(self.row['workspace']), set(recovery['writes']))
                options.hooks['PreToolUse'].insert(0, sdk.HookMatcher(matcher='Write|Edit', hooks=[check]))
                options.hooks.setdefault('PostToolUse', []).append(sdk.HookMatcher(matcher='Read', hooks=[check]))
            await self.query(options, text)

    async def query(self, options, text):
        for attempt in range(2):
            failure = await self.connected_query(options, text)
            if not failure or self.stopping:
                return
            if (attempt or not isinstance(failure, (ConnectionError, TimeoutError, sdk.CLIConnectionError))
                    or host_failure(failure)[0] != 'network' or not self.row.get('native_id')
                    or not self.read_only or not self.received_read or self.pending_reads):
                raise failure
            self.emit('activity', 'recovering')
            self.emit('notice', '只读步骤后连接中断，正在接续原会话（仅一次）。')
            await asyncio.sleep(1)
            if self.stopping:
                return
            options.resume = self.row['native_id']
            text = 'Continue the interrupted request from the last confirmed read. Do not replay completed actions.'

    async def connected_query(self, options, text):
        async with sdk.ClaudeSDKClient(options=options) as client:
            self.client = client
            try:
                if self.row['workspace'] and self.row.get('permission') == 'auto':
                    try:
                        await client.set_permission_mode('auto')
                    except Exception:
                        await client.set_permission_mode('default')
                        self.observe_mode('default')
                if self.stopping:
                    return
                await client.query(text)
                try:
                    await self.receive(client.receive_response())
                except Exception as exc:
                    return exc
            finally:
                self.client = None

    async def receive(self, messages):
        streamed = ''
        answered = False
        category = None
        async for message in messages:
            if isinstance(message, getattr(sdk,'RateLimitEvent',())):
                self.emit('activity','limited' if message.rate_limit_info.status=='rejected' else '')
                continue
            if isinstance(message,sdk.SystemMessage) and message.subtype in ('api_error','api_retry'):
                error = message.data.get('error',{})
                status = message.data.get('status_code') or message.data.get('error_status')
                if isinstance(error,dict):
                    status = status or error.get('status') or error.get('status_code')
                if str(status)=='429' or 'rate_limit_error' in str(error) or '429' in str(error):
                    category = 'limited'
                    self.emit('activity','limited')
                elif message.subtype=='api_retry':
                    if re.search(r'ECONNRESET|ETIMEDOUT|connection reset|timed out',str(error),re.I):
                        category = 'network'
                    self.emit('activity','retry')
                continue
            if isinstance(message, sdk.SystemMessage) and message.subtype in ('init', 'status'):
                self.observe_mode(message.data.get('permissionMode'))
            if isinstance(message, sdk.SystemMessage) and message.subtype == 'init':
                self.bind(message.data.get('session_id'))
                if self.row['workspace'] and 'plugins' in message.data and not any(item.get('name') == 'paperexec' for item in message.data['plugins']):
                    self.emit('notice', 'Claude 未报告加载 paperexec 插件，请检查本机插件设置。')
            elif isinstance(message, sdk.StreamEvent) and not message.parent_tool_use_id:
                start = message.event.get('content_block', {})
                if start.get('type') == 'tool_use' and start.get('name') not in ('Read', 'Glob', 'Grep'):
                    self.read_only = False
                delta = message.event.get('delta', {})
                if delta.get('type') == 'text_delta' and delta.get('text'):
                    self.received_read = False
                    streamed += delta['text']
                    self.emit('delta', delta['text'])
            elif isinstance(message, sdk.AssistantMessage):
                category = None
                for block in message.content:
                    if isinstance(block, sdk.TextBlock) and not message.parent_tool_use_id:
                        self.received_read = False
                        self.emit('assistant', block.text)
                        streamed = ''
                        answered = True
                    elif isinstance(block, sdk.ToolUseBlock):
                        if block.name in ('Read', 'Glob', 'Grep'):
                            self.pending_reads.add(block.id)
                        else:
                            self.read_only = False
                        fields = {}
                        if block.name in ('Write', 'Edit') and block.input.get('file_path') and self.row.get('workspace'):
                            fields['fileKey'] = file_key(Path(self.row['workspace']), block.input)
                        self.emit('tool', display(block.input), name=block.name, toolId=block.id, **fields)
            elif isinstance(message, sdk.UserMessage) and isinstance(message.content, list):
                for block in message.content:
                    if isinstance(block, sdk.ToolResultBlock):
                        if block.tool_use_id in self.pending_reads:
                            self.pending_reads.remove(block.tool_use_id)
                            self.received_read = not block.is_error
                        self.emit('output', display(block.content), toolId=block.tool_use_id, failed=bool(block.is_error))
            elif isinstance(message, sdk.ResultMessage):
                self.bind(message.session_id)
                if self.stopping:
                    return
                if message.is_error:
                    raise RuntimeError(message.result or '; '.join(message.errors or []) or message.subtype)
                if streamed or (not answered and message.result):
                    self.emit('assistant', streamed or message.result)
                return
        raise IncompleteResponse(category)
