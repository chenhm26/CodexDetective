"""AppKit window and WKWebView. All user interaction stays on the main thread."""

import json
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path

import AppKit as A
import UserNotifications as UN
import WebKit as WK
import objc
from Foundation import NSObject, NSTimer, NSURL, NSURLRequest

from desktop_actions import DesktopActions, open_external
from macos.host import message, navigation
from monitor_settings import MINI_LAYOUTS, NOTICES, allowed_notice, notice_title
from window_frame import fit_window_position


def install_menu(app):
    bar = A.NSMenu.alloc().init()
    for title, items in (
        ("Codex 侦探姬", [("隐藏", "hide:", "h"), ("退出 Codex 侦探姬", "terminate:", "q")]),
        ("编辑", [("撤销", "undo:", "z"), ("重做", "redo:", "Z"), ("剪切", "cut:", "x"),
                ("拷贝", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")]),
        ("窗口", [("最小化", "performMiniaturize:", "m"), ("缩放", "performZoom:", ""),
                ("关闭窗口", "performClose:", "w")]),
    ):
        menu = A.NSMenu.alloc().initWithTitle_(title)
        bar.addItemWithTitle_action_keyEquivalent_(title, None, "").setSubmenu_(menu)
        for label, action, key in items:
            menu.addItemWithTitle_action_keyEquivalent_(label, action, key)
    app.setMainMenu_(bar)


def select_file(action, name=None):
    if action == "import":
        panel = A.NSOpenPanel.openPanel()
        panel.setTitle_("选择本地回包文件")
        panel.setAllowsMultipleSelection_(False)
        panel.setCanChooseDirectories_(False)
        panel.setAllowedFileTypes_(["json", "jsonl", "sse", "txt"])
    else:
        panel = A.NSSavePanel.savePanel()
        panel.setTitle_("导出脱敏报表" if name else "导出请求明细")
        name = name or time.strftime("CodexDetective-%Y%m%d-%H%M%S.csv")
        panel.setAllowedFileTypes_([Path(name).suffix[1:]])
        panel.setNameFieldStringValue_(name)
    if panel.runModal() == A.NSModalResponseOK:
        return Path(str(panel.URL().path()))


# PyObjC attaches the completion block signatures through NSObject's metadata.
# Declaring the raw Objective-C protocols here loses those block signatures.
class Delegate(NSObject):
    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        self.host.activate()
        return True

    def applicationShouldTerminate_(self, app):
        self.host.stop()
        return A.NSTerminateCancel  # Unwind the server and its workers before exiting.

    def windowWillClose_(self, notification):
        self.host.stop()

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, decide):
        host = self.host
        url = action.request().URL()
        source, frame = action.sourceFrame(), action.targetFrame()
        target = str(url.absoluteString()) if url else ""
        # The initial native load has no source document yet.
        main = (source.isMainFrame() if source else target == host.url) and (not frame or frame.isMainFrame())
        policy = navigation(host.url, target, main,
                            action.shouldPerformDownload(), action.navigationType() == WK.WKNavigationTypeLinkActivated)
        if policy == "allow":
            decide(WK.WKNavigationActionPolicyAllow)
        elif policy == "download" and not host.check:
            decide(WK.WKNavigationActionPolicyDownload)
        else:
            decide(WK.WKNavigationActionPolicyCancel)
            if policy == "external" and not host.check:
                open_external(target, lambda _: bool(A.NSWorkspace.sharedWorkspace().openURL_(url)), host.send)

    def webView_didFinishNavigation_(self, view, nav):
        if view.URL().absoluteString() == self.host.url:
            self.host.loaded = True
            self.host.tools.replay_update()
            self.host.opening.setHidden_(True)
            self.host.compact(False)

    def webView_didFailProvisionalNavigation_withError_(self, view, nav, error):
        if not self.host.loaded:
            self.host.stop("本机监控页面加载失败，请重新打开应用。")

    def webViewWebContentProcessDidTerminate_(self, view):
        self.host.stop("监控页面已意外退出，请重新打开应用。")

    def userContentController_didReceiveScriptMessage_(self, controller, event):
        host = self.host
        frame = event.frameInfo()
        if not frame or not frame.request() or not frame.request().URL() or event.webView() != host.web or not host.on_page():
            return
        data = message(host.url, frame.request().URL().absoluteString(), frame.isMainFrame(),
                       event.body(), host.check)
        if data:
            host.requests.append(data)

    def webView_navigationAction_didBecomeDownload_(self, view, action, download):
        download.setDelegate_(self)

    def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
            self, download, response, filename, complete):
        # WebKit requires a new destination. Save only after the native chooser confirms.
        name = Path(str(filename)).name
        if not self.host.on_page() or Path(name).suffix not in (".csv", ".xlsx"):
            complete(None)
            return
        folder = tempfile.TemporaryDirectory(prefix="CodexDetective-report-")
        self.host.downloads[download] = folder, name
        complete(NSURL.fileURLWithPath_(str(Path(folder.name) / name)))

    def downloadDidFinish_(self, download):
        folder, name = self.host.downloads.pop(download)
        self.host.requests.append({"action": "report", "folder": folder, "name": name})

    def download_didFailWithError_resumeData_(self, download, error, resume):
        if download in self.host.downloads:
            self.host.downloads.pop(download)[0].cleanup()
            self.host.requests.append({"action": "error", "text": "无法导出报表，请重试。"})

    def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, response, done):
        identifier = response.notification().request().identifier()
        self.host.requests.append({"action": "showUpdate" if identifier == "update" else "showAlerts"})
        done()

    def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, notification, done):
        done(UN.UNNotificationPresentationOptionBanner)

    @objc.typedSelector(b"v@:@")
    def tick_(self, timer):
        try:
            self.host.tick()
        except Exception as exc:
            self.host.stop(f"窗口刷新失败（{type(exc).__name__}）。请重新打开应用。")


def size_mini(win, style, position):
    area = (win.screen() or A.NSScreen.mainScreen()).visibleFrame()
    size, minimum = MINI_LAYOUTS[style]
    win.setContentMinSize_(minimum)
    win.setContentSize_(size)
    win.setFrameOrigin_(mini_origin(position, win.frame(), area))


def mini_origin(position, frame, area):
    if position is None:
        return A.NSMaxX(area) - frame.size.width - 18, area.origin.y + 18
    x, y = position
    width, height = frame.size.width, frame.size.height
    center = x + width / 2, y + height / 2
    for screen in A.NSScreen.screens():
        if A.NSPointInRect(center, screen.frame()):
            area = screen.visibleFrame()
            break
    work_area = area.origin.x, area.origin.y, area.size.width, area.size.height
    return fit_window_position(position, (width, height), work_area)


class Window:
    def __init__(self, title, profile, server, check):
        self.app = A.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(A.NSApplicationActivationPolicyAccessory if check
                                     else A.NSApplicationActivationPolicyRegular)
        self.check = check
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_port}/"
        self.prefs = server.preferences
        self.template = server.page.replace(b' data-desktop="1"', b' data-desktop="1" data-platform="macos"', 1)
        server.page = self.prefs.embed(self.template)
        self.lock = profile / "window.lock"
        self.stamp = self.lock.stat().st_mtime_ns
        self.requests = deque()
        self.downloads = {}
        self.center = None
        self.normal = None
        self.mini_position = None
        self.error = None
        self.loaded = False
        self.testing = False
        self.deadline = time.monotonic() + 35
        self.delegate = Delegate.alloc().init()
        self.delegate.host = self
        self.app.setDelegate_(self.delegate)
        install_menu(self.app)
        area = A.NSScreen.mainScreen().visibleFrame()
        width = 1200 if check else min(1366, int(area.size.width * .92))
        height = 800 if check else min(890, int(area.size.height * .90))
        style = (A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable |
                 A.NSWindowStyleMaskResizable | A.NSWindowStyleMaskMiniaturizable)
        self.win = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            A.NSMakeRect(0, 0, width, height), style, A.NSBackingStoreBuffered, False)
        self.win.setDelegate_(self.delegate)
        self.win.setReleasedWhenClosed_(False)
        self.win.setTitle_(title)
        self.win.setContentMinSize_((min(780, width), min(580, height)))
        self.win.setCollectionBehavior_(A.NSWindowCollectionBehaviorFullScreenNone)
        self.win.center()
        config = WK.WKWebViewConfiguration.alloc().init()
        config.setWebsiteDataStore_(WK.WKWebsiteDataStore.nonPersistentDataStore())
        config.userContentController().addScriptMessageHandler_name_(self.delegate, "codexDetective")
        self.web = WK.WKWebView.alloc().initWithFrame_configuration_(self.win.contentView().bounds(), config)
        self.web.setNavigationDelegate_(self.delegate)
        self.win.setContentView_(self.web)
        self.opening = A.NSTextField.labelWithString_(server.startup_text())
        self.opening.setFont_(A.NSFont.boldSystemFontOfSize_(22))
        self.opening.setAlignment_(A.NSTextAlignmentCenter)
        self.opening.setFrame_(A.NSMakeRect(0, height / 2 - 35, width, 70))
        self.web.addSubview_(self.opening)
        self.tools = DesktopActions(server, self.send, select_file, self.pin, self.compact,
                                    diagnostics=not check, auto_check=not check and self.prefs.auto_check,
                                    exit_for_update=None if check else self.stop)

    def activate(self):
        if not self.check:
            self.win.deminiaturize_(None)
            self.win.makeKeyAndOrderFront_(None)
            self.app.activateIgnoringOtherApps_(True)

    def pin(self, enabled):
        self.win.setLevel_(A.NSFloatingWindowLevel if enabled else A.NSNormalWindowLevel)

    def compact(self, enabled):
        if enabled and self.normal is None:
            self.normal = self.win.frame(), self.win.contentMinSize(), self.win.level()
            size_mini(self.win, self.prefs.mini_settings["miniSize"], self.mini_position)
            self.win.setAlphaValue_(self.prefs.mini_opacity)
            self.pin(self.prefs.mini_settings["miniPinned"])
        elif not enabled and self.normal is not None:
            origin = self.win.frame().origin
            self.mini_position = origin.x, origin.y
            frame, minimum, level = self.normal
            self.normal = None
            self.win.setAlphaValue_(1.0)
            self.win.setContentMinSize_(minimum)
            self.win.setFrame_display_(frame, True)
            self.win.setLevel_(level)

    def on_page(self):
        return self.web.URL() is not None and self.web.URL().absoluteString() == self.url

    def send(self, data):
        if self.on_page():
            payload = json.dumps(data, ensure_ascii=True)
            script = "window.dispatchEvent(new MessageEvent('codex-detective',{data:" + payload + "}))"
            self.web.evaluateJavaScript_completionHandler_(script, None)

    def notifications(self):
        if self.center is None:
            self.center = UN.UNUserNotificationCenter.currentNotificationCenter()
            self.center.setDelegate_(self.delegate)
        return self.center

    def authorize(self):
        def finished(granted, error):
            if not granted or error:
                self.requests.append({"action": "denied"})
        self.notifications().requestAuthorizationWithOptions_completionHandler_(
            UN.UNAuthorizationOptionAlert, finished)

    def notice(self, kind):
        if self.normal and self.win.isVisible() and not self.win.isMiniaturized():
            return
        if not allowed_notice(self.prefs.value, kind, time.time()):
            return
        content = UN.UNMutableNotificationContent.alloc().init()
        content.setTitle_(notice_title(kind))
        content.setBody_(NOTICES[kind])
        request = UN.UNNotificationRequest.requestWithIdentifier_content_trigger_(kind, content, None)

        def finished(error):
            if error:
                self.requests.append({"action": "error", "text": "系统通知未发出。"})
        self.notifications().addNotificationRequest_withCompletionHandler_(request, finished)
        return True

    def handle(self, data):
        action = data["action"]
        if action == "sync.control":
            if not self.check and self.server.resets and self.server.resets.sync:
                self.send({"deviceSync":self.server.resets.sync.control(data["op"],data["code"])})
            return
        if action == "preferences":
            previous = self.prefs.value.get("system")
            style = self.prefs.mini_settings["miniSize"]
            self.prefs.save(data["value"])
            if self.normal is not None:
                if style != self.prefs.mini_settings["miniSize"]:
                    origin = self.win.frame().origin
                    size_mini(self.win, self.prefs.mini_settings["miniSize"], (origin.x, origin.y))
                self.pin(self.prefs.mini_settings["miniPinned"])
            self.tools.set_auto_check(not self.check and self.prefs.auto_check)
            self.server.page = self.prefs.embed(self.template)
            if not self.check and self.prefs.value["system"] and not previous:
                self.authorize()
        elif action == "denied":
            self.prefs.save(dict(self.prefs.value, system=False))
            self.server.page = self.prefs.embed(self.template)
            self.send({"systemDenied": True, "monitorError": "请在「系统设置 → 通知」中允许侦探姬发送通知。"})
        elif action == "notice":
            if not self.check:
                self.notice(data["kind"])
        elif action in ("showAlerts", "showUpdate"):
            self.compact(False)
            self.activate()
            self.send({action: True})
        elif action == "report":
            with data["folder"] as folder:
                path = select_file("report", data["name"])
                if path:
                    shutil.copyfile(Path(folder) / data["name"], path)
        elif action == "error":
            self.send({"monitorError": data["text"]})
        else:
            self.tools.request(data)

    def tick(self):
        if (self.check or not self.loaded) and time.monotonic() > self.deadline:
            self.stop("本机监控页面启动超时。")
            return
        if not self.loaded:
            self.opening.setStringValue_(self.server.startup_text())
            return
        stamp = self.lock.stat().st_mtime_ns
        if self.stamp != stamp:
            self.stamp = stamp
            self.activate()
        if self.requests:
            data = self.requests.popleft()
            try:
                self.handle(data)
            except (OSError, ValueError) as exc:
                if data["action"] == "preferences":
                    self.send(self.prefs.save_error())
                elif data["action"] in ("denied", "report"):
                    self.send({"monitorError": "保存失败，请检查目标文件夹的写入权限。"})
                else:
                    self.send({"id": data.get("id"), "error": f"桌面操作失败（{type(exc).__name__}）。"})
        self.tools.tick(time.monotonic())
        if not self.check:
            self.prefs.notify_update(self.tools.pending_update, self.notice)
        if self.check and not self.testing:
            from desktop_selfcheck import probe
            self.testing = True
            self.web.evaluateJavaScript_completionHandler_(probe, self.checked)

    def checked(self, result, error):
        self.testing = False
        if error:
            self.stop("无法执行窗口自检。")
        elif result == "ready":
            if self.normal is not None or self.win.level() != A.NSFloatingWindowLevel:
                self.stop("悬浮窗还原或窗口置顶自检失败。")
            else:
                self.stop()

    def stop(self, reason=None):
        self.error = reason
        self.app.stop_(None)
        # Wake the event loop even when the last callback was an idle timer.
        event = A.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            A.NSApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
        self.app.postEvent_atStart_(event, True)

    def run(self):
        timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            .2, self.delegate, "tick:", None, True)
        try:
            self.activate()
            self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(self.url)))
            self.app.run()
        finally:
            timer.invalidate()
            self.tools.close()
            self.web.configuration().userContentController().removeScriptMessageHandlerForName_("codexDetective")
            self.web.setNavigationDelegate_(None)
            self.win.setDelegate_(None)
            self.win.orderOut_(None)
            self.app.setDelegate_(None)
            if self.center:
                self.center.setDelegate_(None)
            self.delegate.host = None
        if self.error:
            raise RuntimeError(self.error)


def show(title, profile, server, check):
    with objc.autorelease_pool():
        Window(title, profile, server, check).run()
