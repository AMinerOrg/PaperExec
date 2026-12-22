"""Resource observations, not host-wide capacity promises."""
import csv
import json
from importlib.util import find_spec
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys


def read_limit(root, *names):
    for name in names:
        try:
            return (root / name).read_text().strip()
        except OSError:
            continue
    return None


def number(value):
    return int(value) if value and value.isdecimal() and int(value) < 2**60 else None


def query(command, timeout=5):
    result = subprocess.run(command, capture_output=True, timeout=timeout, check=True,
                            cwd=Path(sys.executable).parent, encoding='utf-8', errors='replace')
    return result.stdout.strip()


def mac_resources():
    def probe(*command):
        try:
            return query(list(command), timeout=2)
        except (OSError, subprocess.SubprocessError):
            return ''

    total = number(probe('/usr/sbin/sysctl', '-n', 'hw.memsize')) or None
    chip = probe('/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string')
    machine = platform.machine()
    translated = False
    if machine == 'x86_64':
        flag = probe('/usr/sbin/sysctl', '-n', 'sysctl.proc_translated')
        translated = flag == '1' if flag in ('0', '1') else chip.startswith('Apple ')
    unified = machine == 'arm64' or translated or chip.startswith('Apple ')
    stats = probe('/usr/bin/vm_stat')
    page = re.search(r'page size of (\d+) bytes', stats)
    pages = dict(re.findall(r'^Pages (free|inactive):[ \t]*(\d+)\.?[ \t]*$', stats, re.MULTILINE))
    available = None
    if total and page and len(pages) == 2:
        size = number(page[1])
        counts = [number(count) for count in pages.values()]
        if size in (4096, 16384) and None not in counts:
            estimate = size * sum(counts)
            if estimate <= total:
                available = estimate
    return dict(memory_limit=total, memory_available=available, memory_used=None, memory_estimated=available is not None,
                chip=chip or None, unified_memory=unified, rosetta=translated)


def hardware():
    failed = False
    try:
        output = query(['nvidia-smi', '--query-gpu=name,memory.total,memory.free', '--format=csv,noheader,nounits'])
        devices = []
        for name, total, free in csv.reader(output.splitlines(), skipinitialspace=True):
            devices.append(dict(name=name, total=int(total)*1048576 if total.isdecimal() else None,
                                free=int(free)*1048576 if free.isdecimal() else None))
        if devices:
            return devices, 'detected'
    except FileNotFoundError:
        pass
    except (ValueError, csv.Error, OSError, subprocess.SubprocessError):
        failed = True
    try:
        if platform.system() == 'Windows':
            names = query(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                           '[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_VideoController -ErrorAction Stop | Select-Object -ExpandProperty Name'])
            devices = [dict(name=name) for name in names.splitlines() if name and not any(
                marker in name.lower() for marker in ('idddriver', 'remote display', 'basic display', 'virtual display'))]
        elif platform.system() == 'Darwin':
            displays = json.loads(query(['/usr/sbin/system_profiler','SPDisplaysDataType','-json']))
            devices = [dict(name=item.get('sppci_model') or item['_name']) for item in displays['SPDisplaysDataType']]
        else:
            devices = []
            for node in sorted(Path('/dev/dri').glob('renderD*')):
                device = Path('/sys/class/drm') / node.name / 'device'
                vendor = {'0x1002':'AMD', '0x8086':'Intel', '0x10de':'NVIDIA'}.get(read_limit(device,'vendor'), 'GPU')
                devices.append(dict(name=vendor+' '+(read_limit(device,'device') or node.name)))
            if not devices and Path('/dev/nvidia0').exists():
                failed = True
        return devices, 'detected' if devices else 'error' if failed else 'not_seen'
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return [], 'error'


TORCH_PROBE = '''
import json, torch
if torch.cuda.is_available():
    print(json.dumps(['rocm' if torch.version.hip else 'cuda', [torch.cuda.get_device_name(index) for index in range(torch.cuda.device_count())]]))
elif hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
    print(json.dumps(['mps', ['Apple MPS']]))
else:
    print(json.dumps(['unavailable' if torch.version.cuda or torch.version.hip else 'cpu', []]))
'''


def accelerator():
    if find_spec('torch') is None:
        return 'missing', []
    try:
        return json.loads(query([sys.executable,'-I','-c',TORCH_PROBE], 15))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 'error', []


def gpu_facts():
    devices, status = hardware()
    backend, visible = accelerator()
    if visible and not devices:
        devices, status = [dict(name=name) for name in visible], 'detected'
    return dict(gpu=visible[0] if visible else None, gpu_devices=devices, gpu_status=status,
                acceleration=backend, accelerated_devices=visible)


def observe(directory='.', cgroup=Path('/sys/fs/cgroup'), check_gpu=False):
    system = platform.system()
    cpu = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count()
    if system == 'Darwin':
        memory = mac_resources()
        pids_limit = pids_current = None
    else:
        cpu, memory = system_resources(cpu, cgroup)
        pids_limit = number(read_limit(cgroup, 'pids.max', 'pids/pids.max'))
        pids_current = number(read_limit(cgroup, 'pids.current', 'pids/pids.current'))
    graphics = dict(gpu=None, gpu_status='unchecked')
    wheelhouse = os.getenv('PAPEREXEC_WHEELHOUSE')
    if check_gpu or os.environ.get('PAPEREXEC_CHECK_GPU') == '1' or __name__ == '__main__':
        graphics = gpu_facts()
    return dict(cpu=cpu, **memory, pids_limit=pids_limit, pids_current=pids_current,
                disk_free=shutil.disk_usage(directory).free, **graphics,
                platform=system, python=platform.python_version(),
                pip=find_spec('pip') is not None, venv=find_spec('venv') is not None,
                ensurepip=find_spec('ensurepip') is not None, architecture=platform.machine(),
                wheelhouse=bool(wheelhouse and Path(wheelhouse).is_dir()),
                profile=os.getenv('PAPEREXEC_IMAGE_PROFILE', 'unmanaged'))


def system_resources(cpu, cgroup):
    quota = read_limit(cgroup, 'cpu.max')
    ticks, period = quota.split()[:2] if quota else (
        read_limit(cgroup, 'cpu/cpu.cfs_quota_us'), read_limit(cgroup, 'cpu/cpu.cfs_period_us'))
    if number(ticks) and number(period):
        cpu = min(cpu or float('inf'), int(ticks) / int(period))
    limit = number(read_limit(cgroup, 'memory.max', 'memory/memory.limit_in_bytes'))
    used = number(read_limit(cgroup, 'memory.current', 'memory/memory.usage_in_bytes'))
    free = None
    if os.name == 'nt':
        import ctypes
        memory = (ctypes.c_uint64 * 8)()
        memory[0] = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            limit, free = memory[1], memory[2]
    elif Path('/proc/meminfo').exists():
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith('MemAvailable:'):
                free = int(line.split()[1]) * 1024
    if limit is not None and used is not None:
        free = min(free if free is not None else limit, max(0, limit - used))
    return cpu, dict(memory_limit=limit, memory_available=free, memory_used=used)


if __name__ == '__main__':
    print(json.dumps(observe(sys.argv[1] if len(sys.argv) > 1 else '.')))
