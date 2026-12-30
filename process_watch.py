"""Sample executable names and CPU time only. Never request command lines or stop tasks."""
import ctypes as ct
import os
import subprocess
import sys
from typing import NamedTuple


class Process(NamedTuple):
    pid: int
    parent: int
    name: str
    cpu: float


def descendants(rows):
    children = {}
    pending = []
    for row in rows:
        if row.name in ("codex", "chatgpt") or row.name.startswith(("codex-x86_64-", "codex-aarch64-")):
            pending.append(row.pid)
        children.setdefault(row.parent, []).append(row)
    seen = set()
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        for row in children.get(parent, ()):
            pending.append(row.pid)
            if row.name in ("node", "git", "git-lfs", "codex-windows-sandbox-setup"):
                yield row


def windows_snapshot():
    from ctypes import wintypes as w

    class Entry(ct.Structure):
        _fields_ = [
            ("size", w.DWORD), ("used", w.DWORD), ("pid", w.DWORD), ("heap", ct.c_size_t),
            ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
            ("flags", w.DWORD), ("exe", w.WCHAR * 260),
        ]

    api = ct.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.restype = api.OpenProcess.restype = w.HANDLE
    api.CloseHandle.argtypes = [w.HANDLE]
    api.Process32FirstW.argtypes = api.Process32NextW.argtypes = [w.HANDLE, ct.POINTER(Entry)]
    api.GetProcessTimes.argtypes = [w.HANDLE] + [ct.POINTER(ct.c_uint64)] * 4
    handle = api.CreateToolhelp32Snapshot(2, 0)
    if handle == ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    rows = []
    try:
        entry = Entry(size=ct.sizeof(Entry))
        valid = api.Process32FirstW(handle, ct.byref(entry))
        while valid:
            name = entry.exe.lower().removesuffix(".exe")
            rows.append(Process(entry.pid, entry.parent, name, 0))
            valid = api.Process32NextW(handle, ct.byref(entry))
        if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ct.WinError(ct.get_last_error())
    finally:
        api.CloseHandle(handle)
    # Only collect CPU counters for attributed Git processes.
    for row in descendants(rows):
        if row.name.startswith("git"):
            proc = api.OpenProcess(0x1000, False, row.pid)
            if proc:
                try:
                    times = [ct.c_uint64() for _ in range(4)]
                    if api.GetProcessTimes(proc, *map(ct.byref, times)):
                        row = row._replace(cpu=(times[2].value + times[3].value) / 1e7)
                finally:
                    api.CloseHandle(proc)
        yield row


def unix_snapshot():
    ps = "/bin/ps" if sys.platform == "darwin" else "/usr/bin/ps"
    data = subprocess.run([ps, "-A", "-o", "pid=,ppid=,time=,comm="], capture_output=True, check=True,
                          timeout=4, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    rows = []
    for line in os.fsdecode(data.stdout).splitlines():
        fields = line.split(None, 3)
        if len(fields) != 4:
            continue
        pid, parent, duration, cmd = fields
        days, _, clock = duration.rpartition("-")
        seconds = float(days or 0) * 86400 + sum(float(v) * 60**i for i, v in enumerate(reversed(clock.split(":"))))
        rows.append(Process(int(pid), int(parent), os.path.basename(cmd).lower(), seconds))
    if not rows:
        raise ValueError("missing process snapshot")
    yield from descendants(rows)


def snapshot():
    try:
        return list(windows_snapshot() if os.name == "nt" else unix_snapshot())
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
