"""User-scope ZCode CLI hooks for explicitly registered paper workspaces."""
import json
from pathlib import Path
import sys

from paperexec.portable import directory_link, file_lock


PACKAGE = Path(__file__).resolve().parents[2]
SCRIPT = PACKAGE / 'hooks/paperexec_hook.py'
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'PostToolUseFailure', 'Stop')
FLAG = '--cli-workspaces'


def directory():
    return Path.home() / '.zcode/cli'


def receipt_path():
    return directory() / 'paperexec-workspaces.json'


def object_from(data, path):
    value = json.loads(data) if data is not None else {}
    if not isinstance(value, dict):
        raise ValueError(f'Expected a JSON object in {path}')
    return value


def registrations(data):
    state = object_from(data, receipt_path())
    if data is not None and (state.get('version') != 1 or not isinstance(state.get('package'), str)
            or not isinstance(state.get('python'), str) or not isinstance(state.get('workspaces'), list)
            or not all(isinstance(path, str) and Path(path).is_absolute() for path in state['workspaces'])
            or not isinstance(state.get('added'), list) or not all(name in EVENTS for name in state['added'])
            or not isinstance(state.get('created'), list)
            or not all(key in (*EVENTS, 'file', 'hooks', 'events', 'enabled') for key in state['created'])):
        raise ValueError(f'Invalid ownership record; review {receipt_path()} before making changes.')
    return state


def safe_paths(*paths):
    if any(directory_link(path) for path in (directory().parent, directory(), *paths)):
        raise ValueError('Refusing to follow linked ZCode CLI configuration paths.')
    if any(path.exists() and not path.is_file() for path in paths):
        raise ValueError('Expected regular ZCode CLI configuration files.')


def allowed_roots():
    safe_paths(receipt_path())
    state = registrations(read_optional(receipt_path()))
    return {Path(path) for path in state['workspaces']} if state.get('package') == str(PACKAGE) else set()


def group(python, scoped=True):
    args = ['-I', str(SCRIPT), 'zcode', FLAG] if scoped else [str(SCRIPT), 'zcode']
    return {'hooks': [{'type': 'process', 'command': python, 'args': args, 'timeoutMs': 10000}]}


def read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def plan(config, state, workspace, remove, config_exists):
    if not state:
        state.update(version=1, package=str(PACKAGE), python=sys.executable, workspaces=[], added=[], created=[])
        for key, present in [('file', config_exists), ('hooks', 'hooks' in config)]:
            if not present:
                state['created'].append(key)
    hooks = config.get('hooks', {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get('events', {}), dict):
        raise ValueError('Invalid user hooks configuration; no changes made.')
    events = hooks.get('events', {})
    expected = group(state['python'])
    if remove:
        state['workspaces'].remove(workspace)
        if state['workspaces']:
            return
        for name in state['added']:
            entries = events.get(name)
            if isinstance(entries, list) and entries.count(expected) == 1:
                entries.remove(expected)
                if not entries and name in state['created']:
                    del events[name]
        if not events and 'events' in state['created']:
            hooks.pop('events', None)
        if not any(events.values()) and 'enabled' in state['created'] and hooks.get('enabled') is True:
            del hooks['enabled']
        if not hooks and 'hooks' in state['created']:
            config.pop('hooks', None)
        return

    if hooks.get('enabled', not any(events.values())) is not True:
        raise ValueError('User hooks are disabled or unreviewed; review them in ZCode before enabling CLI feedback.')
    if not state['workspaces']:
        state['created'].extend(key for key in ('events', 'enabled') if key not in hooks)
    config['hooks'] = hooks
    hooks.update(enabled=True, events=events)
    for name in EVENTS:
        entries = events.get(name, [])
        if not isinstance(entries, list):
            raise ValueError(f'Expected an array in user hooks.events.{name}.')
        if name in state['added'] and entries.count(expected) != 1:
            raise ValueError(f'Managed {name} hook changed; review it before registering another workspace.')
        if expected in entries or any(group(cmd, scoped=False) in entries for cmd in (state['python'], 'python3')):
            continue
        if name not in events:
            state['created'].append(name)
        events[name] = [*entries, expected]
        state['added'].append(name)
    if workspace not in state['workspaces']:
        state['workspaces'].append(workspace)


def configure(workspace, remove, apply_workspace, write_config):
    paper = Path(workspace).expanduser().resolve()
    receipt = receipt_path()
    path = directory() / 'config.json'
    guard = directory() / '.paperexec.lock'
    legacy = directory() / 'paper-repro-workspaces.json'
    if not remove and (legacy.exists() or directory_link(legacy)):
        safe_paths(legacy)
        previous = object_from(read_optional(legacy), legacy).get('workspaces')
        if not isinstance(previous, list) or not all(isinstance(item, str) and Path(item).is_absolute() for item in previous):
            raise ValueError(f'Review {legacy} using the original checkout before registering PaperExec.')
        if any(paper.is_relative_to(item) or Path(item).is_relative_to(paper) for item in previous):
            raise ValueError('Uninstall overlapping CLI hooks using the original checkout before registering PaperExec.')
    if remove and not receipt.exists() and not directory_link(receipt):
        return apply_workspace()
    safe_paths(receipt, path, guard)
    directory().mkdir(parents=True, exist_ok=True)
    with file_lock(guard, timeout=5):
        old_state = read_optional(receipt)
        state = registrations(old_state)
        if remove and str(paper) not in state.get('workspaces', []):
            return apply_workspace()
        if state and state['package'] != str(PACKAGE):
            raise ValueError(f'CLI hooks belong to {state["package"]}; uninstall using the original checkout first.')
        old_config = read_optional(path)
        config = object_from(old_config, path)
        plan(config, state, str(paper), remove, old_config is not None)
        last = not state['workspaces']
        drop_config = remove and (old_config is None or (not config and 'file' in state['created']))
        changes = [(receipt, old_state, None if last else state), (path, old_config, None if drop_config else config)]
        if remove:
            changes.reverse()
        changed = []
        try:
            for target, before, value in changes:
                if value == (json.loads(before) if before is not None else None):
                    continue
                if read_optional(target) != before:
                    raise ValueError(f'{target} changed during installation; retry.')
                if value is None:
                    target.unlink(missing_ok=True)
                    after = None
                else:
                    after = write_config(target, value)
                changed.append((target, before, after))
            if not remove or paper.exists():
                apply_workspace()
        except (OSError, ValueError):
            for target, before, after in reversed(changed):
                if read_optional(target) != after:
                    print(f'Left concurrently modified {target} untouched.', file=sys.stderr)
                    continue
                if before is None:
                    target.unlink(missing_ok=True)
                else:
                    write_config(target, before)
            raise
        print('Removed the last CLI registration; user-owned hooks were kept.' if last else
              f'CLI feedback registrations for this checkout: {len(state["workspaces"])}.')
