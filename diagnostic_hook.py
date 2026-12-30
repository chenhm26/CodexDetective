"""Short-lived Codex hook. Consume one event without starting a desktop window."""
import ctypes
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing

BROWSER_TEST = re.compile(
    r"\b(?:playwright(?:\.cmd)?\s+(?:test|open|codegen|screenshot|pdf|run-server)|"
    r"playwright-cli\s+(?:open|launch)|(?:chromium|chrome|msedge)(?:\.exe)?[\"']?\s+--|"
    r"chromium\s*\.\s*(?:launch|launch_server|launchServer|launch_persistent_context|launchPersistentContext)\s*\()",
    re.I,
)


def browser_decision(event, check):
    tool = event.get("tool_input")
    if event.get("hook_event_name") != "PreToolUse" or event.get("tool_name") != "Bash" or not isinstance(tool, dict):
        return {}
    command = tool.get("command")
    if not isinstance(command, str) or not BROWSER_TEST.search(command):
        return {}
    try:
        status = check()
    except OSError:
        status = {}
    if status.get("state") == "local" and status.get("locked") is False and status.get("failures") == 0:
        return {}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "侦探姬未确认 Windows 本机账户未锁定且验证失败为零。请暂停浏览器测试，勿重试。",
    }}


def hook_result(topic, event, folder, check=None, now=None):
    if topic == "browser":
        return browser_decision(event, check)
    if event.get("hook_event_name") != "PostCompact" or event.get("trigger") != "auto":
        return {}
    ids = [event.get(k) for k in ("session_id", "turn_id")]
    if not all(isinstance(v, str) and 0 < len(v) <= 256 for v in ids):
        return {}
    key = hashlib.sha256(json.dumps(ids).encode()).hexdigest()
    stamp = int(time.time() if now is None else now)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "automatic-compaction.sqlite"
    if path.is_symlink() or folder.is_symlink():
        raise OSError("linked counter file")
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS recent (turn TEXT, at INTEGER)")
        db.execute("DELETE FROM recent WHERE at<? OR at>?", (stamp-600, stamp))
        db.execute("INSERT INTO recent VALUES (?,?)", (key, stamp))
        count = db.execute("SELECT count(*) FROM recent WHERE turn=?", (key,)).fetchone()[0]
        if count >= 3:
            db.execute("DELETE FROM recent WHERE turn=?", (key,))
            return {"continue": False, "stopReason": "侦探姬已停止本轮。10 分钟内自动压缩 3 次，请核对进度后再继续。"}
    return {}


def pipe(number, mode):
    stream = sys.stdin if mode == "rb" else sys.stdout
    if stream is not None:
        return stream.buffer
    # A Windows GUI build can inherit redirected handles without Python stream objects.
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.restype = ctypes.c_void_p
    handle = kernel.GetStdHandle(number)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError("missing hook pipe")
    flags = os.O_BINARY | (os.O_RDONLY if mode == "rb" else os.O_WRONLY)
    return os.fdopen(msvcrt.open_osfhandle(handle, flags), mode)


def main(topic):
    try:
        event = json.loads(pipe(-10, "rb").read(1048577))
        if not isinstance(event, dict):
            return 1
        if topic == "browser":
            from windows_account import read_account
            result = hook_result(topic, event, None, read_account)
        else:
            from codex_speed import codex_home
            from desktop_capture import capture_directory
            result = hook_result(topic, event, capture_directory(codex_home()))
        output = pipe(-11, "wb")
        output.write(json.dumps(result).encode("ascii") + b"\n")
        output.flush()
        return 0
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, sqlite3.Error):
        return 1
