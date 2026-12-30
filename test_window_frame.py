import base64
import ctypes
import json
import sys
import unittest
from unittest.mock import Mock, patch

from desktop_actions import parse_request
from window_frame import frame_edge, fit_maximized, enable_drag_regions, install_frame, post_resize, system_command


class WindowFrameTests(unittest.TestCase):
    def test_mini_position_keeps_negative_coordinates_and_fits_a_changed_work_area(self):
        from window_frame import fit_window_position
        size = (352, 181)
        self.assertEqual(fit_window_position((-850, 200), size, (-1280, 25, 1280, 800)), (-850, 200))
        self.assertEqual(fit_window_position((-850, 200), size, (0, 25, 1280, 800)), (0, 200))
        self.assertEqual(fit_window_position((1100, 700), size, (0, 25, 1280, 800)), (928, 644))
        self.assertEqual(fit_window_position((0, 0), size, (0, 25, 300, 150)), (0, 25))

    @patch('window_frame.ctypes.WINFUNCTYPE', ctypes.CFUNCTYPE, create=True)
    @patch('window_frame.ctypes.windll', create=True)
    def test_compact_frame_keeps_native_caption_out_of_transparent_pixels(self, dll):
        dll.dwmapi.DwmSetWindowAttribute.return_value = 0
        default = dll.comctl32.DefSubclassProc
        default.return_value = 1
        compact = True
        frame = install_frame(7, 5, lambda: compact)
        paint, activate = 0x85, 0x86  # WM_NCPAINT, WM_NCACTIVATE

        self.assertEqual(frame(7, paint, 1, 0, 1, 0), 0)
        default.assert_not_called()
        for active in (0, 1):
            self.assertEqual(frame(7, activate, active, 0, 1, 0), 1)
            default.assert_called_with(7, activate, active, -1)

        compact = False
        for message in (paint, activate):
            frame(7, message, 1, 0, 1, 0)
            default.assert_called_with(7, message, 1, 0)

    @patch('window_frame.ctypes.windll', create=True)
    def test_lens_alpha_keeps_the_backdrop_clear_and_releases_the_region(self, dll):
        from window_frame import set_lens_alpha
        calls = []
        def compose(hwnd, ref):
            bb = ref._obj
            calls.append((hwnd.value, bb.flags, bb.enabled, bb.region))
            return 0
        dll.gdi32.CreateRectRgn.return_value = 123
        dll.dwmapi.DwmEnableBlurBehindWindow.side_effect = compose
        self.assertTrue(set_lens_alpha(7, True))
        set_lens_alpha(7, False)
        self.assertEqual(calls, [(7, 3, 1, 123), (7, 1, 0, None)])
        dll.gdi32.DeleteObject.assert_called_once()
        self.assertEqual(dll.gdi32.DeleteObject.call_args.args[0].value, 123)

    @unittest.skipUnless(sys.platform == 'win32', 'WinForms only')
    def test_lens_region_protects_antialiasing_on_both_axes_without_filling_gaps(self):
        import clr
        clr.AddReference('System.Drawing')
        from System.Drawing import Size
        from window_frame import lens_region
        rows = bytearray(240 * 4)
        for y in range(45, 180):
            rows[y*4:y*4+4] = bytes((30, 150, 180, 222))
        for w,h in [(184,216), (230,270), (448,540)]:
            with self.subTest(size=(w,h)):
                region = lens_region(base64.b64encode(rows), Size(w,h))
                self.addCleanup(region.Dispose)
                width = min(w,h/1.18)
                left = round((w-width)/2 + width*30/240)
                top = round((h-width*1.18)/2 + width*1.18*45/240)
                self.assertTrue(region.IsVisible(left-2, top))
                self.assertTrue(region.IsVisible(left, top-2))
                self.assertTrue(region.IsVisible(left+2, top+2))
                self.assertFalse(region.IsVisible(round(w*.69), h//2))
                self.assertFalse(region.IsVisible(4, 4))

    @patch('window_frame.ctypes.windll', create=True)
    def test_only_lens_suppresses_rectangular_shadow_and_forced_round_corners(self, dll):
        from window_frame import set_lens_frame
        calls=[]
        def attribute(hwnd, name, ref, size):
            calls.append((hwnd.value, name, ref._obj.value, size))
            return 0
        dll.dwmapi.DwmSetWindowAttribute.side_effect=attribute
        set_lens_frame(1, True)
        self.assertCountEqual(calls, [(1, 2, 1, 4), (1, 33, 1, 4)])
        calls.clear()
        set_lens_frame(1, False)
        self.assertCountEqual(calls, [(1, 2, 0, 4), (1, 33, 2, 4)])

    def test_late_lens_frames_cannot_clip_the_current_image(self):
        old_mask = base64.b64encode(bytes((18, 145, 162, 200))*240).decode()
        for mask in ("", old_mask, None, "!"*1280):
            payload = json.dumps(dict(action="window.lens", mask=mask, id=3))
            self.assertIsNone(parse_request("u", "u", payload))

    def test_only_valid_local_dial_outlines_are_accepted(self):
        def message(mask):
            return json.dumps(dict(action="window.outline", mask=mask, id=3))
        for mask in ("", base64.b64encode(bytes((20, 180, 200, 220))*240).decode()):
            self.assertEqual(parse_request("u", "u", message(mask))["mask"], mask)
            self.assertIsNone(parse_request("u", "v", message(mask)))
        for mask in (None, 9, "!"*1280, "AA", "A"*1280, "/"*1280):
            self.assertIsNone(parse_request("u", "u", message(mask)))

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
    def test_small_window_scales_the_content_with_or_without_a_native_caption(self):
        import clr
        clr.AddReference('System.Drawing')
        clr.AddReference('System.Windows.Forms')
        from System.Drawing import Size
        from System.Windows.Forms import Form
        from window_frame import set_compact
        for framed in (False, True):
            with self.subTest(framed=framed):
                form = Form()
                self.addCleanup(form.Dispose)
                form.Size = Size(980, 620)
                hwnd = form.Handle.ToInt64()
                frame = install_frame(hwnd, 5) if framed else None
                bounds = form.Bounds
                saved = set_compact(form, True, None, 1.25, framed, style="small")
                self.assertEqual(form.ClientSize, Size(230, 270))
                self.assertTrue(form.TopMost)
                set_compact(form, False, saved, 1.25, framed)
                self.assertEqual((form.Bounds, form.Handle.ToInt64()), (bounds, hwnd))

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
