//! Run the actual paired reader against a synthetic home, using local pipes and no SSH.
use super::*;
use crate::{db, process, remote::Remote};
use anyhow::ensure;
use chrono::{DateTime, Utc};
use rusqlite::{Connection, params};
use serde_json::Value;
use std::fs;
const ID: &str = "12345678-1111-2222-3333-555555555551";
fn exchange(channel: &mut channel::Channel, value: Value, now: f64) -> Result<cache::Page> {
    ensure!(channel.send(value), "模拟管道未能写入");
    loop {
        if let Some(value) = channel
            .poll()
            .map_err(|state| anyhow::anyhow!("远端模拟读取器 {state}"))?
        {
            return cache::Page::parse(value, &[ID.to_owned()], now);
        }
        thread::sleep(Duration::from_millis(20));
    }
}
#[test]
fn remote_reader_to_gauge_history_and_cursor_without_a_network_or_a_user_profile() -> Result<()> {
    let root = tempfile::tempdir()?;
    let remote = root.path().join("peer");
    let now = Utc::now().timestamp();
    let stamp = DateTime::<Utc>::from_timestamp(now - 3, 0)
        .unwrap()
        .to_rfc3339();
    let home = root.path().join("local");
    fs::create_dir_all(remote.join("sessions"))?;
    fs::create_dir_all(home.join("sqlite"))?;
    fs::create_dir_all(home.join("sessions"))?;
    let path = remote.join(format!("sessions/rollout-2026-01-01T00-00-00-{ID}.jsonl"));
    let raw = format!(
        "{{\"timestamp\":\"{stamp}\",\"type\":\"token_usage_record\",\"payload\":{}}}\n",
        json!({"thread_id":ID,"turn_id":"t","response_id":"reply","model":"gpt-6.3-astra","secret":"canary","usage":{"output_tokens":72,"input_tokens":113,"cached_input_tokens":4}})
    );
    fs::write(&path, &raw)?;
    let db = Connection::open(remote.join("state_5.sqlite"))?;
    db.execute_batch("CREATE TABLE threads(id,rollout_path,creator_account_id,creator_user_id,archived,updated_at)")?;
    db.execute(
        "INSERT INTO threads VALUES (?,?,'account','user',0,?)",
        params![ID, path.to_str(), now],
    )?;
    drop(db);
    let db = Connection::open(home.join("sqlite/codex.db"))?;
    db.execute_batch("CREATE TABLE local_thread_catalog_hosts(host_id,host_kind);
  CREATE TABLE local_thread_catalog(host_id,thread_id,display_title,source_updated_at,missing_candidate,model_provider);
  INSERT INTO local_thread_catalog_hosts VALUES ('paired','remote-control');")?;
    db.execute(
        "INSERT INTO local_thread_catalog VALUES ('paired',?,'demo',?,0,'openai')",
        params![ID, now],
    )?;
    drop(db);
    let now = now as f64;
    let python = std::env::var_os("DETECTIVE_TEST_PYTHON")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| {
            if cfg!(windows) {
                let venv = Path::new(env!("CARGO_MANIFEST_DIR"))
                    .join(".tokki-build/venv/Scripts/python.exe");
                if venv.is_file() {
                    return venv;
                }
                "python.exe".into()
            } else {
                "python3".into()
            }
        });
    let mut cmd = process::command(python);
    cmd.current_dir(&remote).env("CODEX_HOME", &remote).args([
        "-IBu",
        "-c",
        "import sys,json;exec(json.loads(sys.stdin.buffer.readline()))",
    ]);
    let mut channel = channel::Channel::spawn(cmd)?;
    let page = exchange(&mut channel, json!([ID]), now)?;
    assert_eq!(page.state, "online");
    let dir = root.path().join("sync");
    let storage = Cache::choose(&dir, &dir)?;
    storage.apply("paired", &Default::default(), &page)?;
    storage.apply("paired", &Default::default(), &page)?;
    let saved = storage.positions("paired")?;
    assert_eq!(saved[ID].1, raw.len() as u64);
    let resumed = exchange(
        &mut channel,
        cache::request(&[ID.into()], saved.clone()),
        now,
    )?;
    assert_eq!(resumed.positions, saved);
    assert_eq!(resumed.owners, page.owners);
    drop(channel);
    let mut supervisor = Supervisor {
        state: "ready",
        cache: Some(storage),
        ..Default::default()
    };
    supervisor
        .plan
        .members
        .insert(ID.into(), ("paired".into(), now));
    supervisor.plan.targets.insert(
        "paired".into(),
        targets::Target {
            addresses: vec![],
            identity: None,
            windows: false,
            alias: false,
            port: 22,
        },
    );
    supervisor.reconcile();
    let transfer = supervisor.active.get_mut("paired").unwrap();
    transfer.owners = page.owners;
    transfer.state = "online";
    let paired = supervisor.view(now);
    let lines = fs::read_to_string(&paired.files[ID][0])?;
    assert_eq!(lines.lines().count(), 1);
    assert!(!lines.contains("canary") && !lines.contains("account"));
    let paths = Paths::new(home, root.path().join("profile"))?;
    let mut monitor = Remote {
        paired: Arc::new(paired),
        ..Default::default()
    };
    let live = monitor.live(&paths, now, 1)?;
    assert_eq!(live[0].0["minute_tokens"], 72);
    let history = db::writer(&paths.db())?;
    let mut snapshot = Snapshot {
        scope: Some(digest("account\0user")),
        ..Default::default()
    };
    monitor.sync(&paths, &history, now, now - 86400., &mut snapshot)?;
    monitor.paired.account(&mut snapshot);
    assert!(snapshot.remote_owners[&key(ID)]);
    let total: (i64, i64, i64) = history.query_row(
        "SELECT sum(tokens),sum(inputs),sum(cached) FROM paired_batches",
        [],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    assert_eq!(total, (72, 113, 4));
    assert_eq!(fs::read_to_string(path)?, raw);
    Ok(())
}
