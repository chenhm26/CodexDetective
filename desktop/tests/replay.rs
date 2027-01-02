//! Non-GUI migration check, fed only the temporary fixtures in compare.py.
use anyhow::{Context, Result};
use codex_detective::{
    files::{Cursor, Paths},
    history::History,
    key,
    live::Monitor,
    preferences::Preferences,
    pricing, query,
    session::Session,
};
use serde_json::{Value, json};
use std::{io::BufRead, path::Path};

fn main() -> Result<()> {
    for line in std::io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line?)?;
        let now = input["now"].as_f64().context("now")?;
        if let Some(data) = input.get("bulletin") {
            let feed = codex_detective::online::forecast::Feed::decode(
                &serde_json::to_vec(data)?,
                now as i64,
            );
            let result = feed.ok().map(|f| f.view(now as i64, &input["account"]));
            println!("{}", json!(result));
            continue;
        }
        let path = Path::new(input["path"].as_str().context("path")?);
        if let Some(topic) = input["protection"].as_str() {
            anyhow::ensure!(path.join("synthetic-only").is_file(), "缺少验收目录标志");
            let result = codex_detective::health::protection::run(
                &path.join("codex"),
                topic,
                "inspect",
                &Value::Null,
            );
            println!("{result}");
            continue;
        }
        if let Some(op) = input["backup"].as_str() {
            anyhow::ensure!(
                path.join("synthetic-only").is_file() && matches!(op, "inspect" | "poll"),
                "仅支持模拟备份读取"
            );
            let config = codex_detective::health::config::Config::new(
                &path.join("codex"),
                &path.join("profile"),
            );
            println!(
                "{}",
                config.run(op, &Value::Null, now as i64, 0., || Ok(true))
            );
            continue;
        }
        if let Some(queries) = input["queries"].as_array() {
            anyhow::ensure!(path.join("synthetic-only").is_file(), "缺少验收目录标志");
            let paths = Paths::new(path.join("codex"), path.join("profile"))?;
            let mut history = History::default();
            history.sync(&paths, now)?;
            history.sync(&paths, now)?;
            for params in queries {
                let item = query::read(
                    &paths,
                    &history.snapshot,
                    params.as_str().context("筛选条件")?,
                    now,
                )?;
                println!("{item}");
            }
            if let Some(settings) = input.get("save") {
                let mut prefs = Preferences::load(&paths.profile);
                println!("{}", json!(prefs.settings));
                prefs.update(settings.clone())?;
                let mut monitor = Monitor::new(&paths);
                let mut view = monitor.read(&paths, &history.snapshot, 1, now, None)?;
                view.as_object_mut().unwrap().remove("revision");
                println!("{view}");
                let thread = monitor.thread(&key("thread-000")).context("模拟记录缺失")?;
                let records =
                    codex_detective::records::Records::load(&paths, thread, &monitor.reports)?;
                let mut page = records.view(Some(1), false)?;
                page.as_object_mut().unwrap().remove("snapshot");
                println!("{page}");
                records.export(&path.join("out.csv"), false)?;
            }
            continue;
        }
        let mut session = Session::new(input["thread"].as_str().context("thread")?);
        Cursor::default().read(path, &mut session, None)?;
        let mut out = session.state(now, now);
        out["batches"] = json!(
            session
                .calls
                .iter()
                .map(|c| json!({
                    "uid":c.uid(&key(&session.thread),"openai"),"rate":c.rate,"output":c.output,
                    "price":pricing::price(c),"selected":c.selected,"requested":c.requested
                }))
                .collect::<Vec<_>>()
        );
        println!("{out}");
    }
    Ok(())
}
