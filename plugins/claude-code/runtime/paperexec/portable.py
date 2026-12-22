"""OS boundaries for locks, process observation and shell advice."""
from contextlib import contextmanager
import errno
import os
import shlex
import stat
import time


@contextmanager
def file_lock(path, timeout=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            def acquire():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            def release():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            def acquire():
                fcntl.flock(stream, fcntl.LOCK_EX | (fcntl.LOCK_NB if timeout is not None else 0))
            def release():
                fcntl.flock(stream, fcntl.LOCK_UN)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('Task is busy; retry after the current command finishes') from exc
                time.sleep(.025)
        try:
            yield
        finally:
            release()


def directory_link(path):
    if os.name == 'nt':
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except FileNotFoundError:
            return False
    return path.is_symlink()


def pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        from .windows import is_alive
        return is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def quote_arg(value):
    return "'" + value.replace("'", "''") + "'" if os.name == 'nt' else shlex.quote(value)


def format_args(values):
    return ' '.join(quote_arg(value) for value in values)


def format_command(values):
    return ('& ' if os.name == 'nt' else '') + format_args(values)
