//! Non-interactive hook commands consume one bounded event and never initialize a WebView.
use super::storage;
use crate::{
    digest,
    files::{Paths, open_regular},
    session::text,
};
use anyhow::{Result, ensure};
use regex::Regex;
use rusqlite::{Connection, TransactionBehavior, params};
use serde_json::{Value, json};
use std::{
    io::{self, Read, Write},
    path::Path,
    sync::LazyLock,
    time::Duration,
};
const MAX: u64 = 1024 * 1024;
static LAUNCH: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
    r"(?i)\b(?:playwright(?:\.cmd)?\s+(?:test|open|codegen|screenshot|pdf|run-server)|",
    r#"playwright-cli\s+(?:open|launch)|(?:chromium|chrome|msedge)(?:\.exe)?["']?\s+--|"#,
    r"chromium\s*\.\s*(?:launch|launch_server|launchServer|launch_persistent_context|launchPersistentContext)\s*\()"
)).unwrap()
});

fn browser(event: &Value, check: impl FnOnce() -> bool) -> Value {
    if event["hook_event_name"] != "PreToolUse"
        || event["tool_name"] != "Bash"
        || !LAUNCH.is_match(text(&event["tool_input"], "command"))
        || check()
    {
        return json!({});
    }
    json!({"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny",
        "permissionDecisionReason":"侦探姬未确认 Windows 本机账户未锁定且验证失败为零。请暂停浏览器测试，勿重试。"}})
}
fn safe() -> bool {
    #[cfg(windows)]
    {
        crate::account::safe(&crate::account::read(None))
    }
    #[cfg(not(windows))]
    {
        false
    }
}

// Python's previous hook hashed an ASCII-escaped JSON array with a space after its comma.
fn turn_key(session: &str, turn: &str) -> String {
    use std::fmt::Write as _;
    let pair = format!("[{}, {}]", json!(session), json!(turn));
    let mut ascii = String::new();
    for c in pair.encode_utf16() {
        if c >= 127 {
            write!(ascii, "\\u{c:04x}").unwrap();
        } else {
            ascii.push(c as u8 as char);
        }
    }
    digest(&ascii)
}
fn compact_key(event: &Value) -> Option<String> {
    if event["hook_event_name"] != "PostCompact" || event["trigger"] != "auto" {
        return None;
    }
    let session = text(event, "session_id");
    let turn = text(event, "turn_id");
    if [session, turn]
        .iter()
        .all(|v| (1..=256).contains(&v.chars().count()))
    {
        Some(turn_key(session, turn))
    } else {
        None
    }
}
fn compact(folder: &Path, key: &str, now: i64) -> Result<Value> {
    storage::local(folder)?;
    let name = "automatic-compaction.sqlite";
    for suffix in ["", "-journal", "-wal", "-shm"] {
        let file = folder.join(format!("{name}{suffix}"));
        match file.symlink_metadata() {
            Ok(_) => {
                open_regular(&file)?;
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    let mut db = Connection::open(folder.join(name))?;
    db.busy_timeout(Duration::from_secs(1))?;
    db.execute_batch("PRAGMA trusted_schema=OFF;")?;
    let txn = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    txn.execute(
        "CREATE TABLE IF NOT EXISTS recent (turn TEXT, at INTEGER)",
        [],
    )?;
    txn.execute(
        "DELETE FROM recent WHERE at<? OR at>?",
        params![now - 600, now],
    )?;
    txn.execute("INSERT INTO recent VALUES (?,?)", params![key, now])?;
    let count: i64 = txn.query_row("SELECT count(*) FROM recent WHERE turn=?", [key], |r| {
        r.get(0)
    })?;
    if count >= 3 {
        txn.execute("DELETE FROM recent WHERE turn=?", [key])?;
    }
    txn.commit()?;
    Ok(if count >= 3 {
        json!({"continue":false,"stopReason":"侦探姬已停止本轮。10 分钟内自动压缩 3 次，请核对进度后再继续。"})
    } else {
        json!({})
    })
}

pub fn run(flag: &str) -> Result<()> {
    let mut bytes = Vec::new();
    io::stdin().lock().take(MAX + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= MAX, "检查事件过大");
    let event: Value = serde_json::from_slice(&bytes)?;
    ensure!(event.is_object(), "检查事件格式不对");
    let result = match flag {
        "--detective-browser" => browser(&event, safe),
        "--detective-compact" => match compact_key(&event) {
            Some(key) => compact(
                &Paths::local()?.profile,
                &key,
                chrono::Utc::now().timestamp(),
            )?,
            None => json!({}),
        },
        _ => anyhow::bail!("无法识别检查项目"),
    };
    let mut out = io::stdout().lock();
    writeln!(out, "{result}")?;
    out.flush()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unrelated_actions_do_not_request_account_status() {
        let mut event = json!({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"git status"}});
        assert_eq!(browser(&event, || panic!()), json!({}));
        for command in [
            "npx playwright test",
            "chrome.exe --headless",
            "playwright.chromium.launch()",
            "playwright-cli launch",
        ] {
            event["tool_input"]["command"] = json!(command);
            assert_eq!(
                browser(&event, || false)["hookSpecificOutput"]["permissionDecision"],
                "deny"
            );
            assert_eq!(browser(&event, || true), json!({}));
        }
    }
    #[test]
    fn counter_matches_legacy_keys_and_never_keeps_event_contents() -> Result<()> {
        let folder = tempfile::tempdir()?;
        let path = folder.path().canonicalize()?;
        let event = json!({"hook_event_name":"PostCompact","trigger":"auto","session_id":"中文😄","turn_id":"t1"});
        let key = compact_key(&event).unwrap();
        assert_eq!(
            key,
            "36a97ca95d8989f8e07f91216b6680e79cf58452c591d137764c77e52fb4324f"
        );
        for (id, at) in [
            (&key, 0),
            (&key, 620),
            (&turn_key("other", "turn"), 630),
            (&key, 640),
        ] {
            assert_eq!(compact(&path, id, at)?, json!({}));
        }
        assert_eq!(compact(&path, &key, 650)?["continue"], false);
        assert_eq!(compact(&path, &key, 655)?, json!({}));
        let file = path.join("automatic-compaction.sqlite");
        assert!(!String::from_utf8_lossy(&std::fs::read(&file)?).contains("中文"));
        std::fs::hard_link(&file, path.join("copy"))?;
        assert!(compact(&path, &key, 660).is_err());
        Ok(())
    }
}
