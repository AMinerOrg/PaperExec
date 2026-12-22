"""Detached command worker with a durable exit record and owned process group."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def process_identity(pid: int) -> str | None:
    """Identify PID reuse; OS process creation time or Linux birth ticks."""
    try:
        if os.name == 'nt':
            from .windows import identity
            return identity(pid)
        if sys.platform.startswith("linux"):
            stat = Path(f"/proc/{pid}/stat").read_text()
            birth = stat[stat.rfind(")") + 2:].split()[19]
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            return f"linux:{boot}:{pid}:{birth}"
        r = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="],
                           text=True, capture_output=True, timeout=2)
        return f"posix:{pid}:{r.stdout.strip()}" if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return None


def windows_run(command, exitfile, timeout):
    from windows import experiment
    deadline = time.monotonic() + timeout if timeout > 0 else None
    with experiment(command) as (process, terminate):
        while process.poll() is None:
            cancel = (exitfile.parent / 'cancel.request').exists()
            if cancel or (deadline is not None and time.monotonic() >= deadline):
                terminate()
                process.wait()
                (exitfile.parent / 'termination.json').write_text(json.dumps({'timed_out': not cancel}))
                return 143 if cancel else 124
            time.sleep(.05)
        return process.returncode


def main():
    if not os.getenv('PAPEREXEC_METER'):
        return execute(int(sys.argv[2]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from paperexec_plugin.compute import measure
    try:
        with measure(Path(sys.argv[1]).parent, int(sys.argv[2])) as timeout:
            return execute(timeout)
    except (ValueError, TimeoutError) as exc:
        print(str(exc), file=sys.stderr)
        Path(sys.argv[1]).write_text('125', encoding='ascii')
        return 0


def execute(timeout):
    exitfile = Path(sys.argv[1])
    command = sys.argv[3:]
    interrupted = False

    def on_term(signum, frame):
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    code, timed_out = 127, False
    try:
        deadline = float(os.environ.get('REPRO_BUDGET_DEADLINE', 'inf'))
        remaining = deadline - time.time()
        if deadline != float('inf'):
            timeout = min(timeout, remaining) if timeout > 0 else remaining
        if remaining <= 0:
            (exitfile.parent / 'termination.json').write_text(json.dumps({'timed_out': True}))
            code = 124
        elif os.name == 'nt':
            code = windows_run(command, exitfile, timeout)
        else:
            # The worker survives group termination so a final exit record means
            # cleanup has completed, including descendants ignoring SIGTERM.
            child = subprocess.Popen(command, start_new_session=True)
            deadline = time.monotonic() + timeout if timeout > 0 else None
            while child.poll() is None:
                if interrupted or (deadline is not None and time.monotonic() >= deadline):
                    timed_out = not interrupted
                    code = 124 if timed_out else 143
                    (exitfile.parent / "termination.json").write_text(json.dumps({"timed_out": timed_out}))
                    os.killpg(child.pid, signal.SIGTERM)
                    # Do not reap the leader before the final group signal: its
                    # PID must remain reserved even if it exits before a child.
                    time.sleep(1)
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
                    break
                time.sleep(0.05)
            else:
                code = child.returncode
    except OSError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
    temporary = exitfile.with_suffix(".tmp")
    temporary.write_text(str(code) + "\n")
    temporary.replace(exitfile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
