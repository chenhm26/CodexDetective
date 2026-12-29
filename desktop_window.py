"""Windows-only WebView2 host. Import CLR on the GUI thread, after entering the STA."""

import ctypes
import json
import os
import sys
import time
from collections import deque
from pathlib import Path

from desktop_actions import DesktopActions, open_external, parse_request
from updates import INSTALLER, PORTABLE
from monitor_settings import NOTICES, allowed_notice, notice_title
from window_frame import COMMANDS, enable_drag_regions, install_frame, post_command, post_resize
from window_tray import TrayWindow
from windows_account import AccountWatch

WEBVIEW_HELP = "未能启动 Microsoft Edge WebView2。请安装或修复 WebView2 运行时，再打开侦探姬。"


def show_system_notice(tray, icons, settings, kind, *, compact, visible, minimized):
    # The pinned mini window occupies the same corner as Windows notifications.
    if compact and visible and not minimized:
        return
    if not allowed_notice(settings, kind, time.time()):
        return
    tray.Visible = True
    icon = icons.Warning if kind in ("diff", "low", "account") else getattr(icons, "None")
    tray.ShowBalloonTip(5000, notice_title(kind), NOTICES[kind], icon)
    return True


def load_runtime():
    root = Path(__file__).resolve().parent
    sdk = (root if getattr(sys, "frozen", False) else root / ".tokki-build") / "webview2"
    import clr
    clr.AddReference("System.Drawing")
    clr.AddReference("System.Windows.Forms")
    for part in ("Core", "WinForms"):
        clr.AddReference(str(sdk / f"Microsoft.Web.WebView2.{part}.dll"))
    from Microsoft.Web.WebView2.Core import CoreWebView2Environment
    CoreWebView2Environment.SetLoaderDllFolderPath(str(sdk))
    try:
        CoreWebView2Environment.GetAvailableBrowserVersionString(None)
    except Exception as exc:
        raise RuntimeError(WEBVIEW_HELP) from exc


def select_file(form, action):
    from System.Windows.Forms import DialogResult, OpenFileDialog, SaveFileDialog
    dialog = OpenFileDialog() if action == "import" else SaveFileDialog()
    try:
        dialog.RestoreDirectory = True
        if action == "import":
            dialog.Title = "选择本地回包文件"
            dialog.Filter = "回包或事件流|*.json;*.jsonl;*.sse;*.txt"
            dialog.CheckFileExists = True
        elif action in ("update.save", "update.zip"):
            portable = action == "update.zip"
            dialog.Title = "保存新版免安装包" if portable else "保存新版安装包"
            dialog.Filter = "Windows 免安装包|*.zip" if portable else "Windows 安装包|*.exe"
            dialog.FileName = PORTABLE if portable else INSTALLER
            dialog.DefaultExt = "zip" if portable else "exe"
            dialog.OverwritePrompt = True
        else:
            dialog.Title = "导出请求明细"
            dialog.Filter = "CSV 表格|*.csv"
            dialog.FileName = "CodexDetective-" + time.strftime("%Y%m%d-%H%M%S") + ".csv"
            dialog.DefaultExt = "csv"
            dialog.OverwritePrompt = True
        if dialog.ShowDialog(form) == DialogResult.OK:
            return Path(dialog.FileName)
    finally:
        dialog.Dispose()


def show(url, title, icon, profile, instance, server, check=False):
    if ctypes.windll.ole32.CoInitializeEx(None, 2) < 0:
        raise RuntimeError("无法初始化 Windows 窗口，请重新打开侦探姬。")
    try:
        load_runtime()
        run_window(url, title, icon, profile, instance, server, check)
    finally:
        ctypes.windll.ole32.CoUninitialize()


def startup_label(server,background):
    from System.Drawing import Color, ContentAlignment, Font, FontStyle
    from System.Windows.Forms import DockStyle, Label
    opening = Label()
    opening.Dock = DockStyle.Fill
    opening.TextAlign = ContentAlignment.MiddleCenter
    opening.BackColor = background
    opening.ForeColor = Color.FromArgb(245, 245, 247)
    opening.Font = Font("Microsoft YaHei UI",18.0,FontStyle.Bold)
    opening.Text = server.startup_text()
    return opening


def run_window(url, title, icon, profile, instance, server, check):
    from System.Drawing import Color, Icon, Size
    from System.Windows.Forms import (Application, DockStyle, Form, FormStartPosition,
                                      FormWindowState, Screen, Timer, ToolTipIcon)
    from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2

    Application.EnableVisualStyles()
    area = Screen.PrimaryScreen.WorkingArea
    form = Form()
    form.Text = title
    form.Icon = Icon(str(icon))
    form.BackColor = Color.FromArgb(36, 36, 38)
    form.StartPosition = FormStartPosition.CenterScreen
    scale = ctypes.windll.user32.GetDpiForSystem() / 96
    width = min(int(1366 * scale), int(area.Width * .92))
    height = min(int(890 * scale), int(area.Height * .92))
    form.Size = Size(width, height)
    form.MinimumSize = Size(min(width, int(780 * scale)), min(height, int(580 * scale)))

    browser = WebView2()
    browser.Dock = DockStyle.Fill
    browser.DefaultBackgroundColor = form.BackColor
    props = CoreWebView2CreationProperties()
    props.UserDataFolder = str(profile / "WebView2")
    browser.CreationProperties = props
    form.Controls.Add(browser)
    # Use the existing window while WebView2 is starting. Never block the UI on I/O.
    opening = startup_label(server,form.BackColor)
    form.Controls.Add(opening)
    opening.BringToFront()
    timer = Timer()
    timer.Interval = 200
    deadline = time.monotonic() + 30
    error = None
    loaded = False
    probe = None
    requests = deque()
    prefs = server.preferences
    template = server.page
    server.page = prefs.embed(template)

    def send(data):
        core = browser.CoreWebView2
        if core and core.Source == url:
            core.PostWebMessageAsJson(json.dumps(data, ensure_ascii=True))

    frame = None
    grip = max(3, round(4 * scale))
    last_maximized = None

    def save_preferences(value):
        prefs.save(value)
        tools.set_auto_check(not check and prefs.auto_check)
        server.page = prefs.embed(template)

    tray = TrayWindow(form, prefs, send, save_preferences, scale, browser=browser)
    tools = DesktopActions(server, send, lambda action: select_file(form, action),
                           lambda value: setattr(form, "TopMost", value), tray.set_compact,
                           auto_check=not check and prefs.auto_check)
    account = AccountWatch(tools.worker.submit, send)

    def notify(kind):
        if show_system_notice(tray.icon, ToolTipIcon, prefs.value, kind,
                              compact=tray.compact, visible=form.Visible,
                              minimized=form.WindowState == FormWindowState.Minimized):
            tray.balloon_kind = kind
            return True
        return False

    def navigation(sender, args):
        args.Cancel = args.Uri != url

    def external(sender, args):
        args.Handled = True
        if args.IsUserInitiated and not check:
            open_external(args.Uri, os.startfile, send)

    def message(sender, args):
        data = parse_request(url, args.Source, args.WebMessageAsJson)
        if data and (not check or data["action"] in ("pin", "records")):
            if data["action"] == "sync.control":
                if server.resets and server.resets.sync:
                    send({"deviceSync":server.resets.sync.control(data["op"], data["code"])})
                return
            if data["action"] == "preferences":
                # Commit the preference before the very next X or Alt+F4.
                try:
                    tray.save_preferences(data["value"])
                except (OSError, ValueError):
                    send({**prefs.save_error(), "closeAction": prefs.value.get("closeAction", "ask"),
                          "watchAccount": prefs.watch_account})
                return
            if data["action"] == "window.outline":
                tray.set_outline(data["mask"])
                return
            if data["action"] in COMMANDS or data["action"] == "window.resize":
                if frame is not None:
                    try:
                        if data["action"] == "window.resize":
                            post_resize(hwnd, data["edge"])
                        else:
                            post_command(hwnd, data["action"])
                    except OSError:
                        send({"windowError": "窗口操作失败，请重试。"})
                return
            # Do not run modal file dialogs inside a WebView2 event callback.
            requests.append(data)

    def complete(sender, args):
        nonlocal loaded, error, last_maximized
        if args.IsSuccess and sender.Source == url:
            if not check and not loaded:
                tray.enable()
                tray.icon.Visible = True
            tray.prompting = False
            tray.apply_layout(False)
            loaded = True
            last_maximized = None
            opening.Hide()
            tools.last_phase = None
        elif not loaded:
            error = "无法打开本机监控页面，请重新启动侦探姬。"

    def init(sender, args):
        nonlocal error, frame, template
        if not args.IsSuccess:
            error = WEBVIEW_HELP
            return
        core = browser.CoreWebView2
        core.Settings.AreHostObjectsAllowed = False
        core.Settings.AreDevToolsEnabled = False
        core.Settings.AreDefaultContextMenusEnabled = False
        core.Settings.IsStatusBarEnabled = False
        # Keep the native title bar unless both drag regions and our own frame work.
        if not check and enable_drag_regions(core.Settings):
            try:
                frame = install_frame(hwnd, grip, lambda: tray.compact)
            except OSError as exc:
                import logging
                logging.getLogger(__name__).warning("Keeping standard window frame: %s", exc)
            else:
                # WebView fills the client rectangle. Resize targets overlay its edges.
                tray.framed = True
                template = template.replace(b' data-desktop="1"', b' data-desktop="1" data-frame="1"', 1)
                server.page = prefs.embed(template)
        core.NavigationStarting += navigation
        core.FrameNavigationStarting += navigation
        core.NavigationCompleted += complete
        core.NewWindowRequested += external
        core.WebMessageReceived += message
        core.Navigate(url)

    def tick(sender, args):
        nonlocal error, probe, last_maximized
        if not loaded:
            opening.Text = server.startup_text()
        if loaded and not error:
            maximized = form.WindowState == FormWindowState.Maximized
            if frame is not None and maximized != last_maximized:
                last_maximized = maximized
                send({"windowMaximized": maximized})
            if requests:
                data = requests.popleft()
                try:
                    if data["action"] == "window.choose":
                        tray.choose(data["choice"], data["value"])
                        if tray.exiting:
                            return
                    elif data["action"] == "notice":
                        notify(data["kind"])
                    else:
                        tools.request(data)
                except Exception as exc:
                    if data["action"] == "notice":
                        send({"monitorError": "系统通知未发出"})
                    elif data["action"] == "window.choose":
                        send({"closeError": "窗口操作失败，请重试。"})
                    else:
                        send({"id":data["id"], "error":f"桌面操作失败（{type(exc).__name__}），请重试。"})
            now = time.monotonic()
            tools.tick(now)
            if not check:
                account.tick(now, enabled=prefs.watch_account)
                tray.set_update(tools.update_version)
                prefs.notify_update(tools.pending_update, notify)
        if not check and instance.activated():
            tray.show_main()
        if (check or not loaded) and time.monotonic() > deadline:
            error = "侦探姬窗口启动超时，请检查 WebView2 运行时和本机目录权限。"
        if error:
            if check:
                Application.ExitThread()
            else:
                tray.exit()
        elif loaded and check:
            if form.TopMost and probe and probe.IsCompleted and probe.Result == '"ready"':
                Application.ExitThread()
            elif probe is None or probe.IsCompleted:
                probe = browser.CoreWebView2.ExecuteScriptAsync(
                    """(() => {
                      const find = s => document.querySelector(s)
                      if (!document.title.includes('Codex 侦探姬') || !find('.instrument') ||
                          !find('footer')?.textContent.includes('上次更新')) return
                      if (find('.raw-fields')?.textContent.includes('selfcheck-response')) return 'ready'
                      if (find('.raw-records')) return
                      if (find('.pin-tool[aria-pressed=true]')) find('.tool-choice')?.click()
                      else if (find('.pin-tool')) {
                        if (!window.pinTest) {window.pinTest=true;find('.pin-tool').click()}
                      } else if (window.guideTest) find('.desktop-tools')?.click()
                      else if (find('.capture-guide')) {
                        window.guideTest=true
                        find('.tool-close')?.click()
                      } else find('.capture-entry')?.click()
                    })()"""
                )

    browser.CoreWebView2InitializationCompleted += init
    timer.Tick += tick
    try:
        # The hidden check runs the same WinForms message loop without showing a window.
        hwnd = form.Handle.ToInt64()
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20,
                                                   ctypes.byref(ctypes.c_int(1)), 4)
        if not check:
            form.Show()
            opening.Update()
        browser.CreateControl()
        browser.EnsureCoreWebView2Async(None)
        timer.Start()
        if check:
            Application.Run()
        else:
            Application.Run(form)
    finally:
        timer.Dispose()
        tray.dispose()
        tools.close()
        form.Dispose()
    if error:
        raise RuntimeError(error)
