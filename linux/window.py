"""GTK desktop shell for the local, read-only monitor."""

import json
import secrets
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
gi.require_version("Notify", "0.7")
from gi.repository import GLib, Gtk, Notify, WebKit2 as WebKit

from desktop_actions import DesktopActions, allowed_external
from linux.host import message
from monitor_settings import MINI_LAYOUTS, NOTICES, allowed_notice, notice_title
from window_frame import fit_window_position


def size_mini(win, style, position):
    size, minimum = MINI_LAYOUTS[style]
    win.set_size_request(*minimum)
    win.resize(*size)
    if position is not None:
        restore_position(win, position, size)


def show_error(title, exc):
    if not Gtk.init_check()[0]:
        raise RuntimeError("请在 Linux 图形桌面中打开侦探姬。") from exc
    dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                               text="无法打开 Codex 侦探姬")
    dialog.set_title(title)
    dialog.format_secondary_text(str(exc) if isinstance(exc, RuntimeError) else
                                 f"请检查应用文件和个人目录的读写权限。（{type(exc).__name__}）")
    dialog.run()
    dialog.destroy()


def bridge_script(url, token):
    # WebKitGTK's message signal lacks frame metadata. Give only the initial
    # top-level document a private sender, never the HTTP page or its subframes.
    source = f"""(() => {{
        if (location.href !== {json.dumps(url)}) return
        const channel = window.webkit.messageHandlers.codexDetective
        const send = channel.postMessage.bind(channel)
        window.codexDetective = {{ postMessage: data => send({json.dumps(token)} + data) }}
    }})()"""
    return WebKit.UserScript.new(source, WebKit.UserContentInjectedFrames.TOP_FRAME,
                                 WebKit.UserScriptInjectionTime.START, None, None)


def restore_position(win, position, size):
    # Window managers without global coordinates may ignore move requests.
    x, y = position
    monitor = win.get_display().get_monitor_at_point(x + size[0] // 2, y + size[1] // 2)
    area = monitor.get_workarea()
    win.move(*fit_window_position(position, size, (area.x, area.y, area.width, area.height)))


class Window:
    def __init__(self, title, profile, server, check):
        self.server = server
        self.check = check
        self.url = f"http://127.0.0.1:{server.server_port}/"
        self.prefs = server.preferences
        self.template = server.page.replace(b' data-desktop="1"', b' data-desktop="1" data-platform="linux"', 1)
        server.page = self.prefs.embed(self.template)
        self.lock = profile / "window.lock"
        self.stamp = self.lock.stat().st_mtime_ns
        self.requests = deque()
        self.downloads = {}
        self.notices = {}
        self.normal = self.error = None
        self.mini_position = None
        self.pinned = self.loaded = self.testing = False
        self.deadline = time.monotonic() + 40

        self.win = Gtk.Window(title=title)
        self.win.set_icon_from_file(str(Path(__file__).resolve().parents[1] / "preview/public/detective.png"))
        self.win.set_default_size(1200, 800)
        self.win.set_size_request(320, 320)
        self.win.connect("delete-event", self.close)
        self.win.connect("key-press-event", self.key_press)
        self.context = WebKit.WebContext.new_ephemeral()
        self.context.connect("download-started", self.download)
        self.web = WebKit.WebView.new_with_context(self.context)
        self.web.connect("decide-policy", self.decide)
        self.web.connect("load-changed", self.load_changed)
        self.web.connect("load-failed", self.load_failed)
        self.web.connect("web-process-terminated", self.terminated)
        self.token = secrets.token_hex(32)
        manager = self.web.get_user_content_manager()
        manager.connect("script-message-received::codexDetective", self.receive)
        if not manager.register_script_message_handler("codexDetective"):
            raise RuntimeError("无法连接 Linux 桌面工具。")
        manager.add_script(bridge_script(self.url, self.token))
        overlay = Gtk.Overlay()
        overlay.add(self.web)
        self.opening = Gtk.Label(label=server.startup_text())
        overlay.add_overlay(self.opening)
        self.win.add(overlay)
        self.tools = DesktopActions(server, self.send, self.choose, self.pin, self.compact,
                                    diagnostics=not check, auto_check=not check and self.prefs.auto_check,
                                    exit_for_update=None if check else self.stop)

    def decide(self, view, decision, kind):
        if kind == WebKit.PolicyDecisionType.RESPONSE:
            return False
        action = decision.get_navigation_action()
        target = action.get_request().get_uri()
        if kind == WebKit.PolicyDecisionType.NAVIGATION_ACTION and target == self.url:
            decision.use()
        elif not self.check and view.get_uri() == self.url and target.startswith("blob:" + self.url):
            decision.download()
        else:
            decision.ignore()
            if (not self.check and view.get_uri() == self.url and action.is_user_gesture()
                    and action.get_navigation_type() == WebKit.NavigationType.LINK_CLICKED
                    and allowed_external(target)):
                try:
                    Gtk.show_uri_on_window(self.win, target, Gtk.get_current_event_time())
                except GLib.Error:
                    self.send({"monitorError": "无法打开链接，请检查默认浏览器。"})
        return True

    def receive(self, manager, result):
        value = result.get_js_value()
        if not value.is_string():
            return
        raw = value.to_string()
        if raw.startswith(self.token):
            data = message(self.url, self.web.get_uri(), raw[len(self.token):], self.check)
            if data:
                self.requests.append(data)

    def send(self, data):
        if self.web.get_uri() == self.url:
            payload = json.dumps(data, ensure_ascii=True)
            script = "window.dispatchEvent(new MessageEvent('codex-detective',{data:" + payload + "}))"
            self.web.evaluate_javascript(script, -1, None, None, None, None)

    def load_changed(self, view, event):
        if event == WebKit.LoadEvent.FINISHED and view.get_uri() == self.url:
            self.loaded = True
            self.tools.replay_update()
            self.opening.hide()
            self.compact(False)

    def load_failed(self, view, event, url, error):
        if not self.loaded:
            self.stop("本机监控页面加载失败，请重新打开应用。")
        return True

    def terminated(self, view, reason):
        self.stop("监控页面已意外退出，请重新打开应用。")

    def pin(self, enabled):
        self.pinned = enabled
        self.win.set_keep_above(enabled)

    def compact(self, enabled):
        if enabled and self.normal is None:
            self.normal = self.win.get_size(), self.win.get_position(), self.win.is_maximized(), self.pinned
            self.win.unmaximize()
            size_mini(self.win, self.prefs.mini_settings["miniSize"], self.mini_position)
            self.win.props.opacity = self.prefs.mini_opacity
            self.pin(self.prefs.mini_settings["miniPinned"])
        elif not enabled and self.normal is not None:
            self.mini_position = self.win.get_position()
            size, position, maximized, pinned = self.normal
            self.normal = None
            self.win.props.opacity = 1.0
            self.win.set_size_request(320, 320)
            self.win.resize(*size)
            restore_position(self.win, position, size)
            if maximized:
                self.win.maximize()
            self.pin(pinned)

    def choose(self, action, name=None):
        importing = action == "import"
        if importing:
            title, patterns = "选择本地回包文件", ("json", "jsonl", "sse", "txt")
        else:
            if name:
                title = "导出脱敏报表"
            else:
                title, name = "导出请求明细", time.strftime("CodexDetective-%Y%m%d-%H%M%S.csv")
            patterns = (Path(name).suffix[1:],)
        mode = Gtk.FileChooserAction.OPEN if importing else Gtk.FileChooserAction.SAVE
        dialog = Gtk.FileChooserNative.new(title, self.win, mode, "打开" if importing else "保存", "取消")
        dialog.set_modal(True)
        dialog.set_local_only(True)
        if not importing:
            dialog.set_current_name(name)
            dialog.set_do_overwrite_confirmation(True)
        types = Gtk.FileFilter()
        types.set_name("、".join(p.upper() for p in patterns))
        for suffix in patterns:
            types.add_pattern("*." + suffix)
        dialog.add_filter(types)
        try:
            if dialog.run() == Gtk.ResponseType.ACCEPT and dialog.get_filename():
                path = Path(dialog.get_filename())
                if path.suffix.lower()[1:] not in patterns:
                    raise ValueError("文件扩展名不匹配")
                return path
        finally:
            dialog.destroy()

    def download(self, context, download):
        if (self.check or download.get_web_view() != self.web or self.web.get_uri() != self.url
                or not download.get_request().get_uri().startswith("blob:" + self.url)):
            download.cancel()
            return
        download.connect("decide-destination", self.destination)
        download.connect("failed", self.download_failed)
        download.connect("finished", self.download_finished)

    def destination(self, download, filename):
        name = Path(filename).name
        if Path(name).suffix not in (".csv", ".xlsx"):
            download.cancel()
            return True
        folder = tempfile.TemporaryDirectory(prefix="CodexDetective-report-")
        self.downloads[download] = folder, name
        download.set_destination((Path(folder.name) / name).as_uri())
        return True

    def download_failed(self, download, error):
        if download in self.downloads:
            self.downloads.pop(download)[0].cleanup()
        self.send({"monitorError": "无法导出报表，请重试。"})

    def download_finished(self, download):
        if download in self.downloads:
            folder, name = self.downloads.pop(download)
            self.requests.append({"action": "report", "folder": folder, "name": name})

    def notice(self, kind):
        if self.normal and self.win.is_visible() and self.web.get_mapped():
            return
        if not allowed_notice(self.prefs.value, kind, time.time()):
            return
        if not Notify.is_initted():
            Notify.init("Codex 侦探姬")
        notification = Notify.Notification.new(notice_title(kind), NOTICES[kind], "codex-detective")
        notification.add_action("default", "查看", self.open_notice, kind)
        self.notices[kind] = notification
        return notification.show()

    def open_notice(self, notification, action, kind):
        self.compact(False)
        self.win.present()
        self.send({"showUpdate" if kind == "update" else "showAlerts": True})

    def handle(self, data):
        action = data["action"]
        if action == "sync.control":
            if not self.check and self.server.resets and self.server.resets.sync:
                self.send({"deviceSync":self.server.resets.sync.control(data["op"],data["code"])})
            return
        if action == "preferences":
            style = self.prefs.mini_settings["miniSize"]
            self.prefs.save(data["value"])
            if self.normal is not None:
                if style != self.prefs.mini_settings["miniSize"]:
                    size_mini(self.win, self.prefs.mini_settings["miniSize"], self.win.get_position())
                self.pin(self.prefs.mini_settings["miniPinned"])
            self.tools.set_auto_check(not self.check and self.prefs.auto_check)
            self.server.page = self.prefs.embed(self.template)
        elif action == "notice":
            try:
                self.notice(data["kind"])
            except GLib.Error:
                self.send({"monitorError": "系统通知未发出，请检查桌面通知设置。"})
        elif action == "report":
            with data["folder"] as folder:
                path = self.choose("report", data["name"])
                if path:
                    shutil.copyfile(Path(folder) / data["name"], path)
        else:
            self.tools.request(data)

    def tick(self):
        try:
            self.refresh()
        except Exception as exc:
            self.stop(f"窗口刷新失败（{type(exc).__name__}）。请重新打开应用。")
        return True

    def refresh(self):
        now = time.monotonic()
        if (self.check or not self.loaded) and now > self.deadline:
            self.stop("本机监控页面启动超时。")
            return
        if not self.loaded:
            self.opening.set_text(self.server.startup_text())
            return
        stamp = self.lock.stat().st_mtime_ns
        if stamp != self.stamp:
            self.stamp = stamp
            self.win.present()
        if self.requests:
            data = self.requests.popleft()
            try:
                self.handle(data)
            except (OSError, ValueError, GLib.Error) as exc:
                if data["action"] == "preferences":
                    self.send(self.prefs.save_error())
                elif data["action"] == "report":
                    self.send({"monitorError": "保存失败，请检查扩展名及目标文件夹的写入权限。"})
                else:
                    self.send({"id": data["id"], "error": f"请检查文件类型和读写权限。（{type(exc).__name__}）"})
        self.tools.tick(now)
        if not self.check:
            self.prefs.notify_update(self.tools.pending_update, self.notice)
        if self.check and not self.testing:
            from desktop_selfcheck import probe
            self.testing = True
            self.web.evaluate_javascript(probe, -1, None, None, None, self.checked)

    def checked(self, view, result):
        self.testing = False
        try:
            value = view.evaluate_javascript_finish(result)
        except GLib.Error as exc:
            self.stop(f"无法执行窗口自检。{exc.message}")
            return
        if value.is_string() and value.to_string() == "ready":
            self.stop(None if self.normal is None and self.pinned else "还原主窗口或置顶自检失败。")

    def key_press(self, window, event):
        from gi.repository import Gdk
        if event.state & Gdk.ModifierType.CONTROL_MASK and event.keyval in (Gdk.KEY_q, Gdk.KEY_w):
            self.stop()
            return True
        return False

    def close(self, window, event):
        self.stop()
        return True

    def stop(self, reason=None):
        self.error = reason
        Gtk.main_quit()

    def run(self):
        timer = GLib.timeout_add(150, self.tick)
        try:
            self.win.show_all()
            self.web.load_uri(self.url)
            Gtk.main()
        finally:
            GLib.source_remove(timer)
            self.tools.close()
            self.web.get_user_content_manager().unregister_script_message_handler("codexDetective")
            for download in list(self.downloads):
                download.cancel()
            self.win.destroy()
        if self.error:
            raise RuntimeError(self.error)


def show(title, profile, server, check):
    if not Gtk.init_check()[0]:
        raise RuntimeError("请在 Linux 图形桌面中打开侦探姬。")
    GLib.set_application_name("Codex 侦探姬")
    Window(title, profile, server, check).run()
