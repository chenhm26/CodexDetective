import ctypes
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from monitor_settings import Preferences
from window_tray import TrayWindow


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
    from System.Drawing import Size
    from System.Windows.Forms import Application, Form, FormWindowState
    from window_frame import install_frame, post_command
    with TemporaryDirectory() as path:
        prefs = Preferences(Path(path))
        form = Form()
        form.Size = Size(910, 620)
        hwnd = form.Handle.ToInt64()
        frame = install_frame(hwnd, 4)
        tray = TrayWindow(form, prefs, Mock(), prefs.save, 1)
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
            command('window.minimize')
            assert not form.Visible
            tray.show_mini()
            assert form.Visible and form.WindowState == FormWindowState.Normal
            command('window.close')
            assert not form.Visible and tray.icon.Visible
            tray.show_main()
            assert form.Visible and form.WindowState == FormWindowState.Maximized
            command('window.toggle')
            assert form.Bounds == bounds and form.Handle.ToInt64() == hwnd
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
        self.tray = TrayWindow(self.form, self.prefs, self.send, self.prefs.save, 1)
        self.addCleanup(self.tray.dispose)
        # Exercise native handles and events without showing a window or a notification icon.
        self.activate = self.enterContext(patch.object(self.tray, 'activate'))
        self.tray.enable()

    def closing(self, reason='UserClosing'):
        from System.Windows.Forms import CloseReason, FormClosingEventArgs
        event = FormClosingEventArgs(getattr(CloseReason, reason), False)
        self.tray.closing(self.form, event)
        return event.Cancel

    def test_native_window_commands_restore_bounds_on_an_isolated_desktop(self):
        subprocess.run([sys.executable, '-B', '-c',
                        'from test_window_tray import check_visible_form; check_visible_form()'],
                       cwd=Path(__file__).parent, check=True, timeout=15,
                       creationflags=subprocess.CREATE_NO_WINDOW)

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
        items['显示悬浮小窗'].PerformClick()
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
