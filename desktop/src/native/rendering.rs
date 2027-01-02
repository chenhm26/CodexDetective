//! WebKitGTK compositing on a local X server without a graphics device.
use gtk::{cairo, prelude::WidgetExt};
use std::{
    cell::RefCell,
    ffi::OsString,
    io,
    path::Path,
    rc::Rc,
    time::{Duration, Instant},
};
use webkit2gtk::{HardwareAccelerationPolicy, SettingsExt, WebView, WebViewExt};

// The X11 geometry can change before WebKit receives the new layout. Never
// present part of the old dashboard. During a menu resize, retain just the
// instrument itself at the same desktop coordinates until WebKit catches up.
struct Face {
    image: cairo::ImageSurface,
    offset: (f64, f64),
}

#[derive(Default)]
pub(super) struct Presentation {
    ticket: u32,
    started: Option<Instant>,
    requested: bool,
    view: Option<WebView>,
    opening: Option<(gtk::ApplicationWindow, f64)>,
    face: Rc<RefCell<Option<Face>>>,
}

impl Presentation {
    pub fn bind(&mut self, view: WebView) {
        let face = self.face.clone();
        view.connect_draw(move |_, cr| {
            if let Some(face) = face.borrow().as_ref() {
                let (x, y) = face.offset;
                match cr
                    .set_source_surface(&face.image, x, y)
                    .and_then(|_| cr.paint())
                {
                    Ok(()) => return gtk::glib::Propagation::Stop,
                    Err(err) => eprintln!("悬浮窗过渡绘制失败 {err}"),
                }
            }
            gtk::glib::Propagation::Proceed
        });
        self.view = Some(view);
    }

    fn start(&mut self) {
        self.ticket = self.ticket.wrapping_add(1).max(1);
        self.started = Some(Instant::now());
        self.requested = false;
    }

    pub fn begin(&mut self, window: &tao::window::Window) {
        use tao::platform::unix::WindowExtUnix;
        self.cancel();
        self.start();
        let widget = window.gtk_window();
        let empty = cairo::Region::create();
        if widget.display().default_screen().is_composited() {
            // An empty client shape can leave the WM's opaque backing visible.
            widget.input_shape_combine_region(Some(&empty));
            self.opening = Some((widget.clone(), widget.opacity()));
            widget.set_opacity(0.);
        } else {
            widget.shape_combine_region(Some(&empty));
        }
    }

    pub fn opacity(&mut self, percent: u8) -> u8 {
        if let Some((_, target)) = &mut self.opening {
            *target = f64::from(percent) / 100.;
            0
        } else {
            percent
        }
    }

    pub fn hold(
        &mut self,
        source: (i32, i32),
        dest: (i32, i32),
        size: (i32, i32),
    ) -> anyhow::Result<()> {
        let view = self
            .view
            .as_ref()
            .ok_or_else(|| anyhow::anyhow!("未绑定悬浮窗"))?;
        let k = f64::from(view.scale_factor());
        let offset = (f64::from(dest.0) / k, f64::from(dest.1) / k);
        if let Some(face) = self.face.borrow_mut().as_mut() {
            face.offset = offset;
        } else {
            // Render only this widget to an in-memory surface, never read
            // from the desktop or another window.
            let image = cairo::ImageSurface::create(cairo::Format::ARgb32, size.0, size.1)?;
            image.set_device_scale(k, k);
            let cr = cairo::Context::new(&image)?;
            cr.translate(-f64::from(source.0) / k, -f64::from(source.1) / k);
            view.draw(&cr);
            cr.status()?;
            self.face.replace(Some(Face { image, offset }));
        }
        self.start();
        Ok(())
    }

    pub fn pending(&self) -> bool {
        self.started.is_some()
    }

    pub fn cancel(&mut self) {
        self.started = None;
        if let Some((window, opacity)) = self.opening.take() {
            window.set_opacity(opacity);
        }
        if self.face.take().is_some()
            && let Some(view) = &self.view
        {
            view.queue_draw();
        }
    }

    pub fn finish(&mut self, ticket: u64) -> bool {
        if ticket != u64::from(self.ticket) || !self.pending() {
            return false;
        }
        self.cancel();
        true
    }

    pub fn poll(&mut self, view: &wry::WebView, expanded: bool) -> bool {
        let Some(started) = self.started else {
            return false;
        };
        // A failed script or stalled renderer must never leave a hidden window.
        if started.elapsed() >= Duration::from_secs(1) {
            eprintln!("悬浮窗绘制超时，恢复窗口轮廓");
            self.cancel();
            return true;
        }
        if self.requested {
            return false;
        }
        self.requested = true;
        let script = format!(
            r#"(() => {{
            const until = performance.now() + 1000
            function paint() {{
                const face = document.querySelector('.mini-area .mini')
                const menu = document.querySelector('.activity-anchor:not([data-side=inside])')
                if (face && !!menu === {expanded} &&
                    !face.querySelector('.cloud-window[aria-busy=true],.lens-artwork[data-loading]')) {{
                    requestAnimationFrame(() => window.detectiveHost.postMessage({{id:{}, action:'window.presented'}}))
                }} else if (performance.now() < until) requestAnimationFrame(paint)
            }}
            requestAnimationFrame(paint)
        }})()"#,
            self.ticket
        );
        if let Err(err) = view.evaluate_script(&script) {
            eprintln!("悬浮窗绘制确认失败 {err}");
            self.cancel();
            return true;
        }
        false
    }
}

pub(super) fn solid_surface(x11: bool, composited: bool, software: bool) -> bool {
    // An X compositor can be present even when WebKit must emulate the GPU.
    // In that case transparent frames can retain the previous session list.
    x11 && (!composited || software)
}

pub(super) fn use_software() -> bool {
    software_only(|key| std::env::var_os(key), Path::try_exists)
}

pub fn configure(view: &WebView) {
    // With no GPU, emulating the compositor can cost more than drawing the
    // dashboard directly. Keep this per-view so other applications are unaffected.
    if use_software()
        && let Some(settings) = WebViewExt::settings(view)
    {
        settings.set_hardware_acceleration_policy(HardwareAccelerationPolicy::Never);
    }
}

fn software_only(
    env: impl Fn(&str) -> Option<OsString>,
    exists: impl Fn(&Path) -> io::Result<bool>,
) -> bool {
    let local_x = env("DISPLAY").is_some_and(|s| s.as_encoded_bytes().starts_with(b":"));
    if !local_x
        || [
            "WAYLAND_DISPLAY",
            "WEBKIT_FORCE_COMPOSITING_MODE",
            "WEBKIT_DISABLE_COMPOSITING_MODE",
            "LIBGL_ALWAYS_INDIRECT",
        ]
        .iter()
        .any(|key| env(key).is_some())
    {
        return false;
    }
    // Unknown permissions are not evidence of a missing device.
    ["/dev/dri", "/dev/nvidiactl", "/dev/dxg"]
        .iter()
        .all(|node| matches!(exists(Path::new(node)), Ok(false)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn local(name: &str) -> Option<OsString> {
        (name == "DISPLAY").then(|| ":99".into())
    }

    #[test]
    fn a_delayed_frame_cannot_reveal_the_next_layout() {
        let mut paint = Presentation {
            ticket: 2,
            started: Some(Instant::now()),
            requested: true,
            ..Default::default()
        };
        assert!(!paint.finish(1));
        assert!(paint.pending());
        assert!(paint.finish(2));
        assert!(!paint.finish(2));
    }

    #[test]
    fn local_x_without_a_graphics_device_avoids_emulated_compositing() {
        assert!(software_only(local, |_| Ok(false)));
    }

    #[test]
    fn composited_x11_without_graphics_uses_the_same_card_as_plain_x11() {
        assert!(solid_surface(
            true,
            true,
            software_only(local, |_| Ok(false))
        ));
    }

    #[test]
    fn only_x11_can_switch_to_the_card() {
        assert!(solid_surface(true, false, false));
        assert!(!solid_surface(true, true, false));
        for composited in [true, false] {
            for software in [true, false] {
                assert!(!solid_surface(false, composited, software));
            }
        }
    }

    #[test]
    fn graphics_devices_or_unknown_access_keep_the_webkit_default() {
        for device in ["/dev/dri", "/dev/nvidiactl", "/dev/dxg"] {
            assert!(!software_only(local, |path| Ok(path == Path::new(device))));
        }
        assert!(!software_only(local, |_| Err(
            io::ErrorKind::PermissionDenied.into()
        )));
    }

    #[test]
    fn remote_displays_wayland_and_explicit_settings_keep_their_policy() {
        for (key, value) in [
            ("DISPLAY", "localhost:10"),
            ("WAYLAND_DISPLAY", "wayland-0"),
            ("WEBKIT_FORCE_COMPOSITING_MODE", "1"),
            ("WEBKIT_DISABLE_COMPOSITING_MODE", "0"),
            ("LIBGL_ALWAYS_INDIRECT", "1"),
        ] {
            let env = |name: &str| {
                if name == key {
                    Some(value.into())
                } else {
                    local(name)
                }
            };
            assert!(!software_only(env, |_| Ok(false)), "{key}");
        }
        assert!(!software_only(|_| None, |_| Ok(false)));
    }
}
