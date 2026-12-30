"""Private desktop operations. Nothing in this module is an HTTP endpoint."""

import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.error import HTTPError
from uuid import uuid4

from codex_speed import Session
from desktop_update import AuthorizationError, apply, finish_windows, prepare
from desktop_health import ACTIONS as HEALTH_ACTIONS, DesktopHealth
from diagnostic_protection import TOPICS
from details import RecordSnapshot, export_csv
from desktop_capture import DesktopAliasUnavailable, capture_target, desktop_running, launch_desktop
from model_audit import MODEL, Reports
from preview.history import digest
from probe import run_probe
from updates import NoPackage, packaged_channel
from monitor_settings import NOTICES, valid_preferences
from window_frame import COMMANDS, RESIZE_HITS, valid_lens_mask

UPDATE_INTERVAL = 60 * 60
SSH_SETTINGS = "codex://settings/connections/ssh"


def allowed_external(url):
    # Only the settings page. Host names and commands must never come from a session.
    return url in ("https://learn.chatgpt.com/docs/pricing", "https://developers.openai.com/api/docs/pricing/",
                   SSH_SETTINGS)


def open_external(url, opener, send):
    if not allowed_external(url):
        return
    try:
        # Windows returns None on success. NSWorkspace reports a boolean.
        opened = opener(url)
    except OSError:
        opened = False
    if opened is False:
        send({"sshSettingsUnavailable": True} if url == SSH_SETTINGS else
             {"monitorError": "无法打开链接，请检查默认浏览器。"})


FIELDS = {
    **HEALTH_ACTIONS,
    **{name: set() for name in COMMANDS},
    "window.resize": {"edge"},
    "window.outline": {"mask"},
    "window.choose": {"choice", "value"},
    "window.rules.inspect": set(),
    "window.rules.apply": {"confirm", "revision"},
    "window.rules.undo": {"confirm", "revision"},
    "preferences": {"value"},
    "sync.control": {"op","code"},
    "peaks.control": {"op"},
    "notice": {"kind"},
    "pin": {"enabled"},
    "compact": {"enabled"},
    "billing.day": {"day"},
    "quota.refresh": set(),
    "update.check": set(),
    "update.restart": {"confirm"},
    "capture.start": {"confirm"},
    "capture.cancel": set(),
    "records": {"key"},
    "records.close": {"key", "snapshot"},
    "import": set(),
    "export": {"key", "differences"},
    "probe": {"key", "model", "confirm"},
}


def parse_request(url, source, payload, *, windows=True):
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
    if not isinstance(action, str) or action not in FIELDS:
        return None
    fields = FIELDS[action]
    # Keep the original key-only request for older embedded pages.
    if action == "records" and "page" in data:
        fields = fields | {"page", "differences", "snapshot"}
        if type(data["page"]) is not int or not 1 <= data["page"] < 2**53:
            return None
    elif action == "export" and "snapshot" in data:
        fields = fields | {"snapshot"}
    if set(data) != fields | {"id", "action"}:
        return None
    if action.startswith("protection.") and data["topic"] not in TOPICS:
        return None
    if not windows and data.get("topic") in ("browser", "encoding"):
        return None
    if "selection" in data:
        service = data.get("topic")
        pattern = "default" if service and service != "mcp" else "[a-f0-9]{32}"
        if not isinstance(data["selection"], str) or not re.fullmatch(pattern, data["selection"]):
            return None
    if action == "disk.open" and (not isinstance(data["location"], str)
                                  or not re.fullmatch("[a-z]{3,12}|git-[a-f0-9]{16}", data["location"])):
        return None
    if "snapshot" in data:
        token = data["snapshot"]
        opening = action == "records" and data["page"] == 1 and token is None
        if not opening and (not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token)):
            return None
    if "confirm" in data and data["confirm"] is not True:
        return None
    if "revision" in data and (not isinstance(data["revision"], str)
                               or not re.fullmatch("[a-f0-9]{64}", data["revision"])):
        return None
    if action == "window.resize" and (not isinstance(data["edge"], str) or data["edge"] not in RESIZE_HITS):
        return None
    if action == "window.outline" and not valid_lens_mask(data["mask"]):
        return None
    if action == "window.choose":
        choice, value = data["choice"], data["value"]
        if choice not in ("tray", "exit", "cancel"):
            return None
        if value is not None and (not valid_preferences(value) or value.get("closeAction") != choice):
            return None
    if action == "preferences" and not valid_preferences(data["value"]):
        return None
    if action == "peaks.control" and data["op"] not in ("status", "refresh", "join", "joinAll", "leave"):
        return None
    if action == "sync.control":
        if data["op"] not in ("create","join","show","off","refresh") or not isinstance(data["code"],str):
            return None
        if data["op"]=="join":
            if not re.fullmatch(r"[A-Za-z0-9_-]{40}",data["code"]):
                return None
        elif data["code"]:
            return None
    # Only the native update channel may trigger a release notification.
    if action == "notice" and (not isinstance(data["kind"], str) or data["kind"] not in NOTICES
                               or data["kind"] == "update"):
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
        self.snapshot = None
        self.source = None
        self.version = None

    def session(self, key):
        with self.server.lock:
            for s in self.server.monitor.sessions.values():
                if digest(s.thread)[:16] == key:
                    return s
        raise ActionError("会话已移出监控列表，请重新选择。")

    def saved_records(self, key, snapshot):
        if self.snapshot is None or key != self.key or snapshot != self.version:
            raise ActionError("原始明细已变更，请刷新明细。")
        return self.snapshot

    def close_records(self, key, snapshot):
        if key != self.key or snapshot != self.version:
            return False
        self.key = self.source = self.snapshot = self.version = None
        return True

    def records(self, key, *, page=None, differences=False, snapshot=None):
        if snapshot is not None:
            saved = self.saved_records(key, snapshot)
            return dict(saved.view(page, differences), key=key, snapshot=snapshot)
        entry = self.session(key)
        monitor = self.server.monitor
        path = entry.path.resolve()
        if path.suffix != ".jsonl" or not path.is_relative_to((monitor.home / "sessions").resolve()):
            raise ActionError("会话日志路径无效。")
        source = self.source
        if source is None or source.thread != entry.thread or source.path != path:
            source = Session(entry.thread)
        # A failed append may have advanced the parser. Retry from a fresh
        # reader, keeping the last successful immutable snapshot usable.
        self.source = None
        source.read(path, full=True)
        source.samples.clear()  # Only the live monitor needs a rolling minute.
        # For a short log, prepare lookups outside the lock instead of copying
        # a much larger capture index. The locked lookup uses the latest reader.
        receipts = None
        if len(monitor.reports.captured) > len(source.calls):
            receipts = {c.response: digest(c.response) for c in source.calls if c.response}
        # Freeze the immutable evidence before releasing the live monitor.
        # Comparing a long log and formatting pages must not block sampling.
        with self.server.lock:
            reports = monitor.reports.copy_for_records(source, receipts)
        saved = RecordSnapshot(source, reports, entry.provider, receipts)
        result = saved.view(page, differences)
        self.key, self.snapshot = key, saved
        self.version = uuid4().hex if page is not None else None
        result["key"] = key
        if page is not None:
            self.source = source
            result["snapshot"] = self.version
        return result

    def import_file(self, path):
        reports = Reports()
        count = reports.import_text(path.read_text(encoding="utf-8-sig"))
        if count:
            with self.server.lock:
                self.server.monitor.reports.merge_imports(reports)
                self.server.cache.clear()
        return count

    def export_file(self, key, differences, path, snapshot=None):
        if path.suffix.lower() != ".csv":
            raise ActionError("请重新打开原始明细并选择 CSV 文件。")
        saved = self.saved_records(key, snapshot)
        indices = saved.indices(differences)
        export_csv(path, saved.rows(indices))
        return len(indices)

    def probe(self, key, model):
        if not MODEL.fullmatch(model) or self.session(key).model != model:
            raise ActionError("会话模型已变更，请重新确认。")
        try:
            return run_probe(model)
        except FileNotFoundError as exc:
            raise ActionError("找不到 Codex 命令行程序，请检查安装和启动环境。") from exc


def discard_result(future):
    if not future.cancelled() and future.exception() is None:
        future.result().discard()


class DesktopActions:
    """Receive validated messages, keeping file dialogs on the GUI thread and I/O off it."""

    def __init__(self, server, send, choose_file, set_pin, set_compact=None, *, auto_check=False,
                 diagnostics=False, exit_for_update=None):
        self.tools = SessionTools(server)
        self.send = send
        self.choose_file = choose_file
        self.set_pin = set_pin
        self.set_compact = set_compact
        self.worker = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tokki-tools")
        self.capture = CaptureFlow(server.monitor.home, self.worker.submit)
        self.health = DesktopHealth(server, self.worker.submit, send) if diagnostics else None
        self.job = None
        self.last_phase = None
        self.channel = packaged_channel()
        self.auto_check = auto_check
        self.next_update_check = 0
        self.manual_check = False
        self.exit_for_update = exit_for_update
        self.applying = self.preparing = self.staged = None
        self.update_version = self.pending_update = None
        self.last_update = {}
        self.check = None
        if exit_for_update and finish_windows():
            self.last_update = {"state":"failed", "error":"上次更新未完成，请检查程序目录的写入权限后重试。"}
            self.next_update_check = float("inf")
        elif auto_check and self.channel.feed:
            self.check = self.worker.submit(self.channel.check)
            self.last_update = {"state":"checking"}

    def set_auto_check(self, enabled):
        if enabled != self.auto_check:
            self.auto_check = enabled
            self.next_update_check = 0
            self.pending_update = None
            if not enabled and self.preparing and not self.manual_check:
                self.channel.cancel.set()

    def replay_update(self):
        if self.last_update:
            self.send({"update":self.last_update})

    def publish_update(self, **status):
        self.last_update = status
        self.send({"update":status})

    def poll_updates(self, now):
        # Use the native window's monotonic clock, including when the WebView is hidden.
        if self.applying:
            if self.applying.done():
                self.finish_restart()
            return
        if self.staged:
            return
        if self.preparing:
            if self.preparing.done():
                self.finish_preparation()
            elif self.last_update.get("progress") != self.channel.progress:
                self.publish_update(state="preparing", version=self.last_update["version"],
                                    progress=self.channel.progress)
            return
        if not self.check:
            if self.auto_check and self.channel.feed and now >= self.next_update_check:
                self.check = self.worker.submit(self.channel.check)
                self.publish_update(state="checking")
            return
        if not self.check.done():
            return
        check, self.check = self.check, None
        self.next_update_check = now + UPDATE_INTERVAL
        if not self.manual_check and not self.auto_check:
            self.publish_update()
            return
        try:
            tag = check.result()
        except NoPackage:
            self.publish_update(state="unavailable")
        except HTTPError as exc:
            self.publish_update(state="unpublished" if exc.code == 404 else "failed")
        except (ValueError, OSError, HTTPException, RecursionError):
            self.publish_update(state="failed")
        else:
            if tag:
                self.channel.progress = 0
                self.channel.cancel.clear()
                self.publish_update(state="preparing", version=tag, progress=0)
                self.preparing = self.worker.submit(prepare, self.channel)
                return
            self.publish_update(state="current")
        self.manual_check = False

    def finish_preparation(self):
        future, self.preparing = self.preparing, None
        manual, self.manual_check = self.manual_check, False
        if not manual and not self.auto_check:
            discard_result(future)
            self.publish_update()
            return
        try:
            self.staged = future.result()
        except NoPackage:
            self.publish_update(state="unavailable")
        except PermissionError:
            self.publish_update(state="failed", error="无法写入程序目录，请检查权限后重试。")
        except Exception:
            self.publish_update(state="failed", error="更新下载或校验失败，当前版本仍可使用。")
        else:
            self.update_version = self.staged.version
            self.pending_update = None if manual else self.update_version
            self.publish_update(state="ready", version=self.update_version)

    def finish_restart(self):
        future, self.applying = self.applying, None
        try:
            future.result()
        except AuthorizationError:
            self.publish_update(state="ready", version=self.update_version, error="未获得系统授权，可再次确认重启。")
        except Exception:
            self.worker.submit(self.staged.discard)
            self.staged = self.update_version = None
            self.publish_update(state="failed", error="更新未完成，请检查磁盘空间和程序目录权限后重试。")
        else:
            self.staged = None
            self.tools.server.restart_after_update = True
            self.exit_for_update()

    def request_update(self, data):
        rid = data["id"]
        if data["action"] == "update.restart":
            if data.get("confirm") is not True or not self.staged or not self.exit_for_update:
                self.send({"id":rid, "error":"更新尚未就绪，请稍后再试。"})
                return
            self.pending_update = None
            self.applying = self.worker.submit(apply, self.staged)
            self.publish_update(state="applying", version=self.update_version)
        elif not self.channel.feed:
            self.send({"id":rid, "error":"无法读取更新地址，请检查应用是否完整。"})
            return
        elif self.preparing or self.staged:
            self.replay_update()
        else:
            if not self.check:
                self.check = self.worker.submit(self.channel.check)
            self.manual_check = True
            self.publish_update(state="checking")
        self.send({"id":rid, "result":None})

    def request(self, data):
        action, rid = data["action"], data["id"]
        if action=="quota.refresh":
            check = self.tools.server.history.quota_check
            if check:
                check.request()
                self.send({"id":rid,"result":check.view()})
            else:
                self.send({"id":rid,"error":"当前窗口未启用额度核对。"})
            return
        if action == "peaks.control":
            board = self.tools.server.leaderboard
            if board:
                self.send({"id":rid, "leaderboard":board.control(data["op"])})
            return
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
        if self.job or self.applying:
            self.send({"id":rid, "error":"上一项操作尚未完成，请稍后再试。"})
            return
        if action == "records.close":
            self.send({"id":rid, "result":self.tools.close_records(data["key"], data["snapshot"])})
            return
        if action == "records" and data.get("snapshot") is not None:
            # Reading one cached page needs no disk I/O or extra timer tick.
            try:
                page = self.tools.records(data["key"], page=data["page"], differences=data["differences"],
                                          snapshot=data["snapshot"])
            except (ValueError, OSError, OverflowError):
                self.send({"id":rid, "error":"无法读取此页，请刷新明细。"})
            else:
                self.send({"id":rid, "result":page})
            return
        if action in HEALTH_ACTIONS:
            if not self.health:
                self.send({"id":rid, "error":"当前窗口不支持本机诊断。"})
                return
            job = self.worker.submit(self.health.request, data)
        elif action.startswith("window.rules."):
            from browser_rules import browser_rules
            job = self.worker.submit(browser_rules, self.tools.server.monitor.home,
                                     action.removeprefix("window.rules."), data.get("revision"))
        elif action=="billing.day":
            job = self.worker.submit(self.tools.server.history.set_billing_day,data["day"])
        elif action in ("update.check", "update.restart"):
            self.request_update(data)
            return
        elif action in ("import", "export"):
            if action == "export":
                try:
                    self.tools.saved_records(data["key"], data.get("snapshot"))
                except ActionError as exc:
                    self.send({"id":rid, "error":str(exc)})
                    return
            path = self.choose_file(action)
            if not path:
                self.send({"id":rid, "result":None})
                return
            if action == "import":
                job = self.worker.submit(self.tools.import_file, path)
            else:
                job = self.worker.submit(self.tools.export_file, data["key"], data["differences"], path,
                                         data.get("snapshot"))
        elif action == "records":
            job = self.worker.submit(self.tools.records, data["key"], page=data.get("page"),
                                     differences=data.get("differences", False))
        elif action == "probe":
            job = self.worker.submit(self.tools.probe, data["key"], data["model"])
        else:
            return
        self.job = rid, job

    def tick(self, now):
        self.capture.tick(now, self.tools.server.monitor.reports.active)
        self.poll_updates(now)
        if self.health:
            self.health.tick(now)
        if self.last_phase != self.capture.phase:
            self.last_phase = self.capture.phase
            self.send({"phase":self.last_phase})
        if not self.job or not self.job[1].done():
            return
        rid, job = self.job
        self.job = None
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
        self.channel.cancel.set()
        if self.preparing:
            self.preparing.add_done_callback(discard_result)
            self.preparing = None
        if self.staged and not self.applying:
            self.staged.discard()
            self.staged = None
        self.worker.shutdown(wait=False, cancel_futures=True)
