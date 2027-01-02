//! Single history writer. A failed transaction also discards its in-memory cursors.
use crate::{
    db, digest,
    evidence::{Reports, nonempty},
    files::{Cursor, Paths, normal},
    index::{self, Route, Thread},
    meters::Meters,
    session::{Call, Session},
};
use anyhow::{Result, ensure};
use regex::Regex;
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
    sync::LazyLock,
};

pub type ProjectMap = HashMap<String, (String, String)>;

#[derive(Default, Clone)]
pub struct Snapshot {
    pub synced: f64,
    pub skipped: Vec<f64>,
    pub error: bool,
    pub progress: [usize; 2],
    pub labels: HashMap<String, Value>,
    pub replay: HashMap<String, crate::session::Replay>,
    pub continuing: Vec<String>,
    pub scope: Option<String>,
    pub owners: HashMap<String, String>,
    pub accounts: HashMap<String, String>,
    pub quota_check: Value,
    pub custom: HashMap<String, String>,
    pub remote_owners: HashMap<String, bool>,
    pub remote_gap: f64,
    pub report: Value,
    pub alerts: Vec<Value>,
    pub compared: Vec<Value>,
    pub paired_projects: ProjectMap,
}

impl Snapshot {
    pub fn session(&self, id: &str) -> Value {
        self.labels.get(id).cloned().unwrap_or_else(||json!({"key":id,"name":format!("历史会话 {}",id.chars().take(6).collect::<String>()),"finished":null}))
    }

    pub fn prepare_owners(&self, db: &Connection) -> Result<()> {
        db.execute("DELETE FROM quota_owners", [])?;
        let mut sql = db.prepare_cached("INSERT OR REPLACE INTO quota_owners VALUES(?,?)")?;
        for (k, v) in &self.remote_owners {
            sql.execute(params![k, v])?;
        }
        if let Some(scope) = &self.scope
            && self.owners.values().any(|s| s == scope)
        {
            for (k, owner) in &self.owners {
                if owner != scope {
                    sql.execute(params![k, false])?;
                }
            }
        }
        for k in self.custom.keys() {
            sql.execute(params![k, false])?;
        }
        Ok(())
    }
}

struct Segment {
    cursor: Cursor,
    session: Session,
    provenance: (String, Option<String>, bool),
}

impl Segment {
    fn new(t: &Thread) -> Self {
        Self {
            cursor: Cursor::default(),
            session: Session::new(&t.id),
            provenance: (t.provider.clone(), t.scope.clone(), t.route.0 == "custom"),
        }
    }
}

#[derive(Default)]
pub struct Catalog {
    scanned: f64,
    paths: HashMap<String, Vec<PathBuf>>,
}

impl Catalog {
    pub fn refresh(&mut self, root: &Path, now: f64) -> Result<()> {
        if (0. ..30.).contains(&(now - self.scanned)) && self.scanned != 0. {
            return Ok(());
        }
        let mut all = HashMap::new();
        if root.try_exists()? && root.symlink_metadata()?.is_dir() {
            scan(root, 3, &mut all)?;
        }
        for files in all.values_mut() {
            files.sort();
            files.dedup();
        }
        self.paths = all;
        self.scanned = now;
        Ok(())
    }
    pub fn paths(&self, id: &str) -> &[PathBuf] {
        self.paths.get(id).map(Vec::as_slice).unwrap_or_default()
    }
}

fn scan(root: &Path, depth: u8, all: &mut HashMap<String, Vec<PathBuf>>) -> Result<()> {
    static NAME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-([^_]+)(?:_.+)?\.jsonl(?:\.zst)?$")
            .unwrap()
    });
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        if depth > 0
            && kind.is_dir()
            && entry
                .file_name()
                .as_encoded_bytes()
                .iter()
                .all(u8::is_ascii_digit)
        {
            scan(&entry.path(), depth - 1, all)?;
        } else if depth == 0
            && kind.is_file()
            && let Some(name) = entry.file_name().to_str()
            && let Some(id) = NAME.captures(name)
        {
            let path = entry.path();
            all.entry(id[1].into())
                .or_default()
                .push(if name.ends_with(".zst") {
                    path.with_extension("")
                } else {
                    path
                });
        }
    }
    Ok(())
}

#[derive(Default)]
pub struct History {
    pub remote: crate::remote::Remote,
    pub reports: Reports,
    pub meters: Meters,
    pub quota: crate::quota::Reconcile,
    pub catalog: Catalog,
    segments: HashMap<(String, PathBuf), Segment>,
    receipts: HashMap<String, Vec<(String, f64)>>,
    last: f64,
    pub snapshot: Snapshot,
}

fn save_batch(conn: &Connection, c: &Call, uid: &str, key: &str, reports: &Reports) -> Result<()> {
    let evidence = reports.lookup(c, false);
    let category = evidence.category;
    conn.prepare_cached("INSERT INTO batches VALUES(?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(uid) DO UPDATE SET reported=excluded.reported,source=excluded.source,status=excluded.status,category=excluded.category
        WHERE excluded.session=batches.session AND excluded.category!='missing'
        AND (excluded.category!='unknown' OR batches.category IN ('missing','unknown'))
        AND (excluded.reported!=batches.reported OR excluded.source!=batches.source OR excluded.status!=batches.status)")?
        .execute(params![uid,key,c.at,nonempty(&c.selected,"—"),nonempty(&c.requested,"—"),evidence.reported,evidence.source,evidence.status,category,c.output,c.rate])?;
    if let Some(rate) = c.rate {
        conn.prepare_cached("UPDATE batches SET batch=? WHERE uid=? AND session=? AND at=? AND tokens=? AND batch IS NULL")?
            .execute(params![rate,uid,key,c.at,c.output])?;
    }
    if !c.effort.is_empty() {
        conn.prepare_cached("INSERT OR IGNORE INTO efforts VALUES(?,?)")?
            .execute(params![uid, c.effort])?;
    }
    if let Some(a) = c.counts {
        conn.prepare_cached("INSERT OR IGNORE INTO accounting VALUES(?,?,?,?)")?
            .execute(params![uid, a.inputs, a.cached, a.writes])?;
    }
    Ok(())
}

fn classify(conn: &Connection, threads: &mut [Thread], since: f64) -> Result<()> {
    conn.execute("DELETE FROM inferred_routes WHERE seen<?", [since])?;
    let mut get = conn.prepare_cached(
        "SELECT EXISTS(SELECT 1 FROM inferred_routes WHERE session=? AND indexed=?)",
    )?;
    let mut set=conn.prepare_cached("INSERT INTO inferred_routes VALUES(?,?,?) ON CONFLICT(session) DO UPDATE SET indexed=excluded.indexed,seen=excluded.seen WHERE seen<>excluded.seen OR indexed<>excluded.indexed")?;
    for t in threads {
        if !matches!(t.provider.as_str(), "" | "—" | "openai") {
            continue;
        }
        let known = t.provider == "openai";
        let k = t.key();
        if t.route.0 != "custom" && get.query_row(params![k, known], |r| r.get::<_, bool>(0))? {
            t.route = Route("custom", "saved");
        }
        if t.route.0 == "custom" {
            set.execute(params![k, known, t.updated])?;
        }
    }
    Ok(())
}

impl History {
    pub fn sync(&mut self, paths: &Paths, now: f64) -> Result<()> {
        self.sync_while(paths, now, |_| true)
    }
    pub fn sync_while(
        &mut self,
        paths: &Paths,
        now: f64,
        mut progress: impl FnMut([usize; 2]) -> bool,
    ) -> Result<()> {
        let mut db = db::writer(&paths.db())?;
        let result = self.sync_with(paths, &mut db, now, &mut progress);
        if let Err(e) = &result {
            eprintln!("历史更新未完成 {e}");
            self.snapshot.error = true;
            self.segments.clear();
            self.receipts.clear();
            self.remote.invalidate();
            self.meters = Meters::default();
            self.reports = Reports::default();
            self.last = 0.;
        }
        result
    }

    fn recheck(&self, conn: &Connection) -> Result<()> {
        if self.reports.changes.is_empty() {
            return Ok(());
        }
        let mut read = conn.prepare("SELECT requested FROM batches WHERE uid=?")?;
        let mut save = conn.prepare(
            "UPDATE batches SET reported=?,source=?,status=?,category=? WHERE uid=?
            AND (?!='unknown' OR category IN ('missing','unknown'))",
        )?;
        for receipt in &self.reports.changes {
            if let Some(entries) = self.receipts.get(receipt) {
                for (uid, _) in entries {
                    let mut rows = read.query([uid])?;
                    if let Some(row) = rows.next()? {
                        let requested: String = row.get(0)?;
                        let v = self.reports.compare(receipt, &requested, false);
                        if v.category != "missing" {
                            save.execute(params![
                                v.reported, v.source, v.status, v.category, uid, v.category
                            ])?;
                        }
                    }
                }
            }
        }
        Ok(())
    }

    fn sync_with(
        &mut self,
        paths: &Paths,
        db: &mut Connection,
        now: f64,
        progress: &mut impl FnMut([usize; 2]) -> bool,
    ) -> Result<()> {
        ensure!(now.is_finite() && now >= 0., "采样时刻无效");
        let since = db::midnight(now, 14)?;
        let initial = self.last == 0.;
        let earlier = if initial {
            (now - 63. * 86400.).max(0.)
        } else {
            since
        };
        let (mut threads, skipped) = index::threads(&paths.home, earlier)?;
        let count = threads.len();
        ensure!(progress([0, count]), "已停止历史更新");
        let mut snapshot = Snapshot {
            progress: [threads.len(); 2],
            skipped: vec![now; skipped],
            ..Default::default()
        };
        let skipped = self.reports.refresh(paths, now);
        snapshot.skipped.extend(std::iter::repeat_n(now, skipped));
        if let Err(e) = self.catalog.refresh(&paths.home.join("sessions"), now) {
            eprintln!("无法检查会话的其他片段 {e}");
            snapshot.skipped.push(now);
        }
        let conn = db.transaction()?;
        classify(&conn, &mut threads, since)?;
        if initial || db::midnight(self.last, 14)? != since {
            db::save_days(&conn, 0., since, &[], true)?;
            conn.execute("DELETE FROM batches WHERE at<?", [since])?;
            conn.execute("DELETE FROM paired_batches WHERE at<?", [since])?;
            self.receipts.retain(|_, items| {
                items.retain(|(_, at)| *at >= since);
                !items.is_empty()
            });
        }
        self.recheck(&conn)?;
        let mut retained = HashSet::new();
        let mut changed = if initial { since } else { f64::INFINITY };
        let mut older: Option<Connection> = None;
        if threads.iter().any(|t| {
            self.segments
                .get(&(t.id.clone(), normal(&t.path)))
                .is_some_and(|s| {
                    s.provenance != (t.provider.clone(), t.scope.clone(), t.route.0 == "custom")
                })
        }) {
            self.segments.clear();
            self.meters = Meters::default();
        }
        for (index, thread) in threads.into_iter().enumerate() {
            let mut keep = || progress([index, count]);
            ensure!(keep(), "已停止历史更新");
            let k = thread.key();
            let primary = normal(&thread.path);
            if thread.updated >= since {
                if let Some(scope) = &thread.scope {
                    snapshot.owners.insert(k.clone(), scope.clone());
                    if let Some(account) = &thread.account {
                        snapshot.accounts.insert(k.clone(), account.clone());
                    }
                }
                if thread.route.0 == "custom" {
                    snapshot.custom.insert(
                        k.clone(),
                        nonempty(&thread.provider, "configured").to_owned(),
                    );
                }
                snapshot.labels.insert(
                    k.clone(),
                    json!({"key":k,"name":thread.name,"finished":null}),
                );
            }
            let others = self
                .catalog
                .paths(&thread.id)
                .iter()
                .filter(|p| **p != primary && p.with_extension("jsonl.zst") != primary);
            for raw in others.chain(std::iter::once(&primary)) {
                let segment = (thread.id.clone(), raw.clone());
                let mut source = self
                    .segments
                    .remove(&segment)
                    .unwrap_or_else(|| Segment::new(&thread));
                let was_incomplete = source.session.invalid > 0;
                let read = paths.rollout(raw, true).and_then(|p| {
                    source
                        .cursor
                        .read_while(&p, &mut source.session, None, &mut keep)
                });
                if read.is_err() {
                    ensure!(keep(), "已停止历史更新");
                    if thread.updated >= since {
                        snapshot.skipped.push(thread.updated);
                    }
                    continue;
                }
                let s = &mut source.session;
                // A change in completeness matters even when no batch could be added.
                if was_incomplete != (s.invalid > 0) {
                    changed = changed.min(thread.updated);
                }
                if s.invalid > 0 {
                    snapshot.skipped.push(thread.updated);
                }
                for (at, limits) in s.limits.drain(..) {
                    if at >= since {
                        self.meters.observe(&thread, at, &limits);
                    }
                }
                for c in s.superseded.drain(..) {
                    changed = changed.min(c.at);
                    conn.execute(
                        "DELETE FROM batches WHERE uid=? AND session=?",
                        params![c.uid(&k, &thread.provider), k],
                    )?;
                }
                for c in s.calls.drain(..) {
                    ensure!(keep(), "已停止历史更新");
                    if c.at < earlier {
                        continue;
                    }
                    let uid = c.uid(&k, &thread.provider);
                    if c.at < since {
                        if older.is_none() {
                            let scratch = Connection::open_in_memory()?;
                            scratch.execute_batch(db::SCHEMA)?;
                            db::prepare(&scratch)?;
                            scratch.execute_batch("BEGIN")?;
                            older = Some(scratch);
                        }
                        save_batch(older.as_ref().unwrap(), &c, &uid, &k, &self.reports)?;
                        continue;
                    }
                    if !c.response.is_empty() {
                        let entries = self.receipts.entry(digest(&c.response)).or_default();
                        if !entries.iter().any(|(old, _)| old == &uid) {
                            entries.push((uid.clone(), c.at));
                        }
                    }
                    changed = changed.min(c.at);
                    save_batch(&conn, &c, &uid, &k, &self.reports)?;
                }
                s.reroutes.clear();
                if thread.updated >= since {
                    if raw == &primary {
                        snapshot.labels.get_mut(&k).unwrap()["finished"] = json!(s.finished());
                        if thread.updated < (now - 3600.).floor() && s.continuing(now) {
                            snapshot.continuing.push(thread.id.clone());
                        }
                        if thread.updated >= now - 86400. {
                            snapshot
                                .replay
                                .insert(k.clone(), s.replay(&source.cursor, now));
                        }
                    }
                    retained.insert(segment.clone());
                    self.segments.insert(segment, source);
                }
            }
        }
        self.segments.retain(|id, _| retained.contains(id));
        conn.execute_batch("SAVEPOINT paired_sync")?;
        match self.remote.sync(paths, &conn, now, since, &mut snapshot) {
            Ok(at) => changed = changed.min(at),
            Err(e) => {
                eprintln!("无法更新配对会话 {e}");
                conn.execute_batch("ROLLBACK TO paired_sync")?;
                self.remote.invalidate();
                snapshot.skipped.push(now);
            }
        }
        conn.execute_batch("RELEASE paired_sync")?;
        if let Some(older) = older {
            db::save_days(&older, earlier, since, &[], true)?;
            let mut read = older.prepare("SELECT * FROM usage_days")?;
            let mut rows = read.query([])?;
            while let Some(row) = rows.next()? {
                let values = (0..10)
                    .map(|i| row.get(i))
                    .collect::<rusqlite::Result<Vec<rusqlite::types::Value>>>()?;
                conn.execute(
                    "INSERT OR IGNORE INTO usage_days VALUES(?,?,?,?,?,?,?,?,?,?,1)",
                    rusqlite::params_from_iter(values),
                )?;
            }
        }
        if changed.is_finite() {
            let lower = db::midnight(changed.max(since), 0)?;
            conn.execute(
                "DELETE FROM usage_days WHERE day BETWEEN ? AND ?",
                [db::date(lower)?.to_string(), db::date(now)?.to_string()],
            )?;
            db::save_days(&conn, lower, now + 0.001, &snapshot.skipped, false)?;
        }
        self.meters.rebuild(since, now);
        self.quota
            .update(&mut self.meters, &mut snapshot, since, now);
        self.remote.paired.account(&mut snapshot);
        self.meters
            .save_cycles(&conn, since, now, changed, &snapshot.skipped)?;
        snapshot.synced = now;
        if initial
            || changed.is_finite()
            || !self.reports.changes.is_empty()
            || db::date(now)? != db::date(self.last)?
        {
            review(&conn, &mut snapshot, since, now)?;
        } else {
            snapshot.alerts.clone_from(&self.snapshot.alerts);
            snapshot.compared.clone_from(&self.snapshot.compared);
        }
        ensure!(progress([count, count]), "已停止历史更新");
        conn.commit()?;
        self.snapshot = snapshot;
        self.last = now;
        self.reports.changes.clear();
        Ok(())
    }
}

pub fn median(values: &mut [f64]) -> Option<f64> {
    if values.is_empty() {
        return None;
    }
    values.sort_unstable_by(f64::total_cmp);
    let mid = values.len() / 2;
    Some(if values.len().is_multiple_of(2) {
        (values[mid - 1] + values[mid]) / 2.
    } else {
        values[mid]
    })
}

pub fn tenth(value: f64) -> f64 {
    // Format the original binary value before rounding. Multiplication by 10 changes halfway cases.
    format!("{value:.1}").parse().unwrap_or(value)
}

#[derive(Default)]
struct Speeds {
    days: HashSet<chrono::NaiveDate>,
    history: Vec<f64>,
    today: Vec<f64>,
}

fn review(conn: &Connection, snapshot: &mut Snapshot, since: f64, now: f64) -> Result<()> {
    let midnight = db::midnight(now, 0)?;
    let mut groups = BTreeMap::new();
    let mut stmt=conn.prepare("SELECT requested,effort,tokens,at,batch,session FROM local_batches JOIN efforts USING(uid)
      WHERE batch>0 AND tokens>0 AND at>=? AND at<=? AND requested NOT IN ('','—') AND effort<>'' ORDER BY at,seq")?;
    let mut rows = stmt.query([since, now])?;
    while let Some(row) = rows.next()? {
        let tokens: u64 = row.get(2)?;
        let length = match tokens {
            0..=255 => "1–255",
            256..=1023 => "256–1023",
            _ => "1024+",
        };
        let at: f64 = row.get(3)?;
        let rate: f64 = row.get(4)?;
        let route = snapshot.custom.get(&row.get::<_, String>(5)?);
        let key = (
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            length,
            route,
        );
        let speeds = groups.entry(key).or_insert_with(Speeds::default);
        if at < midnight {
            speeds.history.push(rate);
            if speeds.days.len() < 3 {
                speeds.days.insert(db::date(at)?);
            }
        } else {
            speeds.today.push(rate);
        }
    }
    for ((model, effort, length, route), mut group) in groups {
        if group.days.len() < 3 || group.history.len() < 30 || group.today.len() < 20 {
            continue;
        }
        let recent = group.today.len() - 20;
        let (first, last) = group.today[recent..].split_at_mut(10);
        let baseline = median(&mut group.history).unwrap();
        let previous = median(first).unwrap();
        let latest = median(last).unwrap();
        let mut item = json!({"model":model,"effort":effort,"length":length,"baseline":tenth(baseline),"previous":tenth(previous),"recent":tenth(latest)});
        if route.is_some() {
            item["custom"] = json!(true);
        }
        if previous.max(latest) < baseline * 0.7 {
            snapshot.alerts.push(item.clone());
        }
        snapshot.compared.push(item);
    }
    Ok(())
}
