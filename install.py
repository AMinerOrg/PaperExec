"""Install the checked-out PaperExec plugin; no downloads or model calls here."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
ZCODE = ROOT / 'plugins/zcode'
PLUGIN = 'paperexec@paperexec'


def write_config(path, config):
    data = config if isinstance(config, bytes) else (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            if path.exists() and hasattr(os, 'fchmod'):
                os.fchmod(output.fileno(), stat.S_IMODE(path.stat().st_mode))
            output.write(data)
            output.close()
            os.replace(temporary, path)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)
    return data


def linked(path):
    if path.is_symlink():
        return True
    if os.name == 'nt':
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except FileNotFoundError:
            pass
    return False


def link_skill(source, target):
    if os.name == 'nt':
        from _winapi import CreateJunction
        CreateJunction(str(source), str(target))
    else:
        target.symlink_to(source, target_is_directory=True)


def unlink_skill(target):
    if target.is_symlink():
        target.unlink()
    else:
        target.rmdir()


def host_cli(name):
    if os.name != 'nt':
        return [name]
    native = shutil.which(name + '.exe')
    if native:
        return [native]
    shim = shutil.which(name + '.cmd')
    if shim:
        package = {'claude': '@anthropic-ai/claude-code', 'codex': '@openai/codex'}[name]
        folder = Path(shim).parent / 'node_modules' / package
        manifest = folder / 'package.json'
        if manifest.is_file():
            bins = json.loads(manifest.read_text(encoding='utf-8')).get('bin', {})
            entry = bins.get(name) if isinstance(bins, dict) else bins
            if isinstance(entry, str) and (folder / entry).is_file():
                binary = folder / entry
                if binary.suffix.lower() == '.exe':
                    return [str(binary)]
                node = shutil.which('node.exe')
                if node and binary.suffix.lower() in {'.js', '.cjs', '.mjs'}:
                    return [node, str(binary)]
    raise ValueError(f'{name} not found. Install the native CLI or its official global npm package, then reopen PowerShell.')


def zcode_workspace(workspace, remove):
    workspace = Path(workspace).expanduser().resolve(strict=True)
    if not workspace.is_dir() or workspace.is_relative_to(ROOT):
        raise ValueError('Choose a paper workspace, not the plugin checkout.')
    settings = workspace / '.zcode'
    skills = settings / 'skills'
    primary, alternate = settings / 'config.json', workspace / 'zcode.json'
    if any(linked(path) for path in (settings, skills, primary, alternate)):
        raise ValueError('Refusing to edit linked ZCode configuration paths.')
    if primary.exists() and alternate.exists():
        raise ValueError('Both ZCode workspace configurations exist. Use the plugin marketplace instead.')
    path = alternate if alternate.exists() else primary
    config = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    before = json.dumps(config)
    if not isinstance(config, dict) or not isinstance(config.get('hooks', {}), dict):
        raise ValueError('Unsupported ZCode config; no files changed.')
    hooks = config.get('hooks', {})
    if not remove and hooks.get('enabled', not bool(hooks.get('events'))) is not True:
        raise ValueError('Workspace hooks are disabled. Review them in ZCode before enabling.')
    events = hooks.get('events', {})
    if not isinstance(events, dict):
        raise ValueError('Expected hooks.events to be an object.')
    sources = sorted(path.parent for path in (ZCODE / 'skills').glob('paperexec-*/SKILL.md'))
    if not remove and any(skills.glob('zscience-task-contract')):
        raise ValueError('Uninstall the previous ZCode workspace plugin from its original checkout before installing PaperExec.')
    for source in sources:
        target = skills / source.name
        if not remove and (target.exists() or linked(target)) and not (
                linked(target) and target.resolve() == source):
            raise ValueError(f'Skill already exists: {target}. No files changed.')
    groups = json.loads((ZCODE / 'hooks/hooks.json').read_text())['hooks']
    for name, (group,) in groups.items():
        group['hooks'][0]['args'][0] = str(ZCODE / 'hooks/paperexec_hook.py')
        if os.name == 'nt':
            group['hooks'][0]['command'] = sys.executable
        existing = events.get(name, [])
        if not isinstance(existing, list):
            raise ValueError(f'Expected hooks.events.{name} to be an array.')
        def this_hook(entry):
            if entry == group:
                return True
            if os.name != 'nt' or not isinstance(entry, dict) or set(entry) != {'hooks'}:
                return False
            hooks_list = entry['hooks']
            return (isinstance(hooks_list, list) and len(hooks_list) == 1 and isinstance(hooks_list[0], dict)
                    and {**hooks_list[0], 'command': sys.executable} == group['hooks'][0])
        if remove and any(map(this_hook, existing)):
            existing[:] = [entry for entry in existing if not this_hook(entry)]
            if not existing:
                del events[name]
        elif not remove and group not in existing:
            events[name] = [entry for entry in existing if not this_hook(entry)] + [group]
    if not remove:
        config['hooks'] = {**hooks, 'enabled': True, 'events': events}
        skills.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for source in sources:
            target = skills / source.name
            if remove and linked(target) and target.resolve() == source:
                unlink_skill(target)
            elif not remove and not linked(target):
                link_skill(source, target)
                created.append(target)
        if json.dumps(config) != before:
            write_config(path, config)
    except OSError:
        for target in created:
            unlink_skill(target)
        raise
    print('Removed this checkout’s workspace skills and hooks; paper data kept.' if remove else
          f'Installed workspace skills and hooks in {workspace}. Start a new ZCode session.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', choices=('claude', 'codex', 'zcode'))
    parser.add_argument('--workspace', help='ZCode: existing paper directory')
    parser.add_argument('--cli-hooks', action='store_true', help='ZCode: opt in to user-level CLI feedback for this workspace')
    parser.add_argument('--remove', action='store_true', help='Remove the plugin integration, not paper data')
    args = parser.parse_args()
    if sys.version_info < (3, 10) or os.name not in {'posix', 'nt'}:
        parser.error('PaperExec requires Python 3.10+ on Linux, macOS, Windows or WSL.')
    if args.host == 'zcode':
        workspace = args.workspace or input('ZCode 论文工作目录（已有目录的路径）: ').strip()
        if not workspace:
            parser.error('No workspace given.')
        def apply_workspace():
            zcode_workspace(workspace, args.remove)
        if args.remove or args.cli_hooks or (not args.workspace and sys.stdin.isatty()):
            sys.path.insert(0, str(ZCODE / 'runtime'))
            from paperexec_plugin import cli_hooks
            if not args.remove:
                print(f'Optional CLI feedback: {cli_hooks.directory() / "config.json"}\n'
                      f'Hook: {cli_hooks.SCRIPT}\nEvents: {", ".join(cli_hooks.EVENTS)}')
            if args.remove or args.cli_hooks or input('Enable user-level CLI hooks for this workspace? [y/N] ').strip().lower() in ('y', 'yes'):
                cli_hooks.configure(workspace, args.remove, apply_workspace, write_config)
                return
        apply_workspace()
    elif args.workspace or args.cli_hooks:
        parser.error('--workspace and --cli-hooks are for ZCode only.')
    elif args.host == 'claude':
        command = ['uninstall', PLUGIN] if args.remove else ['install', 'paperexec', '--marketplace', str(ROOT)]
        subprocess.run([*host_cli('claude'), 'plugin', *command], check=True)
    else:
        if not args.remove:
            subprocess.run([*host_cli('codex'), 'plugin', 'marketplace', 'add', str(ROOT)], check=True)
        subprocess.run([*host_cli('codex'), 'plugin', 'remove' if args.remove else 'add', PLUGIN], check=True)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, EOFError, subprocess.CalledProcessError) as error:
        sys.exit(f'paperexec: {error}')
