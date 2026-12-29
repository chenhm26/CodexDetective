"""Private desktop operations. Nothing in this module is an HTTP endpoint."""

import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.error import HTTPError

from codex_speed import Session
from details import COLUMNS, export_csv, history_row, is_difference
from desktop_capture import DesktopAliasUnavailable, capture_target, desktop_running, launch_desktop
from model_audit import MODEL, Reports
from preview.history import digest
from probe import run_probe
from updates import NoPackage, packaged_channel
from monitor_settings import NOTICES, valid_preferences
from window_frame import COMMANDS, RESIZE_HITS


def allowed_external(url):
    return url in ("https://learn.chatgpt.com/docs/pricing", "https://developers.openai.com/api/docs/pricing/")


FIELDS = {
    **{name: set() for name in COMMANDS},
    "window.resize": {"edge"},
    "window.choose": {"choice", "value"},
    "preferences": {"value"},
    "notice": {"kind"},
    "pin": {"enabled"},
    "compact": {"enabled"},
    "billing.day": {"day"},
    "update.check": set(),
    "update.save": set(),
    "update.zip": set(),
    "update.dmg": set(),
    "capture.start": {"confirm"},
    "capture.cancel": set(),
    "records": {"key"},
    "import": set(),
    "export": {"key", "differences"},
    "probe": {"key", "model", "confirm"},
}


def parse_request(url, source, payload):
    """Only accept known commands from this exact top-level document."""
    if source != url or not isinstance(payload, str) or len(payload) > 2048:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or type(data.get("id")) is not int or not 0 < data["id"] < 2**53:
        return None
    action = data.get("action")
    if not isinstance(action, str) or action not in FIELDS or set(data) != FIELDS[action] | {"id", "action"}:
        return None
    if "confirm" in data and data["confirm"] is not True:
        return None
    if action == "window.resize" and (not isinstance(data["edge"], str) or data["edge"] not in RESIZE_HITS):
        return None
    if action == "window.choose":
        choice, value = data["choice"], data["value"]
        if choice not in ("tray", "exit", "cancel"):
            return None
        if value is not None and (not valid_preferences(value) or value.get("closeAction") != choice):
            return None
    if action == "preferences" and not valid_preferences(data["value"]):
        return None
    if action == "notice" and (not isinstance(data["kind"], str) or data["kind"] not in NOTICES):
        return None
    if action == "billing.day" and (type(data["day"]) is not int or not 1<=data["day"]<=31):
        return None
    for field in ("enabled", "differences"):
        if field in data and type(data[field]) is not bool:
            return None
    if "key" in data and (not isinstance(data["key"], str) or not re.fullmatch("[a-f0-9]{16}", data["key"])):
        return None
    if "model" in data and (not isinstance(data["model"], str) or not MODEL.fullmatch(data["model"])):
        return None
    return data


class CaptureFlow:
    """Poll from the UI thread. A pending process check never launches anything by itself."""

    def __init__(self, home, submit):
        self.home = home
        self.submit = submit
        self.phase = "idle"
        self.pending = None
        self.next_check = 0

    def start(self, active):
        if active or self.phase not in ("idle", "error", "timeout", "unavailable"):
            return
        self.phase = "checking"
        self.pending = self.submit(capture_target)
        self.next_check = 0

    def cancel(self):
        if self.phase in ("checking", "waiting"):
            self.pending = None
            self.phase = "idle"

    def tick(self, now, active):
        if active:
            self.pending = None
            self.phase = "idle"
            return
        if self.phase == "connecting" and now >= self.next_check:
            self.phase = "timeout"
        if self.phase == "waiting" and not self.pending and now >= self.next_check:
            self.pending = self.submit(desktop_running)
        if not self.pending or not self.pending.done():
            return
        future, self.pending = self.pending, None
        try:
            result = future.result()
        except DesktopAliasUnavailable:
            self.phase = "unavailable"
            return
        except (OSError, ValueError, subprocess.SubprocessError):
            self.phase = "error"
            return
        if self.phase == "checking":
            self.phase = "waiting"
        elif self.phase == "starting":
            self.phase = "connecting"
            self.next_check = now + 45
        elif result:
            self.next_check = now + 1.5
        else:
            self.phase = "starting"
            self.pending = self.submit(launch_desktop, self.home)


class ActionError(ValueError):
    """A fixed message safe to show in the desktop panel."""


class SessionTools:
    """Read the indexed log on demand. Keep imported evidence out of persistent history."""

    def __init__(self, server):
        self.server = server
        self.key = None
        self.rows = []

    def session(self, key):
        with self.server.lock:
            for s in self.server.monitor.sessions.values():
                if digest(s.thread)[:16] == key:
                    return s
        raise ActionError("会话已移出监控列表，请重新选择。")

    def records(self, key):
        entry = self.session(key)
        monitor = self.server.monitor
        path = entry.path.resolve()
        if path.suffix != ".jsonl" or not path.is_relative_to((monitor.home / "sessions").resolve()):
            raise ActionError("会话日志路径无效。")
        source = Session(entry.thread)
        source.read(path, full=True)
        with self.server.lock:
            rows = [history_row(c, source, monitor.reports) for c in reversed(source.calls)]
        fields = [column[0] for column in COLUMNS]
        self.key, self.rows = key, rows
        return {"provider": entry.provider, "key": key, "rows": [
            dict(zip(fields, row), difference=is_difference(row)) for row in rows
        ]}

    def import_file(self, path):
        reports = Reports()
        count = reports.import_text(path.read_text(encoding="utf-8-sig"))
        if count:
            with self.server.lock:
                for rid, fields in reports.by_id.items():
                    self.server.monitor.reports.by_id[rid].update(fields)
                self.server.cache.clear()
        return count

    def export_file(self, key, differences, path):
        if self.key != key or path.suffix.lower() != ".csv":
            raise ActionError("请重新打开原始明细并选择 CSV 文件。")
        rows = [r for r in self.rows if is_difference(r)] if differences else self.rows
        export_csv(path, rows)
        return len(rows)

    def probe(self, key, model):
        if not MODEL.fullmatch(model) or self.session(key).model != model:
            raise ActionError("会话模型已变更，请重新确认。")
        return run_probe(model)


class DesktopActions:
    """Receive validated messages, keeping file dialogs on the GUI thread and I/O off it."""

    def __init__(self, server, send, choose_file, set_pin, set_compact=None, *, auto_check=False):
        self.tools = SessionTools(server)
        self.send = send
        self.choose_file = choose_file
        self.set_pin = set_pin
        self.set_compact = set_compact
        self.worker = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tokki-tools")
        self.capture = CaptureFlow(server.monitor.home, self.worker.submit)
        self.job = None
        self.last_phase = None
        self.channel = packaged_channel()
        self.check = self.worker.submit(self.channel.check) if auto_check and self.channel.feed else None
        self.saving = False
        self.progress = None

    def update_status(self):
        try:
            tag = self.check.result()
        except NoPackage:
            return {"state":"unavailable"}
        except HTTPError as exc:
            return {"state":"unpublished" if exc.code == 404 else "failed"}
        except (ValueError, OSError, HTTPException, RecursionError):
            return {"state":"failed"}
        if not tag:
            return {"state":"current"}
        return {"state":"available", "version":tag, "actions":list(self.channel.assets)}

    def request(self, data):
        action, rid = data["action"], data["id"]
        if action in ("pin","compact"):
            handler = self.set_pin if action=="pin" else self.set_compact
            handler(data["enabled"])
            self.send({"id":rid, "result":data["enabled"]})
            return
        if action.startswith("capture."):
            if action == "capture.start":
                self.capture.start(self.tools.server.monitor.reports.active)
            else:
                self.capture.cancel()
            self.send({"id":rid, "result":self.capture.phase})
            return
        if self.job:
            self.send({"id":rid, "error":"上一项操作尚未完成，请稍后再试。"})
            return
        if action=="billing.day":
            job = self.worker.submit(self.tools.server.history.set_billing_day,data["day"])
        elif action == "update.check":
            if not self.channel.feed:
                self.send({"id":rid, "error":"更新地址不可用，请重新安装或完整解压应用。"})
                return
            if not self.check:
                self.check = self.worker.submit(self.channel.check)
            self.send({"update":{"state":"checking"}})
            self.send({"id":rid, "result":None})
            return
        elif action in ("update.save", "update.zip", "update.dmg"):
            if self.check or action not in self.channel.assets:
                self.send({"id":rid,"error":"没有可用的新版本。"})
                return
            path = self.choose_file(action)
            if not path:
                self.send({"id":rid,"result":None})
                return
            self.saving = True
            self.progress = None
            self.channel.progress = 0
            job = self.worker.submit(self.channel.save, path, action)
        elif action in ("import", "export"):
            path = self.choose_file(action)
            if not path:
                self.send({"id":rid, "result":None})
                return
            if action == "import":
                job = self.worker.submit(self.tools.import_file, path)
            else:
                job = self.worker.submit(self.tools.export_file, data["key"], data["differences"], path)
        elif action == "records":
            job = self.worker.submit(self.tools.records, data["key"])
        elif action == "probe":
            job = self.worker.submit(self.tools.probe, data["key"], data["model"])
        else:
            return
        self.job = rid, job

    def tick(self, now):
        self.capture.tick(now, self.tools.server.monitor.reports.active)
        if self.check and self.check.done():
            self.send({"update":self.update_status()})
            self.check = None
        if self.saving and self.progress != self.channel.progress:
            self.progress = self.channel.progress
            self.send({"updateProgress":self.progress})
        if self.last_phase != self.capture.phase:
            self.last_phase = self.capture.phase
            self.send({"phase":self.last_phase})
        if not self.job or not self.job[1].done():
            return
        rid, job = self.job
        self.job = None
        if self.saving:
            self.saving = False
            try:
                self.send({"id":rid,"result":job.result()})
            except (OSError, ValueError, HTTPException):
                self.send({"id":rid,"error":"更新下载或校验失败，原文件未变更。"})
            return
        try:
            result = job.result()
        except subprocess.TimeoutExpired:
            self.send({"id":rid, "error":"操作超时，请检查 Codex 登录和网络。"})
        except UnicodeError:
            self.send({"id":rid, "error":"文件编码无法读取，请选择 UTF-8 格式的回包文件。"})
        except ActionError as exc:
            self.send({"id":rid, "error":str(exc)})
        except ValueError:
            self.send({"id":rid, "error":"内容格式有误，请检查会话日志或所选文件。"})
        except Exception as exc:
            self.send({"id":rid, "error":f"操作失败（{type(exc).__name__}），请检查日志、文件权限或桌面版安装。"})
        else:
            self.send({"id":rid, "result":result})

    def close(self):
        self.capture.cancel()
        self.worker.shutdown(wait=False, cancel_futures=True)
