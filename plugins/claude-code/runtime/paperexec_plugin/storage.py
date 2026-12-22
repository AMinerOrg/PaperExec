"""Task-local persistence. Nothing is written to a user's host configuration."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
if '.' in (__package__ or ''):
    from ..paperexec.portable import file_lock
else:
    from paperexec.portable import file_lock

CONFIG = ".reprostate/plugin/task.json"
TASK_SCHEMA = "paperexec.task.v1"


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def lock(path: Path, timeout=5.0):
    return file_lock(path, timeout)


def task_root(start: str | Path) -> Path | None:
    """Find an explicit task, but never cross a nested Git/worktree boundary."""
    p = Path(start).resolve()
    if not p.is_dir():
        return None
    for candidate in (p, *p.parents):
        if (candidate / CONFIG).is_file():
            return candidate
        if (candidate / ".git").exists():
            return None
    return None


def config(root: Path, *, relocate=False) -> dict:
    value = read_json(root / CONFIG)
    if not isinstance(value, dict) or value.get("schema") != TASK_SCHEMA or not value.get("task_id"):
        raise ValueError("Incompatible task format; existing data preserved. Use a fresh PaperExec workspace.")
    if not relocate and value.get("root") != str(root.resolve()):
        raise ValueError("Task was moved or copied; use resume --relocate to bind this copy explicitly")
    return value


def session_path(root: Path, host: str, session_id: str) -> Path:
    key = hashlib.sha256((host + "\0" + session_id).encode()).hexdigest()
    return root / ".reprostate/plugin/sessions" / (key + ".json")


def relative_output(root: Path, name: str) -> str:
    path = Path(name)
    if path.anchor or not path.parts or ".." in path.parts:
        raise ValueError("Output paths must be relative and remain inside the task")
    if os.name == 'nt':
        reserved = getattr(os.path, 'isreserved', None) or (lambda part: Path(part).is_reserved())
        if any(':' in part or part.endswith((' ', '.')) or reserved(part) for part in path.parts):
            raise ValueError('Invalid Windows output path')
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError("Output escapes the task")
    if os.path.normcase(path.parts[0]) in {".reprostate", ".git"}:
        raise ValueError("Deliverables must not overwrite task state or Git internals")
    return path.as_posix()
