"""A client-drawn title bar on the app's own WinForms window, retaining native sizing."""

import ctypes
import logging
from ctypes import wintypes

WM_NCCALCSIZE, WM_NCHITTEST, WM_NCDESTROY = 0x83, 0x84, 0x82
WM_NCLBUTTONDOWN = 0xA1
WM_SYSCOMMAND = 0x112
SC_MINIMIZE, SC_MAXIMIZE, SC_CLOSE, SC_RESTORE = 0xF020, 0xF030, 0xF060, 0xF120
COMMANDS = {'window.minimize': SC_MINIMIZE, 'window.toggle': SC_MAXIMIZE, 'window.close': SC_CLOSE}
RESIZE_HITS = {'w': 10, 'e': 11, 'n': 12, 'nw': 13, 'ne': 14, 's': 15, 'sw': 16, 'se': 17}


class WindowPlacement(ctypes.Structure):
    _fields_ = [('length', wintypes.UINT), ('flags', wintypes.UINT), ('showCmd', wintypes.UINT),
                ('minPosition', wintypes.POINT), ('maxPosition', wintypes.POINT),
                ('normal', wintypes.RECT)]


def system_command(action, maximized):
    if action == 'window.toggle' and maximized:
        return SC_RESTORE
    return COMMANDS[action]


def post_command(hwnd, action):
    # Post to the owning thread, outside the WebView2 event callback.
    user = ctypes.windll.user32
    handle = wintypes.HWND(hwnd)
    code = system_command(action, user.IsZoomed(handle))
    if not user.PostMessageW(handle, WM_SYSCOMMAND, code, 0):
        raise ctypes.WinError()


def post_resize(hwnd, edge):
    """Hand a WebView edge press to the native sizing loop on the owning window."""
    user = ctypes.windll.user32
    handle = wintypes.HWND(hwnd)
    # Ignore delayed presses after release, including when the primary button is swapped.
    primary = 2 if user.GetSystemMetrics(23) else 1  # SM_SWAPBUTTON
    if user.IsZoomed(handle) or not (user.GetAsyncKeyState(primary) & 0x8000):
        return
    point = wintypes.POINT()
    if not user.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError()
    position = ((point.y & 0xffff) << 16) | (point.x & 0xffff)
    user.ReleaseCapture()
    if not user.PostMessageW(handle, WM_NCLBUTTONDOWN, RESIZE_HITS[edge], position):
        raise ctypes.WinError()


def enable_drag_regions(settings):
    try:
        settings.IsNonClientRegionSupportEnabled = True
        return bool(settings.IsNonClientRegionSupportEnabled)
    except Exception as exc:
        # Older WebView2 runtimes lack this interface, even with a recent SDK.
        logging.getLogger(__name__).info('Keeping standard window frame: %s', exc)
        return False


def frame_edge(x, y, width, height, grip):
    # HTTOPLEFT, HTTOP, HTTOPRIGHT / HTLEFT, HTCLIENT, HTRIGHT / bottom corners.
    col = 0 if x < grip else 2 if x >= width-grip else 1
    row = 0 if y < grip else 2 if y >= height-grip else 1
    return ((13, 12, 14), (10, 1, 11), (16, 15, 17))[row][col]


def fit_maximized(rect, top, bottom):
    # Preserve the invisible resize border on every side, including above the work area.
    rect.top = top + (bottom - rect.bottom)


def set_compact(form, enabled, saved, scale, framed):
    """Return the main window snapshot while the same form is in mini mode."""
    from System.Drawing import Size
    from System.Windows.Forms import FormWindowState, Screen

    if enabled and saved is None:
        state = form.WindowState
        bounds = form.RestoreBounds if state == FormWindowState.Maximized else form.Bounds
        saved = state, bounds, form.MinimumSize, form.TopMost
        form.WindowState = FormWindowState.Normal
        if framed:
            form.MinimumSize = Size(round(292*scale), round(151*scale))
            form.Size = Size(round(352*scale), round(181*scale))
        else:
            form.MinimumSize = Size(int(308*scale), int(190*scale))
            form.Size = Size(int(368*scale), int(220*scale))
        screen = Screen.FromControl(form).WorkingArea
        form.Left = max(screen.Left, screen.Right-form.Width-18)
        form.Top = max(screen.Top, screen.Bottom-form.Height-18)
        form.TopMost = True
    elif not enabled and saved is not None:
        state, bounds, minimum, pinned = saved
        form.WindowState = FormWindowState.Normal
        form.MinimumSize = minimum
        form.Bounds = bounds
        form.TopMost = pinned
        form.WindowState = state
        return None
    return saved


def install_frame(hwnd, grip):
    """Keep the returned callback alive until the form has been disposed."""
    user = ctypes.windll.user32
    common = ctypes.windll.comctl32
    handle = wintypes.HWND(hwnd)
    msg_types = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *msg_types, ctypes.c_size_t, ctypes.c_size_t)
    default = common.DefSubclassProc
    default.argtypes, default.restype = msg_types, ctypes.c_ssize_t

    @proc
    def frame(window, msg, wp, lp, key, data):
        if msg == WM_SYSCOMMAND and wp & 0xfff0 == SC_RESTORE and user.IsZoomed(handle):
            # WinForms can add the invisible caption and borders again when
            # unmaximizing. Keep the saved size, including after a trip to the tray.
            placement = WindowPlacement(length=ctypes.sizeof(WindowPlacement))
            if user.GetWindowPlacement(handle, ctypes.byref(placement)):
                rect = placement.normal
                width, height = rect.right-rect.left, rect.bottom-rect.top
                result = default(window, msg, wp, lp)
                if width > 0 and height > 0 and not user.IsZoomed(handle):
                    user.SetWindowPos(handle, None, 0, 0, width, height, 0x16)
                return result
        if msg == WM_NCCALCSIZE:
            if user.IsZoomed(handle):
                # Both RECT and NCCALCSIZE_PARAMS start with the proposed window rectangle.
                rect = wintypes.RECT.from_address(lp)
                top, bottom = rect.top, rect.bottom
                default(window, msg, wp, lp)
                fit_maximized(rect, top, bottom)
            return 0
        if msg == WM_NCHITTEST:
            rect = wintypes.RECT()
            if not user.IsZoomed(handle) and user.GetWindowRect(handle, ctypes.byref(rect)):
                x = ctypes.c_short(lp).value - rect.left
                y = ctypes.c_short(lp >> 16).value - rect.top
                return frame_edge(x, y, rect.right-rect.left, rect.bottom-rect.top, grip)
            return 1
        if msg == WM_NCDESTROY:
            common.RemoveWindowSubclass(handle, frame, key)
        return default(window, msg, wp, lp)

    if not common.SetWindowSubclass(handle, frame, 1, 0):
        raise ctypes.WinError()
    # SWP_FRAMECHANGED without moving, resizing, activating or changing the Z order.
    if not user.SetWindowPos(handle, None, 0, 0, 0, 0, 0x37):
        common.RemoveWindowSubclass(handle, frame, 1)
        raise ctypes.WinError()
    # Request native corners without the accent outline. Windows 10 ignores both hints.
    dwm = ctypes.windll.dwmapi
    dwm.DwmSetWindowAttribute(handle, 33, ctypes.byref(ctypes.c_int(2)), 4)  # DWMWCP_ROUND
    dwm.DwmSetWindowAttribute(handle, 34, ctypes.byref(ctypes.c_uint(0xFFFFFFFE)), 4)
    return frame
