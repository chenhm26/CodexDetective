"""A client-drawn title bar on the app's own WinForms window, retaining native sizing."""

import base64
import ctypes
import logging
from ctypes import wintypes

from monitor_settings import MINI_LAYOUTS

WM_NCCALCSIZE, WM_NCHITTEST, WM_NCDESTROY = 0x83, 0x84, 0x82
WM_NCPAINT, WM_NCACTIVATE = 0x85, 0x86
WM_NCLBUTTONDOWN = 0xA1
WM_SYSCOMMAND = 0x112
SC_MINIMIZE, SC_MAXIMIZE, SC_CLOSE, SC_RESTORE = 0xF020, 0xF030, 0xF060, 0xF120
COMMANDS = {'window.minimize': SC_MINIMIZE, 'window.toggle': SC_MAXIMIZE, 'window.close': SC_CLOSE}
RESIZE_HITS = {'w': 10, 'e': 11, 'n': 12, 'nw': 13, 'ne': 14, 's': 15, 'sw': 16, 'se': 17}


def pointer_over(hwnd, point=None):
    """Respect the shaped window, its WebView children and any window in front."""
    user = ctypes.windll.user32
    if point is None:
        point = wintypes.POINT()
        if not user.GetCursorPos(ctypes.byref(point)):
            return False
    user.WindowFromPoint.restype = wintypes.HWND
    target = user.WindowFromPoint(point)
    return target == hwnd or bool(user.IsChild(wintypes.HWND(hwnd), wintypes.HWND(target)))


def valid_lens_mask(mask):
    """The local renderer sends at most two opaque intervals per normalized row."""
    if not isinstance(mask, str):
        return False
    if not mask:
        return True
    if len(mask) != 1280:
        return False
    try:
        rows = base64.b64decode(mask, validate=True)
    except ValueError:
        return False
    if len(rows) != 240 * 4:
        return False
    for i in range(0, len(rows), 4):
        a, b, c, d = rows[i:i+4]
        if not (a <= b <= 240 and (c == d == 0 or b <= c < d <= 240)):
            return False
        # The center of the dial must remain reachable.
        if 110 <= i//4 < 148 and not (a <= 120 < b or c <= 120 < d):
            return False
    return True


def lens_region(mask, size, style="small"):
    """Keep clicks near the artwork without cutting off its antialiased edges."""
    from System import Array
    from System.Drawing import Rectangle, Region
    from System.Drawing.Drawing2D import FillMode, GraphicsPath

    w, h = size.Width, size.Height
    # The illustrated lens uses its own art ratio. Other masks fill a centered
    # copy of the preset canvas, including room for the detached controls.
    (design_w, design_h), _ = MINI_LAYOUTS[style]
    ratio = 1.18 if style == "small" else design_h / design_w
    width = min(w, h / ratio)
    height = width * ratio
    # The hit region has hard edges. Keep them outside the WebView's soft edge,
    # even if CSS and the 240-row grid round in opposite directions at this DPI.
    pad = max(3, round(width * .015))
    xs = [round((w-width)/2 + n*width/240) for n in range(241)]
    ys = [round((h-height)/2 + n*height/240) for n in range(241)]
    rows = base64.b64decode(mask)
    rects = []
    for y in range(240):
        for x in (4*y, 4*y+2):
            left, right = xs[rows[x]], xs[rows[x+1]]
            if right > left:
                rects.append(Rectangle.FromLTRB(left-pad, ys[y]-pad, right+pad, ys[y+1]+pad))
    # Padded rows overlap. The default even-odd fill would punch holes in them.
    path = GraphicsPath(FillMode.Winding)
    try:
        path.AddRectangles(Array[Rectangle](rects))
        return Region(path)
    finally:
        path.Dispose()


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


def fit_window_position(position, size, work_area):
    """Keep a restored window reachable if the display layout has changed."""
    x, y = position
    width, height = size
    min_x, min_y, available_width, available_height = work_area
    return (max(min_x, min(x, min_x + available_width - width)),
            max(min_y, min(y, min_y + available_height - height)))


def set_compact(form, enabled, saved, scale, framed, *, style="standard", topmost=True, mini_bounds=None):
    """Return the main window snapshot while the same form is in mini mode."""
    from System.Drawing import Point, Size
    from System.Windows.Forms import FormWindowState, Screen

    if enabled:
        opening = saved is None
        if opening:
            state = form.WindowState
            bounds = form.RestoreBounds if state == FormWindowState.Maximized else form.Bounds
            saved = state, bounds, form.MinimumSize, form.TopMost
        form.WindowState = FormWindowState.Normal
        previous = mini_bounds if opening else form.Bounds
        screen = Screen.FromRectangle(previous if previous is not None else form.Bounds).WorkingArea
        if style != "standard":
            # Use the actual non-client insets for the native title bar fallback.
            dx = form.Width - form.ClientSize.Width
            dy = form.Height - form.ClientSize.Height

            def outer(width, height):
                return Size(round(width * scale) + dx, round(height * scale) + dy)

            size, minimum = MINI_LAYOUTS[style]
            form.MinimumSize = outer(*minimum)
            form.Size = outer(*size)
        elif framed:
            form.MinimumSize = Size(round(292*scale), round(151*scale))
            form.Size = Size(round(352*scale), round(181*scale))
        else:
            form.MinimumSize = Size(int(308*scale), int(190*scale))
            form.Size = Size(int(368*scale), int(220*scale))
        if previous is None:
            position = screen.Right - form.Width - 18, screen.Bottom - form.Height - 18
        elif opening:
            position = previous.Left, previous.Top
        else:
            # Changing presets in place keeps the dragged corner fixed.
            position = previous.Right - form.Width, previous.Bottom - form.Height
        area = screen.Left, screen.Top, screen.Width, screen.Height
        form.Location = Point(*fit_window_position(position, (form.Width, form.Height), area))
        form.TopMost = topmost
    elif not enabled and saved is not None:
        state, bounds, minimum, pinned = saved
        form.WindowState = FormWindowState.Normal
        form.MinimumSize = minimum
        form.Bounds = bounds
        form.TopMost = pinned
        form.WindowState = state
        return None
    return saved


class _BlurBehind(ctypes.Structure):
    _fields_ = [('flags', wintypes.DWORD), ('enabled', wintypes.BOOL),
                ('region', wintypes.HRGN), ('transition', wintypes.BOOL)]


def set_lens_alpha(hwnd, enabled):
    """Let DWM composite WebView2's alpha. An empty blur region keeps the desktop sharp."""
    gdi = ctypes.windll.gdi32
    options = _BlurBehind(flags=1, enabled=enabled)  # DWM_BB_ENABLE
    if enabled:
        gdi.CreateRectRgn.restype = wintypes.HRGN
        options.region = gdi.CreateRectRgn(0, 0, -1, -1)
        if not options.region:
            logging.getLogger(__name__).warning("Cannot create the lens composition region")
            return False
        options.flags |= 2  # DWM_BB_BLURREGION
    try:
        result = ctypes.windll.dwmapi.DwmEnableBlurBehindWindow(wintypes.HWND(hwnd), ctypes.byref(options))
        if result:
            logging.getLogger(__name__).warning("Cannot change lens composition: %s", result)
        return result == 0
    finally:
        if options.region:
            gdi.DeleteObject(wintypes.HRGN(options.region))


def set_lens_frame(hwnd, lens):
    """The desktop compositor must not cast a rectangular shadow around the cutout."""
    handle = wintypes.HWND(hwnd)
    dwm = ctypes.windll.dwmapi
    # DWMWA_NCRENDERING_POLICY: disable only while the transparent lens is active.
    policy = ctypes.c_int(1 if lens else 0)  # DWMNCRP_DISABLED / USEWINDOWSTYLE
    result = dwm.DwmSetWindowAttribute(handle, 2, ctypes.byref(policy), 4)
    if result:
        logging.getLogger(__name__).warning("Could not update window shadow: %s", result)
    # Windows 10 ignores this optional Windows 11 corner hint.
    corners = ctypes.c_int(1 if lens else 2)  # DWMWCP_DONOTROUND / ROUND
    dwm.DwmSetWindowAttribute(handle, 33, ctypes.byref(corners), 4)


def install_frame(hwnd, grip, compact=lambda: False):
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
        # The native caption can show through the transparent WebView on a
        # focus or pin change. Keep activation, but skip its frame repaint.
        if msg == WM_NCPAINT and compact():
            return 0
        if msg == WM_NCACTIVATE and compact():
            return default(window, msg, wp, -1)
        # A double click on WebView2's drag region also sends SC_MAXIMIZE.
        if msg == WM_SYSCOMMAND and wp & 0xfff0 == SC_MAXIMIZE and compact():
            return 0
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
    set_lens_frame(hwnd, False)
    dwm.DwmSetWindowAttribute(handle, 34, ctypes.byref(ctypes.c_uint(0xFFFFFFFE)), 4)
    return frame
