//! Only count threads and classify fixed diagnostic signatures. Never return log text.
use super::*;
use crate::files;
use regex::Regex;
use rusqlite::{Connection, params};
use std::{
    sync::LazyLock,
    time::{Duration, Instant},
};
fn reader(folder: &Path, name: &str) -> Result<Connection> {
    storage::local(folder)?;
    let path = folder.join(name);
    files::open_regular(&path)?;
    for suffix in ["-shm", "-wal", "-journal"] {
        let file = folder.join(format!("{name}{suffix}"));
        match file.symlink_metadata() {
            Ok(_) => {
                files::open_regular(&file)?;
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    let db = files::read_only(&path)?;
    db.busy_timeout(Duration::from_millis(150))?;
    let until = Instant::now() + Duration::from_millis(300);
    db.progress_handler(5000, Some(move || Instant::now() >= until));
    Ok(db)
}
fn counts(folder: &Path) -> Result<(i64, i64)> {
    let db = reader(folder, "state_5.sqlite")?;
    Ok(db.query_row(
        "SELECT count(*), count(CASE WHEN archived=0 THEN 1 END) FROM threads",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?)
}
pub(super) fn history(home: &Path, settings: &toml::Table) -> Value {
    let current = settings
        .get("sqlite_home")
        .and_then(toml::Value::as_str)
        .map(Path::new)
        .unwrap_or(home);
    let current = files::normal(current);
    if !storage::candidate(&current) {
        return unavailable("存储位置待确认", vec![]);
    }
    let mut active = None;
    let mut other = false;
    let mut lines = vec![];
    let mut seen = std::collections::HashSet::new();
    let child = home.join("sqlite");
    for (label, path) in [
        ("当前目录", current.as_path()),
        ("默认目录", home),
        ("sqlite 子目录", child.as_path()),
    ] {
        if !seen.insert(path) {
            continue;
        }
        let n = match counts(path) {
            Ok((total, n)) => {
                lines.push(format!("{label} · {n} 条未归档，{} 条已归档", total - n));
                n
            }
            Err(e) if missing(&e) => {
                lines.push(format!("{label} · 未找到索引"));
                0
            }
            Err(_) => {
                lines.push(format!("{label} · 索引无法读取"));
                continue;
            }
        };
        if path == current {
            active = Some(n);
        } else {
            other |= n > 0;
        }
    }
    match active {
        Some(0) if other => finding("其他目录仍有会话", lines, true),
        Some(n) => finding(format!("{n} 条未归档"), lines, false),
        None => unavailable("索引不可读", lines),
    }
}

static PRIVATE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)tool[_ ](?:call|output)|sse event|response_item|prompt[:=]").unwrap()
});
static LOGIN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"CreateProcessWithLogonW failed:\s*(1326|1909|1907)\b").unwrap());
static SETUP: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)helper_sandbox_lock_failed|sandbox setup required|sandbox setup failed")
        .unwrap()
});
static CONNECTION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)stream disconnected|websocket (?:connection )?(?:failed|timed out|closed)|reconnecting\W+\d/5").unwrap()
});

pub(super) fn logs(home: &Path, now: i64) -> Result<(Value, Value)> {
    let db = reader(home, "logs_2.sqlite")?;
    let mut q = db.prepare(
        "SELECT substr(target,1,128),substr(feedback_log_body,1,512) FROM logs
        WHERE id>(SELECT coalesce(max(id),0)-8000 FROM logs)
        AND ts BETWEEN ? AND ? AND
        (target LIKE '%sandbox%' OR target LIKE 'codex_core::client%'
        OR target LIKE 'codex_api::transport%' OR target LIKE 'codex_core::session%'
        OR target LIKE 'codex_app_server%')
        ORDER BY id DESC LIMIT 800",
    )?;
    let mut rows = q.query(params![now - 600, now + 2])?;
    let mut errors = vec![];
    let mut disconnects = 0;
    while let Some(row) = rows.next()? {
        let (Ok(target), Ok(body)) = (row.get_ref(0)?.as_str(), row.get_ref(1)?.as_str()) else {
            continue;
        };
        if PRIVATE.is_match(body) {
            continue;
        }
        let code = if let Some(code) = LOGIN.captures(body) {
            match &code[1] {
                "1326" => ("1326", "登录验证失败"),
                "1909" => ("1909", "所指账户被锁定"),
                _ => ("1907", "需要更新密码"),
            }
        } else if target.contains("sandbox") && SETUP.is_match(body) {
            ("初始化", "重复安装或初始化失败")
        } else {
            if CONNECTION.is_match(body) {
                disconnects += 1;
            }
            continue;
        };
        if let Some((_, n)) = errors.iter_mut().find(|(key, _)| key == &code) {
            *n += 1;
        } else {
            errors.push((code, 1));
        }
    }
    let failure = errors
        .iter()
        .any(|((code, _), n)| *code != "初始化" || *n >= 3);
    let lines = errors
        .into_iter()
        .map(|((code, label), n)| format!("{code} · {label} · {n} 次"))
        .collect();
    let sandbox = finding(
        if failure {
            "启动异常"
        } else {
            "未见连续失败"
        },
        lines,
        failure,
    );
    let network = finding(
        if disconnects > 0 {
            format!("断线或重试 {disconnects} 次")
        } else {
            "未见连续断线".into()
        },
        vec![format!("近 10 分钟 · {disconnects} 条连接异常记录")],
        disconnects >= 3,
    );
    Ok((network, sandbox))
}

fn rollouts(folder: &Path, limit: usize) -> Result<String> {
    let volume = storage::local(folder)?;
    let mut count = 0;
    let mut latest = None;
    let mut seen = 0;
    let mut pending = vec![(folder.to_owned(), 0)];
    'outer: while let Some((path, depth)) = pending.pop() {
        if storage::local(&path)? != volume {
            continue;
        }
        for entry in fs::read_dir(path)? {
            seen += 1;
            if seen >= limit {
                break 'outer;
            }
            let entry = entry?;
            let name = entry.file_name();
            let name = name.to_string_lossy();
            let meta = entry.metadata()?;
            if !storage::ordinary(&meta) {
                continue;
            }
            if meta.is_dir() && depth < 3 && name.bytes().all(|c| c.is_ascii_digit()) {
                pending.push((entry.path(), depth + 1));
            } else if meta.is_file()
                && name.starts_with("rollout-")
                && (name.ends_with(".jsonl") || name.ends_with(".jsonl.zst"))
            {
                count += 1;
                latest = latest.max(Some(meta.modified()?));
            }
        }
    }
    let prefix = if seen >= limit { "至少 " } else { "" };
    let stamp = latest
        .map(|at| {
            chrono::DateTime::<chrono::Local>::from(at)
                .format(" · 最近写入 %Y-%m-%d %H:%M")
                .to_string()
        })
        .unwrap_or_default();
    Ok(format!("{prefix}{count} 份记录{stamp}"))
}
pub fn find(home: &Path) -> Value {
    let mut lines = vec![];
    for (key, label) in [("sessions", "会话"), ("archived_sessions", "归档")] {
        let summary = match rollouts(&home.join(key), 12000) {
            Ok(s) => s,
            Err(e) if missing(&e) => "未找到".into(),
            Err(_) => "无法读取".into(),
        };
        lines.push(format!("{label}目录 · {summary}"));
    }
    json!({"lines":lines})
}
