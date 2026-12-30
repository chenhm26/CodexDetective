"""Bounded metadata sampling of local diagnostic directories. Never clean files."""
import fnmatch
import hashlib
import os
import shutil
import stat
import subprocess
import sys
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

MIB = 1024 * 1024
MAX_ENTRIES = 16000
INTERVAL = 60


class Target(NamedTuple):
    key: str
    label: str
    folder: Path
    patterns: tuple
    depth: int = 0


def targets(home, profile, now, workspaces=()):
    yield Target("database", "Codex 数据库和写入日志", home, ("*.sqlite", "*.sqlite-wal", "*.sqlite-shm"))
    yield Target("logs", "Codex 日志", home / "log", ("*.log*",))
    today = datetime.fromtimestamp(now).strftime("%Y/%m/%d")
    yield Target("sessions", "今天的会话文件", home / "sessions" / today, ("*.jsonl", "*.jsonl.zst"))
    yield Target("history", "侦探姬本机历史", profile, ("history.sqlite3*",))
    yield Target("staging", "插件安装暂存", home / ".tmp/marketplaces/.staging", ("*",), 6)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
        yield Target("trace", "远程桌面跟踪（含 WSLg）", base / "Temp/DiagOutputDir/RdClientAutoTrace", ("*.etl",))
        yield Target("crash", "应用崩溃转储", base / "CrashDumps", ("codex*.dmp", "chatgpt*.dmp"))
    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support/com.openai.codex/web/Crashpad"
        yield Target("crash", "应用崩溃转储", base / "pending", ("*.dmp", "*_sidecar.json"))
    # Only direct pack directories of recent local roots, never a search up the tree.
    local = [Path.home()]
    for path in workspaces:
        # Codex indexes local Windows drives as \\?\C:\... . Do not resolve UNC/WSL paths.
        root = Path(str(path).removeprefix("\\\\?\\")) if os.name == "nt" else path
        if root.is_absolute() and not root.drive.startswith("\\\\") and ".." not in root.parts:
            local.append(root)
    for root in dict.fromkeys(local):
        name = "用户主目录" if root == Path.home() else root.name
        key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        yield Target("git-" + key, "Git 临时包 · " + name, root / ".git/objects/pack", ("tmp_*",))


def local_directory(folder):
    if not folder.is_absolute() or ".." in folder.parts or folder.drive.startswith("\\\\"):
        raise OSError("non-local directory")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) != 3:
            raise OSError("not a fixed drive")
    for path in (*reversed(folder.parents), folder):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x441400:
            raise OSError("linked or offline directory")
    return info.st_dev


def measure(target):
    volume = local_directory(target.folder)
    size = count = latest = 0
    pending = [(target.folder, target.depth)]
    while pending:
        folder, depth = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                count += 1
                if count > MAX_ENTRIES:
                    raise OSError("sampling limit exceeded")
                if not depth and not any(fnmatch.fnmatch(entry.name, p) for p in target.patterns):
                    continue
                # On Windows DirEntry.stat() can return zero for both st_dev and st_nlink.
                info = os.stat(entry.path, follow_symlinks=False)
                if info.st_dev != volume or getattr(info, "st_file_attributes", 0) & 0x441400:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if depth:
                        pending.append((entry.path, depth - 1))
                    elif target.depth:
                        raise OSError("sampling depth exceeded")
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    size += info.st_size
                    latest = max(latest, info.st_mtime)
    drive = shutil.disk_usage(target.folder)
    return volume, size, drive.free, drive.total, int(latest) or None


class DiskWatch:
    def __init__(self, home, profile):
        self.home = home
        self.profile = profile
        self.samples = {}
        self.locations = {}

    def reset_history(self):
        # The last displayed folders are still usable for manual inspection.
        self.samples.clear()

    def sample(self, now, workspaces=(), *, track=True):
        locations = {}
        rows = []
        samples = self.samples if track else {}
        for target in targets(self.home, self.profile, now, workspaces):
            key = target.key
            row = dict(key=key, label=target.label, risk=False)
            try:
                volume, size, free, total, latest = measure(target)
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                row["unavailable"] = True
                rows.append(row)
                continue
            locations[key] = target.folder
            history = samples.setdefault(key, deque(maxlen=11))
            if history and (self.locations.get(key) != target.folder or volume != history[-1][3]
                            or not 0 <= now - history[-1][0] <= 2 * INTERVAL):
                history.clear()
            while history and history[0][0] < now - 600:
                history.popleft()
            if not history or now - history[-1][0] >= INTERVAL:
                history.append((now, size, free, volume))
            seconds = now - history[0][0]
            growth = size - history[0][1] if seconds else None
            # Require two consecutive increases AND decreases in available space on the same volume.
            if len(history) >= 3:
                a, b, c = list(history)[-3:]
                threshold = (64 if free <= 2048 * MIB else 256) * MIB
                row["risk"] = (a[1] < b[1] < c[1] <= size and a[2] > b[2] > c[2] >= free
                               and growth >= threshold and history[0][2] > free)
            row.update(size=size, growth=growth, seconds=seconds, free=free, total=total, modified=latest)
            rows.append(row)
        self.locations = locations
        self.samples = {key: samples[key] for key in locations} if track else {}
        rows.sort(key=lambda r: (r["risk"], r.get("growth") or 0), reverse=True)
        return dict(at=now, rows=rows)

    def open_folder(self, key):
        folder = self.locations.get(key)
        if not folder:
            raise ValueError("unavailable target")
        open_local(folder)


def open_local(folder):
    local_directory(folder)
    if sys.platform == "win32":
        os.startfile(folder, "explore")
    else:
        opener = "/usr/bin/open" if sys.platform == "darwin" else "/usr/bin/xdg-open"
        subprocess.run([opener, str(folder)], timeout=8, check=True, capture_output=True)
