//! 只使用 Codex 已配对目录。活动时间决定是否显示会话，绝不换算为输出。
mod activity;
mod events;
pub mod ssh;
mod store;

use crate::{
    digest,
    evidence::Reports,
    files::{Paths, Version, open_regular, read_only},
    history::{Catalog, Snapshot},
    index::{self, Thread, columns},
    live::row,
    peaks::Window,
};
use anyhow::Result;
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
};

struct Entry {
    host: String,
    thread: Thread,
    activity: f64,
    ledger: Vec<events::Event>,
    stamp: Sha256,
}

fn catalog(home: &Path, now: f64, details: bool) -> Result<Vec<Entry>> {
    let path = home.join("sqlite/codex.db");
    if !path.try_exists()? {
        return Ok(vec![]);
    }
    open_regular(&path)?;
    let db = read_only(&path)?;
    let names = columns(&db, "local_thread_catalog")?;
    if names.is_empty() || columns(&db, "local_thread_catalog_hosts")?.is_empty() {
        return Ok(vec![]);
    }
    let index = home.join("state_5.sqlite");
    let mut seen = HashSet::new();
    if index.try_exists()? {
        let data = read_only(&index)?;
        for id in data
            .prepare("SELECT id FROM threads WHERE typeof(id)='text'")?
            .query_map([], |r| r.get::<_, String>(0))?
        {
            seen.insert(id?);
        }
    }
    let model = if names.contains("model_provider") {
        "local_thread_catalog.model_provider"
    } else {
        "NULL"
    };
    let mut items = Vec::new();
    let mut lookup = HashMap::new();
    let mut stmt = db.prepare(&format!(
        "SELECT host_id,host_kind,thread_id,display_title,source_updated_at,{model}
        FROM local_thread_catalog JOIN local_thread_catalog_hosts USING(host_id)
        WHERE host_kind IN ('local','remote-control') AND coalesce(missing_candidate,0)=0
        ORDER BY host_kind='local' DESC,source_updated_at DESC,host_id"
    ))?;
    let mut rows = stmt.query([])?;
    while let Some(raw) = rows.next()? {
        let string = |i| raw.get::<_, String>(i).unwrap_or_default();
        let id = string(2);
        if id.is_empty() || seen.contains(&id) {
            continue;
        }
        if string(1) == "local" {
            seen.insert(id);
            continue;
        }
        let host = string(0);
        let updated = raw.get::<_, f64>(4).unwrap_or(f64::NAN);
        if host.is_empty() || !(0. ..=now + 60.).contains(&updated) {
            continue;
        }
        let label = string(3);
        let name = if label.is_empty() || label == id.chars().take(8).collect::<String>() {
            "未命名会话".into()
        } else {
            label.chars().take(100).collect()
        };
        let provider = string(5);
        seen.insert(id.clone());
        lookup.insert(id.clone(), items.len());
        let thread = Thread {
            id,
            name,
            model: String::new(),
            path: PathBuf::new(),
            route: index::recorded_route(&provider),
            provider,
            updated,
            created: updated,
            cwd: String::new(),
            scope: None,
            account: None,
        };
        items.push(Entry {
            thread,
            host,
            activity: 0.,
            ledger: vec![],
            stamp: Sha256::new(),
        });
    }
    if items.is_empty() || !details {
        return Ok(items);
    }
    let columns_present = |table: &str, required: &[&str]| -> Result<bool> {
        let fields = columns(&db, table)?;
        Ok(required.iter().all(|name| fields.contains(*name)))
    };
    if columns_present(
        "thread_timeline_ledger",
        &["host_id", "thread_id", "payload_json"],
    )? {
        let mut stmt=db.prepare("SELECT host_id,thread_id,payload_json FROM thread_timeline_ledger
            JOIN local_thread_catalog_hosts USING(host_id) WHERE host_kind='remote-control' AND length(payload_json)<65536
            AND (instr(payload_json,'token_usage_record') OR instr(payload_json,'thread/tokenUsage/updated')
               OR instr(payload_json,'token_count') OR instr(payload_json,'task_started')
               OR instr(payload_json,'task_complete') OR instr(payload_json,'turn_aborted') OR instr(payload_json,'turn_context'))")?;
        let mut ledger = stmt.query([])?;
        while let Some(row) = ledger.next()? {
            let Ok(id) = row.get_ref(1)?.as_str() else {
                continue;
            };
            if let Some(&n) = lookup.get(id)
                && row.get_ref(0)?.as_str().ok() == Some(items[n].host.as_str())
                && let Ok(raw) = row.get_ref(2)?.as_bytes()
                && let Some(event) = events::parse(raw, id)
            {
                let entry = &mut items[n];
                entry.stamp.update((raw.len() as u32).to_le_bytes());
                entry.stamp.update(raw);
                entry.ledger.push(event);
            }
        }
    }
    if columns_present("active_chat_turns", &["thread_id", "observed_at_ms"])? {
        let mut query=db.prepare("SELECT thread_id,max(observed_at_ms)/1000.0 FROM active_chat_turns WHERE typeof(observed_at_ms) IN ('integer','real')
                   AND observed_at_ms BETWEEN ? AND ? GROUP BY thread_id")?;
        let mut rows = query.query(params![(now - 86400.) * 1000., now * 1000.])?;
        while let Some(row) = rows.next()? {
            if let Ok(id) = row.get_ref(0)?.as_str()
                && let Some(&n) = lookup.get(id)
            {
                items[n].activity = row.get(1)?;
            }
        }
    }
    Ok(items)
}

#[derive(PartialEq)]
struct Source {
    host: String,
    ledger: [u8; 32],
    files: Vec<(PathBuf, Version)>,
    since: Option<f64>,
}

struct Cached {
    source: Source,
    reading: events::Reading,
    at: f64,
}

#[derive(Default, Clone)]
pub struct Paired {
    pub devices: HashMap<String, String>,
    pub missing: HashMap<String, f64>,
    pub files: HashMap<String, Vec<PathBuf>>,
    pub states: HashMap<String, String>,
    pub summary: Option<Value>,
    pub owners: HashMap<String, String>,
    pub projects: crate::history::ProjectMap,
    pub gap: f64,
}

#[derive(Default)]
pub struct Remote {
    logs: Catalog,
    last_scan: f64,
    readings: HashMap<String, Cached>,
    pub paired: std::sync::Arc<Paired>,
    pub activity: activity::Activity,
}

impl Remote {
    pub fn invalidate(&mut self) {
        self.readings.clear();
    }
    fn sources(&mut self, paths: &Paths, now: f64) -> Result<Vec<Entry>> {
        let mut entries = catalog(&paths.home, now, true)?;
        if entries.is_empty() {
            self.readings.clear();
            return Ok(entries);
        }
        if now - self.last_scan >= 10.
            || self.last_scan > now
            || entries
                .iter()
                .any(|e| !self.readings.contains_key(&e.thread.id))
        {
            self.logs = Catalog::default();
            self.logs.refresh(&paths.home.join("sessions"), now)?;
            self.last_scan = now;
        }
        let exists: HashSet<_> = entries.iter().map(|e| e.thread.id.clone()).collect();
        self.readings.retain(|id, _| exists.contains(id));
        if let Some(latest) = self.activity.times(&exists, now) {
            for entry in &mut entries {
                if let Some(at) = latest.get(&entry.thread.id) {
                    entry.activity = entry.activity.max(*at);
                }
            }
        }
        Ok(entries)
    }

    fn update(
        &mut self,
        paths: &Paths,
        entry: &mut Entry,
        now: f64,
        since: Option<f64>,
    ) -> Result<bool> {
        let id = &entry.thread.id;
        let mut files = Vec::new();
        for raw in self.logs.paths(id) {
            if let Ok(log) = paths.rollout(raw, false)
                && let Ok((_, stamp)) = open_regular(&log)
            {
                files.push((log, stamp));
            }
        }
        if self.paired.current(id, &entry.host)
            && let Some(known) = self.paired.files.get(id)
        {
            for file in known {
                if since.is_none() && !Paired::recent(file, now - 60.) {
                    continue;
                }
                let (.., stamp) = open_regular(file)?;
                files.push((file.clone(), stamp));
            }
        }
        let source = Source {
            host: entry.host.clone(),
            ledger: entry.stamp.clone().finalize().into(),
            files,
            since,
        };
        if self
            .readings
            .get(id)
            .is_some_and(|r| r.source == source && r.at <= now && now < r.reading.next)
        {
            return Ok(false);
        }
        for (path, version) in &source.files {
            let (file, actual) = open_regular(path)?;
            anyhow::ensure!(actual.appended_to(version), "配对记录已更新");
            events::log(
                file,
                version.len,
                since.unwrap_or(now - 60.),
                id,
                &mut entry.ledger,
            )?;
        }
        let reading = events::replay(id, std::mem::take(&mut entry.ledger), now, since)?;
        self.readings.insert(
            id.clone(),
            Cached {
                source,
                reading,
                at: now,
            },
        );
        Ok(true)
    }

    pub fn sync(
        &mut self,
        paths: &Paths,
        db: &Connection,
        now: f64,
        since: f64,
        snapshot: &mut Snapshot,
    ) -> Result<f64> {
        let mut first = f64::INFINITY;
        let mut entries = self.sources(paths, now)?;
        for entry in &mut entries {
            let k = entry.thread.key();
            let device = device(&entry.host);
            snapshot.labels.insert(
                k.clone(),
                json!({"key":k,"name":entry.thread.name,"device":device,
              "origin":"remote-control","finished":null}),
            );
            if entry.thread.route.0 == "custom" {
                snapshot.custom.insert(k, entry.thread.provider.clone());
            }
            match self.update(paths, entry, now, Some(since)) {
                Ok(true) => {
                    let cache = self
                        .readings
                        .get_mut(&entry.thread.id)
                        .expect("已读取远程记录");
                    let calls = std::mem::take(&mut cache.reading.session.calls);
                    if !calls.is_empty() {
                        first = first.min(store::save(db, &entry.thread, &device, &calls)?);
                    }
                }
                Ok(false) => {}
                Err(e) => {
                    eprintln!("无法读取配对记录 {e}");
                    snapshot.skipped.push(now);
                }
            }
        }
        snapshot.paired_projects.clone_from(&self.paired.projects);
        Ok(first)
    }

    pub fn live(&mut self, paths: &Paths, now: f64, hours: u8) -> Result<Vec<(Value, Window)>> {
        let mut items = Vec::new();
        let empty = Reports::default();
        for mut entry in self.sources(paths, now)? {
            self.update(paths, &mut entry, now, None)?;
            let mut t = entry.thread;
            let reading = &self.readings[&t.id].reading;
            let activity = entry.activity.max(reading.activity);
            let s = &reading.session;
            let unmeasured = s.calls.is_empty();
            if unmeasured && activity.max(t.updated) < now - 3600. * f64::from(hours) {
                continue;
            }
            t.model = s.selected().into();
            let recent = s.calls[s.calls.len().saturating_sub(30)..]
                .iter()
                .map(|c| empty.lookup(c, true).item(c))
                .collect::<Vec<_>>();
            let mut item = row(s, &t, &recent, now);
            item["origin"] = json!("remote-control");
            item["device"] = json!(device(&entry.host));
            item["catalogAt"] = json!(t.updated);
            item["probeAllowed"] = json!(false);
            item["supportsHistory"] = json!(true);
            if self.paired.current(&t.id, &entry.host)
                && let Some(state) = self.paired.states.get(&t.id)
            {
                item["sshState"] = json!(state);
            }
            if activity > 0. {
                item["activityAt"] = json!(activity);
            }
            if reading.counter {
                item["counterSource"] = json!("token_count");
            }
            if unmeasured {
                item["minute_tokens"] = Value::Null;
                item["rate"] = Value::Null;
                item["reported"] = json!("—");
                item["status"] = json!("无计数");
                item["finished"] = if s.finished() {
                    json!(true)
                } else {
                    Value::Null
                };
                item["active"] = json!(
                    !s.finished() && activity > 0. && (now - 3600. ..=now).contains(&activity)
                );
            }
            items.push((item, Window::measure(s, &empty, now)));
        }
        Ok(items)
    }
}

pub fn device(host: &str) -> String {
    format!("远程 {}", digest(host)[..4].to_uppercase())
}
