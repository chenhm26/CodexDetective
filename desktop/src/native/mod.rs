#[cfg(windows)]
mod account;
mod assets;
#[cfg(not(target_os = "linux"))]
mod capture;
mod check;
mod diagnostics;
mod frame;
mod instance;
#[cfg(not(target_os = "linux"))]
mod launch;
#[cfg(target_os = "macos")]
mod mac_notice;
mod notice;
mod poll;
#[cfg(target_os = "linux")]
mod rendering;
mod reports;
#[cfg(unix)]
mod shortcuts;
#[cfg(windows)]
mod tray;
#[cfg(target_os = "linux")]
mod twin;
#[cfg(target_os = "linux")]
use gtk::prelude::{Cast, GtkWindowExt, WidgetExt};
#[cfg(target_os = "linux")]
use tao::platform::unix::WindowExtUnix;
#[cfg(target_os = "linux")]
use wry::WebViewExtUnix;
mod updater;
mod workers;

use anyhow::{Context, Result, ensure};
use codex_detective::{
    bridge::{self, Request},
    files::Paths,
    preferences::Preferences,
    session::text,
    token,
};
use serde_json::{Value, json};
use std::{
    io::Cursor,
    path::Path,
    sync::{Arc, RwLock},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tao::{
    dpi::LogicalSize,
    event::{Event as TaoEvent, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy},
    platform::run_return::EventLoopExtRunReturn,
    window::{Icon, Window, WindowBuilder},
};
use wry::{NewWindowResponse, WebContext, WebView, WebViewBuilder};

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
type Proxy = EventLoopProxy<Event>;
enum Event {
    #[cfg(target_os = "linux")]
    MiniMapped,
    #[cfg(target_os = "linux")]
    Rows(String),
    #[cfg(target_os = "linux")]
    Choice(Option<String>, bool),
    Request(Request),
    #[cfg(target_os = "linux")]
    MiniRequest(Request),
    #[cfg(target_os = "linux")]
    Relay(bool, String),
    Reply {
        local: bool,
        body: Value,
    },
    External(String),
    #[cfg(target_os = "linux")]
    FileChosen(Option<std::path::PathBuf>),
    #[cfg(target_os = "linux")]
    RendererExited(bool),
    Notice(bool),
    #[cfg(target_os = "macos")]
    NoticeDenied,
    #[cfg(windows)]
    Tray(String),
}

fn icon() -> Result<(Vec<u8>, u32, u32)> {
    let mut dec = png::Decoder::new(Cursor::new(assets::ICON));
    dec.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = dec.read_info()?;
    let mut bytes = vec![0; reader.output_buffer_size().context("应用图标过大")?];
    let details = reader.next_frame(&mut bytes)?;
    bytes.truncate(details.buffer_size());
    if details.color_type == png::ColorType::Rgb {
        bytes = bytes
            .as_chunks::<3>()
            .0
            .iter()
            .flat_map(|c| [c[0], c[1], c[2], 255])
            .collect();
    }
    ensure!(
        bytes.len() == (details.width * details.height * 4) as usize,
        "应用图标应为 RGBA"
    );
    Ok((bytes, details.width, details.height))
}

#[cfg(target_os = "linux")]
// The window manager can restore the original layer after GTK maps a
// hidden toplevel. Read the actual preference on MapNotify, not at startup.
fn observe_mini(window: &Window, proxy: &Proxy) {
    use gtk::prelude::WidgetExtManual;
    let w = window.gtk_window();
    let send = proxy.clone();
    w.connect_map_event(move |_, _| {
        if send.send_event(Event::MiniMapped).is_err() {
            eprintln!("无法同步已经关闭的小窗层级");
        }
        gtk::glib::Propagation::Proceed
    });
}

fn build_webview(
    window: &Window,
    context: &mut WebContext,
    proxy: &Proxy,
    page: Arc<RwLock<assets::Page>>,
    checking: bool,
    #[cfg(target_os = "linux")] solid: bool,
    #[cfg(target_os = "linux")] companion: bool,
) -> Result<WebView> {
    let secret = token()?;
    let init = assets::init(&secret, checking);
    let messages = proxy.clone();
    let navigation = proxy.clone();
    let links = proxy.clone();
    let builder = WebViewBuilder::new_with_web_context(context)
        .with_transparent(cfg!(any(windows, target_os = "macos")))
        .with_devtools(false)
        .with_hotkeys_zoom(false)
        .with_back_forward_navigation_gestures(false)
        .with_initialization_script_for_main_only(init, true)
        .with_custom_protocol("detective".into(), move |_, request| {
            page.read()
                .unwrap_or_else(|e| e.into_inner())
                .respond(request)
        })
        .with_navigation_handler(move |url| {
            if url == assets::ORIGIN {
                return true;
            }
            if !checking && bridge::external(&url) {
                let _ = navigation.send_event(Event::External(url));
            }
            false
        })
        .with_new_window_req_handler(move |url, _| {
            if !checking && bridge::external(&url) {
                let _ = links.send_event(Event::External(url));
            }
            NewWindowResponse::Deny
        })
        .with_download_started_handler(|_, _| false)
        .with_ipc_handler(move |message| {
            if message.uri() != assets::ORIGIN {
                return;
            }
            if let Some(request) = Request::decode(message.body(), &secret, checking) {
                #[cfg(target_os = "linux")]
                if companion {
                    let _ = messages.send_event(Event::MiniRequest(request));
                    return;
                }
                let _ = messages.send_event(Event::Request(request));
            } else if checking {
                eprintln!("验收文档发送了不支持的操作");
            }
        })
        .with_url(assets::URL);
    #[cfg(windows)]
    let builder = {
        use wry::WebViewBuilderExtWindows;
        builder
            .with_https_scheme(true)
            .with_browser_accelerator_keys(false)
            .with_default_context_menus(false)
    };
    #[cfg(target_os = "linux")]
    {
        use gtk::prelude::WidgetExt;
        use tao::platform::unix::WindowExtUnix;
        use webkit2gtk::WebViewExt;
        use wry::{WebViewBuilderExtUnix, WebViewExtUnix};
        let vbox = window.default_vbox().context("无法创建 GTK 内容区")?;
        // Software WebKit can retain the previous task list under transparent
        // pixels. Use the compositor for alpha or an opaque, GTK-shaped surface.
        let transparent = !solid && vbox.display().default_screen().is_composited();
        let builder = if solid {
            builder.with_initialization_script_for_main_only(
                "document.addEventListener('DOMContentLoaded',()=>document.documentElement.dataset.miniSurface='solid',{once:true})",
                true,
            )
        } else {
            builder
        };
        let view = builder
            .with_transparent(transparent)
            .with_background_color((0, 0, 0, 255))
            .build_gtk(vbox)?;
        if !transparent {
            rendering::configure(&view.webview());
        }
        let proxy = proxy.clone();
        view.webview()
            .connect_web_process_terminated(move |_, reason| {
                eprintln!("WebKit 显示进程退出 {reason:?}");
                let _ = proxy.send_event(Event::RendererExited(companion));
            });
        Ok(view)
    }
    #[cfg(not(target_os = "linux"))]
    Ok(builder.build(window)?)
}

fn open_url(url: &str) -> Result<()> {
    ensure!(bridge::external(url), "不可打开此地址");
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
        let link: Vec<u16> = url.encode_utf16().chain(Some(0)).collect();
        // SAFETY: only constant allow-listed links are passed to the default handler.
        let result = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                std::ptr::null(),
                link.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                SW_SHOWNORMAL,
            )
        };
        ensure!(result as isize > 32, "没有可用的链接处理程序");
    }
    #[cfg(unix)]
    {
        let opener = if cfg!(target_os = "macos") {
            "/usr/bin/open"
        } else {
            "/usr/bin/xdg-open"
        };
        ensure!(
            std::process::Command::new(opener)
                .arg(url)
                .status()?
                .success(),
            "系统未能打开链接"
        );
    }
    Ok(())
}

#[cfg(target_os = "linux")]
struct Companion {
    view: WebView,
    window: Window,
    frame: frame::Frame,
    visible: bool,
}

struct Desktop {
    #[cfg(target_os = "linux")]
    mini: Companion,
    #[cfg(target_os = "linux")]
    menu: Option<twin::Panel>,
    view: WebView,
    #[cfg(windows)]
    tray: Option<tray::Tray>,
    window: Window,
    frame: frame::Frame,
    prefs: Preferences,
    workers: workers::Workers,
    updater: updater::Flow,
    notified: Option<String>,
    #[cfg(target_os = "linux")]
    proxy: Proxy,
    #[cfg(target_os = "linux")]
    picker: Option<(gtk::FileChooserNative, Request)>,
    #[cfg(target_os = "linux")]
    page: Arc<RwLock<assets::Page>>,
    #[cfg(target_os = "linux")]
    last_recovery: Option<Instant>,
    #[cfg(target_os = "macos")]
    notices: Option<mac_notice::Center>,
    #[cfg(windows)]
    account: Option<account::Watch>,
    paths: Paths,
    #[cfg(not(target_os = "linux"))]
    capture: capture::Flow,
    #[cfg(not(target_os = "linux"))]
    capturing: bool,
    checking: bool,
    closing: bool,
    exit: Option<i32>,
    last_stage: String,
}

impl Desktop {
    #[cfg(target_os = "linux")]
    fn recover_renderer(&mut self) -> Result<()> {
        use gtk::{ButtonsType, DialogFlags, MessageDialog, MessageType, ResponseType, prelude::*};
        use tao::platform::unix::WindowExtUnix;
        use webkit2gtk::WebViewExt;
        use wry::WebViewExtUnix;
        ensure!(!self.checking, "自检期间显示进程退出");
        if let Some((dialog, _)) = self.picker.take() {
            dialog.hide();
        }
        let mut settings = self.prefs.settings.clone();
        if self.prefs.activity_paused {
            settings.share_activity = Some(false);
        }
        let restored = assets::Page::restored(&settings, self.frame.compact(), self.frame.pinned)?;
        *self.page.write().unwrap_or_else(|e| e.into_inner()) = restored;
        let previous = self.last_recovery.replace(Instant::now());
        if previous.is_none_or(|at| at.elapsed() >= Duration::from_secs(60)) {
            return Ok(self.view.load_url(assets::URL)?);
        }
        // Leave the history writer running, but never loop on a crashing page.
        let parent = self.window.gtk_window().clone();
        let prompt = MessageDialog::new(
            Some(&parent),
            DialogFlags::MODAL | DialogFlags::DESTROY_WITH_PARENT,
            MessageType::Warning,
            ButtonsType::None,
            "显示进程多次退出。要重新加载窗口吗？",
        );
        prompt.add_button("退出侦探姬", ResponseType::Close);
        prompt.add_button("重新加载", ResponseType::Accept);
        prompt.set_default_response(ResponseType::Accept);
        let view = self.view.webview();
        let responded = std::cell::Cell::new(false);
        prompt.connect_response(move |dialog, response| {
            // Closing a GTK dialog can deliver a second, delete-event response.
            if responded.replace(true) {
                return;
            }
            if response != ResponseType::DeleteEvent {
                dialog.close();
            }
            if response == ResponseType::Close {
                parent.close();
            } else {
                view.load_uri(assets::URL);
            }
        });
        prompt.show_all();
        Ok(())
    }

    fn emit(&self, local: bool, body: Value) -> Result<()> {
        Self::deliver(&self.view, local, body)
    }
    #[cfg(target_os = "linux")]
    fn mini_send(&self, body: Value) -> Result<()> {
        Self::deliver(&self.mini.view, false, body)
    }
    fn deliver(view: &WebView, local: bool, body: Value) -> Result<()> {
        let channel = if local {
            "codex-data"
        } else {
            "codex-detective"
        };
        let escaped = serde_json::to_string(&body.to_string())?
            .replace('\u{2028}', "\\u2028")
            .replace('\u{2029}', "\\u2029");
        view.evaluate_script(&format!(
            "window.dispatchEvent(new MessageEvent('{channel}',{{data:JSON.parse({escaped})}}))"
        ))?;
        Ok(())
    }
    fn send(&self, body: Value) -> Result<()> {
        self.emit(false, body)
    }
    #[cfg(target_os = "linux")]
    fn close_menu(&mut self) {
        if let Some(w) = self.menu.take() {
            w.win.hide();
            w.win.close();
            self.mini.view.webview().set_has_tooltip(w.tooltip);
        }
    }
    #[cfg(target_os = "linux")]
    fn verify_activity(&self) -> Result<()> {
        let readout = self.mini.window.gtk_window();
        let panel = &self.menu.as_ref().context("列表未打开")?.win;
        ensure!(
            self.mini.visible
                && readout.is_mapped()
                && panel.is_mapped()
                && !self.window.gtk_window().is_visible(),
            "窗口映射错误"
        );
        ensure!(
            !readout.is_decorated() && !panel.is_decorated(),
            "Linux 悬浮窗展开时仍有系统标题栏"
        );
        ensure!(
            panel.transient_for().as_ref() == Some(readout.upcast_ref()),
            "列表未关联读数窗口"
        );
        let (x, y) = readout.position();
        let (w, h) = readout.size();
        let (px, py) = panel.position();
        let (pw, ph) = panel.size();
        ensure!(
            (w, h) == (280, 116)
                && pw > 0
                && ph > 0
                && (x + w == px || px + pw == x)
                && py < y + h
                && y < py + ph,
            "列表与读数窗口重叠或脱离 ({x},{y},{w},{h}) ({px},{py},{pw},{ph})"
        );
        Ok(())
    }
    #[cfg(not(target_os = "linux"))]
    fn show(&mut self, mini: bool) -> Result<()> {
        self.frame.set(&self.window, mini, &self.prefs.settings)?;
        self.window.set_minimized(false);
        self.window.set_visible(true);
        #[cfg(windows)]
        self.frame.shown(&self.window, &self.prefs.settings)?;
        self.window.set_focus();
        self.view.focus()?;
        self.send(json!({"windowCompact":mini}))
    }
    #[cfg(target_os = "linux")]
    fn show(&mut self, mini: bool) -> Result<()> {
        self.close_menu();
        let (window, view, old) = if mini {
            (&self.mini.window, &self.mini.view, &self.window)
        } else {
            (&self.window, &self.view, &self.mini.window)
        };
        self.mini.visible = mini;
        // Visibility is not the user's explicit dismissal of the list.
        self.mini_send(json!({"miniVisible":mini}))?;
        let previous = old.gtk_window();
        if previous.is_visible() {
            let (x, y) = previous.position();
            previous.hide();
            previous.move_(x, y);
        }
        let target = window.gtk_window();
        target.show_all();
        if mini {
            self.mini.frame.apply_outline(window);
        }
        target.deiconify();
        target.present();
        view.focus()?;
        if self.checking {
            if mini {
                self.mini.view.evaluate_script(include_str!("check.js"))?;
            } else {
                self.view.evaluate_script("window.miniReturned=true")?;
            }
        }
        self.send(json!({"windowHidden":mini}))
    }
    fn close(&mut self) -> Result<()> {
        if self.updater.applying() {
            return self.send(json!({"windowError":"更新正在安装，请稍候。"}));
        }
        if self.checking {
            self.exit = Some(2);
            return Ok(());
        }
        #[cfg(windows)]
        if self.tray.is_some() {
            if self.frame.compact() {
                self.window.set_visible(false);
                return Ok(());
            }
            match self.prefs.settings.close_action.as_deref() {
                Some("exit") => self.exit = Some(0),
                Some("tray") => self.show(true)?,
                _ => {
                    self.closing = true;
                    self.send(json!({"closePrompt":true}))?;
                }
            }
            return Ok(());
        }
        self.exit = Some(0);
        Ok(())
    }
    fn update_settings(&mut self, value: Value) -> Result<bool> {
        let mini = self.prefs.settings.mini();
        #[cfg(target_os = "macos")]
        let previous = self.prefs.settings.system;
        let stored = self.prefs.update(value);
        self.workers.set_activity(
            !self.prefs.activity_paused && self.prefs.settings.share_activity == Some(true),
        );
        if let Err(err) = stored {
            eprintln!("偏好无法保存 {err}");
            self.send(self.prefs.failure())?;
            return Ok(false);
        }
        self.updater
            .automatic(self.prefs.settings.auto_check.unwrap_or(true));
        self.workers.diagnostics.update(&self.prefs.settings);
        #[cfg(windows)]
        if let Some(watch) = &mut self.account {
            watch.update(&self.prefs.settings)?;
        }
        #[cfg(target_os = "macos")]
        if !previous
            && self.prefs.settings.system
            && let Some(center) = &self.notices
        {
            center.authorize();
        }
        if self.prefs.settings.mini() != mini {
            #[cfg(target_os = "linux")]
            {
                self.close_menu();
                self.mini
                    .frame
                    .set(&self.mini.window, true, &self.prefs.settings)?;
                self.mini_send(json!({"miniActivity":null}))?;
            }
            #[cfg(not(target_os = "linux"))]
            if self.frame.compact() {
                self.frame.set(&self.window, true, &self.prefs.settings)?;
                self.send(json!({"miniActivity":null}))?;
            }
            self.send(json!({"miniSettings":self.prefs.settings.mini()}))?;
            #[cfg(windows)]
            if let Some(tray) = &self.tray {
                tray.refresh(&self.prefs.settings)?;
            }
        }
        Ok(true)
    }
    #[cfg(windows)]
    fn tray_event(&mut self, name: &str) -> Result<()> {
        match name {
            "main" => self.show(false)?,
            "quit" if !self.updater.applying() => self.exit = Some(0),
            "alerts" => {
                self.show(false)?;
                self.send(json!({"showAlerts":true}))?;
            }
            "mini" => self.show(true)?,
            _ => {
                let s = &self.prefs.settings;
                let mut v = json!(s);
                if self.prefs.activity_paused {
                    v["shareActivity"] = json!(false);
                }
                if let Some(style) = name.strip_prefix("style:") {
                    v["miniSize"] = json!(style);
                } else if let Some(alpha) = name.strip_prefix("alpha:") {
                    v["miniTransparency"] = json!(alpha.parse::<u8>()?);
                } else if name == "pin" {
                    v["miniPinned"] = json!(!s.mini_pinned.unwrap_or(true));
                } else {
                    return Ok(());
                }
                self.update_settings(v)?;
            }
        }
        Ok(())
    }
    fn request(&mut self, r: Request, #[cfg(target_os = "linux")] companion: bool) -> Result<()> {
        // Two authenticated documents, one reader and one preference writer.
        #[cfg(target_os = "linux")]
        if r.action == "dual.signal" {
            let source = if companion {
                &self.mini.view
            } else {
                &self.view
            };
            let proxy = self.proxy.clone();
            source.evaluate_script_with_callback(
                &format!("window.dualRead?.({}) ?? null", r.id),
                move |s| {
                    let _ = proxy.send_event(Event::Relay(companion, s));
                },
            )?;
            return Ok(());
        }
        #[cfg(target_os = "linux")]
        if companion
            && !(self.checking && r.action == "selfcheck")
            && !matches!(
                r.action.as_str(),
                "ready" | "window.drag" | "window.outline" | "window.presented" | "mini.activity"
            )
        {
            return self.mini_send(r.error("只读悬浮窗不支持此操作。"));
        }
        let data = &r.data;
        match r.action.as_str() {
            #[cfg(target_os = "linux")]
            "ready" if companion => return Ok(()),
            "ready" => {
                self.workers.diagnostics.update(&self.prefs.settings);
                if self.updater.state.get("state").is_some() {
                    self.send(json!({"update":self.updater.state}))?;
                }
                if self.checking {
                    self.view.evaluate_script(include_str!("check.js"))?;
                } else if let Some(error) = self.prefs.warning {
                    self.send(json!({"monitorError":error}))?;
                }
                #[cfg(windows)]
                if !self.checking && self.tray.is_none() {
                    self.send(json!({"monitorError":"系统托盘不可用，关闭窗口将退出侦探姬。"}))?;
                }
            }
            "selfcheck" if self.checking => {
                let stage = text(data, "stage");
                #[cfg(target_os = "linux")]
                ensure!(
                    !companion || !matches!(stage, "done" | "awaiting quota"),
                    "只允许主窗口完成自检"
                );
                self.last_stage = stage.into();
                eprintln!("窗口验收 {}", self.last_stage);
                if data["ok"] != true {
                    self.exit = Some(2);
                } else if self.last_stage == "awaiting quota" {
                    check::append_quota(&self.paths)?;
                } else if self.last_stage == "activity expanded" {
                    #[cfg(windows)]
                    frame::verify_popup(&self.window)?;
                    #[cfg(target_os = "linux")]
                    self.verify_activity()?;
                } else if self.last_stage == "activity collapsed" {
                    #[cfg(target_os = "linux")]
                    ensure!(
                        self.menu.is_none()
                            && self.mini.visible
                            && self.mini.window.gtk_window().size() == (280, 116),
                        "列表未收起或读数尺寸变化"
                    );
                } else if self.last_stage == "done" {
                    #[cfg(target_os = "linux")]
                    ensure!(
                        self.window.is_decorated()
                            && !self.mini.visible
                            && !self.mini.window.gtk_window().is_visible()
                            && self.window.gtk_window().is_mapped(),
                        "Linux 主窗未恢复系统标题栏或小窗未收起"
                    );
                    check::verify_diagnostics(&self.paths)?;
                    let restored = Preferences::load(self.prefs_path()).settings;
                    ensure!(
                        restored.mini_size.as_deref() == Some("standard")
                            && !self.frame.compact()
                            && self.frame.pinned,
                        "窗口状态或偏好未恢复"
                    );
                    self.exit = Some(0);
                }
            }
            #[cfg(target_os = "linux")]
            "window.drag" if companion && self.mini.visible => {
                self.mini.frame.moving = true;
                self.mini.frame.begin_move(&self.mini.window);
            }
            #[cfg(target_os = "linux")]
            "window.drag" if !companion => self.window.drag_window()?,
            #[cfg(not(target_os = "linux"))]
            "window.drag" => {
                #[cfg(windows)]
                if self.frame.compact() {
                    self.frame.moving = true;
                }
                self.window.drag_window()?;
                #[cfg(target_os = "macos")]
                if self.frame.compact() {
                    self.send(json!({"miniDragging":false}))?;
                }
            }
            "window.resize" => {
                if let Some(edge) = frame::direction(text(data, "edge")) {
                    self.window.drag_resize_window(edge)?;
                }
            }
            "window.minimize" => self.window.set_minimized(true),
            "window.toggle" => self.window.set_maximized(!self.window.is_maximized()),
            "window.close" => self.close()?,
            "window.choose" if self.closing => {
                if self.updater.applying() {
                    return self.send(json!({"closeError":"更新正在安装，请稍候。"}));
                }
                let choice = text(data, "choice");
                if !data["value"].is_null() && !self.update_settings(data["value"].clone())? {
                    return self.send(json!({"closeError":"选择未保存，请重试或取消记住选择。"}));
                }
                self.closing = false;
                self.send(json!({"closePrompt":false,"closeAction":self.prefs.settings.close_action.as_deref().unwrap_or("ask")}))?;
                match choice {
                    "exit" => self.exit = Some(0),
                    "tray" => self.show(true)?,
                    _ => {}
                }
            }
            #[cfg(target_os = "linux")]
            "window.presented" => self.mini.frame.painted(&self.mini.window, r.id),
            #[cfg(target_os = "linux")]
            "window.outline" if companion => {
                let mask = bridge::outline(text(data, "mask")).context("无效的悬浮窗边界")?;
                self.mini.frame.outline(&self.mini.window, mask);
                self.mini_send(json!({"miniOutline":r.id}))?;
            }
            #[cfg(target_os = "linux")]
            "mini.activity" if companion => {
                if data["height"] == 0 {
                    self.close_menu();
                    self.mini.frame.activity(&self.mini.window, 0);
                    if self.checking {
                        self.mini
                            .view
                            .evaluate_script("window.checkListOpen=false")?;
                    }
                } else if self.mini.visible && !self.mini.frame.moving {
                    let send = self.proxy.clone();
                    self.mini.view.evaluate_script_with_callback(
                        "window.twinRows?.() ?? null",
                        move |v| {
                            let _ = send.send_event(Event::Rows(v));
                        },
                    )?;
                }
            }
            #[cfg(not(target_os = "linux"))]
            "window.outline" => {
                let mask = bridge::outline(text(data, "mask")).context("无效的悬浮窗边界")?;
                self.frame.outline(&self.window, mask);
                self.send(json!({"miniOutline":r.id}))?;
            }
            #[cfg(not(target_os = "linux"))]
            "mini.activity" => {
                let view = self
                    .frame
                    .activity(&self.window, data["height"].as_u64().unwrap_or_default());
                self.send(json!({"miniActivity":view}))?;
            }
            "preferences" => {
                self.update_settings(data["value"].clone())?;
            }
            "notice" => {
                if let Err(err) = self.notify(text(data, "kind")) {
                    eprintln!("通知失败 {err}");
                    self.send(json!({"monitorError":"系统通知未发出。"}))?;
                }
            }
            "update.check" | "update.restart" => {
                let response = match self.updater.request(r.action == "update.restart") {
                    Ok(()) => {
                        self.send(json!({"update":self.updater.state}))?;
                        r.result(Value::Null)
                    }
                    Err(err) => r.error(&err.to_string()),
                };
                self.send(response)?;
            }
            "pin" => {
                self.frame.pinned = data["enabled"] == true;
                if !self.frame.compact() {
                    self.window.set_always_on_top(self.frame.pinned);
                }
                self.send(r.result(json!(self.frame.pinned)))?;
            }
            #[cfg(target_os = "linux")]
            "compact" => {
                let active = data["enabled"] == true;
                self.show(active)?;
                self.send(r.result(json!(false)))?;
                if !active {
                    self.view.evaluate_script("requestAnimationFrame(()=>document.querySelector('.mini-button')?.focus())")?;
                }
            }
            #[cfg(not(target_os = "linux"))]
            "compact" => {
                let active = data["enabled"] == true;
                self.frame.set(&self.window, active, &self.prefs.settings)?;
                self.send(r.result(json!(active)))?;
            }
            "report.save" | "import" | "export" => self.choose_file(r)?,
            "capture.start" | "capture.cancel" => {
                #[cfg(not(target_os = "linux"))]
                let phase = if self.checking {
                    "unavailable"
                } else {
                    self.capture
                        .action(r.action == "capture.start", self.capturing)
                };
                #[cfg(target_os = "linux")]
                let phase = "unavailable";
                self.send(r.result(json!(phase)))?;
            }
            "local.read" | "billing.day" | "records" | "records.close" | "probe"
            | "sync.control" | "peaks.control" | "quota.refresh" => {
                let local = r.action == "local.read";
                if let Some(error) = self.workers.submit(r, None) {
                    self.emit(local, error)?;
                }
            }
            name if codex_detective::health::action(name) => {
                if let Some(error) = self.workers.submit(r, None) {
                    self.send(error)?;
                }
            }
            _ => self.send(r.error("无法识别窗口请求。"))?,
        }
        Ok(())
    }
    fn prefs_path(&self) -> &Path {
        &self.paths.profile
    }
    fn handle(&mut self, e: Event) -> Result<()> {
        match e {
            Event::Reply { local, body } => {
                #[cfg(not(target_os = "linux"))]
                if local && let Some(active) = body["result"]["capturing"].as_bool() {
                    self.capturing = active;
                }
                self.emit(local, body)
            }
            #[cfg(target_os = "linux")]
            Event::MiniMapped => {
                if self.mini.visible {
                    let pinned = self.prefs.settings.mini_pinned.unwrap_or(true);
                    self.mini.window.gtk_window().set_keep_above(pinned);
                }
                Ok(())
            }
            #[cfg(target_os = "linux")]
            Event::MiniRequest(r) => self.request(r, true),
            #[cfg(target_os = "linux")]
            Event::Request(r) => self.request(r, false),
            #[cfg(not(target_os = "linux"))]
            Event::Request(r) => self.request(r),
            #[cfg(target_os = "linux")]
            Event::Relay(from_mini, s) => {
                let data: Value = serde_json::from_str(&s)?;
                if !data.is_object() {
                    return Ok(());
                }
                let body = json!({"dualPacket":data});
                if from_mini {
                    self.send(body)
                } else {
                    self.mini_send(body)
                }
            }
            #[cfg(target_os = "linux")]
            Event::Rows(value) => {
                if self.mini.visible && !self.mini.frame.moving {
                    let model: Value = serde_json::from_str(&value)?;
                    if let Some(panel) = &mut self.menu
                        && (model["keyboard"] != true || panel.win.accepts_focus())
                    {
                        return panel.update(&model);
                    }
                    self.close_menu();
                    let view = self.mini.view.webview();
                    self.menu = Some(twin::open(
                        self.mini.window.gtk_window().upcast_ref(),
                        &self.proxy,
                        &model,
                        view.has_tooltip(),
                    )?);
                    view.set_has_tooltip(false);
                    if self.checking {
                        self.mini
                            .view
                            .evaluate_script("window.checkListOpen=true")?;
                    }
                }
                Ok(())
            }
            #[cfg(target_os = "linux")]
            Event::Choice(key, focus) => {
                self.close_menu();
                if focus && self.mini.visible {
                    self.mini.window.gtk_window().present();
                    self.mini.view.focus()?;
                }
                self.mini_send(json!({"twinDone":true,"key":key,"focus":focus}))
            }
            #[cfg(target_os = "linux")]
            Event::RendererExited(companion) => {
                self.show(false)?;
                if companion {
                    self.send(json!({"windowError":"悬浮窗显示进程已退出，请重新打开应用。"}))
                } else {
                    self.recover_renderer()
                }
            }
            #[cfg(target_os = "linux")]
            Event::FileChosen(path) => {
                if let Some((_, request)) = self.picker.take() {
                    self.file_chosen(request, path)?;
                }
                Ok(())
            }
            Event::Notice(update) => {
                self.show(false)?;
                self.send(if update {
                    json!({"showUpdate":true})
                } else {
                    json!({"showAlerts":true})
                })
            }
            #[cfg(target_os = "macos")]
            Event::NoticeDenied => {
                let mut value = json!(self.prefs.settings);
                value["system"] = json!(false);
                self.update_settings(value)?;
                self.send(json!({"systemDenied":true,"monitorError":"请在「系统设置 → 通知」中允许侦探姬发送通知。"}))
            }
            #[cfg(windows)]
            Event::Tray(id) => self.tray_event(&id),
            Event::External(url) => {
                if let Err(e) = open_url(&url) {
                    eprintln!("外部链接未打开 {e}");
                    self.send(if url == bridge::SSH_SETTINGS {
                        json!({"sshSettingsUnavailable":true})
                    } else {
                        json!({"monitorError":"无法打开链接，请检查默认浏览器。"})
                    })?;
                }
                Ok(())
            }
        }
    }
}

pub fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--check-forecast" {
        return codex_detective::online::check_forecast();
    }
    if let [flag] = args.as_slice()
        && let Some(option @ ("--detective-browser" | "--detective-compact")) = flag.to_str()
    {
        return codex_detective::health::hook::run(option);
    }
    let checking = args.len() == 1 && args[0] == "--check";
    let package = args.len() == 1 && args[0] == "--check-package";
    if args.len() == 1 && args[0] == "--version" {
        println!("CodexDetective {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    ensure!(
        args.is_empty() || checking || package,
        "无法识别启动参数。可用 --version、--check-package、--check 或 --check-forecast 进行检查。"
    );
    let fixture = if checking || package {
        Some(check::Fixture::new()?)
    } else {
        None
    };
    let paths = if let Some(f) = &fixture {
        if package {
            check::append_quota(&f.paths)?;
        }
        f.verify()?;
        f.paths.clone()
    } else {
        Paths::local()?
    };
    let pixels = icon()?;
    if package {
        eprintln!(
            "CodexDetective {} {} {} 资源和模拟数据验收通过",
            env!("CARGO_PKG_VERSION"),
            std::env::consts::OS,
            std::env::consts::ARCH
        );
        return Ok(());
    }
    let Some(mut instance) = instance::Instance::claim(&paths.profile)? else {
        return Ok(());
    };
    let prefs = Preferences::load(&paths.profile);
    let page = Arc::new(RwLock::new(assets::Page::new(&prefs.settings, checking)?));
    let mut events = EventLoopBuilder::<Event>::with_user_event().build();
    let proxy = events.create_proxy();
    let window = WindowBuilder::new()
        .with_title("Codex 侦探姬 · 会话监控")
        .with_inner_size(LogicalSize::new(1230, 820))
        .with_min_inner_size(LogicalSize::new(frame::MIN.0, frame::MIN.1))
        .with_decorations(!cfg!(windows))
        .with_transparent(cfg!(any(windows, target_os = "macos", target_os = "linux")))
        .with_window_icon(Some(Icon::from_rgba(pixels.0.clone(), pixels.1, pixels.2)?))
        .with_focused(!checking)
        .with_visible(true)
        .build(&events)?;
    #[cfg(target_os = "macos")]
    shortcuts::install(checking)?;
    #[cfg(target_os = "linux")]
    shortcuts::install(&window);
    #[cfg(windows)]
    let tray = if checking {
        None
    } else {
        tray::Tray::new(&proxy, &prefs.settings, pixels, &paths.profile)
            .inspect_err(|err| eprintln!("系统托盘不可用 {err}"))
            .ok()
    };
    let mut context = WebContext::new(Some(paths.profile.join("webview-rust")));
    #[cfg(target_os = "linux")]
    let frame = frame::Frame::for_display(&window);
    #[cfg(not(target_os = "linux"))]
    let frame = frame::Frame::default();
    let view = build_webview(
        &window,
        &mut context,
        &proxy,
        page.clone(),
        checking,
        #[cfg(target_os = "linux")]
        frame.solid,
        #[cfg(target_os = "linux")]
        false,
    )?;
    #[cfg(target_os = "linux")]
    let (mini, mini_context) = {
        let (size, min) = frame::sizes(prefs.settings.style());
        let mini_window = WindowBuilder::new()
            .with_title("CDT Readout")
            .with_inner_size(LogicalSize::new(size.0, size.1))
            .with_min_inner_size(LogicalSize::new(min.0, min.1))
            .with_decorations(false)
            .with_transparent(true)
            .with_always_on_top(prefs.settings.mini_pinned.unwrap_or(true))
            .with_focused(true)
            .with_visible(false)
            .build(&events)?;
        shortcuts::install(&mini_window);
        observe_mini(&mini_window, &proxy);
        let mut mini_context = WebContext::new(None);
        let mini_page = Arc::new(RwLock::new(assets::Page::restored(
            &prefs.settings,
            true,
            false,
        )?));
        let mut mini_frame = frame::Frame::companion(&mini_window, &prefs.settings)?;
        let mini_view = build_webview(
            &mini_window,
            &mut mini_context,
            &proxy,
            mini_page,
            checking,
            mini_frame.solid,
            true,
        )?;
        mini_frame.observe_press(&mini_view);
        let mini = Companion {
            view: mini_view,
            window: mini_window,
            frame: mini_frame,
            visible: false,
        };
        (mini, mini_context)
    };
    let workers = workers::Workers::start(
        paths.clone(),
        proxy.clone(),
        checking,
        prefs.settings.share_activity == Some(true),
    )?;
    #[cfg(target_os = "linux")]
    twin::style(window.gtk_window().upcast_ref())?;
    let mut app = Desktop {
        #[cfg(target_os = "linux")]
        mini,
        #[cfg(target_os = "linux")]
        menu: None,
        view,
        window,
        frame,
        updater: updater::Flow::new(checking, prefs.settings.auto_check.unwrap_or(true)),
        notified: notice::previous(&paths.profile),
        #[cfg(target_os = "linux")]
        proxy: proxy.clone(),
        #[cfg(target_os = "linux")]
        picker: None,
        #[cfg(target_os = "linux")]
        page,
        #[cfg(target_os = "linux")]
        last_recovery: None,
        #[cfg(target_os = "macos")]
        notices: mac_notice::Center::new(proxy.clone(), checking),
        #[cfg(windows)]
        account: if checking {
            None
        } else {
            Some(account::Watch::new(proxy.clone(), &prefs.settings)?)
        },
        prefs,
        workers,
        paths,
        #[cfg(not(target_os = "linux"))]
        capture: capture::Flow::default(),
        #[cfg(not(target_os = "linux"))]
        capturing: false,
        #[cfg(windows)]
        tray,
        checking,
        closing: false,
        exit: None,
        last_stage: "启动".into(),
    };
    #[cfg(target_os = "linux")]
    app.frame.observe_press(&app.view);
    let start = Instant::now();
    let mut next = start;
    #[cfg(windows)]
    let mut hidden = false;
    #[cfg(windows)]
    let (mut hover, mut next_hover) = (false, start);
    let code = events.run_return(|event, _, flow| {
        #[cfg(target_os = "linux")]
        if matches!(event, TaoEvent::MainEventsCleared) {
            app.mini.frame.present(&app.mini.window, &app.mini.view);
        }
        // GTK gives the window manager the pointer grab. WebKit may never
        // receive pointerup, so finish the gesture when the actual button lifts.
        #[cfg(target_os = "linux")]
        if app.mini.frame.moving
            && matches!(event, TaoEvent::MainEventsCleared)
            && !frame::primary_pressed(&app.mini.window)
        {
            match app.mini_send(json!({"miniDragging":false})) {
                Ok(()) => app.mini.frame.moving = false,
                Err(err) => eprintln!("悬浮窗移动状态未能更新 {err}"),
            }
        }
        #[cfg(windows)]
        if matches!(event, TaoEvent::MainEventsCleared) && Instant::now() >= next_hover {
            // Native dragging consumes pointerup. Resume web hover only once
            // the primary button really is up, even after leaving the widget.
            if app.frame.moving && !frame::primary_pressed() {
                match app.send(json!({"miniDragging":false})) {
                    Ok(()) => app.frame.moving = false,
                    Err(err) => eprintln!("悬浮窗移动状态未能更新 {err}"),
                }
            }
            let inside = app.frame.compact() && !hidden && frame::pointer_inside(&app.window);
            if hover != inside {
                match app.send(json!({"miniHover":inside})) {
                    Ok(()) => hover = inside,
                    Err(err) => eprintln!("悬浮窗鼠标状态未能更新 {err}"),
                }
            }
            next_hover = Instant::now() + Duration::from_millis(75);
        }
        let result = match event {
            // WebView2 handles native drag regions without a DOM pointerdown.
            // Observe the host as well, before the 220 ms hover timer can fire.
            #[cfg(windows)]
            TaoEvent::WindowEvent {
                event: WindowEvent::DecorationsClick | WindowEvent::Moved(_),
                ..
            } if app.frame.compact() && !app.frame.moving && frame::primary_pressed() => {
                app.frame.moving = true;
                app.send(json!({"miniDragging":true}))
            }
            TaoEvent::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => app.close(),
            #[cfg(target_os = "linux")]
            TaoEvent::WindowEvent {
                event: WindowEvent::Resized(_),
                window_id,
                ..
            } => {
                if window_id == app.mini.window.id() {
                    app.mini.frame.apply_outline(&app.mini.window);
                    Ok(())
                } else {
                    app.send(json!({"windowMaximized":app.window.is_maximized()}))
                }
            }
            #[cfg(not(target_os = "linux"))]
            TaoEvent::WindowEvent {
                event: WindowEvent::Resized(_),
                ..
            } => {
                if app.frame.compact() {
                    app.frame.apply_outline(&app.window);
                    Ok(())
                } else {
                    app.send(json!({"windowMaximized":app.window.is_maximized()}))
                }
            }
            TaoEvent::UserEvent(e) => app.handle(e),
            TaoEvent::MainEventsCleared if Instant::now() >= next => {
                next = Instant::now() + Duration::from_millis(260);
                #[cfg(windows)]
                {
                    let invisible = !app.window.is_visible() || app.window.is_minimized();
                    if invisible != hidden {
                        match app.send(json!({"windowHidden":invisible})) {
                            Ok(()) => hidden = invisible,
                            Err(err) => eprintln!("窗口可见状态未能更新 {err}"),
                        }
                    }
                }
                if app.updater.tick()
                    && let Err(err) = app.send(json!({"update":app.updater.state}))
                {
                    eprintln!("更新状态未能显示 {err}");
                }
                if app.updater.should_exit {
                    app.exit = Some(0);
                }
                if let Err(err) = app.notify_update() {
                    eprintln!("更新通知偏好未保存 {err}");
                }
                #[cfg(not(target_os = "linux"))]
                if !checking
                    && let Some(phase) = app.capture.tick(app.capturing, &app.paths)
                    && let Err(err) = app.send(json!({"phase":phase}))
                {
                    eprintln!("采集状态未能显示 {err}");
                }
                if checking && start.elapsed() > Duration::from_secs(40) {
                    eprintln!("窗口验收超时，最后阶段 {}", app.last_stage);
                    app.exit = Some(2);
                }
                match instance.activated() {
                    Ok(true) => app.show(false),
                    Ok(false) => Ok(()),
                    Err(err) => Err(err),
                }
            }
            _ => Ok(()),
        };
        if let Err(e) = result {
            eprintln!("窗口操作失败 {e:#}");
            if checking {
                app.exit = Some(2);
            } else if let Err(err) = app.send(json!({"windowError":"操作未完成，请稍后重试。"}))
            {
                eprintln!("窗口通信中断 {err}");
            }
        }
        #[cfg(windows)]
        let next = if app.frame.compact() && !hidden {
            next.min(next_hover)
        } else {
            next
        };
        #[cfg(target_os = "linux")]
        let next = if app.mini.frame.moving {
            next.min(Instant::now() + Duration::from_millis(45))
        } else {
            next
        };
        *flow = app
            .exit
            .map_or(ControlFlow::WaitUntil(next), ControlFlow::ExitWithCode);
    });
    #[cfg(not(target_os = "linux"))]
    drop(app.capture);
    app.workers.stop();
    #[cfg(target_os = "linux")]
    drop(app.mini);
    #[cfg(target_os = "linux")]
    drop(mini_context);
    drop(app.view);
    drop(context);
    drop(app.window);
    drop(instance);
    drop(fixture);
    #[cfg(unix)]
    if let Some(exe) = app.updater.restart.as_ref() {
        codex_detective::update::restart(exe).context("已完成升级，请手动打开侦探姬")?;
    }
    ensure!(code == 0, "桌面自检未完成，最后阶段为 {}", app.last_stage);
    Ok(())
}
