use super::*;
use crate::{files::normal, health::Workspace};
use rusqlite::{Connection, params};
use std::path::PathBuf;

fn fixture() -> Result<(tempfile::TempDir, PathBuf)> {
    let temp = tempfile::tempdir()?;
    let root = normal(&temp.path().canonicalize()?);
    Ok((temp, root))
}
fn activity(path: &Path) -> Activity {
    Activity {
        folders: vec![Workspace {
            path: path.to_owned(),
            count: 2,
            active: 1,
        }],
        busy: true,
        last_output: 1.,
    }
}
fn index(path: &Path, count: i64) -> Result<()> {
    fs::create_dir_all(path)?;
    let db = Connection::open(path.join("state_5.sqlite"))?;
    db.execute_batch("CREATE TABLE threads(id TEXT,archived INTEGER);INSERT INTO threads VALUES ('private-title',1);")?;
    for id in 0..count {
        db.execute("INSERT INTO threads VALUES (?,0)", [id])?;
    }
    Ok(())
}
#[test]
fn counts_alternate_indexes_without_opening_titles_or_creating_databases() -> Result<()> {
    let (_temp, home) = fixture()?;
    let mut config = toml::Table::new();
    assert_eq!(database::history(&home, &config)["risk"], false);
    assert_eq!(fs::read_dir(&home)?.count(), 0);
    let other = home.join("sqlite");
    index(&home, 0)?;
    index(&other, 5)?;
    let path = other.join("state_5.sqlite");
    let before = fs::read(&path)?;
    let status = database::history(&home, &config);
    assert_eq!(status["risk"], true);
    assert!(status.to_string().contains("5 条未归档"));
    assert!(!status.to_string().contains("private-title"));
    assert_eq!(fs::read(path)?, before);
    config.insert(
        "sqlite_home".into(),
        toml::Value::String(other.to_string_lossy().to_string()),
    );
    assert_eq!(database::history(&home, &config)["risk"], false);
    fs::write(home.join("state_5.sqlite"), "not a database")?;
    let bad = database::history(&home, &toml::Table::new());
    assert_eq!(bad["unavailable"], true);
    assert_eq!(bad["risk"], false);
    Ok(())
}
#[test]
fn log_classifier_excludes_conversation_and_expires_old_signatures() -> Result<()> {
    let (_temp, home) = fixture()?;
    let db = Connection::open(home.join("logs_2.sqlite"))?;
    db.execute(
        "CREATE TABLE logs(id INTEGER PRIMARY KEY,ts INTEGER,target TEXT,feedback_log_body TEXT)",
        [],
    )?;
    for (target, body) in [
        (
            "codex_api::sse::responses",
            "SSE event: stream disconnected private",
        ),
        (
            "codex_core::client",
            "tool output: CreateProcessWithLogonW failed: 1909",
        ),
        (
            "codex_core::client",
            "websocket connection failed, token=private",
        ),
        ("codex_core::client", "stream disconnected"),
        (
            "codex_core::session",
            "stream disconnected before completion",
        ),
        (
            "codex_windows_sandbox::setup",
            "CreateProcessWithLogonW failed: 1909",
        ),
    ] {
        db.execute(
            "INSERT INTO logs(ts,target,feedback_log_body) VALUES(1000,?,?)",
            params![target, body],
        )?;
    }
    drop(db);
    let (net, sandbox) = database::logs(&home, 1020)?;
    assert_eq!(net["summary"], "断线或重试 3 次");
    assert_eq!(net["risk"], true);
    assert!(sandbox.to_string().contains("1909 · 所指账户被锁定 · 1 次"));
    assert!(!net.to_string().contains("private"));
    let (net, sandbox) = database::logs(&home, 2000)?;
    assert_eq!(
        (net["risk"] == true, sandbox["risk"] == true),
        (false, false)
    );
    Ok(())
}
#[test]
fn manual_search_counts_only_rollout_filenames_without_reading_them() -> Result<()> {
    let (_temp, home) = fixture()?;
    let date = home.join("sessions/2026/12/30");
    fs::create_dir_all(&date)?;
    fs::write(date.join("rollout-one.jsonl.zst"), "private")?;
    fs::write(date.join("other.jsonl"), "private")?;
    let status = find(&home);
    assert!(status["lines"][0].as_str().unwrap().contains("1 份记录"));
    assert!(!status.to_string().contains("private"));
    Ok(())
}
#[test]
fn project_rule_estimate_uses_override_and_never_exposes_contents() -> Result<()> {
    let (_temp, home) = fixture()?;
    let project = home.join("project");
    let sub = project.join("src");
    fs::create_dir_all(project.join(".git"))?;
    fs::create_dir_all(&sub)?;
    fs::write(project.join("AGENTS.md"), "private")?;
    fs::write(project.join("AGENTS.override.md"), "private-secret")?;
    fs::write(sub.join("AGENTS.md"), "private".repeat(13))?;
    fs::write(
        home.join("config.toml"),
        "project_doc_max_bytes=90\n[mcp_servers.demo]\nenv={token='private'}",
    )?;
    let result = inspect(
        &home,
        &activity(&sub),
        &mut processes::Watch::default(),
        1000,
        true,
    );
    assert_eq!(result["items"]["rules"]["risk"], true);
    assert!(result.to_string().contains("AGENTS.override.md"));
    assert!(!result.to_string().contains("private"));
    assert_eq!(result["projects"][0]["selection"], selection(&sub));
    assert_eq!(result["items"]["network"]["unavailable"], true);
    Ok(())
}
#[test]
fn missing_managed_worktrees_and_index_locks_are_distinguished() -> Result<()> {
    let (_temp, home) = fixture()?;
    let path = home.join("worktrees/one/repo");
    let tree = || -> Result<Value> {
        Ok(projects::inspect(&home, &activity(&path), &toml::Table::new())?.1)
    };
    assert_eq!(tree()?["risk"], true);
    fs::create_dir_all(&path)?;
    fs::write(path.join(".git"), "gitdir: ../../meta")?;
    assert_eq!(tree()?["risk"], true);
    let meta = home.join("worktrees/meta");
    fs::create_dir(&meta)?;
    fs::write(meta.join("index.lock"), "")?;
    let data = tree()?;
    assert_eq!(data["risk"], false);
    for label in ["2 个会话", "1 个未结束", "索引锁"] {
        assert!(data.to_string().contains(label), "{data}");
    }
    Ok(())
}
