//! Standard system shortcuts. Close through the same path as the title bar during upgrades.
#[cfg(target_os = "linux")]
pub fn install(window: &tao::window::Window) {
    use gtk::{
        gdk::{ModifierType, keys::constants},
        glib::Propagation,
        prelude::*,
    };
    use tao::platform::unix::WindowExtUnix;
    window.gtk_window().connect_key_press_event(|w, key| {
        let modifiers = key.state() & gtk::accelerator_get_default_mod_mask();
        if modifiers == ModifierType::CONTROL_MASK
            && matches!(key.keyval(), constants::q | constants::w)
        {
            w.close();
            Propagation::Stop
        } else {
            Propagation::Proceed
        }
    });
}

#[cfg(target_os = "macos")]
pub fn install(checking: bool) -> anyhow::Result<()> {
    use anyhow::{Context, ensure};
    use objc2::{MainThreadMarker, MainThreadOnly, runtime::Sel, sel};
    use objc2_app_kit::{NSApplication, NSMenu};
    use objc2_foundation::NSString;

    let mtm = MainThreadMarker::new().context("需要在主线程创建菜单")?;
    let application = NSApplication::sharedApplication(mtm);
    let bar = NSMenu::new(mtm);
    type Item = (&'static str, Sel, &'static str);
    // The app has one window. Both shortcuts must allow an in-progress update to block exit.
    let menus: &[(&str, &[Item])] = &[
        (
            "Codex 侦探姬",
            &[
                ("隐藏", sel!(hide:), "h"),
                ("退出 Codex 侦探姬", sel!(performClose:), "q"),
            ],
        ),
        (
            "编辑",
            &[
                ("撤销", sel!(undo:), "z"),
                ("重做", sel!(redo:), "Z"),
                ("剪切", sel!(cut:), "x"),
                ("拷贝", sel!(copy:), "c"),
                ("粘贴", sel!(paste:), "v"),
                ("全选", sel!(selectAll:), "a"),
            ],
        ),
        (
            "窗口",
            &[
                ("最小化", sel!(performMiniaturize:), "m"),
                ("缩放", sel!(performZoom:), ""),
                ("关闭窗口", sel!(performClose:), "w"),
            ],
        ),
    ];
    for &(title, commands) in menus {
        let title = NSString::from_str(title);
        let menu = NSMenu::initWithTitle(NSMenu::alloc(mtm), &title);
        // SAFETY: top-level items have no action. AppKit retains their submenus.
        let item = unsafe {
            bar.addItemWithTitle_action_keyEquivalent(&title, None, &NSString::from_str(""))
        };
        item.setSubmenu(Some(&menu));
        for &(name, action, key) in commands {
            // SAFETY: each constant selector is a one-argument AppKit responder action.
            unsafe {
                menu.addItemWithTitle_action_keyEquivalent(
                    &NSString::from_str(name),
                    Some(action),
                    &NSString::from_str(key),
                );
            }
        }
    }
    application.setMainMenu(Some(&bar));
    if checking {
        let current = application.mainMenu().context("未找到应用菜单")?;
        for (i, (_, commands)) in menus.iter().enumerate() {
            let menu = current
                .itemAtIndex(i as isize)
                .and_then(|item| item.submenu())
                .context("缺少子菜单")?;
            for (j, (_, action, key)) in commands.iter().enumerate() {
                let item = menu.itemAtIndex(j as isize).context("缺少菜单项")?;
                ensure!(
                    item.action() == Some(*action) && item.keyEquivalent().to_string() == *key,
                    "菜单快捷键不匹配"
                );
            }
        }
        eprintln!("应用菜单、编辑和窗口快捷键验收通过");
    }
    Ok(())
}
