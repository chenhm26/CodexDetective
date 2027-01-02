//! Only fixed titles and messages reach the OS. The WebView can never provide free text.
use super::Desktop;
#[cfg(target_os = "linux")]
use super::{Event, Proxy};
use anyhow::{Context, Result};
use codex_detective::{
    files::{read_small, save},
    preferences::Settings,
};
use serde_json::json;
use std::path::Path;

fn text(kind: &str) -> Option<(&'static str, &'static str)> {
    Some(match kind {
        "done" => ("任务完成", "点击查看已完成的会话"),
        "stall" => ("暂时无输出", "点击查看等待中的会话"),
        "compact" => ("频繁压缩", "点击查看多次压缩且用量仍在增加的任务"),
        "disk" => ("磁盘空间持续减少", "点击查看占用持续增长的位置"),
        "diagnostic" => ("本机诊断提醒", "点击查看本机异常和处理建议"),
        "config" => ("检查 Codex 配置", "点击查看配置检查结果和恢复选项"),
        "diff" => ("模型名称不同", "点击查看请求与回包的模型"),
        "slow" => ("持续降速", "点击查看受影响的会话"),
        "low" => ("额度偏低", "点击查看剩余额度"),
        "restored" => ("额度恢复", "点击查看最新余量"),
        "account" => ("Windows 账户提醒", "点击查看本机登录风险和修复选项"),
        "many" => ("多条新提醒", "点击查看全部提醒"),
        "update" => ("发现新版本", "新版已准备好，点击查看并确认重启侦探姬"),
        _ => return None,
    })
}
fn allowed(settings: &Settings, kind: &str, now: f64, visible_mini: bool) -> bool {
    !visible_mini && settings.allows(kind, now) && text(kind).is_some()
}
pub fn previous(profile: &Path) -> Option<String> {
    let path = profile.join("update-notified.txt");
    if !path.is_file() {
        return None;
    }
    match read_small(&path, 64).and_then(|bytes| Ok(String::from_utf8(bytes)?)) {
        Ok(saved) => Some(saved.trim().into()),
        Err(e) => {
            eprintln!("无法读取更新提醒状态 {e}");
            None
        }
    }
}

impl Desktop {
    pub(super) fn notify(&self, kind: &str) -> Result<bool> {
        let visible =
            self.frame.compact() && self.window.is_visible() && !self.window.is_minimized();
        if self.checking || !allowed(&self.prefs.settings, kind, super::now(), visible) {
            return Ok(false);
        }
        let (title, body) = text(kind).context("无效的通知类型")?;
        #[cfg(windows)]
        self.tray
            .as_ref()
            .context("系统托盘不可用")?
            .notify(kind, title, body)?;
        #[cfg(target_os = "macos")]
        self.notices
            .as_ref()
            .context("请先将侦探姬安装到应用程序目录")?
            .send(kind, title, body);
        #[cfg(target_os = "linux")]
        linux(self.proxy.clone(), kind == "update", title, body)?;
        Ok(true)
    }
    pub(super) fn notify_update(&mut self) -> Result<()> {
        let Some(version) = self.updater.pending.as_ref() else {
            return Ok(());
        };
        if self.notified.as_ref() == Some(version) || self.prefs.settings.auto_check == Some(false)
        {
            return Ok(());
        }
        let result = self.notify("update");
        if matches!(result, Ok(false)) {
            return Ok(());
        }
        self.notified = Some(version.clone());
        if let Err(e) = result {
            eprintln!("更新通知未显示 {e}");
            return self.send(json!({"monitorError":"系统通知未发出。"}));
        }
        save(
            &self.paths.profile.join("update-notified.txt"),
            version.as_bytes(),
        )
    }
}

#[cfg(target_os = "linux")]
fn linux(proxy: Proxy, update: bool, title: &'static str, body: &'static str) -> Result<()> {
    use codex_detective::process;
    use std::sync::atomic::AtomicBool;
    std::thread::Builder::new()
        .name("notification".into())
        .spawn(move || {
            let mut cmd = process::command("/usr/bin/notify-send");
            cmd.args([
                "--app-name=Codex 侦探姬",
                "--icon=codex-detective",
                "--expire-time=7000",
                "--action=default=查看",
                title,
                body,
            ]);
            match process::output(&mut cmd, 90, &AtomicBool::new(false)) {
                Ok(bytes) if bytes.starts_with(b"default") => {
                    let _ = proxy.send_event(Event::Notice(update));
                }
                Ok(_) => {}
                Err(_) => {
                    let _ = proxy.send_event(Event::Reply {
                        local: false,
                        body: json!({"monitorError":"系统通知未发出。"}),
                    });
                }
            }
        })?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_visible_mini_mute_or_opt_out_blocks_system_banners() {
        let mut settings = Settings {
            system: true,
            mute_until: 100,
            ..Default::default()
        };
        assert!(allowed(&settings, "done", 100., false));
        assert!(!allowed(&settings, "done", 100., true));
        assert!(!allowed(&settings, "done", 99., false));
        assert!(!allowed(&settings, "arbitrary text", 100., false));
        settings.disabled.push("done".into());
        assert!(!allowed(&settings, "done", 100., false));
        settings.system = false;
        assert!(!allowed(&settings, "update", 100., false));
    }
    #[test]
    fn an_existing_notification_is_not_resent_after_restart() -> Result<()> {
        let dir = tempfile::tempdir()?;
        assert!(previous(dir.path()).is_none());
        save(&dir.path().join("update-notified.txt"), b"0.3.0\n")?;
        assert_eq!(previous(dir.path()).as_deref(), Some("0.3.0"));
        Ok(())
    }
}
