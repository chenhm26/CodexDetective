//! Each check gets a fresh Codex index, rollout, application profile and WebView store.
use super::{assets, now};
use anyhow::{Result, ensure};
use chrono::{SecondsFormat, Utc};
use codex_detective::{
    files::{Paths, normal},
    history::History,
    key,
    live::Monitor,
    preferences::{Preferences, Settings},
    query,
    records::Records,
};
use rusqlite::{Connection, params};
use serde_json::json;
use std::fs;

const CONFIG: &str =
    "[mcp_servers.sample]\r\nenabled = true  # 按原样保留\r\ncommand = 'synthetic-only'\r\n";

pub fn verify_diagnostics(paths: &Paths) -> Result<()> {
    #[cfg(target_os = "linux")]
    {
        let preview = codex_detective::health::protection::run(
            &paths.home,
            "compact",
            "inspect",
            &serde_json::Value::Null,
        );
        let stored: serde_json::Value =
            serde_json::from_slice(&fs::read(paths.home.join("hooks.json"))?)?;
        ensure!(
            preview["state"] == "installed"
                && stored["unrelated"] == "preserve"
                && stored["hooks"]["PostCompact"][0]["hooks"][0]["command"] == preview["command"],
            "迁移旧版压缩保护时没有保留其他设置"
        );
    }
    ensure!(
        fs::read(paths.home.join("config.toml"))? == CONFIG.as_bytes(),
        "服务恢复后配置字节不一致"
    );
    let config = codex_detective::health::config::Config::new(&paths.home, &paths.profile);
    let state = config.run(
        "inspect",
        &serde_json::Value::Null,
        now() as i64,
        0.,
        || Ok(true),
    );
    ensure!(
        state["enabled"] == false && state["versions"][0]["same"] == true,
        "停止备份后未保留已加密的模拟版本"
    );
    Ok(())
}

pub struct Fixture {
    root: tempfile::TempDir,
    pub paths: Paths,
}
impl Fixture {
    pub fn new() -> Result<Self> {
        let root = tempfile::Builder::new()
            .prefix("detective-check-")
            .tempdir()?;
        let base = normal(&root.path().canonicalize()?);
        let paths = Paths::new(base.join("codex"), base.join("profile"))?;
        let sessions = paths.home.join("sessions");
        fs::create_dir_all(&sessions)?;
        #[cfg(target_os = "linux")]
        fs::write(paths.home.join("hooks.json"),json!({"unrelated":"preserve","hooks":{
            "PostCompact":[{"matcher":"^auto$","hooks":[{"type":"command","timeout":8,
                "statusMessage":"Codex 侦探姬 · 自动压缩检查",
                "command":"/usr/bin/python3 -E -s -B /usr/share/codex-detective/tokki.py --detective-compact"
            }]}]
        }}).to_string())?;
        let path = sessions.join("rollout-selfcheck.jsonl");
        let config = paths.home.join("config.toml");
        fs::write(&config, CONFIG)?;
        fs::File::options()
            .write(true)
            .open(config)?
            .set_modified(std::time::SystemTime::now() - std::time::Duration::from_secs(90))?;
        let project = base.join("验收项目");
        fs::create_dir_all(project.join(".git"))?;
        let now = Utc::now();
        let at = |sec| {
            (now - chrono::Duration::seconds(sec)).to_rfc3339_opts(SecondsFormat::Millis, true)
        };
        let rows = [
            json!({"timestamp":at(19),"type":"event_msg","payload":{"type":"task_started","turn_id":"one"}}),
            json!({"timestamp":at(18),"type":"turn_context","payload":{"turn_id":"one","model":"selfcheck-model"}}),
            json!({"timestamp":at(2),"type":"token_usage_record","payload":{"thread_id":"check","turn_id":"one",
                "model":"selfcheck-model","response_id":"selfcheck-response","usage":{"input_tokens":8000,
                "cached_input_tokens":200,"output_tokens":6000},"turn_token_usage":{"output_tokens":6000}}}),
        ];
        let raw = rows.iter().map(|v| format!("{v}\n")).collect::<String>();
        fs::write(&path, raw)?;
        let db = Connection::open(paths.home.join("state_5.sqlite"))?;
        db.execute_batch("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived,model_provider,cwd)")?;
        db.execute(
            "INSERT INTO threads VALUES('check','窗口验收','selfcheck-model',?,?,0,'openai',?)",
            params![
                path.to_string_lossy(),
                now.timestamp(),
                project.to_string_lossy()
            ],
        )?;
        Ok(Self { root, paths })
    }

    pub fn verify(&self) -> Result<()> {
        assets::verify()?;
        let paths = &self.paths;
        let before = fs::read(paths.home.join("sessions/rollout-selfcheck.jsonl"))?;
        let mut history = History::default();
        let stamp = now();
        history.sync(paths, stamp)?;
        let mut monitor = Monitor::new(paths);
        let data = monitor.read(paths, &history.snapshot, 1, stamp, None)?;
        let activity = monitor.activity();
        ensure!(
            activity.busy
                && activity.last_output > 0.
                && activity.folders.len() == 1
                && activity.folders[0].path.ends_with("验收项目"),
            "本机诊断没有取得会话工作目录和输出时间"
        );
        ensure!(
            data["rows"][0]["model"] == "selfcheck-model" && data["rows"][0]["rate"] == 100.,
            "实时速率与模拟计数不一致"
        );
        let thread = monitor
            .thread(&key("check"))
            .ok_or_else(|| anyhow::anyhow!("验收会话缺失"))?;
        let records = Records::load(paths, thread, &monitor.reports)?;
        ensure!(
            records.view(Some(1), false)?["rows"][0]["response"] == "selfcheck-response",
            "请求明细不可用"
        );
        ensure!(
            records.export(&self.root.path().join("records.csv"), false)? == 1,
            "导出记录不完整"
        );
        for name in [
            "calls",
            "models",
            "performance",
            "projects",
            "daily",
            "weeks",
            "months",
            "quota",
        ] {
            let view = query::read(paths, &history.snapshot, &format!("view={name}"), stamp)?;
            ensure!(
                view["ready"] == true && view["error"] == false,
                "历史视图不可用 {name}"
            );
        }
        let mut prefs = Preferences::load(&paths.profile);
        let mut v = json!(Settings::default());
        v["miniSize"] = json!("standard");
        v["shareActivity"] = json!(false);
        prefs.update(v)?;
        ensure!(
            Preferences::load(&paths.profile).settings.share_activity == Some(false),
            "偏好未保存"
        );
        ensure!(
            before == fs::read(paths.home.join("sessions/rollout-selfcheck.jsonl"))?,
            "模拟文件意外更改"
        );
        Ok(())
    }
}

pub fn append_quota(paths: &Paths) -> Result<()> {
    use std::io::Write;
    let now = Utc::now();
    let event = json!({"timestamp":now.to_rfc3339_opts(SecondsFormat::Millis, true),
        "type":"event_msg","payload":{"type":"token_count","rate_limits":{"limit_id":"codex",
            "plan_type":"pro","secondary":{"used_percent":23,"window_minutes":10080,"resets_at":now.timestamp()+403200}}}});
    let mut file = fs::OpenOptions::new()
        .append(true)
        .open(paths.home.join("sessions/rollout-selfcheck.jsonl"))?;
    writeln!(file, "{event}")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn recent_output_keeps_an_open_session_visible_after_the_index_stops_updating() -> Result<()> {
        let fixture = Fixture::new()?;
        let paths = &fixture.paths;
        let at = now();
        let db = Connection::open(paths.home.join("state_5.sqlite"))?;
        db.execute("UPDATE threads SET updated_at=?", [at - 3590.])?;
        let mut monitor = Monitor::new(paths);
        let first = monitor.read(paths, &Default::default(), 1, at, None)?;
        assert_eq!(first["rows"][0]["rate"], 100.);
        let after = monitor.read(paths, &Default::default(), 1, at + 20., None)?;
        assert_eq!(after["rows"][0]["rate"], 100., "lost a live turn");
        assert_eq!(after["rows"][0]["active"], true);
        let idle = monitor.read(paths, &Default::default(), 1, at + 3700., None)?;
        assert_eq!(idle["rows"], json!([]));
        Ok(())
    }

    #[test]
    fn stale_index_after_restart_uses_real_output_and_respects_archiving() -> Result<()> {
        let fixture = Fixture::new()?;
        let paths = &fixture.paths;
        let at = now();
        let db = Connection::open(paths.home.join("state_5.sqlite"))?;
        db.execute("UPDATE threads SET updated_at=?", [at - 7200.])?;
        let mut history = History::default();
        history.sync(paths, at)?;
        let mut monitor = Monitor::new(paths);
        for hours in [1, 24] {
            let data = monitor.read(paths, &history.snapshot, hours, at, None)?;
            assert_eq!(data["rows"][0]["active"], true, "{hours}h");
            assert_eq!(data["rows"][0]["rate"], 100.);
        }
        db.execute("UPDATE threads SET archived=1", [])?;
        let archived = monitor.read(paths, &history.snapshot, 1, at, None)?;
        assert_eq!(archived["rows"], json!([]));
        Ok(())
    }

    #[test]
    fn completed_turn_overrides_a_stale_history_snapshot() -> Result<()> {
        let fixture = Fixture::new()?;
        let paths = &fixture.paths;
        let at = now();
        let db = Connection::open(paths.home.join("state_5.sqlite"))?;
        db.execute("UPDATE threads SET updated_at=?", [at - 7200.])?;
        let mut history = History::default();
        history.sync(paths, at)?;
        let mut monitor = Monitor::new(paths);
        let first = monitor.read(paths, &history.snapshot, 1, at, None)?;
        assert_eq!(first["rows"][0]["active"], true);

        let mut file = fs::OpenOptions::new()
            .append(true)
            .open(paths.home.join("sessions/rollout-selfcheck.jsonl"))?;
        let done = json!({"timestamp":Utc::now().to_rfc3339(),"type":"event_msg",
            "payload":{"type":"task_complete","turn_id":"one"}});
        writeln!(file, "{done}")?;
        let hourly = monitor.read(paths, &history.snapshot, 1, at + 1., None)?;
        assert_eq!(hourly["rows"], json!([]));
        let daily = monitor.read(paths, &history.snapshot, 24, at + 1., None)?;
        assert_eq!(daily["rows"][0]["finished"], true);
        assert_eq!(daily["rows"][0]["active"], false);
        Ok(())
    }

    #[test]
    fn local_usage_survives_a_missing_and_then_late_quota_report() -> Result<()> {
        let fixture = Fixture::new()?;
        let p = &fixture.paths;
        let mut history = History::default();
        for received in [false, true] {
            if received {
                append_quota(p)?;
            }
            let stamp = now();
            history.sync(p, stamp)?;
            for name in ["months", "weeks", "quota", "months_export", "weeks_export"] {
                let view = query::read(p, &history.snapshot, &format!("view={name}"), stamp)?;
                let report = if name == "quota" {
                    &view["quota"]["report"]
                } else {
                    &view["report"]
                };
                if received {
                    assert_eq!(report["windows"][0]["used"], 23., "{name}: {report}");
                } else {
                    assert!(report.is_null(), "{name}: {report}");
                }
                if name.starts_with("months") {
                    assert_eq!(view["items"][0]["tokens"], 6000);
                }
            }
        }
        Ok(())
    }
    #[test]
    fn stopping_a_first_scan_rolls_back_and_next_start_reads_each_record_once() -> Result<()> {
        let fixture = Fixture::new()?;
        let p = &fixture.paths;
        let mut history = History::default();
        let mut stages = Vec::new();
        let result = history.sync_while(p, now(), |progress| {
            stages.push(progress);
            progress != [1, 1]
        });
        ensure!(result.is_err() && stages[0] == [0, 1] && stages.last() == Some(&[1, 1]));
        let count = || {
            Connection::open(p.db())?
                .query_row("SELECT count(*) FROM batches", [], |r| r.get::<_, usize>(0))
        };
        assert_eq!(count()?, 0);
        history.sync(p, now())?;
        history.sync(p, now())?;
        assert_eq!(count()?, 1);
        Ok(())
    }
}
