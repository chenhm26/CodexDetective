//! 定时采样和主窗口、悬浮窗共用同一份会话状态。
use crate::{
    digest,
    evidence::{Reports, nonempty},
    files::{Cursor, Paths},
    history::Snapshot,
    index::{self, Route, Thread},
    meters,
    peaks::{Peaks, Window},
    session::{Session, text},
};
use anyhow::{Result, ensure};
use serde_json::{Value, json};
use std::collections::HashMap;

struct Stream {
    cursor: Cursor,
    session: Session,
    thread: Thread,
    recent: Vec<Value>,
}
impl Stream {
    fn new(thread: &Thread) -> Self {
        Self {
            cursor: Cursor::default(),
            session: Session::new(&thread.id),
            thread: thread.clone(),
            recent: vec![],
        }
    }
    fn update(&mut self, paths: &Paths, thread: Thread, now: f64, reports: &Reports) -> Result<()> {
        let log = paths.rollout(&thread.path, false)?;
        self.thread = thread;
        let changed = self.cursor.read(&log, &mut self.session, Some(now))?;
        self.session.trim_live(now);
        let recent = &self.session.calls[self.session.calls.len().saturating_sub(30)..];
        if changed || self.recent.len() != recent.len() || !reports.changes.is_empty() {
            self.recent = recent
                .iter()
                .map(|c| reports.lookup(c, true).item(c))
                .collect();
        }
        Ok(())
    }

    fn row(&self, full: &Snapshot, now: f64) -> Value {
        let mut thread = self.thread.clone();
        if thread.route.0 != "custom" && full.custom.contains_key(&thread.key()) {
            thread.route = Route("custom", "saved");
        }
        let mut result = row(&self.session, &thread, &self.recent, now);
        if let Some(turn) = full.replay.get(text(&result, "key")) {
            self.session.complete(&self.cursor, turn, &mut result);
        }
        result
    }
}

pub fn row(session: &Session, thread: &Thread, recent: &[Value], now: f64) -> Value {
    let mut item = if let Some(c) = session.latest() {
        let mut item = recent.last().cloned().unwrap_or_else(|| json!({}));
        if c.counter.is_some() {
            item["counterSource"] = json!("token_count");
        }
        item
    } else {
        json!({"requested":"—","reported":"待回报","status":"待回报","at":null,"batch":null,"source":""})
    };
    let other = json!({"key":thread.key(),"name":thread.name,"model":nonempty(&thread.model,"—"),
        "route":thread.route.0,"routeEvidence":thread.route.1,"probeAllowed":thread.route==Route("default","index"),
        "project":thread.project(),"recent":recent});
    for source in [other, session.state(now, thread.updated)] {
        if let (Value::Object(out), Value::Object(data)) = (&mut item, source) {
            out.extend(data);
        }
    }
    item
}

pub struct Monitor {
    pub pending: bool,
    pub remote: crate::remote::Remote,
    streams: HashMap<String, Stream>,
    pub reports: Reports,
    peaks: Peaks,
    views: HashMap<u8, Value>,
    sequence: u64,
}

impl Monitor {
    pub fn calendar(&self) -> std::sync::Arc<crate::peaks::periods::Calendar> {
        self.peaks.periods.snapshot()
    }

    pub fn new(paths: &Paths) -> Self {
        Self {
            pending: false,
            streams: HashMap::new(),
            reports: Reports::default(),
            remote: crate::remote::Remote::default(),
            peaks: Peaks::new(&paths.profile),
            views: HashMap::new(),
            sequence: 0,
        }
    }

    pub fn thread(&self, key: &str) -> Option<&Thread> {
        self.streams.get(key).map(|s| &s.thread)
    }

    // Diagnostics only need local activity, never titles, command lines or transcripts.
    pub fn activity(&self) -> crate::health::Activity {
        use crate::{
            files::normal,
            health::{Activity, Workspace},
        };
        let mut out = Activity::default();
        let mut recent = self.streams.values().collect::<Vec<_>>();
        recent.sort_by(|a, b| {
            b.thread
                .updated
                .total_cmp(&a.thread.updated)
                .then_with(|| a.thread.id.cmp(&b.thread.id))
        });
        for stream in recent {
            let active = !stream.session.finished();
            out.busy |= active;
            out.last_output = out.last_output.max(stream.session.last_output());
            if stream.thread.cwd.is_empty() {
                continue;
            }
            let path = normal(std::path::Path::new(&stream.thread.cwd));
            if let Some(folder) = out.folders.iter_mut().find(|w| w.path == path) {
                folder.count += 1;
                folder.active += usize::from(active);
            } else if out.folders.len() < 8 {
                out.folders.push(Workspace {
                    path,
                    count: 1,
                    active: usize::from(active),
                });
            }
        }
        out
    }

    pub fn read(
        &mut self,
        paths: &Paths,
        full: &Snapshot,
        hours: u8,
        now: f64,
        base: Option<&str>,
    ) -> Result<Value> {
        ensure!(matches!(hours, 1 | 24), "会话时间范围无效");
        let since = (now - 3600. * f64::from(hours)).floor();
        // Codex can keep appending output without updating the thread index. The
        // live cursor covers the hour boundary, the history scan covers restarts.
        let continuing: Vec<_> = self
            .streams
            .values()
            .filter(|s| s.thread.updated < since && s.session.continuing(now))
            .map(|s| s.thread.id.as_str())
            .chain(full.continuing.iter().map(String::as_str))
            .collect();
        let (threads, mut skipped) = index::threads_including(&paths.home, since, &continuing)?;
        if !self.pending {
            skipped += self.reports.refresh(paths, now);
        }
        let mut rows = Vec::with_capacity(threads.len());
        let mut current = HashMap::new();
        let mut windows = HashMap::new();
        let mut older = Vec::new();
        for t in threads {
            if !t.path.extension().is_some_and(|ext| ext == "jsonl") {
                continue;
            }
            let key = t.key();
            let mut stream = self.streams.remove(&key).unwrap_or_else(|| Stream::new(&t));
            if stream.update(paths, t, now, &self.reports).is_err() {
                skipped += 1;
                continue;
            }
            let live =
                stream.thread.updated >= (now - 3600.).floor() || stream.session.continuing(now);
            if !live && stream.thread.updated < since {
                continue;
            }
            if stream.session.invalid > 0 {
                skipped += 1;
            }
            if live && !stream.session.finished() {
                windows.insert(
                    key.clone(),
                    Window::measure(&stream.session, &self.reports, now),
                );
            }
            let mut last = stream.row(full, now);
            if self.pending {
                for batch in last["recent"].as_array_mut().into_iter().flatten() {
                    if batch["status"] == "未采集" {
                        batch["reported"] = json!("核对中");
                        batch["status"] = json!("核对中");
                    }
                }
                if last["status"] == "未采集" {
                    last["reported"] = json!("核对中");
                    last["status"] = json!("核对中");
                }
            }
            if live {
                rows.push(last);
            } else {
                older.push(last);
            }
            current.insert(key, stream);
        }
        self.streams = current;
        self.reports.changes.clear();
        let local_live = rows.len();
        let remote = self.remote.live(paths, now, hours);
        let unavailable = remote.is_err();
        match remote {
            Ok(entries) => {
                for (item, window) in entries {
                    windows.insert(text(&item, "key").to_string(), window);
                    rows.push(item);
                }
            }
            Err(e) => eprintln!("配对目录暂时不可用 {e}"),
        }
        // Older local rows may display existing highs, but cannot set a new record.
        let live_count = rows.len();
        rows.extend(older);
        let peaks = self.peaks.observe(&mut rows, live_count, windows, now);
        rows[local_live..].rotate_left(live_count - local_live);
        let (meter, meters) = if full.error {
            (Value::Null, vec![])
        } else {
            meters::live(&full.report, now)
        };
        self.sequence = self.sequence.wrapping_add(1);
        let rev = &digest(&format!("{now:?}-{}-{hours}", self.sequence))[..32];
        let mut view = json!({"time":now,"revision":rev,"meter":meter,"meters":meters,
            "capturing":self.reports.active,"skipped":skipped,"peaks":peaks,
            "alerts":if full.error{&[][..]}else{&full.alerts[..]}});
        view["rows"] = Value::Array(rows);
        if unavailable {
            view["remoteUnavailable"] = json!(true);
        }
        if let Some(ssh) = &self.remote.paired.summary {
            view["ssh"] = ssh.clone();
        }
        let result = if let Some(old) = self.views.get(&hours)
            && base == old["revision"].as_str()
        {
            delta(old, &view)
        } else {
            view.clone()
        };
        self.views.insert(hours, view);
        Ok(result)
    }
}

fn delta(previous: &Value, current: &Value) -> Value {
    let prior: HashMap<_, _> = previous["rows"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|r| (text(r, "key"), r))
        .collect();
    let mut order = Vec::new();
    let mut changes = Vec::new();
    for row in current["rows"].as_array().into_iter().flatten() {
        let key = text(row, "key");
        order.push(key);
        let old = prior.get(key);
        if old.is_some_and(|r| *r == row) {
            continue;
        }
        let mut change = row.clone();
        if let Some(old) = old
            && let Some(xs) = old["recent"].as_array()
            && let Some(ys) = change["recent"].as_array_mut()
            && let Some(n) = (1..=xs.len().min(ys.len()))
                .rev()
                .find(|n| xs[xs.len() - n..] == ys[..*n])
        {
            ys.drain(..n);
            change["keepRecent"] = json!(n);
        }
        changes.push(change);
    }
    let mut data = serde_json::Map::new();
    if let Some(view) = current.as_object() {
        data.extend(
            view.iter()
                .filter(|(k, _)| *k != "rows")
                .map(|(k, v)| (k.clone(), v.clone())),
        );
    }
    data.insert("base".into(), previous["revision"].clone());
    data.insert("order".into(), json!(order));
    data.insert("rows".into(), Value::Array(changes));
    Value::Object(data)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn delta_only_reuses_a_complete_suffix() {
        let old = json!({"revision":"a","rows":[{"key":"A","recent":[1,2,3]},{"key":"B","recent":[4,5]}]});
        let new = json!({"revision":"b","rows":[{"key":"B","recent":[4,5]},{"key":"A","recent":[2,3,4]}]});
        assert_eq!(
            delta(&old, &new),
            json!({"revision":"b","base":"a","order":["B","A"],"rows":[{"key":"A","keepRecent":2,"recent":[4]}]})
        );
    }
    #[test]
    fn a_format_change_after_a_valid_batch_marks_both_views_and_the_saved_day() -> Result<()> {
        use crate::{db, files, history::History};
        use std::{fs, io::Write};

        let dir = tempfile::tempdir()?;
        let home = files::normal(&dir.path().canonicalize()?);
        let paths = Paths::new(home.clone(), home.join("profile"))?;
        fs::create_dir(home.join("sessions"))?;
        let log = home.join("sessions/s.jsonl");
        let now = 1767268805.;
        let index = rusqlite::Connection::open(home.join("state_5.sqlite"))?;
        index.execute_batch("CREATE TABLE threads(id,rollout_path,updated_at,archived)")?;
        index.execute(
            "INSERT INTO threads VALUES('a',?,?,0)",
            rusqlite::params![log.to_string_lossy(), now],
        )?;
        let row = r#"{"timestamp":"2026-01-01T12:00:00Z","type":"token_usage_record","payload":{"thread_id":"a","response_id":"one","usage":{"output_tokens":12}}}"#;
        fs::write(&log, format!("{row}\n"))?;
        let mut history = History::default();
        let mut monitor = Monitor::new(&paths);
        history.sync(&paths, now)?;
        let mut file = fs::OpenOptions::new().append(true).open(&log)?;
        writeln!(
            file,
            "{}",
            row.replace("token_usage_record", "token_usage_record_v2")
        )?;
        drop(file);
        history.sync(&paths, now)?;
        let live = monitor.read(&paths, &history.snapshot, 1, now, None)?;
        assert_eq!(live["skipped"], 1);
        assert_eq!(live["rows"][0]["minute_tokens"], 12);
        assert_eq!(history.snapshot.skipped, [now]);
        let db = db::reader(&paths.db())?;
        assert_eq!(
            db::one(&db, "SELECT partial FROM usage_days", [])?,
            json!({"partial":1})
        );
        files::save(&log, format!("{row}\n").as_bytes())?;
        history.sync(&paths, now)?;
        let live = monitor.read(&paths, &history.snapshot, 1, now, None)?;
        assert_eq!(live["skipped"], 0);
        assert_eq!(
            db::one(&db, "SELECT partial FROM usage_days", [])?,
            json!({"partial":0})
        );
        assert_eq!(
            db::one(&db, "SELECT tokens FROM batches", [])?,
            json!({"tokens":12})
        );
        Ok(())
    }

    #[test]
    fn no_index_never_creates_a_codex_directory() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let paths = Paths::new(dir.path().join("never-created"), dir.path().join("profile"))?;
        let mut monitor = Monitor::new(&paths);
        let data = monitor.read(&paths, &Snapshot::default(), 1, 123., None)?;
        assert_eq!(
            (data["rows"].clone(), paths.home.exists()),
            (json!([]), false)
        );
        Ok(())
    }
}
