//! Only pre-defined, user-confirmed changes to global Codex files.
mod hooks;
mod rules;
mod services;
#[cfg(test)]
mod tests;
use super::{
    Issue, reason,
    storage::{self, CONFLICT, LIMIT},
};
use crate::session::text;
use anyhow::{Result, ensure};
use serde_json::{Value, json};
use std::path::Path;

pub fn run(home: &Path, topic: &str, op: &str, request: &Value) -> Value {
    let guidance = matches!(topic, "rules" | "encoding");
    apply(home, topic, op, request).unwrap_or_else(|e| {
        let mut error = json!({"error":reason(&e)});
        if guidance {
            error["state"] = json!("blocked");
        }
        error
    })
}
fn apply(home: &Path, topic: &str, op: &str, request: &Value) -> Result<Value> {
    storage::local(home)?;
    if op != "inspect" {
        ensure!(
            matches!(op, "apply" | "undo") && request["confirm"] == true,
            Issue("该操作需要确认。")
        );
    }
    let revision = text(request, "revision");
    if matches!(topic, "rules" | "encoding") {
        return rules::edit(home, topic, op, revision);
    }
    let file = match topic {
        "mcp" => "config.toml",
        "compact" | "browser" => "hooks.json",
        _ => anyhow::bail!(Issue("未知检查项目。")),
    };
    let path = home.join(file);
    let saved = storage::read(&path, LIMIT, false)?;
    let raw = saved.bytes.as_deref();
    let token = saved.token();
    let mut preview = json!({"file":file,"revision":token});
    ensure!(op == "inspect" || revision == token, CONFLICT);
    let updated = if topic == "mcp" {
        let original = raw.unwrap_or_default();
        let items = services::items(original)?;
        if op == "inspect" {
            preview["items"] = json!(items);
            return Ok(preview);
        }
        let choice = items
            .iter()
            .find(|item| item.selection == request["selection"])
            .ok_or(CONFLICT)?;
        ensure!(choice.paused == (op == "undo"), CONFLICT);
        Some(choice.update(original)?)
    } else {
        let edit = hooks::plan(raw, topic, op == "apply")?;
        if op == "inspect" {
            preview["state"] = json!(if let Some(command) = edit.previous {
                preview["previousCommand"] = json!(command);
                "legacy"
            } else if edit.installed {
                "installed"
            } else {
                "available"
            });
            preview["command"] = json!(edit.command);
            preview["create"] = json!(raw.is_none());
            preview["delete"] = json!(edit.data.is_none());
            return Ok(preview);
        }
        ensure!(
            edit.previous.is_some() || edit.installed == (op == "undo"),
            CONFLICT
        );
        edit.data
    };
    storage::write(&path, updated.as_deref(), &saved, LIMIT)?;
    apply(home, topic, "inspect", &Value::Null)
}
