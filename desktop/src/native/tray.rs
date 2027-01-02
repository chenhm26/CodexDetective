use super::{Event, Proxy};
use anyhow::Result;
use codex_detective::preferences::Settings;
use std::{cell::Cell, sync::Arc};
use tray_icon::{
    MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent,
    menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem, Submenu},
};
use windows_sys::{
    Win32::{
        Foundation::HWND,
        UI::Shell::{
            DefSubclassProc, NIF_GUID, NIF_INFO, NIIF_NONE, NIIF_WARNING, NIM_MODIFY,
            NIN_BALLOONUSERCLICK, NOTIFYICONDATAW, RemoveWindowSubclass, SetWindowSubclass,
            Shell_NotifyIconW,
        },
    },
    core::GUID,
};

pub struct Tray(TrayIcon, Box<Clicks>, u128);
struct Clicks {
    proxy: Proxy,
    update: Cell<bool>,
}

unsafe extern "system" fn callback(
    hwnd: HWND,
    message: u32,
    w: usize,
    l: isize,
    _: usize,
    data: usize,
) -> isize {
    // tray-icon 0.29 dispatches Shell_NotifyIcon messages on its own hidden window.
    if message == 6002 && l as u32 == NIN_BALLOONUSERCLICK {
        // SAFETY: the box stays at a stable address until Drop removes this subclass.
        let clicks = unsafe { &*(data as *const Clicks) };
        let _ = clicks.proxy.send_event(Event::Notice(clicks.update.get()));
    }
    // SAFETY: pass the unmodified message to the next handler.
    unsafe { DefSubclassProc(hwnd, message, w, l) }
}
impl Drop for Tray {
    fn drop(&mut self) {
        // SAFETY: we own the tray window and detach on the creating thread.
        unsafe {
            RemoveWindowSubclass(self.0.window_handle(), Some(callback), 1);
        }
    }
}

fn menu(settings: &Settings) -> Result<Menu> {
    let m = Menu::new();
    let item = |id: &str, title: &str| MenuItem::with_id(id, title, true, None);
    m.append(&item("main", "打开主窗口"))?;
    m.append(&item("mini", "显示悬浮窗"))?;
    let styles = Submenu::new("悬浮窗风格", true);
    for (id, name) in [
        ("standard", "仪表盘"),
        ("small", "放大镜"),
        ("cloud", "云朵"),
        ("tech", "状态条"),
        ("dial", "圆形仪表"),
    ] {
        styles.append(&CheckMenuItem::with_id(
            format!("style:{id}"),
            name,
            true,
            id == settings.style(),
            None,
        ))?;
    }
    m.append(&styles)?;
    m.append(&CheckMenuItem::with_id(
        "pin",
        "悬浮窗始终置顶",
        true,
        settings.mini_pinned.unwrap_or(true),
        None,
    ))?;
    let alpha = Submenu::new("悬浮窗透明度", true);
    for n in (0..=60).step_by(10) {
        alpha.append(&CheckMenuItem::with_id(
            format!("alpha:{n}"),
            format!("{n}%"),
            true,
            n == settings.mini_transparency.unwrap_or(0),
            None,
        ))?;
    }
    m.append(&alpha)?;
    m.append(&PredefinedMenuItem::separator())?;
    m.append(&item("alerts", "打开提醒"))?;
    m.append(&item("quit", "退出侦探姬"))?;
    Ok(m)
}

impl Tray {
    pub fn new(
        proxy: &Proxy,
        settings: &Settings,
        icon: (Vec<u8>, u32, u32),
        profile: &std::path::Path,
    ) -> Result<Self> {
        let image = tray_icon::Icon::from_rgba(icon.0, icon.1, icon.2)?;
        let id = codex_detective::digest(&format!(
            "{}\0{}",
            std::env::current_exe()?.display(),
            profile.display()
        ));
        let guid = u128::from_str_radix(&id[..32], 16)?;
        let tray = TrayIconBuilder::new()
            .with_guid(guid)
            .with_icon(image)
            .with_menu(Box::new(menu(settings)?))
            .with_tooltip("Codex 侦探姬")
            .with_menu_on_left_click(false)
            .build()?;
        let target = proxy.clone();
        TrayIconEvent::set_event_handler(Some(move |e| {
            if matches!(
                e,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                let _ = target.send_event(Event::Tray("main".into()));
            }
        }));
        let target = proxy.clone();
        MenuEvent::set_event_handler(Some(Arc::new(move |e| {
            let _ = target.send_event(Event::Tray(e.id.0));
        })));
        let clicks = Box::new(Clicks {
            proxy: proxy.clone(),
            update: Cell::new(false),
        });
        // SAFETY: the pointer is tied to the retained Clicks, not the stack.
        anyhow::ensure!(
            unsafe {
                SetWindowSubclass(
                    tray.window_handle(),
                    Some(callback),
                    1,
                    (&*clicks as *const Clicks) as usize,
                )
            } != 0,
            "无法注册通知回调"
        );
        Ok(Self(tray, clicks, guid))
    }
    pub fn notify(&self, kind: &str, title: &str, body: &str) -> Result<()> {
        let mut data = NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.0.window_handle(),
            guidItem: GUID::from_u128(self.2),
            uFlags: NIF_INFO | NIF_GUID,
            dwInfoFlags: if matches!(kind, "diff" | "low" | "account" | "disk" | "config") {
                NIIF_WARNING
            } else {
                NIIF_NONE
            },
            ..Default::default()
        };
        let title: Vec<_> = title.encode_utf16().collect();
        let text: Vec<_> = body.encode_utf16().collect();
        anyhow::ensure!(
            title.len() < data.szInfoTitle.len() && text.len() < data.szInfo.len(),
            "系统提醒内容过长"
        );
        data.szInfoTitle[..title.len()].copy_from_slice(&title);
        data.szInfo[..text.len()].copy_from_slice(&text);
        // SAFETY: fixed strings are zero-terminated and the tray handle is live.
        anyhow::ensure!(
            unsafe { Shell_NotifyIconW(NIM_MODIFY, &data) } != 0,
            "系统通知未发出"
        );
        self.1.update.set(kind == "update");
        Ok(())
    }
    pub fn refresh(&self, settings: &Settings) -> Result<()> {
        self.0.set_menu(Some(Box::new(menu(settings)?)));
        Ok(())
    }
}
