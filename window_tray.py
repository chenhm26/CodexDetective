"""Windows tray and user-initiated closes share one form and one WebView."""

import ctypes
import logging
from contextlib import ExitStack

from monitor_settings import MINI_TRANSPARENCIES, SHAPED_MINI_STYLES
from window_frame import lens_region, pointer_over, set_compact, set_lens_alpha, set_lens_frame

WS_EX_APPWINDOW, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = 0x40000, 0x80, 0x8


def update_icon(original):
    """Overlay a download arrow without changing the app or taskbar icon."""
    from System.Drawing import Bitmap, Brushes, Graphics, Icon, Pen, Rectangle
    from System.Drawing.Drawing2D import SmoothingMode

    with ExitStack() as stack:
        bitmap = Bitmap(32, 32)
        stack.callback(bitmap.Dispose)
        canvas = Graphics.FromImage(bitmap)
        stack.callback(canvas.Dispose)
        # On .NET Framework DrawIcon may interpret a PNG-backed ICO as raw pixels.
        # Borrow the icon already decoded by Windows instead.
        decoded = Icon.FromHandle(original.Handle)
        stack.callback(decoded.Dispose)
        canvas.DrawIcon(decoded, Rectangle(0, 0, 32, 32))
        canvas.SmoothingMode = SmoothingMode.AntiAlias
        canvas.FillEllipse(Brushes.White, 11, 11, 21, 21)
        canvas.FillEllipse(Brushes.RoyalBlue, 12, 12, 19, 19)
        pen = Pen(Brushes.White, 2.5)
        stack.callback(pen.Dispose)
        canvas.DrawLine(pen, 22, 15, 22, 27)
        canvas.DrawLine(pen, 16, 21, 22, 27)
        canvas.DrawLine(pen, 28, 21, 22, 27)
        handle = bitmap.GetHicon()
        try:
            return Icon.FromHandle(handle).Clone()
        finally:
            ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(handle.ToInt64()))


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
    def __init__(self, form, prefs, send, save, scale, *, browser):
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon, ToolStripSeparator

        self.form, self.prefs, self.send, self.save = form, prefs, send, save
        self.browser = browser
        self.background = form.BackColor
        self.border_style = form.FormBorderStyle
        self.composited = False
        self.scale = scale
        self.framed = False
        self.mini_hover = False
        self.lens_mask = ""
        self.normal = None
        self.mini_bounds = None
        self.taskbar = None
        self.prompting = False
        self.exiting = False
        self.icon = NotifyIcon()
        self.icon.Icon = form.Icon
        self.icon.Text = "Codex 侦探姬"
        self.update_version = None
        self.marked_icon = None
        self.balloon_kind = None
        self.menu = ContextMenuStrip()
        self.menu.Items.Add("显示主窗口").Click += self.show_main
        self.menu.Items.Add("显示悬浮窗").Click += lambda *_: self.show_mini()
        self.pin_item = self.menu.Items.Add("悬浮窗始终置顶")
        self.pin_item.Click += lambda *_: self.save_mini("miniPinned", not self.prefs.mini_settings["miniPinned"])
        transparency = self.menu.Items.Add("悬浮窗透明度")
        self.levels = {}
        for percent in MINI_TRANSPARENCIES:
            item = transparency.DropDownItems.Add(f"{percent}%" if percent else "0%（不透明）")
            item.Click += lambda sender, args, level=percent: self.change_transparency(level)
            self.levels[percent] = item
        self.menu.Opening += self.check_mini_menu
        self.check_mini_menu()
        self.update_item = self.menu.Items.Add("查看新版本")
        self.update_item.Available = False
        self.update_item.Click += self.show_update
        self.menu.Items.Add(ToolStripSeparator())
        self.menu.Items.Add("退出侦探姬").Click += self.exit
        self.icon.ContextMenuStrip = self.menu
        self.icon.MouseClick += self.clicked
        self.icon.BalloonTipClicked += self.balloon_clicked

    def check_mini_menu(self, *args):
        settings = self.prefs.mini_settings
        self.pin_item.Checked = settings["miniPinned"]
        for percent, item in self.levels.items():
            item.Checked = percent == settings["miniTransparency"]

    def save_preferences(self, value):
        style = self.prefs.mini_settings["miniSize"]
        self.save(value)
        self.check_mini_menu()
        if self.compact:
            if self.prefs.mini_settings["miniSize"] != style:
                self.apply_layout(True, resize=True)
            self.form.TopMost = self.prefs.mini_settings["miniPinned"]

    def save_mini(self, key, value):
        if self.prefs.mini_settings[key] == value:
            return True
        try:
            self.save_preferences(self.prefs.with_mini_setting(key, value))
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Could not save mini window settings: %s", exc)
            self.send(self.prefs.save_error())
            return False
        self.send({"miniSettings": self.prefs.mini_settings})
        return True

    def change_transparency(self, percent):
        if self.save_mini("miniTransparency", percent):
            if self.compact and self.form.Opacity != self.prefs.mini_opacity:
                self.apply_window_style()

    def set_update(self, version):
        if self.update_version == version:
            return
        self.update_version = version
        self.update_item.Available = bool(version)
        if not version:
            self.icon.Text = "Codex 侦探姬"
            self.icon.Icon = self.form.Icon
            return
        self.update_item.Text = f"查看新版本 {version}…"
        self.icon.Text = f"Codex 侦探姬 · 发现新版本 {version}"
        if self.marked_icon is None:
            try:
                self.marked_icon = update_icon(self.form.Icon)
            except Exception as exc:
                # The menu and tooltip still work if the system cannot draw the overlay.
                logging.getLogger(__name__).warning("Cannot draw tray update icon: %s", exc)
                return
        self.icon.Icon = self.marked_icon

    def enable(self):
        # Only intercept closes after the page can display the question.
        self.form.FormClosing += self.closing
        self.form.Resize += self.resized

    def resized(self, sender, args):
        from System.Windows.Forms import FormWindowState
        if self.compact and self.form.Visible and self.form.WindowState == FormWindowState.Minimized:
            self.form.Hide()
        elif self.lens_mask:
            self.set_outline(self.lens_mask)

    def sync_hover(self):
        # WebView2 delegates the miniature's drag areas to the native frame.
        visible = self.framed and self.compact and self.form.Visible
        inside = visible and pointer_over(self.form.Handle.ToInt64())
        if self.mini_hover != inside:
            self.mini_hover = inside
            self.send({"miniHover": inside})

    def set_outline(self, mask):
        from System.Windows.Forms import FormWindowState
        style = self.prefs.mini_settings["miniSize"]
        if mask and not (self.framed and self.compact and style in SHAPED_MINI_STYLES):
            return
        self.lens_mask = mask
        if not mask or not self.composited or self.form.WindowState != FormWindowState.Normal:
            self.form.Region = None
            return
        try:
            self.form.Region = lens_region(mask, self.form.ClientSize, style)
        except Exception as exc:
            # A rectangular fallback is preferable to a clipped or unreachable window.
            self.lens_mask = ""
            self.form.Region = None
            logging.getLogger(__name__).warning("Cannot apply mini window outline: %s", exc)

    @property
    def compact(self):
        return self.normal is not None

    def set_compact(self, enabled):
        """Switch views at the user's request from the page or the tray."""
        self.apply_layout(enabled)
        # Updating the taskbar style hides the form and can give another
        # window focus. Activate only after the form has been shown again.
        self.activate()

    def apply_layout(self, enabled, *, resize=False):
        from System.Windows.Forms import FormWindowState
        switching = enabled != self.compact
        if switching:
            self.mini_hover = False
        if not switching and not resize:
            return
        if not self.form.Visible and self.compact:
            self.activate()
        if self.form.WindowState == FormWindowState.Minimized:
            self.form.WindowState = FormWindowState.Normal
        if self.compact and not enabled:
            self.mini_bounds = self.form.Bounds
        # WinForms restores the last visible state on Show. Resize while visible
        # so that a maximized main window really returns to normal for the mini.
        settings = self.prefs.mini_settings
        if self.lens_mask:
            self.set_outline("")
        self.normal = set_compact(self.form, enabled, self.normal, self.scale, self.framed,
                                  style=settings["miniSize"], topmost=settings["miniPinned"],
                                  mini_bounds=self.mini_bounds)
        self.apply_window_style()

    def apply_window_style(self):
        from System.Drawing import Color
        from System.Windows.Forms import FormBorderStyle

        # WinForms can rebuild the taskbar flags when layered styles change.
        # Apply it first and preserve the main window's flags across later changes.
        visible = self.form.Visible
        if visible:
            self.form.Hide()
        try:
            lens = self.framed and self.compact and self.prefs.mini_settings["miniSize"] in SHAPED_MINI_STYLES
            # Windows can also paint a caption on title/icon changes, without
            # WM_NCPAINT. Remove the frame at its source, including the sizing
            # border, and let WinForms preserve that style on opacity changes.
            border = getattr(FormBorderStyle, "None") if lens else self.border_style
            if self.form.FormBorderStyle != border:
                self.form.FormBorderStyle = border
            self.form.Opacity = self.prefs.mini_opacity if self.compact else 1.0
            if self.framed:
                hwnd = self.form.Handle.ToInt64()
                set_lens_frame(hwnd, lens)
                if lens or self.composited:
                    self.composited = set_lens_alpha(hwnd, lens) and lens
                    # GDI paints black as zero BGRA. DWM blends the WebView above it.
                    self.form.BackColor = Color.Black if self.composited else self.background
                    self.browser.DefaultBackgroundColor = Color.Transparent if self.composited else self.background
                    if self.lens_mask:
                        self.set_outline(self.lens_mask)
            if self.compact:
                previous = taskbar_style(self.form, WS_EX_TOOLWINDOW)
                if self.taskbar is None:
                    self.taskbar = previous
            elif self.taskbar is not None:
                taskbar_style(self.form, self.taskbar)
                self.taskbar = None
        except OSError as exc:
            # Keep the window usable even if a taskbar style change fails.
            self.taskbar = None
            logging.getLogger(__name__).warning("Could not change taskbar visibility: %s", exc)
        finally:
            if visible:
                self.form.Show()
                # A frame change can clear the native pin while WinForms still
                # caches True. Reapply only when the two states disagree.
                if self.form.TopMost:
                    handle = ctypes.c_void_p(self.form.Handle.ToInt64())
                    if not ctypes.windll.user32.GetWindowLongW(handle, -20) & WS_EX_TOPMOST:
                        self.form.TopMost = False
                        self.form.TopMost = True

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
        self.send({"windowCompact": False})

    def show_mini(self):
        self.dismiss()
        self.set_compact(True)
        self.send({"windowCompact": True})

    def clicked(self, sender, args):
        from System.Windows.Forms import MouseButtons
        if args.Button == MouseButtons.Left:
            self.show_main()

    def show_alerts(self, *args):
        self.dismiss()
        self.show_main()
        self.send({"showAlerts": True})

    def show_update(self, *args):
        self.dismiss()
        self.show_main()
        self.send({"showUpdate": True})

    def balloon_clicked(self, *args):
        if self.balloon_kind == "update":
            self.show_update()
        elif self.balloon_kind == "account":
            self.dismiss()
            self.show_main()
            self.send({"showIssues": True})
        else:
            self.show_alerts()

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
                self.save_preferences(value)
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
        if self.marked_icon is not None:
            self.marked_icon.Dispose()
        self.menu.Dispose()
