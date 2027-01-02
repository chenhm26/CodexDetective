//! Opt-in encrypted history for the global config.toml only.
#[cfg(test)]
mod tests;
mod vault;
use super::{
    Issue, public, reason,
    storage::{self, CONFLICT, Image, LIMIT},
};
use crate::{digest, session::text, token};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use vault::{History, Undo, Vault, Version, pack};

const SETTLE: f64 = 30.;
pub(super) fn parse(bytes: &[u8]) -> Result<toml::Table> {
    let text = std::str::from_utf8(bytes)?.trim_start_matches('\u{feff}');
    Ok(toml::from_str(text)?)
}
pub fn analyse(bytes: Option<&[u8]>) -> Value {
    let status = |state: &str, message: &str| json!({"state":state,"message":message});
    let Some(bytes) = bytes else {
        return status(
            "missing",
            "没有找到用户配置。未创建配置文件时，Codex 可沿用默认设置。",
        );
    };
    if bytes.contains(&0) {
        return status("invalid", "配置含有空字节，可能没有写入完整。");
    }
    let Ok(text) = std::str::from_utf8(bytes) else {
        return status("invalid", "配置无法按 UTF-8 读取。请检查保存时使用的编码。");
    };
    let source = text.strip_prefix('\u{feff}').unwrap_or(text);
    match toml::from_str::<toml::Table>(source) {
        Ok(table) if table.is_empty() => {
            status("empty", "配置为空或只有注释。若是主动清空，无需恢复。")
        }
        Ok(_) => status("valid", "TOML 语法正常。还需由 Codex 核对具体设置。"),
        Err(error) => {
            // TOML's error display may include configuration keys and credentials.
            let place = error
                .span()
                .and_then(|s| source.get(..s.start))
                .map_or_else(
                    || "文件末尾附近".into(),
                    |s| {
                        let row = s.bytes().filter(|&b| b == b'\n').count() + 1;
                        let column = s.rsplit('\n').next().unwrap_or_default().chars().count() + 1;
                        format!("第 {row} 行第 {column} 列")
                    },
                );
            status(
                "invalid",
                &format!("{place}的 TOML 语法有误。请检查引号、括号和路径中的反斜杠。"),
            )
        }
    }
}
fn counts(before: &toml::Table, bytes: &[u8]) -> Result<Value> {
    let after = parse(bytes)?;
    let added = after.keys().filter(|k| !before.contains_key(*k)).count();
    let removed = before.keys().filter(|k| !after.contains_key(*k)).count();
    let changed = before
        .iter()
        .filter(|(k, v)| after.get(*k).is_some_and(|new| new != *v))
        .count();
    Ok(json!({"added":added,"removed":removed,"changed":changed}))
}
fn remember(history: &mut History, current: &Image, now: i64, usage: f64) -> Result<bool> {
    let observed = current.modified() < usage && usage <= now as f64;
    let hash = current.hash();
    if let Some(index) = history.versions.iter().position(|v| v.hash == hash) {
        if index == 0 {
            let entry = &mut history.versions[0];
            let changed = observed && !entry.observed;
            entry.observed |= observed;
            return Ok(changed);
        }
        history.versions.remove(index);
    }
    let raw = pack(current.bytes.as_deref().context("找不到配置")?);
    history.versions.insert(
        0,
        Version {
            id: token()?,
            at: now,
            hash,
            raw,
            observed,
        },
    );
    history.versions.truncate(3);
    Ok(true)
}

pub struct Config {
    home: PathBuf,
    path: PathBuf,
    vault: Vault,
}
impl Config {
    pub fn new(home: &Path, profile: &Path) -> Self {
        Self {
            home: home.into(),
            path: home.join("config.toml"),
            vault: Vault::new(home, profile),
        }
    }
    fn current(&self) -> Result<Image> {
        if let Err(err) = storage::local(&self.home) {
            if err
                .downcast_ref::<std::io::Error>()
                .is_some_and(|e| e.kind() == std::io::ErrorKind::NotFound)
            {
                return Ok(Image::default());
            }
            return Err(err);
        }
        storage::read(&self.path, LIMIT, false)
    }
    pub fn run(
        &self,
        op: &str,
        request: &Value,
        now: i64,
        usage: f64,
        running: fn() -> Result<bool>,
    ) -> Value {
        public(self.action(op, request, now, usage, running))
    }
    fn action(
        &self,
        op: &str,
        request: &Value,
        now: i64,
        usage: f64,
        running: fn() -> Result<bool>,
    ) -> Result<Value> {
        let (stored, mut history) = self.vault.open()?;
        if op == "poll" && !history.enabled {
            return Ok(Value::Null);
        }
        let revision = text(request, "revision");
        if !matches!(op, "inspect" | "poll") {
            ensure!(request["confirm"] == true, Issue("该操作需要确认。"));
        }
        if op == "disable" && history.enabled && revision == stored.token() {
            history.enabled = false;
            self.vault.save(&history, &stored)?;
            return Ok(json!({"state":"stopped","enabled":false}));
        }
        let current = match self.current() {
            Ok(image) => image,
            Err(error) if matches!(op, "inspect" | "poll") && history.enabled => {
                return Ok(
                    json!({"state":"unavailable","enabled":true,"revision":stored.token(),"message":reason(&error)}),
                );
            }
            Err(error) => return Err(error),
        };
        let raw = current.bytes.as_deref();
        let mut status = analyse(raw);
        let settled = now as f64 - current.modified() >= SETTLE;
        let file_token = current.token();
        let token = digest(&format!("{file_token}:{}", stored.hash()));
        if !matches!(op, "inspect" | "poll") {
            ensure!(revision == token, CONFLICT);
        }
        if matches!(op, "enable" | "disable" | "poll") {
            let mut changed = op != "poll";
            if changed {
                history.enabled = op == "enable";
            }
            if history.enabled && settled && status["state"] == "valid" {
                changed |= remember(&mut history, &current, now, usage)?;
            }
            if changed {
                ensure!(current == self.current()?, CONFLICT);
                self.vault.save(&history, &stored)?;
                return self.action("inspect", &Value::Null, now, 0., running);
            }
        }
        let undo = history
            .undo
            .as_ref()
            .filter(|v| raw.is_some() && v.expected.as_ref() == Some(&file_token));
        if matches!(op, "restore" | "undo") {
            let target = if op == "restore" {
                let item = history
                    .versions
                    .iter()
                    .find(|v| v.id == text(request, "selection") && v.hash != current.hash())
                    .context(Issue("请选择另一份可用的备份。"))?;
                let bytes = item.unpack()?;
                ensure!(
                    analyse(Some(&bytes))["state"] == "valid",
                    Issue("备份未通过复核，请选择其他版本。")
                );
                Some(bytes)
            } else {
                undo.context(CONFLICT)?.unpack()?
            };
            ensure!(
                !running().context(Issue("无法确认 Codex 已退出，请稍后重试。"))?,
                Issue("请先退出 Codex 桌面版和命令行，再确认恢复或撤销。")
            );
            if op == "restore" {
                self.restore(&current, target.as_deref(), &stored, &mut history, now)?;
            } else {
                storage::write(&self.path, target.as_deref(), &current, LIMIT)?;
                history.undo = None;
                self.vault
                    .save(&history, &stored)
                    .context(Issue("已撤销恢复，请重新检查本机备份记录。"))?;
            }
            return self.action("inspect", &Value::Null, now, 0., running);
        }
        ensure!(
            matches!(op, "inspect" | "poll"),
            Issue("无法识别本次操作。")
        );
        let comparable = if matches!(text(&status, "state"), "valid" | "empty") {
            Some(parse(raw.unwrap_or_default())?)
        } else {
            None
        };
        let mut versions = vec![];
        let hash = current.hash();
        for item in &history.versions {
            let mut view =
                json!({"id":item.id,"at":item.at,"same":item.hash==hash,"observed":item.observed});
            if let Some(before) = &comparable {
                view["changes"] = counts(before, &item.unpack()?)?;
            }
            versions.push(view);
        }
        status["revision"] = json!(token);
        status["enabled"] = json!(history.enabled);
        status["settled"] = json!(settled);
        status["versions"] = json!(versions);
        status["undo"] = json!(undo.is_some());
        status["undoAt"] = json!(undo.map(|v| v.at));
        status["undoRemoves"] = json!(undo.is_some_and(|v| v.raw.is_none()));
        Ok(status)
    }
    fn restore(
        &self,
        current: &Image,
        bytes: Option<&[u8]>,
        stored: &Image,
        history: &mut History,
        now: i64,
    ) -> Result<()> {
        // Do not grant undo permission until the replacement is verified on disk.
        let prior = history.undo.replace(Undo {
            expected: None,
            at: now,
            raw: current.bytes.as_deref().map(pack),
        });
        let saved = self.vault.save(history, stored)?;
        let written = match storage::write(&self.path, bytes, current, LIMIT) {
            Ok(image) => image,
            Err(error) => {
                if self.current().is_ok_and(|img| img == *current) {
                    history.undo = prior;
                    self.vault.save(history, &saved)?;
                }
                return Err(error);
            }
        };
        history.undo.as_mut().context("缺少安全副本")?.expected = Some(written.token());
        self.vault.save(history, &saved).context(Issue(
            "配置已恢复，但无法确认撤销记录。请重新检查文件和备份状态。",
        ))?;
        Ok(())
    }
}
