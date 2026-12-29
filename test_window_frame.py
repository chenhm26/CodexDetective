import ctypes
import json
import sys
import unittest
from unittest.mock import Mock, patch

from desktop_actions import parse_request
from window_frame import frame_edge, fit_maximized, enable_drag_regions, install_frame, post_resize, system_command


class WindowFrameTests(unittest.TestCase):
    def test_commands_are_fixed_and_local(self):
        for action in ('window.minimize', 'window.toggle', 'window.close'):
            payload = dict(action=action, id=3)
            self.assertEqual(parse_request('u','u',json.dumps(payload)), payload)
            self.assertIsNone(parse_request('u','v',json.dumps(payload)))
            self.assertIsNone(parse_request('u','u',json.dumps(dict(payload, hwnd=1))))
        self.assertIsNone(parse_request('u','u',json.dumps(dict(action='window.move', id=3))))

    def test_only_toggle_changes_with_window_state(self):
        self.assertEqual(system_command('window.toggle', False), 0xF030)
        self.assertEqual(system_command('window.toggle', True), 0xF120)
        self.assertEqual(system_command('window.minimize', True), 0xF020)
        self.assertEqual(system_command('window.close', False), 0xF060)
        with self.assertRaises(KeyError):
            system_command('window.unknown', False)

    def test_resize_accepts_only_a_fixed_direction_from_this_window(self):
        payload = dict(action='window.resize', id=3, edge='sw')
        for edge in ('n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'):
            data = dict(payload, edge=edge)
            self.assertEqual(parse_request('u', 'u', json.dumps(data)), data)
        for extra in ({'hwnd': 123}, {'x': 2}, {'edge': 'move'}, {'edge': []}, {'edge': 12}):
            self.assertIsNone(parse_request('u', 'u', json.dumps(dict(payload, **extra))))
        self.assertIsNone(parse_request('u', 'v', json.dumps(payload)))
        self.assertIsNone(parse_request('u', 'u', json.dumps(dict(action='window.resize', id=3))))

    def test_all_eight_resize_zones_and_content(self):
        for y, row in [(0, (13, 12, 14)), (60, (10, 1, 11)), (149, (16, 15, 17))]:
            for x, expected in zip((0, 100, 291), row):
                self.assertEqual(frame_edge(x, y, 292, 150, 5), expected)
        self.assertEqual(frame_edge(5, 5, 292, 150, 5), 1)

    @patch('window_frame.ctypes.windll', create=True)
    def test_resize_uses_the_current_cursor_and_the_native_hit_codes(self, dll):
        user = dll.user32
        user.IsZoomed.return_value = False
        user.GetSystemMetrics.return_value = 0
        user.GetAsyncKeyState.return_value = 0x8000

        def cursor_position(point):
            point._obj.x, point._obj.y = -10, -20
            return True

        user.GetCursorPos.side_effect = cursor_position
        for edge, x, y in [('nw', 0, 0), ('n', 20, 0), ('ne', 99, 0), ('w', 0, 20),
                           ('e', 99, 20), ('sw', 0, 99), ('s', 20, 99), ('se', 99, 99)]:
            post_resize(123, edge)
            handle, message, hit, position = user.PostMessageW.call_args.args
            self.assertEqual((handle.value, message, hit), (123, 0xA1, frame_edge(x, y, 100, 100, 4)))
            self.assertEqual(position, 0xffecfff6)
        self.assertEqual(user.PostMessageW.call_count, 8)

    @patch('window_frame.ctypes.windll', create=True)
    def test_resize_ignores_maximized_windows_and_released_buttons(self, dll):
        user = dll.user32
        user.IsZoomed.return_value = True
        user.GetAsyncKeyState.return_value = 0x8000
        post_resize(1, 'nw')
        user.IsZoomed.return_value = False
        user.GetAsyncKeyState.return_value = 0
        post_resize(1, 'e')
        user.ReleaseCapture.assert_not_called()
        user.PostMessageW.assert_not_called()

    def test_maximized_keeps_native_insets_but_drops_caption(self):
        from ctypes.wintypes import RECT
        rect = RECT(-1920, 36, 0, 1032)
        fit_maximized(rect, -8, 1040)
        self.assertEqual((rect.left, rect.top, rect.right, rect.bottom), (-1920, 0, 0, 1032))

    def test_unsupported_runtime_keeps_native_title(self):
        settings = Mock()
        self.assertTrue(enable_drag_regions(settings))
        self.assertTrue(settings.IsNonClientRegionSupportEnabled)
        self.assertFalse(enable_drag_regions(object()))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows only')
    def test_hidden_mini_restores_the_original_size_position_and_pin(self):
        import clr
        clr.AddReference('System.Drawing')
        clr.AddReference('System.Windows.Forms')
        from System.Drawing import Rectangle, Size
        from System.Windows.Forms import DockStyle, Form, FormWindowState, Panel
        from window_frame import set_compact
        form = Form()
        try:
            form.Bounds = Rectangle(80, 65, 1020, 680)
            form.MinimumSize = Size(780, 580)
            content = Panel()
            content.Dock = DockStyle.Fill
            form.Controls.Add(content)
            frame = install_frame(form.Handle.ToInt64(), 5)
            original = (form.Bounds, form.MinimumSize, form.TopMost)
            saved = set_compact(form, True, None, 1.25, True)
            self.assertTrue(form.TopMost)
            self.assertEqual(form.Size, Size(440, 226))
            self.assertEqual(form.MinimumSize, Size(365, 189))
            self.assertEqual(content.Bounds, form.ClientRectangle)
            form.WindowState = FormWindowState.Maximized
            self.assertIsNone(set_compact(form, False, saved, 1.25, True))
            self.assertEqual(form.WindowState, FormWindowState.Normal)
            self.assertEqual(original, (form.Bounds, form.MinimumSize, form.TopMost))
            self.assertEqual(content.Bounds, form.ClientRectangle)
            self.assertFalse(form.Visible)
        finally:
            form.Dispose()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows only')
    def test_hidden_native_frame_uses_client_area_without_loading_a_browser(self):
        import clr
        clr.AddReference('System.Windows.Forms')
        from System.Windows.Forms import Form
        from ctypes.wintypes import RECT
        form = Form()
        try:
            hwnd = form.Handle.ToInt64()
            frame = install_frame(hwnd, 5)
            self.assertIsNotNone(frame)
            box = RECT()
            self.assertTrue(ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(box)))
            self.assertEqual(form.ClientSize.Width, box.right-box.left)
            self.assertEqual(form.ClientSize.Height, box.bottom-box.top)
            for x,y,code in [(2,2,13), (140,2,12), (56,45,1)]:
                point = ((box.top+y)&65535)<<16 | ((box.left+x)&65535)
                hit = ctypes.windll.user32.SendMessageW(ctypes.c_void_p(hwnd), 0x84, 0, point)
                self.assertEqual(hit, code)
            self.assertFalse(form.Visible)
        finally:
            form.Dispose()
