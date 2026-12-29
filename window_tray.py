"""Windows tray and user-initiated closes share one form and one WebView."""

import ctypes
import logging

from window_frame import set_compact

WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = 0x40000, 0x80


def taskbar_style(form, flags):
    # ShowInTaskbar would recreate the HWND and discard the WebView's custom frame.
    # Change only the two taskbar flags while the form is hidden.
    user = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = ctypes.c_void_p(form.Handle.ToInt64())
    mask = WS_EX_APPWINDOW | WS_EX_TOOLWINDOW
    ctypes.set_last_error(0)
    style = user.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
    if not style and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    ctypes.set_last_error(0)
    if not user.SetWindowLongW(hwnd, -20, (style & ~mask) | flags) and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return style & mask


class TrayWindow:
    def __init__(self, form, prefs, send, save, scale):
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon, ToolStripSeparator

        self.form, self.prefs, self.send, self.save = form, prefs, send, save
        self.scale = scale
        self.framed = False
        self.normal = None
        self.taskbar = None
        self.prompting = False
        self.exiting = False
        self.icon = NotifyIcon()
        self.icon.Icon = form.Icon
        self.icon.Text = "Codex 侦探姬"
        self.menu = ContextMenuStrip()
        self.menu.Items.Add("显示主窗口").Click += self.show_main
        self.menu.Items.Add("显示悬浮小窗").Click += self.show_mini
        self.menu.Items.Add(ToolStripSeparator())
        self.menu.Items.Add("退出侦探姬").Click += self.exit
        self.icon.ContextMenuStrip = self.menu
        self.icon.MouseClick += self.clicked
        self.icon.BalloonTipClicked += self.show_alerts

    def enable(self):
        # Only intercept closes after the page can display the question.
        self.form.FormClosing += self.closing
        self.form.Resize += self.resized

    def resized(self, sender, args):
        from System.Windows.Forms import FormWindowState
        if self.compact and self.form.Visible and self.form.WindowState == FormWindowState.Minimized:
            self.form.Hide()

    @property
    def compact(self):
        return self.normal is not None

    def set_compact(self, enabled):
        from System.Windows.Forms import FormWindowState
        if enabled == self.compact:
            return
        if not self.form.Visible and self.compact:
            self.activate()
        if self.form.WindowState == FormWindowState.Minimized:
            self.form.WindowState = FormWindowState.Normal
        # WinForms restores the last visible state on Show. Resize while visible
        # so that a maximized main window really returns to normal for the mini.
        self.normal = set_compact(self.form, enabled, self.normal, self.scale, self.framed)
        visible = self.form.Visible
        if visible:
            self.form.Hide()
        try:
            if enabled:
                self.taskbar = taskbar_style(self.form, WS_EX_TOOLWINDOW)
            elif self.taskbar is not None:
                taskbar_style(self.form, self.taskbar)
        except OSError as exc:
            # Keep the window usable even if a taskbar style change fails.
            self.taskbar = None
            logging.getLogger(__name__).warning("Could not change taskbar visibility: %s", exc)
        finally:
            if visible:
                self.form.Show()

    def activate(self):
        from System.Windows.Forms import FormWindowState
        if not self.form.Visible:
            self.form.Show()
        if self.form.WindowState == FormWindowState.Minimized:
            self.form.WindowState = FormWindowState.Normal
        self.form.Activate()
        self.form.BringToFront()

    def show_main(self, *args):
        self.set_compact(False)
        self.activate()
        self.send({"windowCompact": False})

    def show_mini(self, *args):
        self.dismiss()
        self.set_compact(True)
        self.activate()
        self.send({"windowCompact": True})

    def clicked(self, sender, args):
        from System.Windows.Forms import MouseButtons
        if args.Button == MouseButtons.Left:
            self.show_main()

    def show_alerts(self, *args):
        self.dismiss()
        self.show_main()
        self.send({"showAlerts": True})

    def closing(self, sender, args):
        from System.Windows.Forms import CloseReason
        if self.exiting or args.CloseReason != CloseReason.UserClosing:
            return
        action = self.prefs.value.get("closeAction", "ask")
        if not self.compact and action == "exit":
            return
        args.Cancel = True
        if self.compact:
            self.form.Hide()
        elif action == "tray":
            self.show_mini()
        elif not self.prompting:
            self.activate()
            self.prompting = True
            self.send({"closePrompt": True})

    def dismiss(self):
        if self.prompting:
            self.prompting = False
            self.send({"closePrompt": False, "closeAction": self.prefs.value.get("closeAction", "ask")})

    def choose(self, choice, value):
        if not self.prompting:
            return
        if value is not None:
            try:
                self.save(value)
            except (OSError, ValueError) as exc:
                logging.getLogger(__name__).warning("Could not save close preference: %s", exc)
                self.send({"closeError": "无法保存选择。请重试，或取消勾选后只执行这一次。"})
                return
        self.dismiss()
        if choice == "tray":
            self.show_mini()
        elif choice == "exit":
            self.exit()

    def exit(self, *args):
        self.exiting = True
        self.form.Close()

    def dispose(self):
        self.icon.Visible = False
        self.icon.Dispose()
        self.menu.Dispose()
