"""GUI entry point. One desktop window hosts the monitor and the optional tools."""

import ctypes
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

if __name__ == "__main__" and sys.argv[1:] in (["--detective-browser"], ["--detective-compact"]):
    from diagnostic_hook import main as run_hook
    sys.exit(run_hook(sys.argv[1].removeprefix("--detective-")))

from account_quota import QuotaCheck
from codex_speed import Monitor, codex_home
from desktop_capture import capture_directory
from leaderboard import Leaderboard
from monitor_settings import Preferences
from peak_records import PeakRecords
from preview.autosync import AutoSync
from preview.history import History
from preview.live import LiveServer
from preview.remote_history import RemoteHistory
from reset_feed import ResetFeed

BASE = Path(__file__).resolve().parent
PAGE = BASE / "preview" / "exports" / "desktop.html"
ICON = BASE / "assets" / "detective.ico"
TITLE = "Codex 侦探姬 · 会话监控"


class Instance:
    """One auto-reset activation event per Windows session, Codex directory and window."""

    def __init__(self, home, role):
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateEventW.restype = wintypes.HANDLE
        kernel.SetEvent.argtypes = [wintypes.HANDLE]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        name = f"Local\\Tokki.{capture_directory(home).name}.{role}"
        self.kernel = kernel
        self.handle = kernel.CreateEventW(None, False, False, name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.primary = ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS

    def __enter__(self):
        if not self.primary and not self.kernel.SetEvent(self.handle):
            error = ctypes.get_last_error()
            self.kernel.CloseHandle(self.handle)
            raise ctypes.WinError(error)
        return self

    def activated(self):
        return self.kernel.WaitForSingleObject(self.handle, 0) == 0

    def __exit__(self, *exc):
        self.kernel.CloseHandle(self.handle)


@contextmanager
def desktop_server(home, page=PAGE, *, sync_root=None, preload=False, watch_resets=False, watch_quota=False):
    html = page.read_bytes()
    tag = b'<div id="root"'
    if html.count(tag) != 1:
        raise ValueError("缺少主界面资源，请重新解压完整应用。")
    flags = b' data-desktop="1"' + (b' data-activity="1" data-sync="1"' if watch_resets else b'')
    html = html.replace(tag, tag + flags, 1)
    history = History(home,defer_setup=preload)
    with LiveServer(0, html, Monitor(home), history) as server:
        server.preferences = Preferences(capture_directory(home))
        if b'src="./desktop.js"' in html:
            server.module = page.with_name("desktop.js.gz").read_bytes()
        thread = threading.Thread(target=server.serve_forever, args=(0.1,),
                                  name="tokki-http", daemon=True)
        warm = threading.Thread(target=server.preload,name="tokki-first-read",daemon=True) if preload else None
        sampler = None
        thread.start()
        try:
            if sync_root is not None:
                server.remote.sync = AutoSync(home,sync_root,fallback=capture_directory(home)/"sync")
                history.remote_usage = RemoteHistory(home,server.remote.sync)
            if watch_resets:
                from device_sync import DeviceSync
                profile = capture_directory(home)
                server.resets = ResetFeed(server.preferences,DeviceSync(profile,history))
                if watch_quota:
                    history.quota_check = QuotaCheck(home,server.resets,history.stop,history.wake)
                    history.quota_check.request()
                server.peaks = PeakRecords(profile)
                best = server.peaks.view()
                single = server.peaks.singles.observe([], 0)["single"]
                server.leaderboard = Leaderboard(profile, (best["speed"], best["sessions"], single))
                server.leaderboard.worker.start()
                sampler = threading.Thread(target=server.sample_in_background, name="peak-monitor", daemon=True)
                sampler.start()
            if warm:
                warm.start()
            history.worker.start()
            if server.remote.sync:
                server.remote.sync.worker.start()
            if server.resets:
                server.resets.worker.start()
            yield server
        finally:
            history.stop.set()
            history.wake.set()
            if history.quota_check:
                history.quota_check.close()
            if server.leaderboard:
                server.leaderboard.stop.set()
                server.leaderboard.wake.set()
            if server.resets:
                server.resets.stop.set()
                server.resets.sync.wake.set()
            if server.remote.sync:
                server.remote.sync.stop.set()
            server.shutdown()
            thread.join()
            if server.leaderboard and server.leaderboard.worker.is_alive():
                server.leaderboard.worker.join(timeout=1)
            if sampler and sampler.is_alive():
                sampler.join(timeout=2)
            if warm and warm.is_alive():
                warm.join(timeout=2)
            if server.remote.sync and server.remote.sync.worker.is_alive():
                server.remote.sync.worker.join(timeout=4)
            if history.worker.is_alive():
                history.worker.join(timeout=5)


def run(home, check=False):
    if sys.platform in ("darwin", "linux"):
        from desktop_instance import instance
        if sys.platform == "linux":
            from linux.window import show
        else:
            from macos.window import show
        profile = capture_directory(home)
        restart = False
        with instance(profile) as primary:
            if primary:
                with desktop_server(home, sync_root=None if check else profile / "sync",
                                    preload=not check, watch_resets=not check, watch_quota=not check) as server:
                    server.restart_after_update = False
                    show(TITLE, profile, server, check)
                    restart = server.restart_after_update
        if restart and not check:
            # Release the instance lock and stop the old monitor before reopening.
            from desktop_update import fresh_environment
            program = sys.executable if sys.platform == "darwin" else "/usr/bin/codex-detective"
            os.execve(program, [program], fresh_environment())
        return
    with Instance(home, "main") as instance:
        if not instance.primary:
            return
        from desktop_window import show
        root = Path(sys.executable).parent if getattr(sys,"frozen",False) else BASE
        with desktop_server(home,sync_root=None if check else root/"sync",
                            preload=not check,watch_resets=not check,watch_quota=not check) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            show(url, TITLE, ICON, capture_directory(home), instance, server, check)


def check_package(home):
    """Exercise monitoring and request details without creating a browser profile."""
    import ssl
    from desktop_actions import SessionTools
    from preview.usage_stream import open_rollout
    ssl.create_default_context()
    # A single Zstandard frame containing one uncompressed "{}\n" block.
    sample = home/"sample.jsonl.zst"
    sample.write_bytes(bytes.fromhex("28 b5 2f fd 20 03 19 00 00 7b 7d 0a"))
    with open_rollout(sample) as stream:
        if stream.readline()!=b"{}\n" or stream.readline():
            raise RuntimeError("无法解压模拟历史日志")
    with desktop_server(home) as server:
        data = json.loads(server.read_sessions(1))
        if data["capturing"] or [s["requested"] for s in data["rows"]] != ["selfcheck-model"]:
            raise RuntimeError("无法读取模拟请求的模型")
        rows = SessionTools(server).records(data["rows"][0]["key"])["rows"]
        if [r["response"] for r in rows] != ["selfcheck-response"]:
            raise RuntimeError("无法读取模拟请求的明细")


@contextmanager
def isolated_profile():
    keys = ["LOCALAPPDATA"] if sys.platform == "win32" else ["HOME"]
    if sys.platform == "linux":
        keys += ["XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"]
    original = {key: os.environ.get(key) for key in keys}
    with tempfile.TemporaryDirectory(prefix="Tokki-check-", ignore_cleanup_errors=True) as temp:
        home = Path(temp).resolve()
        for key in keys:
            os.environ[key] = str(home / key) if key.startswith("XDG_") else str(home)
        try:
            yield home
        finally:
            for key, value in original.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def self_check(*, package_only=False):
    """Keep synthetic sessions, history and preferences out of the user's profile."""
    with isolated_profile() as home:
        (home / "sessions").mkdir()
        log = home / "sessions" / "sample.jsonl"
        now = datetime.now(timezone.utc)
        event = {
            "timestamp": now.isoformat(), "type": "token_usage_record",
            "payload": {
                "thread_id": "sample", "turn_id": "demo", "response_id": "selfcheck-response",
                "model": "selfcheck-model", "usage": {"output_tokens": 12},
                "turn_token_usage": {"output_tokens": 12},
            },
        }
        log.write_text(json.dumps(event, separators=(",", ":")) + "\n", encoding="utf-8")
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,0)",
                       ("sample", "自检会话", "selfcheck-model", str(log), int(now.timestamp())))
            db.commit()
        if package_only:
            check_package(home)
        else:
            run(home, check=True)


def main():
    package_only = sys.argv[1:] == ["--check-package"]
    prediction_only = sys.argv[1:] == ["--check-forecast"]
    check = package_only or prediction_only or sys.argv[1:] == ["--check"]
    try:
        if sys.platform == "darwin" and getattr(sys, "frozen", False):
            import certifi
            os.environ.setdefault("SSL_CERT_FILE", certifi.where())
        if prediction_only:
            feed = ResetFeed()
            feed.refresh(time.time())
            return 0 if feed.view(time.time())["state"]=="ok" else 1
        if sys.platform == "win32":
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        if check:
            if sys.platform == "win32" and getattr(sys, "frozen", False) and ctypes.windll.kernel32.GetConsoleWindow():
                raise RuntimeError("桌面程序不应附加控制台")
            self_check(package_only=package_only)
        else:
            run(codex_home())
    except Exception as exc:
        if sys.platform == "linux" and not check:
            from linux.window import show_error
            show_error(TITLE, exc)
            return 1
        if sys.platform == "darwin" and not check and getattr(sys, "frozen", False):
            from AppKit import NSAlert
            alert = NSAlert.alloc().init()
            alert.setMessageText_("无法打开 Codex 侦探姬")
            alert.setInformativeText_(str(exc) if isinstance(exc, RuntimeError) else
                                      f"请检查应用是否完整，以及个人文件夹的读写权限。({type(exc).__name__})")
            alert.runModal()
            return 1
        if sys.stderr is not None:
            raise
        if check:
            return 1
        if isinstance(exc, FileNotFoundError):
            reason = "文件不完整，请重新解压应用并保留 _internal 文件夹。"
        elif isinstance(exc, PermissionError):
            reason = "无法访问本机目录，请检查当前用户的读写权限。"
        elif isinstance(exc, sqlite3.Error):
            reason = "无法打开本机历史库，请检查磁盘空间和读写权限。"
        else:
            reason = str(exc) if isinstance(exc, RuntimeError) else "请检查应用文件与 WebView2 运行环境。"
        ctypes.windll.user32.MessageBoxW(None, f"{reason}\n\n{type(exc).__name__}", TITLE, 0x10)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
