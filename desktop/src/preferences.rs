//! 和旧版共用偏好。新增选项单独保存，旧版遇到未知字段会丢弃整份偏好。
use crate::files::{read_small, save};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
};

const EXTRA: [&str; 4] = ["compact", "disk", "config", "diagnostic"];
const ALERTS: [&str; 11] = [
    "done",
    "stall",
    "diff",
    "slow",
    "low",
    "restored",
    "account",
    "compact",
    "disk",
    "config",
    "diagnostic",
];
const STYLES: [&str; 5] = ["standard", "small", "cloud", "tech", "dial"];

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct Settings {
    pub pins: Vec<String>,
    pub density: String,
    pub low: u8,
    pub stall: u8,
    pub mute_until: u64,
    pub system: bool,
    pub disabled: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub banner: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pinned_only: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub appearance: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub close_action: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub auto_check: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub share_activity: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mini_size: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mini_pinned: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mini_transparency: Option<u8>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            pins: vec![],
            density: "auto".into(),
            low: 10,
            stall: 5,
            mute_until: 0,
            system: false,
            disabled: vec![],
            banner: None,
            pinned_only: None,
            appearance: None,
            close_action: None,
            auto_check: None,
            share_activity: None,
            mini_size: None,
            mini_pinned: None,
            mini_transparency: None,
        }
    }
}

pub fn valid_key(key: &str) -> bool {
    key.len() == 16
        && key
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl Settings {
    pub fn parse(raw: Value) -> Result<Self> {
        ensure!(
            raw.as_object()
                .is_some_and(|obj| obj.values().all(|v| !v.is_null())),
            "设置值有误"
        );
        let s: Self = serde_json::from_value(raw)?;
        ensure!(
            s.pins.len() <= 64
                && s.pins.iter().all(|pin| valid_key(pin))
                && s.disabled.iter().all(|k| ALERTS.contains(&k.as_str()))
                && s.disabled.iter().collect::<HashSet<_>>().len() == s.disabled.len()
                && matches!(s.density.as_str(), "auto" | "dense" | "full")
                && matches!(
                    s.appearance.as_deref(),
                    None | Some("auto" | "light" | "dark")
                )
                && matches!(
                    s.close_action.as_deref(),
                    None | Some("ask" | "tray" | "exit")
                )
                && STYLES.contains(&s.style())
                && s.mini_transparency.is_none_or(|n| n <= 60 && n % 10 == 0)
                && matches!(s.low, 5 | 10 | 15 | 20 | 30)
                && matches!(s.stall, 1 | 3 | 5 | 10 | 15 | 30)
                && s.mute_until < 1 << 36,
            "无效的监控偏好"
        );
        Ok(s)
    }

    pub fn style(&self) -> &str {
        self.mini_size.as_deref().unwrap_or("standard")
    }
    pub fn mini(&self) -> Value {
        json!({"miniSize":self.style(),"miniTransparency":self.mini_transparency.unwrap_or(0),
              "miniPinned":self.mini_pinned.unwrap_or(true)})
    }
    pub fn allows(&self, kind: &str, now: f64) -> bool {
        self.system
            && (ALERTS.contains(&kind) || matches!(kind, "many" | "update"))
            && !self.disabled.iter().any(|v| v == kind)
            && now >= self.mute_until as f64
    }
    fn split(&self) -> (Value, Value) {
        let mut shared = self.clone();
        let mut extra = json!({});
        let (new, old): (Vec<_>, Vec<_>) = shared
            .disabled
            .into_iter()
            .partition(|k| EXTRA.contains(&k.as_str()));
        shared.disabled = old;
        if !new.is_empty() {
            extra["disabled"] = json!(new);
        }
        if let Some(v) = shared.pinned_only.take() {
            extra["pinnedOnly"] = json!(v);
        }
        if STYLES[2..].contains(&shared.style()) {
            extra["miniSize"] = json!(shared.mini_size.take());
        }
        (json!(shared), extra)
    }
    fn merged(&self, extra: Value) -> Result<Self> {
        let mut merged = json!(self);
        for (k, v) in extra.as_object().context("扩展偏好应为对象")? {
            match k.as_str() {
                "disabled" => {
                    let names = v.as_array().context("提醒类别错误")?;
                    ensure!(
                        names
                            .iter()
                            .all(|v| v.as_str().is_some_and(|s| EXTRA.contains(&s))),
                        "不支持的提醒类别"
                    );
                    merged["disabled"]
                        .as_array_mut()
                        .context("提醒类别错误")?
                        .extend(names.iter().cloned());
                }
                "pinnedOnly" => merged[k] = v.clone(),
                "miniSize" => {
                    if self.mini_size.is_none()
                        && v.as_str().is_some_and(|s| STYLES[2..].contains(&s))
                    {
                        merged[k] = v.clone()
                    }
                }
                _ => anyhow::bail!("不支持的设置"),
            }
        }
        Self::parse(merged)
    }
}

pub struct Preferences {
    path: PathBuf,
    extra: PathBuf,
    pub settings: Settings,
    pub activity_paused: bool,
    pub warning: Option<&'static str>,
}

fn read(path: &Path) -> Result<Value> {
    Ok(serde_json::from_slice(&read_small(path, 64 * 1024)?)?)
}

impl Preferences {
    pub fn load(profile: &Path) -> Self {
        let mut prefs = Self {
            path: profile.join("monitor-settings.json"),
            extra: profile.join("monitor-alerts.json"),
            settings: Settings::default(),
            activity_paused: false,
            warning: None,
        };
        if !matches!(prefs.path.try_exists(), Ok(false)) {
            match read(&prefs.path).and_then(Settings::parse) {
                Ok(settings) => {
                    prefs.settings = settings;
                    if prefs.settings.split().1 != json!({}) {
                        if prefs.persist(&prefs.settings).is_err() {
                            prefs.warning = Some("偏好已读取，未能保存兼容旧版的副本。");
                        }
                    } else if !matches!(prefs.extra.try_exists(), Ok(false)) {
                        match read(&prefs.extra).and_then(|extra| prefs.settings.merged(extra)) {
                            Ok(merged) => prefs.settings = merged,
                            Err(_) => prefs.warning = Some("扩展偏好无法读取，已保留基础偏好。"),
                        }
                    }
                }
                Err(_) => prefs.warning = Some("偏好无法读取，当前使用默认值。"),
            }
        }
        prefs
    }

    fn persist(&self, value: &Settings) -> Result<()> {
        let (shared, extra) = value.split();
        let old = if self.extra.try_exists()? {
            Some(read_small(&self.extra, 64 * 1024)?)
        } else {
            None
        };
        let new = serde_json::to_vec(&extra)?;
        let changed = (old.is_some() || extra != json!({})) && old.as_ref() != Some(&new);
        if changed {
            save(&self.extra, &new)?;
        }
        if let Err(err) = save(&self.path, &serde_json::to_vec(&shared)?) {
            if changed {
                match old {
                    Some(data) => save(&self.extra, &data).context("无法恢复扩展偏好")?,
                    None => fs::remove_file(&self.extra).context("无法移除未保存的扩展偏好")?,
                }
            }
            return Err(err);
        }
        Ok(())
    }

    pub fn update(&mut self, raw: Value) -> Result<()> {
        let value = Settings::parse(raw)?;
        if self.settings.share_activity == Some(true) && value.share_activity != Some(true) {
            self.activity_paused = true;
        }
        self.persist(&value)?;
        self.settings = value;
        self.activity_paused = false;
        self.warning = None;
        Ok(())
    }
    pub fn failure(&self) -> Value {
        let warning = if self.activity_paused {
            "本次已暂停设备统计。偏好未保存，下次启动后请重新关闭。"
        } else {
            "偏好未保存，请检查文件夹的写入权限。"
        };
        json!({
            "miniSettings": self.settings.mini(),
            "appearanceRestore": self.settings.appearance.as_deref().unwrap_or("auto"),
            "activityRestore": !self.activity_paused && self.settings.share_activity == Some(true),
            "monitorError": warning
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unknown_fields_and_malformed_settings_are_rejected() {
        for (k, v) in [
            ("miniSize", json!(null)),
            ("pins", json!(["ABCD"])),
            ("low", json!(8)),
            ("disabled", json!(["disk", "disk"])),
            ("miniTransparency", json!(61)),
            ("shareActivity", json!(1)),
            ("command", json!("exit")),
        ] {
            let mut value = json!(Settings::default());
            value[k] = v;
            assert!(Settings::parse(value).is_err(), "{k}");
        }
    }
    #[test]
    fn rejected_appearance_restores_the_saved_choice_or_system_default() -> Result<()> {
        for saved in [None, Some("light"), Some("dark"), Some("auto")] {
            let root = tempfile::tempdir()?;
            let mut prefs = Preferences::load(root.path());
            if let Some(choice) = saved {
                let mut value = json!(prefs.settings);
                value["appearance"] = json!(choice);
                prefs.update(value)?;
            }
            let mut prefs = Preferences::load(root.path());
            let mut proposed = json!(prefs.settings);
            proposed["appearance"] = json!(if saved == Some("dark") {
                "light"
            } else {
                "dark"
            });
            fs::create_dir(&prefs.extra)?;
            assert!(prefs.update(proposed.clone()).is_err());
            assert_eq!(
                prefs.failure()["appearanceRestore"],
                saved.unwrap_or("auto")
            );
            fs::remove_dir(&prefs.extra)?;
            prefs.update(proposed.clone())?;
            assert_eq!(json!(Preferences::load(root.path()).settings), proposed);
        }
        Ok(())
    }
    #[test]
    fn failed_write_restores_previous_extensions_and_pauses_sharing() -> Result<()> {
        let root = tempfile::tempdir()?;
        let mut prefs = Preferences::load(root.path());
        let mut value = json!(prefs.settings);
        value["miniSize"] = json!("cloud");
        value["shareActivity"] = json!(true);
        prefs.update(value.clone())?;
        fs::remove_file(&prefs.path)?;
        fs::create_dir(&prefs.path)?;
        value["miniSize"] = json!("dial");
        value["shareActivity"] = json!(false);
        assert!(prefs.update(value).is_err());
        assert_eq!(
            (read(&prefs.extra)?, prefs.activity_paused),
            (json!({"miniSize":"cloud"}), true)
        );
        Ok(())
    }
}
