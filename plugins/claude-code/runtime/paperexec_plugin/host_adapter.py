"""Public CLI adapters, independent of benchmark settings and scientific policy."""
from __future__ import annotations
import json


def recovery_command(primary, host, prompt, max_model_turns):
    command = list(primary)
    if host == 'claude-code':
        positions = [i for i, arg in enumerate(command) if arg in {'-p', '--print'}]
        if len(positions) != 1 or positions[0]+1 >= len(command):
            raise ValueError('Expected Claude print command with an explicit prompt')
        command[positions[0]+1] = prompt
        if any(arg in {'--resume', '-r', '--continue', '-c'} for arg in command[1:]):
            raise ValueError('Recovery requires a fresh session, not a resume command')
        if '--max-turns' in command:
            i = command.index('--max-turns')
            command[i+1] = str(min(int(command[i+1]), max_model_turns))
        else:
            command += ['--max-turns', str(max_model_turns)]
    elif host == 'codex':
        if len(command) < 4 or command[1] != 'exec' or command[2] == 'resume':
            raise ValueError('Expected Codex exec command with prompt as final argument')
        command[-1] = prompt
        # Codex does not expose Claude's max-turns interface. The portable
        # transport independently enforces max_upstream_attempts and deadline.
    else:
        raise ValueError('Unsupported native host')
    return command


def native_command(host, model, prompt, base_url, extra_args=()):
    """Optional standalone launcher; permissions come from caller's extra_args."""
    if host == 'claude-code':
        return (['claude','-p',prompt,'--model',model,'--output-format','stream-json','--verbose',*extra_args],
                {'ANTHROPIC_BASE_URL':base_url, 'ANTHROPIC_AUTH_TOKEN':'local-paperexec-proxy',
                 **{'ANTHROPIC_DEFAULT_'+name+'_MODEL':model for name in ['HAIKU','SONNET','OPUS']}})
    if host != 'codex':
        raise ValueError('Unsupported native host')
    settings = {'model_provider':'paperexec','model_providers.paperexec.name':'PaperExec transport',
                'model_providers.paperexec.base_url':base_url+'/v1',
                'model_providers.paperexec.wire_api':'responses','model_providers.paperexec.env_key':'OPENAI_API_KEY'}
    command = ['codex','exec','--json','--model',model,*extra_args]
    for key,value in settings.items():
        command += ['-c',key+'='+json.dumps(value)]
    return command+[prompt], {'OPENAI_API_KEY':'local-paperexec-proxy'}
