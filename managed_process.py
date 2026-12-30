"""Own only child processes started by a specific local attempt."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

_lock = threading.RLock()
_active = {}
_log = {}
_stopped = set()


def _job(process):
    # The launcher waits for a byte before spawning its first child. This
    # closes the race between CreateProcess and AssignProcessToJobObject.
    import ctypes as c
    from ctypes import wintypes as w
    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    handle = w.HANDLE(k.CreateJobObjectW(None, None))
    if not handle:
        raise c.WinError(c.get_last_error())
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, BasicLimitInformation.LimitFlags
    buf = c.create_string_buffer(144 if c.sizeof(c.c_void_p) == 8 else 112)
    c.c_uint32.from_buffer(buf, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
    if not (k.SetInformationJobObject(handle, 9, buf, len(buf)) and
            k.AssignProcessToJobObject(handle, w.HANDLE(int(process._handle)))):
        err = c.get_last_error()
        k.CloseHandle(handle)
        raise c.WinError(err)
    return k, handle


def note(key, line):
    with _lock:
        messages = _log.setdefault(key, [])
        messages.append(time.strftime("%H:%M:%S ") + line[:300])
        del messages[:-25]


def status(key):
    with _lock:
        entry = _active.get(key)
        return {"pid": entry[0].pid if entry else None, "log": list(_log.get(key, []))}


def finish(key):
    with _lock:
        _stopped.discard(key)
        _log.pop(key, None)


def _kill(proc, job):
    if job:
        if not job[0].TerminateJobObject(job[1], 1):
            raise OSError("无法停止任务进程树")
    elif proc.poll() is None:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stop(key):
    with _lock:
        _stopped.add(key)
        if key in _active:
            _kill(*_active[key])


def run(key, label, argv, timeout, **kwargs):
    if not key:
        return subprocess.run(argv, timeout=timeout, **kwargs)
    job = None
    with _lock:
        if key in _stopped:
            raise ValueError("已取消")
        note(key, label)
        kwargs.pop("stdin", None)
        if kwargs.pop("capture_output", False):
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == "nt":
            import json
            launcher = [sys.executable, "-B", str(Path(__file__).resolve()), json.dumps(argv, ensure_ascii=False)]
            proc = subprocess.Popen(launcher, stdin=subprocess.PIPE, **kwargs)
            try:
                job = _job(proc)
            except Exception:
                proc.kill()
                proc.communicate()
                raise
        else:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, **kwargs)
        _active[key] = (proc, job)
    try:
        go = ("1" if kwargs.get("text") else b"1") if job else None
        try:
            out, err = proc.communicate(input=go, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc, job)
            proc.communicate()
            raise
        with _lock:
            if key in _stopped:
                raise ValueError("已取消")
        note(key, f"{label} · exit {proc.returncode}")
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)
    finally:
        with _lock:
            _active.pop(key, None)
            if job:
                job[0].CloseHandle(job[1])


if __name__ == "__main__":
    import json
    if sys.stdin.buffer.read(1) == b"1":
        try:
            sys.exit(subprocess.call(json.loads(sys.argv[1]), stdin=subprocess.DEVNULL))
        except OSError as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(125)
    sys.exit(1)
