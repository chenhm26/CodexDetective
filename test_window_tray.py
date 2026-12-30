import base64
import ctypes
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from monitor_settings import Preferences
from window_tray import WS_EX_TOPMOST, TrayWindow

OUTLINE = base64.b64encode(bytes((18, 217, 0, 0))*240).decode()


def check_restore_in_front(tray, user):
    """Simulate another window gaining activation while WinForms reapplies the frame."""
    from ctypes import wintypes
    from System.Windows.Forms import Application, Form, FormStartPosition

    form = tray.form
    hwnd = form.Handle.ToInt64()
    bounds = form.Bounds
    point = wintypes.POINT(bounds.Left + 100, bounds.Top + 100)
    user.GetActiveWindow.restype = user.WindowFromPoint.restype = wintypes.HWND
    other = Form()
    other.StartPosition = FormStartPosition.Manual
    other.Bounds = bounds
    apply_style = tray.apply_window_style

    def show_behind_other_window():
        apply_style()
        other.Activate()
        other.BringToFront()
        assert user.WindowFromPoint(point) == other.Handle.ToInt64()

    try:
        other.Show()
        for size in ('small', 'standard'):
            tray.save_preferences(tray.prefs.with_mini_setting('miniSize', size))
            tray.set_compact(True)
            with patch.object(tray, 'apply_window_style', show_behind_other_window):
                tray.set_compact(False)
            Application.DoEvents()
            assert user.WindowFromPoint(point) == hwnd, size
            assert user.GetActiveWindow() == hwnd, size
            assert form.Bounds == bounds and not form.TopMost
            assert not user.GetWindowLongW(wintypes.HWND(hwnd), -20) & WS_EX_TOPMOST
    finally:
        other.Dispose()


def check_visible_form():
    """A private desktop exercises Show/Hide without moving focus or starting WebView2."""
    import uuid
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    desktop = user.CreateDesktopW('TrayTest'+uuid.uuid4().hex, None, None, 0, 0x1ff, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())

    import clr
    clr.AddReference('System.Windows.Forms')
    clr.AddReference('System.Drawing')
    from System.Drawing import Point, Size
    from System.Windows.Forms import Application, Form, FormWindowState, Screen
    from window_frame import install_frame, pointer_over, post_command
    with TemporaryDirectory() as path:
        prefs = Preferences(Path(path))
        form = Form()
        form.Size = Size(910, 620)
        hwnd = form.Handle.ToInt64()
        tray = TrayWindow(form, prefs, Mock(), prefs.save, 1, browser=Mock())
        frame = install_frame(hwnd, 4, lambda: tray.compact)
        tray.framed = True
        tray.enable()
        tray.icon.Visible = True

        def command(action):
            post_command(hwnd, action)
            Application.DoEvents()

        try:
            form.Show()
            bounds = form.Bounds
            command('window.toggle')
            command('window.close')
            tray.choose('tray', None)
            assert form.Visible and form.Size == Size(352, 181)
            area = Screen.FromControl(form).WorkingArea
            assert (form.Right, form.Bottom) == (area.Right - 18, area.Bottom - 18)
            moved = Point(area.Left + 62, area.Top + 75)
            form.Location = moved
            tray.set_compact(False)
            assert form.WindowState == FormWindowState.Maximized
            tray.set_compact(True)
            assert form.Location == moved, form.Bounds
            command('window.toggle')
            assert form.WindowState == FormWindowState.Normal
            command('window.minimize')
            assert not form.Visible
            tray.show_mini()
            assert form.Visible and form.WindowState == FormWindowState.Normal
            menu = {item.Text: item for item in tray.menu.Items}
            tray.save_preferences(prefs.with_mini_setting('miniSize', 'small'))
            menu["显示悬浮窗"].PerformClick()
            assert form.Size == Size(184, 216)
            command('window.toggle')
            assert form.WindowState == FormWindowState.Normal
            tray.set_outline(OUTLINE)
            Application.DoEvents()

            def hit(x, y):
                user.WindowFromPoint.restype = wintypes.HWND
                return user.WindowFromPoint(wintypes.POINT(form.Left+x, form.Top+y)) == hwnd
            assert hit(92, 100) and not hit(4, 4) and hit(24, 62)
            assert pointer_over(hwnd, wintypes.POINT(form.Left+92, form.Top+100))
            assert not pointer_over(hwnd, wintypes.POINT(form.Left+4, form.Top+4))
            tray.set_outline('')
            assert hit(4, 4)
            tray.set_outline(OUTLINE)
            pin = menu["悬浮窗始终置顶"]
            assert user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8  # WS_EX_TOPMOST
            pin.PerformClick()
            assert not user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8
            menu["悬浮窗透明度"].DropDownItems[3].PerformClick()
            form.Refresh()
            Application.DoEvents()
            assert form.Opacity == .7 and form.Handle.ToInt64() == hwnd
            assert user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x40080 == 0x80
            alpha = ctypes.c_ubyte()
            rgb, flags = wintypes.DWORD(), wintypes.DWORD()
            assert user.GetLayeredWindowAttributes(wintypes.HWND(hwnd), ctypes.byref(rgb), ctypes.byref(alpha), ctypes.byref(flags))
            assert flags.value == 2
            assert abs(alpha.value - 255 * .7) <= 1
            assert hit(92, 100) and not hit(4, 4), (hit(92, 100), hit(4, 4), form.Bounds)
            assert not user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8
            pin.PerformClick()
            assert user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8
            lens_position = Point(area.Left + 187, area.Top + 132)
            form.Location = lens_position
            command('window.close')
            assert not form.Visible and tray.icon.Visible
            tray.show_main()
            assert form.Visible and form.WindowState == FormWindowState.Maximized
            assert form.Region is None
            assert form.TransparencyKey.IsEmpty
            assert not form.TopMost
            assert form.Opacity == 1
            command('window.toggle')
            assert form.Bounds == bounds and form.Handle.ToInt64() == hwnd
            # Directly opening the lens starts with the captioned main form.
            # A title change must not be able to draw a new caption underneath it.
            tray.change_transparency(0)
            tray.set_compact(True)
            Application.DoEvents()
            assert form.Location == lens_position, form.Bounds
            assert user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8
            form.Text = "Updated title"
            assert not user.GetWindowLongW(wintypes.HWND(hwnd), -16) & 0x00c40000
            # Simulate a style change dropping the native topmost flag while
            # WinForms still reports the user's pinned setting.
            def unpin_on_show(sender, args):
                if form.Visible:
                    user.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-2), 0, 0, 0, 0, 0x13)
            form.VisibleChanged += unpin_on_show
            tray.change_transparency(30)
            form.VisibleChanged -= unpin_on_show
            assert user.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8
            tray.set_compact(False)
            assert form.Bounds == bounds and not form.TopMost
            check_restore_in_front(tray, user)
            assert frame is not None
        finally:
            tray.dispose()
            form.Dispose()
        assert not tray.icon.Visible


@unittest.skipUnless(sys.platform == 'win32', 'WinForms only')
class TrayWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import clr
        clr.AddReference('System.Drawing')
        clr.AddReference('System.Windows.Forms')

    def setUp(self):
        from System.Windows.Forms import Form
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.prefs = Preferences(Path(folder.name))
        self.value = dict(pins=['a'*16], density='dense', low=10, stall=5,
                          muteUntil=0, system=False, disabled=['slow'])
        self.form = Form()
        self.addCleanup(self.form.Dispose)
        self.send = Mock()
        self.browser = Mock(DefaultBackgroundColor=self.form.BackColor)
        self.tray = TrayWindow(self.form, self.prefs, self.send, self.prefs.save, 1, browser=self.browser)
        self.addCleanup(self.tray.dispose)
        # Exercise native handles and events without showing a window or a notification icon.
        self.activate = self.enterContext(patch.object(self.tray, 'activate'))
        self.tray.enable()

    def closing(self, reason='UserClosing'):
        from System.Windows.Forms import CloseReason, FormClosingEventArgs
        event = FormClosingEventArgs(getattr(CloseReason, reason), False)
        self.tray.closing(self.form, event)
        return event.Cancel

    def test_native_window_commands_restore_bounds_and_focus_on_an_isolated_desktop(self):
        subprocess.run([sys.executable, '-B', '-c',
                        'from test_window_tray import check_visible_form; check_visible_form()'],
                       cwd=Path(__file__).parent, check=True, timeout=15,
                       creationflags=subprocess.CREATE_NO_WINDOW)

    def test_drag_region_hover_only_reports_changes_in_a_visible_mini(self):
        self.tray.framed = True
        self.tray.show_mini()
        self.send.reset_mock()
        with patch('window_tray.pointer_over', return_value=True) as over:
            self.tray.sync_hover()
            over.assert_not_called()
            with patch.object(self.tray, 'form', Mock(Visible=True)):
                self.tray.sync_hover()
                self.tray.sync_hover()
                self.send.assert_called_once_with({'miniHover': True})
                over.return_value = False
                self.tray.sync_hover()
                self.tray.sync_hover()
                self.send.assert_called_with({'miniHover': False})
                self.assertEqual(self.send.call_count, 2)
            self.tray.set_compact(False)
            over.reset_mock()
            self.tray.sync_hover()
            over.assert_not_called()

    def test_lens_removes_caption_and_sizing_frame_from_the_same_native_window(self):
        from window_frame import install_frame
        hwnd = self.form.Handle.ToInt64()
        frame = install_frame(hwnd, 5, lambda: self.tray.compact)
        self.tray.framed = True

        def borders():
            self.assertEqual(self.form.Handle.ToInt64(), hwnd)
            # WS_CAPTION includes WS_BORDER and WS_DLGFRAME. WS_THICKFRAME
            # also paints into the otherwise transparent sides of the lens.
            return ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(hwnd), -16) & 0x00c40000

        normal = borders()
        self.assertNotEqual(normal, 0)
        self.tray.save_preferences(self.prefs.with_mini_setting("miniSize", "small"))
        self.tray.set_compact(True)
        self.assertEqual(borders(), 0)
        self.tray.change_transparency(30)
        self.tray.save_mini("miniPinned", False)
        self.assertEqual(borders(), 0)
        self.tray.save_preferences(self.prefs.with_mini_setting("miniSize", "standard"))
        self.assertEqual(borders(), normal)
        self.tray.save_preferences(self.prefs.with_mini_setting("miniSize", "small"))
        self.assertEqual(borders(), 0)
        self.tray.set_compact(False)
        self.assertEqual(borders(), normal)
        self.assertIsNotNone(frame)

    def test_ask_once_cancel_and_ask_again_without_saving(self):
        self.tray.choose('exit', None)
        self.assertFalse(self.form.IsDisposed)
        self.assertTrue(self.closing())
        self.assertTrue(self.closing())
        self.send.assert_called_once_with({'closePrompt': True})
        self.tray.choose('cancel', None)
        self.assertTrue(self.closing())
        self.tray.choose('tray', None)
        self.assertTrue(self.tray.compact)
        self.assertFalse(self.prefs.path.exists())
        self.tray.show_main()
        self.assertTrue(self.closing())
        self.send.assert_called_with({'closePrompt': True})

    def test_remember_tray_and_restore_the_same_native_window(self):
        from System.Drawing import Rectangle, Size
        from window_frame import install_frame
        self.form.Bounds = Rectangle(70, 65, 1000, 750)
        self.form.MinimumSize = Size(780, 580)
        hwnd = self.form.Handle.ToInt64()
        frame = install_frame(hwnd, 4)
        self.tray.framed = True
        original = self.form.Bounds, self.form.TopMost, self.form.MinimumSize
        def styles():
            return ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(hwnd), -20) & 0x40080
        initial = styles()
        self.assertTrue(self.closing())
        self.tray.choose('tray', dict(self.value, closeAction='tray'))
        self.assertEqual(Preferences(self.prefs.path.parent).value, dict(self.value, closeAction='tray'))
        self.assertEqual(styles(), 0x80)
        self.assertTrue(self.form.TopMost)
        self.assertEqual(self.form.Size, Size(352, 181))
        self.send.assert_any_call({'windowCompact': True})
        self.assertTrue(self.closing())
        self.assertFalse(self.form.IsDisposed)
        self.tray.show_main()
        self.assertEqual((self.form.Bounds, self.form.TopMost, self.form.MinimumSize), original)
        self.assertEqual(styles(), initial)
        self.assertEqual(self.form.Handle.ToInt64(), hwnd)
        self.assertIsNotNone(frame)
        self.send.assert_called_with({'windowCompact': False})
        self.send.reset_mock()
        self.assertTrue(self.closing())
        self.send.assert_called_once_with({'windowCompact': True})
        self.tray.show_main()
        self.form.Dispose()

    def test_save_error_keeps_choice_open_and_does_not_exit(self):
        self.assertTrue(self.closing())
        with self.assertLogs('window_tray'), patch.object(Path, 'replace', side_effect=PermissionError):
            self.tray.choose('exit', dict(self.value, closeAction='exit'))
        self.assertFalse(self.form.IsDisposed)
        self.assertIn('closeError', self.send.call_args.args[0])
        self.assertEqual(self.prefs.value, {})
        self.tray.choose('exit', dict(self.value, closeAction='exit'))
        self.assertEqual(Preferences(self.prefs.path.parent).value['closeAction'], 'exit')
        self.assertTrue(self.form.IsDisposed)

    def test_native_close_from_minimized_main_does_not_save_minimized_bounds(self):
        from System.Windows.Forms import FormWindowState
        self.prefs.save(dict(self.value, closeAction='tray'))
        hwnd = self.form.Handle
        original = self.form.Bounds
        self.form.WindowState = FormWindowState.Minimized
        self.form.Close()
        self.assertTrue(self.tray.compact)
        self.form.Close()
        self.assertFalse(self.form.IsDisposed)
        self.tray.show_main()
        self.assertEqual(self.form.Handle, hwnd)
        self.assertEqual(self.form.WindowState, FormWindowState.Normal)
        self.assertEqual(self.form.Bounds, original)
        self.tray.exit()
        self.assertTrue(self.form.IsDisposed)

    def test_native_close_from_maximized_main_preserves_maximization_and_pin(self):
        from System.Windows.Forms import FormWindowState
        self.prefs.save(dict(self.value, closeAction='tray'))
        hwnd = self.form.Handle
        self.form.TopMost = True
        self.form.WindowState = FormWindowState.Maximized
        self.form.Close()
        self.assertTrue(self.tray.compact)
        self.tray.show_main()
        self.assertEqual(self.form.Handle, hwnd)
        self.assertEqual(self.form.WindowState, FormWindowState.Maximized)
        self.assertTrue(self.form.TopMost)
        self.tray.exit()
        self.assertTrue(self.form.IsDisposed)

    def test_show_mini_from_menu_cancels_prompt_and_ignores_a_late_exit(self):
        self.assertTrue(self.closing())
        self.tray.show_mini()
        self.tray.choose('exit', dict(self.value, closeAction='exit'))
        self.assertFalse(self.form.IsDisposed)
        self.assertFalse(self.prefs.path.exists())
        self.send.assert_any_call({'closePrompt': False, 'closeAction': 'ask'})

    def test_shutdown_and_remembered_exit_do_not_prompt(self):
        for reason in ('WindowsShutDown', 'ApplicationExitCall', 'TaskManagerClosing'):
            self.assertFalse(self.closing(reason))
        self.prefs.save(dict(self.value, closeAction='exit'))
        self.assertFalse(self.closing())
        self.send.assert_not_called()

    def test_menu_can_switch_and_exit_even_if_tray_was_saved(self):
        self.prefs.save(dict(self.value, closeAction='tray'))
        items = {item.Text: item for item in self.tray.icon.ContextMenuStrip.Items}
        items['显示悬浮窗'].PerformClick()
        self.assertTrue(self.tray.compact)
        items['显示主窗口'].PerformClick()
        self.assertFalse(self.tray.compact)
        self.assertTrue(self.closing())
        items['退出侦探姬'].PerformClick()
        self.assertTrue(self.form.IsDisposed)

    def test_click_restores_main_and_only_a_balloon_opens_alerts(self):
        from System.Windows.Forms import MouseButtons, MouseEventArgs
        self.tray.show_mini()
        self.tray.clicked(None, MouseEventArgs(MouseButtons.Right, 1, 0, 0, 0))
        self.assertTrue(self.tray.compact)
        self.send.reset_mock()
        self.tray.clicked(None, MouseEventArgs(MouseButtons.Left, 1, 0, 0, 0))
        self.send.assert_called_once_with({'windowCompact': False})
        self.tray.show_alerts()
        self.send.assert_called_with({'showAlerts': True})

    def test_tray_can_set_transparency_before_first_open_and_keep_the_main_opaque(self):
        items = {item.Text: item for item in self.tray.menu.Items}
        choices = items["悬浮窗透明度"].DropDownItems
        self.assertEqual(choices.Count, 7)
        self.assertTrue(choices[0].Checked)
        choices[6].PerformClick()
        self.assertTrue(choices[6].Checked)
        self.assertFalse(choices[0].Checked)
        self.assertEqual(self.form.Opacity, 1)
        self.assertEqual(Preferences(self.prefs.path.parent).value["miniTransparency"], 60)
        self.assertFalse(self.prefs.value["system"])
        self.tray.show_mini()
        self.assertEqual(self.form.Opacity, .4)
        hwnd = ctypes.c_void_p(self.form.Handle.ToInt64())
        choices[2].PerformClick()
        self.assertEqual(self.form.Opacity, .8)
        self.assertEqual(ctypes.windll.user32.GetWindowLongW(hwnd, -20) & 0x40080, 0x80)
        self.tray.show_main()
        self.assertEqual(self.form.Opacity, 1)
        self.tray.set_compact(True)
        self.assertEqual(self.form.Opacity, .8)
        choices[0].PerformClick()
        self.assertEqual(self.form.Opacity, 1)
        self.assertEqual(ctypes.windll.user32.GetWindowLongW(hwnd, -20) & 0x40080, 0x80)

    def test_mini_and_main_remember_their_own_last_position_across_page_and_tray_switches(self):
        from System.Drawing import Point
        from System.Windows.Forms import Screen
        area = Screen.PrimaryScreen.WorkingArea
        for offset in (40, 105):
            main = Point(area.Left + offset, area.Top + 50)
            self.form.Location = main
            self.tray.show_mini()
            mini = Point(area.Left + offset, area.Top + offset)
            self.form.Location = mini
            self.tray.set_compact(False)
            self.assertEqual(self.form.Location, main)
            self.tray.show_main()
            self.tray.set_compact(True)
            self.assertEqual(self.form.Location, mini)
            self.tray.show_main()

    def test_switching_size_keeps_the_dragged_corner_and_restores_main_and_saved_choice(self):
        from System.Drawing import Rectangle, Size
        from window_frame import install_frame
        self.form.Bounds = Rectangle(30, 45, 940, 650)
        self.form.MinimumSize = Size(780, 580)
        frame = install_frame(self.form.Handle.ToInt64(), 4)
        self.tray.framed = True
        main = self.form.Bounds, self.form.MinimumSize
        self.prefs.save(dict(self.value, closeAction="tray", miniTransparency=20))
        items = {item.Text: item for item in self.tray.menu.Items}
        items["显示悬浮窗"].PerformClick()
        self.form.Left, self.form.Top = 40, 50
        corner = self.form.Right, self.form.Bottom
        self.assertEqual([label for label in items if label.startswith("显示")], ["显示主窗口", "显示悬浮窗"])
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        items["显示悬浮窗"].PerformClick()
        self.assertEqual(self.form.Size, Size(184, 216))
        self.assertEqual((self.form.Right, self.form.Bottom), corner)
        self.assertEqual(self.form.Opacity, .8)
        self.assertEqual(Preferences(self.prefs.path.parent).value,
                         dict(self.value, closeAction="tray", miniTransparency=20, miniSize="small"))
        self.tray.show_main()
        self.assertEqual((self.form.Bounds, self.form.MinimumSize), main)
        self.assertTrue(self.closing())
        self.assertEqual(self.form.Size, Size(184, 216))
        self.assertEqual((self.form.Right, self.form.Bottom), corner)
        items["显示悬浮窗"].PerformClick()
        self.assertEqual(self.form.Size, Size(184, 216))
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'standard'))
        self.assertEqual(self.form.Size, Size(352, 181))
        self.assertEqual(self.form.MinimumSize, Size(292, 151))
        self.assertEqual(self.form.Opacity, .8)
        self.tray.show_main()
        self.assertEqual((self.form.Bounds, self.form.MinimumSize), main)

    @patch('window_tray.set_lens_alpha', return_value=True)
    def test_instruments_keep_their_own_outlines_and_reopen_from_tray(self, alpha):
        from System.Drawing import Size
        from window_frame import install_frame
        frame = install_frame(self.form.Handle.ToInt64(), 4)
        self.tray.framed = True
        self.tray.save_preferences(dict(self.value, miniSize="cloud", miniTransparency=20, miniPinned=False))
        self.tray.show_mini()
        self.tray.set_outline(OUTLINE)
        corner = self.form.Right, self.form.Bottom
        self.tray.save_preferences(self.prefs.with_mini_setting("miniSize", "tech"))
        self.assertIsNone(self.form.Region)
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 0)
        self.assertEqual((self.form.Right, self.form.Bottom), corner)
        self.assertEqual(self.form.MinimumSize, Size(240, 104))
        self.assertEqual(self.form.ClientSize, Size(280, 116))
        self.tray.set_outline(OUTLINE)
        self.assertTrue(self.form.Region.IsVisible(25, 56))
        self.tray.save_preferences(self.prefs.with_mini_setting("miniSize", "dial"))
        self.assertIsNone(self.form.Region)
        self.assertEqual(self.form.MinimumSize, Size(200, 190))
        self.assertEqual((self.form.Right, self.form.Bottom), corner)
        self.tray.set_outline(OUTLINE)
        self.assertTrue(self.form.Region.IsVisible(19, 106))
        self.tray.show_main()
        self.assertIsNone(self.form.Region)
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 255)
        self.tray.show_mini()
        self.assertEqual(self.form.ClientSize, Size(224, 212))
        self.assertFalse(self.form.TopMost)
        self.assertEqual(self.form.Opacity, .8)

    @patch('window_tray.set_lens_alpha', return_value=True)
    def test_cloud_has_its_own_landscape_region_and_clears_it_before_lens(self, alpha):
        from System.Drawing import Size
        from window_frame import install_frame
        frame = install_frame(self.form.Handle.ToInt64(), 4)
        self.tray.framed = True
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'cloud'))
        self.tray.show_mini()
        self.assertEqual(self.form.Size, Size(342, 228))
        self.assertEqual(self.form.MinimumSize, Size(288, 192))
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 0)
        self.tray.set_outline(OUTLINE)
        self.assertTrue(self.form.Region.IsVisible(40, 113))
        self.form.Size = Size(500, 228)
        self.assertFalse(self.form.Region.IsVisible(40, 113))
        self.assertTrue(self.form.Region.IsVisible(120, 113))
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.assertIsNone(self.form.Region)
        self.assertEqual(self.form.Size, Size(184, 216))
        self.tray.show_main()
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 255)

    @patch('window_tray.set_lens_alpha', return_value=True)
    def test_lens_alone_composes_transparent_edges_and_restores_the_main_background(self, alpha):
        from System.Drawing import Color
        background = self.form.BackColor
        self.tray.framed = True
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.tray.show_mini()
        handle = self.form.Handle.ToInt64()
        alpha.assert_called_with(handle, True)
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 0)
        self.assertEqual(self.form.BackColor, Color.Black)
        self.tray.change_transparency(40)
        self.assertEqual(self.form.Opacity, .6)
        self.assertEqual(self.browser.DefaultBackgroundColor.A, 0)
        self.tray.show_main()
        alpha.assert_called_with(handle, False)
        self.assertEqual(self.browser.DefaultBackgroundColor, background)
        self.assertEqual(self.form.BackColor, background)
        self.assertEqual(self.form.Opacity, 1)

    @patch('window_tray.set_lens_frame')
    def test_only_selected_framed_lens_uses_the_fixed_outline(self, frame_style):
        from System.Drawing import Size
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.tray.show_mini()
        self.tray.set_outline(OUTLINE)
        self.assertIsNone(self.form.Region)
        frame_style.assert_not_called()
        self.tray.show_main()
        self.tray.framed = True
        self.tray.show_mini()
        self.tray.set_outline(OUTLINE)
        frame_style.assert_called_with(self.form.Handle.ToInt64(), True)
        self.assertTrue(self.form.Region.IsVisible(92, 100))
        self.form.Size = Size(400, 216)
        self.assertFalse(self.form.Region.IsVisible(92, 100))
        self.assertTrue(self.form.Region.IsVisible(200, 100))
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'standard'))
        frame_style.assert_called_with(self.form.Handle.ToInt64(), False)
        self.tray.set_outline(OUTLINE)
        self.assertIsNone(self.form.Region)
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.tray.set_outline(OUTLINE)
        self.tray.show_main()
        frame_style.assert_called_with(self.form.Handle.ToInt64(), False)
        self.tray.set_outline(OUTLINE)
        self.assertIsNone(self.form.Region)

    @patch('window_tray.set_lens_alpha', return_value=False)
    def test_without_composition_the_lens_stays_accessible_on_a_solid_background(self, alpha):
        background = self.form.BackColor
        self.tray.framed = True
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.tray.show_mini()
        self.tray.set_outline(OUTLINE)
        self.assertEqual(self.browser.DefaultBackgroundColor, background)
        self.assertEqual(self.form.BackColor, background)
        self.assertIsNone(self.form.Region)

    def test_tray_pin_is_independent_of_main_and_persists_across_size_changes(self):
        item = next(item for item in self.tray.menu.Items if item.Text == "悬浮窗始终置顶")
        self.form.TopMost = True
        self.assertTrue(item.Checked)
        item.PerformClick()
        self.assertFalse(item.Checked)
        self.assertTrue(self.form.TopMost)
        self.assertFalse(Preferences(self.prefs.path.parent).mini_settings["miniPinned"])
        self.assertFalse(self.send.call_args.args[0]["miniSettings"]["miniPinned"])
        self.tray.show_mini()
        self.assertFalse(self.form.TopMost)
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.assertFalse(self.form.TopMost)
        self.tray.show_main()
        self.assertTrue(self.form.TopMost)

    def test_mini_pin_changes_in_place_and_does_not_leak_to_main(self):
        item = next(item for item in self.tray.menu.Items if item.Text == "悬浮窗始终置顶")
        self.tray.save_preferences(self.prefs.with_mini_setting('miniSize', 'small'))
        self.tray.show_mini()
        self.tray.change_transparency(30)
        self.form.Left = 80
        bounds = self.form.Bounds
        self.tray.save_preferences(dict(self.prefs.value, miniPinned=False))
        self.assertFalse(item.Checked)
        self.assertFalse(self.form.TopMost)
        item.PerformClick()
        self.assertTrue(item.Checked)
        self.assertTrue(self.form.TopMost)
        self.assertEqual(self.form.Bounds, bounds)
        self.assertEqual(self.form.Opacity, .7)
        self.tray.show_main()
        self.assertFalse(self.form.TopMost)

    def test_failed_pin_save_keeps_window_and_menu_pinned(self):
        self.tray.show_mini()
        item = next(item for item in self.tray.menu.Items if item.Text == "悬浮窗始终置顶")
        with self.assertLogs("window_tray"), patch.object(Path, "replace", side_effect=PermissionError):
            item.PerformClick()
        self.assertTrue(item.Checked)
        self.assertTrue(self.form.TopMost)
        self.assertTrue(self.send.call_args.args[0]["miniSettings"]["miniPinned"])

    def test_failed_transparency_save_keeps_current_opacity_and_shows_error(self):
        self.tray.show_mini()
        items = {item.Text: item for item in self.tray.menu.Items}
        choices = items["悬浮窗透明度"].DropDownItems
        with self.assertLogs("window_tray"), patch.object(Path, "replace", side_effect=PermissionError):
            choices[3].PerformClick()
        self.assertTrue(choices[0].Checked)
        self.assertEqual(self.form.Opacity, 1)
        self.assertIn("monitorError", self.send.call_args.args[0])

    def test_update_mark_and_menu_survive_disabled_notifications_and_restore_the_original_icon(self):
        self.prefs.save(self.value)
        original = self.tray.icon.Icon.Handle
        self.tray.set_update("2.3.4")
        self.assertNotEqual(self.tray.icon.Icon.Handle, original)
        self.assertIn("2.3.4", self.tray.icon.Text)
        self.assertTrue(self.tray.update_item.Available)
        self.assertIn("2.3.4", self.tray.update_item.Text)
        self.activate.assert_not_called()
        self.tray.show_mini()
        self.send.reset_mock()
        self.tray.update_item.PerformClick()
        self.assertFalse(self.tray.compact)
        self.send.assert_called_with({"showUpdate": True})
        self.tray.set_update(None)
        self.assertEqual(self.tray.icon.Icon.Handle, original)
        self.assertEqual(self.tray.icon.Text, "Codex 侦探姬")
        self.assertFalse(self.tray.update_item.Available)

    def test_update_arrow_keeps_the_png_backed_application_icon_and_transparency(self):
        from System.Drawing import Icon
        from window_tray import update_icon
        logo = Icon(str(Path(__file__).parent / "assets" / "detective.ico"))
        self.addCleanup(logo.Dispose)
        marked = update_icon(logo)
        self.addCleanup(marked.Dispose)
        bitmap = marked.ToBitmap()
        self.addCleanup(bitmap.Dispose)
        # The upper half of the face is outside the arrow and the corner is transparent.
        self.assertEqual(bitmap.GetPixel(0, 0).A, 0)
        face = bitmap.GetPixel(16, 10)
        self.assertGreater(min(face.A, face.R, face.G, face.B), 200)

    def test_update_and_task_notifications_open_different_destinations(self):
        self.tray.set_update("2.3.4")
        self.tray.balloon_kind = "update"
        self.tray.balloon_clicked()
        self.send.assert_called_with({"showUpdate": True})
        self.tray.balloon_kind = "done"
        self.tray.balloon_clicked()
        self.send.assert_called_with({"showAlerts": True})
