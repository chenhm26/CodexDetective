use anyhow::Result;
use codex_detective::preferences::Settings;
use serde_json::{Value, json};
#[cfg(windows)]
use tao::platform::windows::WindowExtWindows;
use tao::{
    dpi::{LogicalSize, PhysicalPosition, PhysicalSize},
    window::{ResizeDirection, Window},
};

pub const MIN: (u32, u32) = (720, 480);

pub(super) fn sizes(style: &str) -> ((u32, u32), (u32, u32)) {
    match style {
        "small" => ((184, 216), (168, 196)),
        "cloud" => ((342, 228), (288, 192)),
        "tech" => ((280, 116), (240, 104)),
        "dial" => ((224, 212), (200, 190)),
        _ if cfg!(windows) => ((352, 181), (292, 151)),
        _ => ((368, 192), (308, 160)),
    }
}

pub fn direction(edge: &str) -> Option<ResizeDirection> {
    use ResizeDirection::*;
    Some(match edge {
        "nw" => NorthWest,
        "n" => North,
        "ne" => NorthEast,
        "w" => West,
        "e" => East,
        "sw" => SouthWest,
        "s" => South,
        "se" => SouthEast,
        _ => return None,
    })
}
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Bounds {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
}
impl Bounds {
    fn read(window: &Window) -> Self {
        let p = window.outer_position().unwrap_or_default();
        #[cfg(not(target_os = "macos"))]
        let size = window.inner_size();
        #[cfg(target_os = "macos")]
        let size = {
            use tao::platform::macos::WindowExtMacOS;
            // Wry replaces Tao's original content view. Read the live content
            // rectangle of the containing window after each style change.
            // SAFETY: the UI thread owns this NSWindow for the lifetime of window.
            let native = unsafe { &*window.ns_window().cast::<objc2_app_kit::NSWindow>() };
            let content = native.contentRectForFrameRect(native.frame()).size;
            LogicalSize::new(content.width, content.height)
                .to_physical::<u32>(window.scale_factor())
        };
        Self {
            x: p.x,
            y: p.y,
            w: size.width as i32,
            h: size.height as i32,
        }
    }
    fn area(window: &Window) -> Self {
        #[cfg(windows)]
        {
            use windows_sys::Win32::Graphics::Gdi::{
                GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow,
            };
            let mut info = MONITORINFO {
                cbSize: size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            // SAFETY: the live window and the correctly sized output buffer are local.
            unsafe {
                let screen = MonitorFromWindow(window.hwnd() as _, MONITOR_DEFAULTTONEAREST);
                if GetMonitorInfoW(screen, &mut info) != 0 {
                    let r = info.rcWork;
                    return Self {
                        x: r.left,
                        y: r.top,
                        w: r.right - r.left,
                        h: r.bottom - r.top,
                    };
                }
            }
        }
        if let Some(screen) = window
            .current_monitor()
            .or_else(|| window.primary_monitor())
        {
            let p = screen.position();
            let size = screen.size();
            let gap = (48. * window.scale_factor()) as i32;
            let top = if cfg!(target_os = "macos") {
                gap / 2
            } else {
                0
            };
            Self {
                x: p.x,
                y: p.y + top,
                w: size.width as i32,
                h: size.height as i32 - gap - top,
            }
        } else {
            Self {
                x: 0,
                y: 0,
                w: 1280,
                h: 720,
            }
        }
    }
    fn fit(mut self, area: Self) -> Self {
        self.x = self.x.clamp(area.x, (area.x + area.w - self.w).max(area.x));
        self.y = self.y.clamp(area.y, (area.y + area.h - self.h).max(area.y));
        self
    }
    fn after_expansion_move(mut self, expanded: Self, current: Self) -> Self {
        if current.w == expanded.w && current.h == expanded.h {
            self.x += current.x - expanded.x;
            self.y += current.y - expanded.y;
        }
        self
    }
    #[cfg(windows)]
    fn nearest_work_area(self) -> Option<Self> {
        use windows_sys::Win32::{
            Foundation::RECT,
            Graphics::Gdi::{
                GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromRect,
            },
        };
        // Use the restored face, not the larger session-list rectangle. They may
        // be on different monitors after a drag; the work area excludes taskbars.
        let rect = RECT {
            left: self.x,
            top: self.y,
            right: self.x.saturating_add(self.w),
            bottom: self.y.saturating_add(self.h),
        };
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        // SAFETY: both rectangles are local buffers for a read-only monitor query.
        unsafe {
            let monitor = MonitorFromRect(&rect, MONITOR_DEFAULTTONEAREST);
            if GetMonitorInfoW(monitor, &mut info) == 0 {
                return None;
            }
        }
        let r = info.rcWork;
        Some(Self {
            x: r.left,
            y: r.top,
            w: r.right - r.left,
            h: r.bottom - r.top,
        })
    }
    fn set(self, w: &Window) {
        #[cfg(windows)]
        if !w.has_undecorated_shadow() {
            use windows_sys::Win32::UI::WindowsAndMessaging::{
                SWP_NOACTIVATE, SWP_NOZORDER, SetWindowPos,
            };
            // The popup has no insets. Move and size it together to avoid
            // briefly growing across a monitor boundary at a different DPI.
            // SAFETY: the handle belongs to this window, on the UI thread.
            if unsafe {
                SetWindowPos(
                    w.hwnd() as _,
                    std::ptr::null_mut(),
                    self.x,
                    self.y,
                    self.w,
                    self.h,
                    SWP_NOACTIVATE | SWP_NOZORDER,
                )
            } != 0
            {
                return;
            }
        }
        w.set_inner_size(PhysicalSize::new(
            self.w.max(1) as u32,
            self.h.max(1) as u32,
        ));
        w.set_outer_position(PhysicalPosition::new(self.x, self.y));
    }
    fn expand(self, area: Self, height: i32, scale: f64) -> Option<(Self, Value)> {
        let left = self.x - area.x;
        let right = area.x + area.w - self.x - self.w;
        let width = (360. * scale).round() as i32;
        let side = if right >= width || right >= left {
            "right"
        } else {
            "left"
        };
        let width = width.min(left.max(right));
        if width < (175. * scale).round() as i32 {
            return None;
        }
        let panel = height.min(area.h);
        let extra = (panel - self.h).max(0);
        let top = extra
            .min(self.y - area.y)
            .min((extra / 2).max(self.y + self.h + extra - area.y - area.h))
            .max(0);
        let next = Self {
            x: self.x - if side == "left" { width } else { 0 },
            y: self.y - top,
            w: self.w + width,
            h: self.h + extra,
        };
        let view = json!({"side":side,"width":self.w as f64/next.w as f64,"height":self.h as f64/next.h as f64,
              "top":top as f64/next.h as f64,"panelHeight":panel as f64/next.h as f64});
        Some((next, view))
    }
}

#[derive(Default)]
pub struct Frame {
    saved: Option<(Bounds, bool)>,
    mini: Option<Bounds>,
    extension: Option<(Bounds, Bounds, i32)>,
    pub pinned: bool,
    #[cfg(any(windows, target_os = "linux"))]
    pub moving: bool,
    #[cfg(target_os = "linux")]
    press: std::rc::Rc<std::cell::Cell<Option<DragOrigin>>>,
    #[cfg(target_os = "linux")]
    pub solid: bool,
    #[cfg(target_os = "linux")]
    paint: super::rendering::Presentation,
    style: String,
    mask: Vec<u8>,
}
impl Frame {
    pub fn compact(&self) -> bool {
        self.saved.is_some()
    }
    fn collapse(&mut self, w: &Window) -> Bounds {
        let current = Bounds::read(w);
        if let Some((original, expanded, _)) = self.extension.take() {
            let original = original.after_expansion_move(expanded, current);
            // An expanded list can be moved while its face is anchored to one
            // side. On collapse, retain the dragged position when it fits, and
            // clamp only the out-of-work-area part of the compact face.
            #[cfg(windows)]
            let original = original.fit(
                original
                    .nearest_work_area()
                    .unwrap_or_else(|| Bounds::area(w)),
            );
            self.place(w, original, original);
            original
        } else {
            current
        }
    }
    pub fn activity(&mut self, w: &Window, height: u64) -> Value {
        if !self.compact() {
            return Value::Null;
        }
        // A request already queued by the page must not resize an active drag.
        #[cfg(any(windows, target_os = "linux"))]
        if self.moving && self.extension.is_none() {
            return Value::Null;
        }
        let face = self.collapse(w);
        if height == 0 {
            self.apply_outline(w);
            return Value::Null;
        }
        let scale = w.scale_factor();
        let area = Bounds::area(w);
        let panel = ((height as f64 * scale).round() as i32).min(area.h);
        if let Some((bounds, view)) = face.expand(area, panel, scale) {
            self.extension = Some((face, bounds, panel));
            self.place(w, face, bounds);
            self.apply_outline(w);
            view
        } else {
            self.apply_outline(w);
            json!({"side":"inside"})
        }
    }
    fn place(&mut self, w: &Window, face: Bounds, target: Bounds) {
        #[cfg(target_os = "linux")]
        if self.solid {
            use gtk::prelude::WidgetExt;
            use tao::platform::unix::WindowExtUnix;
            let widget = w.gtk_window();
            if let Some(window) = widget.window() {
                let old = Bounds::read(w);
                let src = (face.x - old.x, face.y - old.y);
                let dst = (face.x - target.x, face.y - target.y);
                match self.paint.hold(src, dst, (face.w, face.h)) {
                    Ok(()) => {
                        // Tao posts the move and resize separately. A single X11
                        // configure operation keeps the face anchored during both.
                        let k = widget.scale_factor();
                        window.move_resize(target.x / k, target.y / k, target.w / k, target.h / k);
                        region(w, &self.style, &[], Some((face, target, 0)), true);
                        return;
                    }
                    Err(err) => eprintln!("悬浮窗过渡画面不可用 {err}"),
                }
            }
        }
        #[cfg(not(target_os = "linux"))]
        let _ = face;
        target.set(w);
    }
    pub fn set(&mut self, w: &Window, mini: bool, prefs: &Settings) -> Result<()> {
        let area = Bounds::area(w);
        let current = self.collapse(w);
        let opening = mini && !self.compact();
        #[cfg(target_os = "linux")]
        if !mini {
            self.paint.cancel();
        } else if self.solid && (opening || self.style != prefs.style()) {
            self.paint.begin(w);
        }
        if mini {
            if opening {
                self.saved = Some((current, w.is_maximized()));
                w.set_maximized(false);
                #[cfg(windows)]
                w.set_undecorated_shadow(false);
                #[cfg(any(target_os = "linux", target_os = "macos"))]
                w.set_decorations(false);
            }
            w.set_always_on_top(prefs.mini_pinned.unwrap_or(true));
            #[cfg(windows)]
            borderless(w)?;
            let scale = w.scale_factor();
            let (size, min) = sizes(prefs.style());
            if opening || self.style != prefs.style() {
                self.style = prefs.style().into();
                let width = (size.0 as f64 * scale).round() as i32;
                let height = (size.1 as f64 * scale).round() as i32;
                let (x, y) = if opening {
                    self.mini
                        .map(|b| (b.x, b.y))
                        .unwrap_or((area.x + area.w - width - 18, area.y + area.h - height - 18))
                } else {
                    (
                        current.x + current.w - width,
                        current.y + current.h - height,
                    )
                };
                w.set_min_inner_size(Some(LogicalSize::new(min.0, min.1)));
                self.mask.clear();
                Bounds {
                    x,
                    y,
                    w: width,
                    h: height,
                }
                .fit(area)
                .set(w);
            }
            self.apply_outline(w);
            let percent = 100 - prefs.mini_transparency.unwrap_or_default();
            #[cfg(target_os = "linux")]
            let percent = self.paint.opacity(percent);
            opacity(w, percent)?;
        } else if let Some((main, maximized)) = self.saved.take() {
            self.mini = Some(current);
            self.mask.clear();
            self.apply_outline(w);
            opacity(w, 100)?;
            // Re-enabling Tao's shadow also restores its normal Win32 frame flags.
            #[cfg(windows)]
            w.set_undecorated_shadow(true);
            #[cfg(any(target_os = "linux", target_os = "macos"))]
            w.set_decorations(true);
            w.set_min_inner_size(Some(LogicalSize::new(MIN.0, MIN.1)));
            main.set(w);
            w.set_maximized(maximized);
            w.set_always_on_top(self.pinned);
        }
        Ok(())
    }
    pub fn outline(&mut self, w: &Window, mask: Vec<u8>) {
        if self.compact() {
            self.mask = mask;
            self.apply_outline(w);
        }
    }
    #[cfg(windows)]
    pub fn shown(&self, w: &Window, prefs: &Settings) -> Result<()> {
        // Showing a hidden window resets the Win32 styles in Tao.
        if self.compact() {
            borderless(w)?;
            self.apply_outline(w);
            opacity(w, 100 - prefs.mini_transparency.unwrap_or_default())?;
        }
        Ok(())
    }
    pub fn apply_outline(&self, w: &Window) {
        #[cfg(windows)]
        region(w, &self.style, &self.mask, self.extension);
        #[cfg(target_os = "linux")]
        if !self.paint.pending() {
            region(
                w,
                &self.style,
                &self.mask,
                self.extension,
                self.solid && self.compact(),
            );
        }
        #[cfg(not(any(windows, target_os = "linux")))]
        let _ = w;
    }
}

#[cfg(target_os = "linux")]
struct DragOrigin(i32, i32, u32);

#[cfg(target_os = "linux")]
impl Frame {
    pub fn painted(&mut self, w: &Window, ticket: u64) {
        if self.paint.finish(ticket) {
            self.apply_outline(w);
        }
    }

    pub fn present(&mut self, w: &Window, view: &wry::WebView) {
        if self.paint.poll(view, self.extension.is_some()) {
            self.apply_outline(w);
        }
    }

    pub fn for_display(w: &Window) -> Self {
        use gtk::prelude::{DisplayExtManual, WidgetExt};
        use tao::platform::unix::WindowExtUnix;
        let display = w.gtk_window().display();
        Self {
            solid: super::rendering::solid_surface(
                display.backend().is_x11(),
                display.default_screen().is_composited(),
                super::rendering::use_software(),
            ),
            ..Self::default()
        }
    }

    // A companion never hosts the dashboard. Give it its permanent size before mapping.
    pub fn companion(w: &Window, prefs: &Settings) -> Result<Self> {
        use gtk::prelude::GtkWindowExt;
        use tao::platform::unix::WindowExtUnix;
        let mut f = Self::for_display(w);
        let a = Bounds::area(w);
        let k = w.scale_factor() as i32;
        let ((width, height), _) = sizes(prefs.style());
        let x = (a.x + a.w - 18) / k - width as i32;
        let y = (a.y + a.h - 18) / k - height as i32;
        w.gtk_window().move_(x.max(a.x / k), y.max(a.y / k));
        f.saved = Some((a, false));
        f.style = prefs.style().into();
        opacity(w, 100 - prefs.mini_transparency.unwrap_or_default())?;
        Ok(f)
    }

    pub fn observe_press(&mut self, view: &wry::WebView) {
        use gtk::prelude::WidgetExt;
        use wry::WebViewExtUnix;
        if self.solid {
            self.paint.bind(view.webview());
        }
        let press = self.press.clone();
        view.webview().connect_button_press_event(move |_, event| {
            if event.button() == 1 {
                let (x, y) = event.root();
                press.set(Some(DragOrigin(x as i32, y as i32, event.time())));
            }
            gtk::glib::Propagation::Proceed
        });
    }

    pub fn begin_move(&self, w: &Window) {
        use gtk::prelude::GtkWindowExt;
        use tao::platform::unix::WindowExtUnix;
        // The web view waits for a movement threshold to distinguish a click.
        // Starting at the cursor's later position loses the first few steps.
        if let Some(DragOrigin(x, y, time)) = self.press.take()
            && primary_pressed(w)
        {
            w.gtk_window().begin_move_drag(1, x, y, time);
        }
    }
}

#[cfg(target_os = "linux")]
pub(super) fn primary_pressed(w: &Window) -> bool {
    use gtk::{
        gdk::ModifierType,
        prelude::{SeatExt, WidgetExt},
    };
    use tao::platform::unix::WindowExtUnix;
    let widget = w.gtk_window();
    let Some(pointer) = widget.display().default_seat().and_then(|s| s.pointer()) else {
        return false;
    };
    widget.window().is_some_and(|window| {
        window
            .device_position(&pointer)
            .3
            .contains(ModifierType::BUTTON1_MASK)
    })
}

// The X11 compatibility surface uses a binary shape. Give the whole card
// and its adjoining list the same visible and interactive outline.
#[cfg(target_os = "linux")]
fn card(rects: &mut Vec<gtk::cairo::RectangleInt>, x: f64, y: f64, width: f64, height: f64) {
    use gtk::cairo::RectangleInt;
    let (x, y) = (x.round() as i32, y.round() as i32);
    let (w, h) = (width.round() as i32, height.round() as i32);
    let r = 18.min(w / 2).min(h / 2);
    rects.push(RectangleInt::new(x, y + r, w, h - 2 * r));
    for i in 0..r {
        let dy = f64::from(r - i) - 0.5;
        let inset = r - (f64::from(r * r) - dy * dy).sqrt().round() as i32;
        for row in [y + i, y + h - i - 1] {
            rects.push(RectangleInt::new(x + inset, row, w - 2 * inset, 1));
        }
    }
}

#[cfg(target_os = "linux")]
fn region(
    w: &Window,
    style: &str,
    mask: &[u8],
    extension: Option<(Bounds, Bounds, i32)>,
    solid: bool,
) {
    use gtk::{
        cairo::{RectangleInt, Region},
        prelude::WidgetExt,
    };
    use tao::platform::unix::WindowExtUnix;
    let widget = w.gtk_window();
    let shaped = mask.len() == 960 && style != "standard";
    if !solid && !shaped && extension.is_none() {
        widget.shape_combine_region(None);
        widget.input_shape_combine_region(None);
        return;
    }
    let (face, bounds, panel) = extension.unwrap_or_else(|| {
        let face = Bounds::read(w);
        (face, face, 0)
    });
    // GTK regions use logical coordinates. The web outline has 240 scan lines
    // with up to two disjoint spans per line, including the active toolbar.
    let scale = w.scale_factor();
    let left = (face.x - bounds.x) as f64 / scale;
    let top = (face.y - bounds.y) as f64 / scale;
    let fw = face.w as f64 / scale;
    let fh = face.h as f64 / scale;
    let mut rects = Vec::new();
    if solid {
        card(&mut rects, left, top, fw, fh);
        if panel > 0 {
            let x = if left > 0. { 0. } else { fw };
            let y = (bounds.h - panel) as f64 / (2. * scale);
            card(
                &mut rects,
                x,
                y,
                (bounds.w - face.w) as f64 / scale,
                panel as f64 / scale,
            );
        }
        let region = Region::create_rectangles(&rects);
        widget.shape_combine_region(Some(&region));
        widget.input_shape_combine_region(Some(&region));
        return;
    }
    let mut add = |x: f64, y: f64, right: f64, bottom: f64| {
        let (x, y) = (x.floor() as i32, y.floor() as i32);
        rects.push(RectangleInt::new(
            x,
            y,
            right.ceil() as i32 - x,
            bottom.ceil() as i32 - y,
        ));
    };
    if shaped {
        let (dw, dh) = sizes(style).0;
        let ratio = if style == "small" {
            1.18
        } else {
            dh as f64 / dw as f64
        };
        let width = fw.min(fh / ratio);
        let height = width * ratio;
        let x = |i: u8| left + (fw - width) / 2. + f64::from(i) * width / 240.;
        let y = |i: usize| top + (fh - height) / 2. + i as f64 * height / 240.;
        for (i, line) in mask.as_chunks::<4>().0.iter().enumerate() {
            for &[start, end] in line.as_chunks::<2>().0 {
                if end > start {
                    add(x(start) - 1., y(i) - 1., x(end) + 1., y(i + 1) + 1.);
                }
            }
        }
    } else {
        add(left, top, left + fw, top + fh);
    }
    if panel > 0 {
        let y = (bounds.h - panel) as f64 / (2. * scale);
        let (start, end, seam) = if left > 0. {
            (0., left, left)
        } else {
            (fw, bounds.w as f64 / scale, fw)
        };
        add(start, y, end, y + panel as f64 / scale);
        let center = left + fw / 2.;
        add(
            seam.min(center),
            top + fh / 3.,
            seam.max(center),
            top + fh * 2. / 3.,
        );
    }
    let region = Region::create_rectangles(&rects);
    // Without a compositor an alpha-only backing is still a solid rectangle.
    let composited = widget.display().default_screen().is_composited();
    widget.shape_combine_region((!composited).then_some(&region));
    widget.input_shape_combine_region(Some(&region));
}

#[cfg(windows)]
pub(super) fn primary_pressed() -> bool {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_LBUTTON};
    // SAFETY: query only the primary mouse button during our native drag.
    unsafe { GetAsyncKeyState(VK_LBUTTON.into()) < 0 }
}

#[cfg(windows)]
pub(super) fn pointer_inside(window: &Window) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GA_ROOT, GetAncestor, GetCursorPos, WindowFromPoint,
    };
    let mut point = Default::default();
    // The WebView can dispatch pointerleave when crossing a native drag area.
    // Include its child windows, but never a different window over the widget.
    // SAFETY: these queries return borrowed handles, valid only for comparison.
    unsafe {
        GetCursorPos(&mut point) != 0
            && GetAncestor(WindowFromPoint(point), GA_ROOT) == window.hwnd() as _
    }
}

#[cfg(windows)]
pub(super) fn verify_popup(window: &Window) -> Result<()> {
    use windows_sys::Win32::Graphics::Gdi::{COMPLEXREGION, GetWindowRgnBox};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GWL_STYLE, GetWindowLongW, WS_CAPTION, WS_THICKFRAME,
    };
    let hwnd = window.hwnd() as *mut _;
    let mut rect = Default::default();
    // SAFETY: both queries use our own live HWND and a local output buffer.
    unsafe {
        anyhow::ensure!(
            GetWindowLongW(hwnd, GWL_STYLE) as u32 & (WS_CAPTION | WS_THICKFRAME) == 0
                && window.inner_size() == window.outer_size()
                && GetWindowRgnBox(hwnd, &mut rect) == COMPLEXREGION,
            "展开活动会话时出现系统边框或未裁切透明区域"
        );
    }
    Ok(())
}

#[cfg(windows)]
fn borderless(window: &Window) -> Result<()> {
    use windows_sys::Win32::Graphics::Gdi::{BLACKNESS, GetDC, PatBlt, ReleaseDC};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GWL_EXSTYLE, GWL_STYLE, GetWindowLongW, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE,
        SWP_NOSIZE, SWP_NOZORDER, SetWindowLongW, SetWindowPos, WS_EX_WINDOWEDGE,
        WS_OVERLAPPEDWINDOW, WS_POPUP,
    };
    let hwnd = window.hwnd() as *mut _;
    // Tao hides its caption via WM_NCCALCSIZE, but the non-client pixels can
    // still be painted behind a transparent WebView after changing its region.
    // SAFETY: this is our live top-level window, on the UI thread.
    unsafe {
        let style = GetWindowLongW(hwnd, GWL_STYLE) as u32;
        let ex = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
        let popup = (style & !WS_OVERLAPPEDWINDOW) | WS_POPUP;
        if (style != popup || ex & WS_EX_WINDOWEDGE != 0)
            && (SetWindowLongW(hwnd, GWL_STYLE, popup as i32) == 0
                || SetWindowLongW(hwnd, GWL_EXSTYLE, (ex & !WS_EX_WINDOWEDGE) as i32) == 0
                || SetWindowPos(
                    hwnd,
                    std::ptr::null_mut(),
                    0,
                    0,
                    0,
                    0,
                    SWP_FRAMECHANGED | SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER,
                ) == 0)
        {
            return Err(std::io::Error::last_os_error().into());
        }
        // A previous face or the main window may leave pixels behind transparent
        // WebView2 content. Clear its backing surface to zero (including alpha).
        let size = window.inner_size();
        let dc = GetDC(hwnd);
        if dc.is_null() {
            anyhow::bail!("无法获取悬浮窗绘图区域");
        }
        let cleared = PatBlt(dc, 0, 0, size.width as i32, size.height as i32, BLACKNESS);
        ReleaseDC(hwnd, dc);
        if cleared == 0 {
            anyhow::bail!("无法清除悬浮窗背景");
        }
    }
    Ok(())
}

#[cfg(windows)]
fn region(window: &Window, style: &str, mask: &[u8], extension: Option<(Bounds, Bounds, i32)>) {
    use windows_sys::Win32::Graphics::Gdi::{
        CombineRgn, CreateRectRgn, DeleteObject, RGN_OR, SetWindowRgn,
    };
    let hwnd = window.hwnd() as *mut _;
    // SAFETY: all regions are owned here until SetWindowRgn accepts the aggregate.
    unsafe {
        let shaped = mask.len() == 960 && style != "standard";
        if !shaped && extension.is_none() {
            SetWindowRgn(hwnd, std::ptr::null_mut(), 1);
            return;
        }
        let (face, bounds, panel) = extension.unwrap_or_else(|| {
            let face = Bounds::read(window);
            (face, face, 0)
        });
        let left = face.x - bounds.x;
        let top = face.y - bounds.y;
        let (dw, dh) = sizes(style).0;
        let ratio = if style == "small" {
            1.18
        } else {
            dh as f64 / dw as f64
        };
        let width = (face.w as f64).min(face.h as f64 / ratio);
        let height = width * ratio;
        let pad = (width * 0.015).round().max(3.) as i32;
        let x =
            |n: u8| left + ((face.w as f64 - width) / 2. + n as f64 * width / 240.).round() as i32;
        let y = |n: usize| {
            top + ((face.h as f64 - height) / 2. + n as f64 * height / 240.).round() as i32
        };
        let all = if shaped {
            CreateRectRgn(0, 0, 0, 0)
        } else {
            CreateRectRgn(left, top, left + face.w, top + face.h)
        };
        if all.is_null() {
            return;
        }
        let add = |x1, y1, x2, y2| {
            let part = CreateRectRgn(x1, y1, x2, y2);
            if part.is_null() {
                return false;
            }
            let result = CombineRgn(all, all, part, RGN_OR);
            DeleteObject(part);
            result != 0
        };
        if panel > 0 {
            let y = (bounds.h - panel) / 2;
            let (start, end, seam) = if left > 0 {
                (0, left, left)
            } else {
                (face.w, bounds.w, face.w)
            };
            // Only the panel, the face and a short crossing at the pointer
            // should intercept the mouse. Leave the desktop above/below free.
            let center = top + face.h / 2;
            let reach = (face.h / 6).min(panel / 2);
            if !add(start, y, end, y + panel)
                || !add(
                    seam.min(left + face.w / 2),
                    center - reach,
                    seam.max(left + face.w / 2),
                    center + reach,
                )
            {
                DeleteObject(all);
                return;
            }
        }
        for (i, line) in mask.as_chunks::<4>().0.iter().enumerate() {
            for pair in line.as_chunks::<2>().0 {
                if pair[1] > pair[0]
                    && !add(
                        x(pair[0]) - pad,
                        y(i) - pad,
                        x(pair[1]) + pad,
                        y(i + 1) + pad,
                    )
                {
                    DeleteObject(all);
                    return;
                }
            }
        }
        if SetWindowRgn(hwnd, all, 1) == 0 {
            DeleteObject(all);
        }
    }
}

#[cfg(windows)]
fn opacity(window: &Window, percent: u8) -> Result<()> {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GWL_EXSTYLE, GetWindowLongPtrW, LWA_ALPHA, SetLayeredWindowAttributes, SetWindowLongPtrW,
        WS_EX_LAYERED,
    };
    let hwnd = window.hwnd() as *mut _;
    // SAFETY: the UI thread owns this live window, and only its layered flag is adjusted.
    unsafe {
        let flags = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        let layered = WS_EX_LAYERED as isize;
        if percent == 100 {
            if flags & layered != 0 {
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, flags & !layered);
            }
        } else {
            if flags & layered == 0 {
                SetWindowLongPtrW(hwnd, GWL_EXSTYLE, flags | layered);
            }
            if SetLayeredWindowAttributes(hwnd, 0, (percent as f64 * 2.55).round() as u8, LWA_ALPHA)
                == 0
            {
                return Err(std::io::Error::last_os_error().into());
            }
        }
    }
    Ok(())
}
#[cfg(target_os = "linux")]
fn opacity(window: &Window, percent: u8) -> Result<()> {
    use gtk::prelude::WidgetExt;
    use tao::platform::unix::WindowExtUnix;
    window.gtk_window().set_opacity(percent as f64 / 100.);
    Ok(())
}
#[cfg(target_os = "macos")]
fn opacity(window: &Window, percent: u8) -> Result<()> {
    use tao::platform::macos::WindowExtMacOS;
    let ptr = window.ns_window().cast::<objc2::runtime::AnyObject>();
    // SAFETY: Tao supplies a valid NSWindow on the main thread. CGFloat is f64 on arm64.
    unsafe {
        let _: () = objc2::msg_send![ptr,setAlphaValue:percent as f64/100.];
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(target_os = "linux")]
    #[test]
    fn x11_cards_keep_the_toolbar_and_list_join_without_square_corners() {
        for style in ["standard", "small", "cloud", "tech", "dial"] {
            let ((w, h), _) = sizes(style);
            let mut rects = vec![];
            card(&mut rects, 360., 0., w.into(), h.into());
            card(&mut rects, 0., 0., 360., 380.);
            let mask = gtk::cairo::Region::create_rectangles(&rects);
            assert!(!mask.contains_point(360, 0));
            assert!(!mask.contains_point(359 + w as i32, h as i32 - 1));
            assert!((0..360 + w as i32).all(|x| mask.contains_point(x, h as i32 / 2)));
        }
    }
    #[test]
    fn restored_face_stays_reachable_after_dragging_expanded_list() {
        // Reproduce a 200% DPI right-edge drag trace: compact right edge was
        // 3198 px on a 3000 px monitor after moving the expanded list 216 px.
        let area = Bounds {
            x: 0,
            y: 0,
            w: 3000,
            h: 1904,
        };
        let face = Bounds {
            x: 2422,
            y: 1654,
            w: 560,
            h: 232,
        };
        let expanded = Bounds {
            x: 1702,
            y: 1172,
            w: 1280,
            h: 732,
        };
        let dragged = Bounds {
            x: 1918,
            ..expanded
        };
        let raw = face.after_expansion_move(expanded, dragged);
        assert_eq!(raw.x + raw.w, 3198);
        let restored = raw.fit(area);
        assert_eq!(
            restored,
            Bounds {
                x: 2440,
                y: 1654,
                ..face
            }
        );
        assert_eq!((restored.w, restored.h), (face.w, face.h));
        // Interior positions are not snapped when no constraint is violated.
        let inward = face.after_expansion_move(
            expanded,
            Bounds {
                x: 1500,
                y: 1000,
                ..expanded
            },
        );
        assert_eq!(inward.fit(area), inward);
    }

    #[test]
    fn collapsed_face_clamps_both_edges_without_resizing_at_each_dpi() {
        for scale in [1., 1.25, 1.5, 1.75, 2.] {
            let px = |n: f64| (n * scale).round() as i32;
            let area = Bounds {
                x: -3840,
                y: -480,
                w: px(1366.),
                h: px(720.),
            };
            let face = Bounds {
                x: area.x + px(500.),
                y: area.y + px(200.),
                w: px(280.),
                h: px(116.),
            };
            let extended = Bounds {
                x: face.x - px(360.),
                y: face.y - px(140.),
                w: face.w + px(360.),
                h: face.h + px(240.),
            };
            for (dx, dy) in [(-px(900.), -px(900.)), (px(1000.), px(1000.)), (0, 0)] {
                let moved = Bounds {
                    x: extended.x + dx,
                    y: extended.y + dy,
                    ..extended
                };
                let restored = face.after_expansion_move(extended, moved).fit(area);
                assert_eq!((restored.w, restored.h), (face.w, face.h));
                assert!(restored.x >= area.x && restored.y >= area.y);
                assert!(restored.x + restored.w <= area.x + area.w);
                assert!(restored.y + restored.h <= area.y + area.h);
                if dx == 0 && dy == 0 {
                    assert_eq!(restored, face);
                }
            }
            // Size changes while expanded are not misinterpreted as a drag.
            assert_eq!(
                face.after_expansion_move(
                    extended,
                    Bounds {
                        w: extended.w + 1,
                        ..extended
                    }
                ),
                face
            );
        }
    }

    #[test]
    fn expansion_holds_the_face_in_place_on_a_second_monitor() {
        let area = Bounds {
            x: -1600,
            y: 0,
            w: 1600,
            h: 900,
        };
        let mini = Bounds {
            x: -302,
            y: 740,
            w: 280,
            h: 116,
        };
        let (next, view) = mini.expand(area, 222, 1.).unwrap();
        assert_eq!(
            (
                next.x + 360,
                next.y + (view["top"].as_f64().unwrap() * next.h as f64).round() as i32,
                view["side"].as_str()
            ),
            (mini.x, mini.y, Some("left"))
        );
    }

    #[test]
    fn session_panel_fits_the_work_area_without_moving_the_reading_at_any_dpi() {
        for scale in [1., 1.25, 1.5, 1.75, 2.] {
            let px = |n: f64| (n * scale).round() as i32;
            let area = Bounds {
                x: -3840,
                y: -480,
                w: px(1366.),
                h: px(720.),
            };
            for (side, x) in [("right", area.x), ("left", area.x + area.w - px(280.))] {
                for y in [area.y, area.y + px(301.), area.y + area.h - px(116.)] {
                    let face = Bounds {
                        x,
                        y,
                        w: px(280.),
                        h: px(116.),
                    };
                    let (next, view) = face.expand(area, px(380.), scale).unwrap();
                    assert_eq!(next, next.fit(area));
                    assert_eq!(view["side"], side);
                    assert_eq!(next.w - face.w, px(360.));
                    assert_eq!(
                        next.y + (view["top"].as_f64().unwrap() * next.h as f64).round() as i32,
                        y
                    );
                }
            }
        }
    }
}
