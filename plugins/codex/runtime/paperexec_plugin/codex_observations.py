"""Translate explicit installed-CLI and skill reads, not scientific outcomes."""
import json
import os
from pathlib import Path
import re
import shlex
import sys

PACKAGE = Path(__file__).resolve().parents[2]
PS_LITERAL = re.compile(r'''(?:'((?:[^']|'')*)'|"([^"`$]*)"|([^\s'"`;|&<>(){}$#@,]+))(?=\s|$)''')


def body_path(skill):
    return PACKAGE / 'skills' / skill / 'SKILL.md'


def powershell_words(command):
    """Read only standalone literal arguments; never expand or evaluate a shell command."""
    command = command.strip()
    if command.startswith('& '):
        command = command[2:].lstrip()
    words = []
    while command:
        match = PS_LITERAL.match(command)
        if not match:
            return []
        single, double, bare = match.groups()
        word = single.replace("''", "'") if single is not None else (double if double is not None else bare)
        words.append(word)
        command = command[match.end():].lstrip()
    return words


def shell_return(observation):
    if (observation.tool != 'Bash' or not observation.tool_id or observation.kind != 'tool_finished'
            or observation.outcome in {'failed', 'interrupted'}):
        return [], None
    try:
        stdout = json.loads(observation.response)
        if not isinstance(stdout, str):
            return [], None
        if any(symbol in observation.command for symbol in ('\n', '\r', '`', '$(')):
            return [], None
        if os.name == 'nt':
            return powershell_words(observation.command), stdout
        lexer = shlex.shlex(observation.command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
        if any(word and all(char in '();<>|&' for char in word) for word in words):
            return [], None
        return words, stdout
    except (TypeError, ValueError):
        return [], None


def cli_call(words, subcommands):
    interpreters = {'python3', sys.executable}
    if os.name == 'nt':
        interpreters.update({'python', 'python.exe', 'python3.exe'})
    if len(words) < 3 or words[0] not in interpreters or words[2] not in subcommands:
        return False
    script = Path(words[1])
    if not script.is_absolute():
        return False
    script = script.resolve()
    if script == PACKAGE / 'scripts/paperexec.py':
        return True
    return (script.name == 'paperexec.py' and script.parent.name == 'scripts'
            and script.parent.parent.parent == PACKAGE / 'skills' and script.is_file())


def route_query(words, root, cwd):
    if not cli_call(words, {'route'}) or len(words[3:]) % 2:
        return None
    query = {'--stage': 'auto', '--input': [], '--workspace': cwd, '--claim': None}
    for key, value in zip(words[3::2], words[4::2]):
        if key not in query or value.startswith('--'):
            return None
        if key == '--input':
            query[key].append(value)
        else:
            query[key] = value
    return query if (Path(cwd) / query['--workspace']).resolve() == root else None


def receipt(stdout):
    try:
        result = json.loads(stdout)
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}
