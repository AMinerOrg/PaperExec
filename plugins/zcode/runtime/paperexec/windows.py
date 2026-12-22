"""Contain a Windows experiment in a kill-on-close Job Object, including descendants."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys


kernel = ctypes.WinDLL('kernel32', use_last_error=True)
handle = wintypes.HANDLE
dword = wintypes.DWORD
pointer = ctypes.c_void_p


def api(name, result, *arguments):
    function = getattr(kernel, name)
    function.argtypes = arguments
    function.restype = result
    return function


open_process = api('OpenProcess', handle, dword, wintypes.BOOL, dword)
close_handle = api('CloseHandle', wintypes.BOOL, handle)
wait_for = api('WaitForSingleObject', dword, handle, dword)
process_times = api('GetProcessTimes', wintypes.BOOL, handle, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
create_job = api('CreateJobObjectW', handle, pointer, wintypes.LPCWSTR)
set_job = api('SetInformationJobObject', wintypes.BOOL, handle, ctypes.c_int, pointer, dword)
assign_job = api('AssignProcessToJobObject', wintypes.BOOL, handle, handle)
terminate_job = api('TerminateJobObject', wintypes.BOOL, handle, wintypes.UINT)


class BasicLimits(ctypes.Structure):
    _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64), ('flags', dword),
                ('min_ws', ctypes.c_size_t), ('max_ws', ctypes.c_size_t), ('max_processes', dword),
                ('affinity', ctypes.c_size_t), ('priority', dword), ('scheduling', dword)]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [('basic', BasicLimits), ('io_counters', ctypes.c_uint64 * 6),
                ('memory_limits', ctypes.c_size_t * 4)]


def checked(result):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def is_alive(pid):
    process = open_process(0x00100000, False, pid)
    if not process:
        return ctypes.get_last_error() == 5
    try:
        return wait_for(process, 0) == 258
    finally:
        close_handle(process)


def identity(pid):
    process = open_process(0x1000, False, pid)
    if not process:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        checked(process_times(process, *(ctypes.byref(value) for value in times)))
        birth = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
        return f'windows:{pid}:{birth}'
    finally:
        close_handle(process)


@contextmanager
def experiment(command, **options):
    """The helper cannot launch user code until it is assigned to our private job."""
    job = checked(create_job(None, None))
    process = None
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000
        checked(set_job(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        process = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), *command],
                                   stdin=subprocess.PIPE, **options)
        checked(assign_job(job, int(process._handle)))
        process.stdin.write(b'1')
        process.stdin.close()
        yield process, lambda: checked(terminate_job(job, 1))
    finally:
        close_handle(job)
        if process is not None:
            if not process.stdin.closed:
                process.stdin.close()
            process.wait()


if __name__ == '__main__':
    if sys.stdin.buffer.read(1) != b'1':
        raise SystemExit(127)
    try:
        status = subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        status = 127
    raise SystemExit(status)
