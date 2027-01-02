//! 实时纪录。以十分之一个 tok/s 存储；不同模型只计算各自在该会话中的输出。
use crate::{
    evidence::Reports,
    files::{open_regular, read_small, save},
    history::tenth,
    session::{Session, text},
};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OptionalExtension, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::{Path, PathBuf},
    time::Duration,
};

pub mod periods;

pub const FAMILIES: [&str; 12] = [
    "gpt", "claude", "gemini", "deepseek", "qwen", "glm", "kimi", "grok", "llama", "mistral",
    "minimax", "doubao",
];

pub fn family(name: &str) -> Option<&'static str> {
    let name = name.rsplit('/').next()?.to_lowercase();
    let aliases = [
        ("千问", "qwen"),
        ("通义千问", "qwen"),
        ("智谱", "glm"),
        ("豆包", "doubao"),
        ("meta-llama", "llama"),
    ];
    FAMILIES
        .into_iter()
        .map(|s| (s, s))
        .chain(aliases)
        .find_map(|(prefix, group)| {
            let after = name.strip_prefix(prefix)?;
            after
                .chars()
                .next()
                .is_none_or(|c| c.is_ascii_digit() || "._:@+(-".contains(c))
                .then_some(group)
        })
}

#[derive(Default, Deserialize, Serialize, Debug, Clone, PartialEq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Totals {
    speed: u64,
    sessions: u64,
    speed_at: Option<u64>,
    sessions_at: Option<u64>,
    at_speed: u64,
}

impl Totals {
    fn load(path: &Path) -> Result<Self> {
        if !path.try_exists()? {
            return Ok(Self::default());
        }
        let raw: Value = serde_json::from_slice(&read_small(path, 1024)?)?;
        ensure!(
            raw.as_object().is_some_and(|obj| obj.len() == 5),
            "纪录字段缺失"
        );
        let data: Self = serde_json::from_value(raw)?;
        for (value, at) in [
            (data.speed, data.speed_at),
            (data.sessions, data.sessions_at),
        ] {
            ensure!(
                value < 1 << 53 && (value > 0) == at.is_some() && at.is_none_or(|t| t < 1 << 36),
                "纪录异常"
            );
        }
        ensure!(
            data.at_speed <= data.sessions && (data.speed > 0) == (data.at_speed > 0),
            "纪录会话数异常"
        );
        Ok(data)
    }
    fn observe(&mut self, rows: &[Value], at: u64) -> bool {
        let (speed, sessions) = reading(rows);
        let changed = speed > self.speed || sessions > self.sessions;
        if speed > self.speed {
            self.speed = speed;
            self.speed_at = Some(at);
            self.at_speed = sessions;
        }
        if sessions > self.sessions {
            self.sessions = sessions;
            self.sessions_at = Some(at);
        }
        changed
    }
}

pub fn reading(rows: &[Value]) -> (u64, u64) {
    let (mut tokens, mut count, mut single) = (0_u64, 0, None);
    for row in rows {
        if row["finished"] != true
            && let Some(n) = row["minute_tokens"].as_u64()
        {
            tokens = tokens.saturating_add(n);
            count += 1;
            single = row["rate"].as_f64();
        }
    }
    let rate = if count == 1
        && let Some(rate) = single
    {
        rate
    } else if tokens % 30 == 15 {
        (tokens as f64 / 6.).round() / 10.
    } else {
        tenth(tokens as f64 / 60.)
    };
    ((rate * 10.).round() as u64, count)
}

#[derive(Default, Clone, PartialEq, Eq, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Score {
    speed: u64,
    at: u64,
    name: String,
    source: String,
}
impl Score {
    fn view(&self) -> Value {
        let mut item = json!({"speed":self.speed,"at":self.at});
        if !self.source.is_empty() {
            item["model"] = json!({"name":self.name,"source":self.source});
        }
        item
    }
}
type Scores = BTreeMap<String, Score>;
fn add(scores: &mut Scores, score: &Score) {
    if score.speed > 0
        && !score.name.is_empty()
        && scores.get(&score.name).is_none_or(|old| {
            score.speed > old.speed || (old.speed == score.speed && score.at < old.at)
        })
    {
        scores.insert(score.name.clone(), score.clone());
    }
}

#[derive(Default, Clone)]
pub struct Window {
    batches: Vec<(u64, u64, String, String)>,
    groups: BTreeMap<String, (u64, &'static str)>,
}

impl Window {
    pub fn measure(session: &Session, reports: &Reports, now: f64) -> Self {
        const ORDER: [&str; 5] = ["reported", "requested", "selected", "unknown", "conflict"];
        let priority = |field: &str| ORDER.iter().position(|s| *s == field);
        let mut result = Self::default();
        for c in session.minute(now).filter(|c| c.output > 0) {
            result
                .batches
                .push((c.at.to_bits(), c.output, c.response.clone(), c.turn.clone()));
            let verdict = reports.lookup(c, true);
            let (name, source) = verdict.best_model(c);
            let group = result
                .groups
                .entry(name.to_lowercase())
                .or_insert((0, source));
            group.0 = group.0.saturating_add(c.output);
            if priority(source) > priority(group.1) {
                group.1 = source;
            }
        }
        result
    }
    fn peak(&self, speed: u64, at: u64) -> Score {
        let mut score = Score {
            speed,
            at,
            ..Score::default()
        };
        if self.groups.len() == 1 {
            if let Some((name, (_, source))) = self.groups.first_key_value() {
                score.name = name.clone();
                score.source = source.to_string();
            }
        } else if !self.groups.is_empty() {
            score.name = self
                .groups
                .keys()
                .filter(|s| !s.is_empty())
                .cloned()
                .collect::<Vec<_>>()
                .join(" / ");
            score.source = if self.groups.contains_key("") {
                "partial"
            } else {
                "mixed"
            }
            .into();
        }
        score
    }
    fn contribute(&self, scores: &mut Scores, total: &Score) {
        for (name, (tokens, source)) in &self.groups {
            let speed = if self.groups.len() == 1 {
                total.speed
            } else {
                (tenth(*tokens as f64 / 60.) * 10.).round() as u64
            };
            add(
                scores,
                &Score {
                    speed,
                    at: total.at,
                    name: name.clone(),
                    source: source.to_string(),
                },
            );
        }
    }
}
struct Active {
    period_at: u64,
    window: Window,
    score: Score,
    owns: bool,
}

#[derive(Default)]
struct Singles {
    visible: Scores,
    pending: Scores,
    corrections: HashSet<String>,
    active: HashMap<String, Active>,
    settled: Scores,
    models: Scores,
    saved: Option<Scores>,
    best: Option<(String, Score)>,
}

const SELECT: &str = "SELECT p.key,p.speed,p.at,COALESCE(m.model,''),COALESCE(m.source,'')
FROM peaks p LEFT JOIN peak_models m USING(key,speed,at)";
fn row_score(row: &rusqlite::Row<'_>) -> rusqlite::Result<(String, Score)> {
    Ok((
        row.get(0)?,
        Score {
            speed: row.get(1)?,
            at: row.get(2)?,
            name: row.get(3)?,
            source: row.get(4)?,
        },
    ))
}

impl Singles {
    fn update(
        &mut self,
        rows: &[Value],
        mut windows: HashMap<String, Window>,
        at: u64,
        periods: &mut periods::Archive,
    ) {
        let mut current = HashMap::new();
        for row in rows {
            let key = text(row, "key");
            let speed = reading(std::slice::from_ref(row)).0;
            if speed == 0 {
                continue;
            }
            let window = windows.remove(key).unwrap_or_default();
            let previous = self.active.remove(key);
            let same = !window.batches.is_empty()
                && previous
                    .as_ref()
                    .is_some_and(|p| p.window.batches == window.batches);
            let mut time = at;
            let mut period_at = at;
            if let Some(old) = &previous {
                if same {
                    time = old.score.at;
                    if old.period_at / periods::DAY as u64 == at / periods::DAY as u64 {
                        period_at = old.period_at;
                    }
                } else {
                    old.window.contribute(&mut self.settled, &old.score);
                    periods.settle(old);
                }
            }
            let score = window.peak(speed, time);
            let saved = self.pending.get(key).or_else(|| self.visible.get(key));
            let higher = saved.is_none_or(|p| p.speed < speed);
            let owns = higher
                || same
                    && previous
                        .as_ref()
                        .is_some_and(|p| p.owns && saved == Some(&p.score));
            if owns && saved != Some(&score) {
                if higher {
                    self.corrections.remove(key);
                } else if !self.pending.contains_key(key) {
                    self.corrections.insert(key.to_string());
                }
                self.pending.insert(key.to_string(), score.clone());
            }
            current.insert(
                key.to_string(),
                Active {
                    period_at,
                    window,
                    score,
                    owns,
                },
            );
        }
        for old in self.active.values() {
            old.window.contribute(&mut self.settled, &old.score);
            periods.settle(old);
        }
        self.active = current;
        self.models.clone_from(&self.settled);
        for a in self.active.values() {
            a.window.contribute(&mut self.models, &a.score);
        }
    }

    fn sync(&mut self, path: &Path, rows: &[Value]) -> Result<()> {
        let keys: HashSet<_> = rows.iter().map(|v| text(v, "key")).collect();
        self.visible.retain(|k, _| keys.contains(k.as_str()));
        let mut wanted: HashSet<_> = keys
            .into_iter()
            .filter(|k| !self.visible.contains_key(*k))
            .map(str::to_owned)
            .collect();
        let dirty =
            !self.pending.is_empty() || self.saved.as_ref().is_some_and(|s| *s != self.models);
        if !dirty && self.saved.is_some() && wanted.is_empty() {
            return Ok(());
        }
        if !path.try_exists()? && !dirty {
            self.saved = Some(Scores::new());
            for k in wanted {
                self.visible.insert(k, Score::default());
            }
            return Ok(());
        }
        if path.try_exists()? {
            open_regular(path)?;
        }
        let mut db = Connection::open(path)?;
        db.busy_timeout(Duration::from_millis(50))?;
        db.execute_batch("PRAGMA trusted_schema=OFF;")?;
        let tx = db.transaction()?;
        tx.execute_batch(include_str!("../peaks.sql"))?;
        let mut written = Scores::new();
        for (key, s) in &self.pending {
            let wins=tx.execute("INSERT INTO peaks VALUES(?,?,?) ON CONFLICT(key)
                 DO UPDATE SET speed=excluded.speed,at=excluded.at WHERE excluded.speed>peaks.speed",
                 params![key,s.speed,s.at])?!=0;
            if (wins || self.corrections.contains(key))
                && tx.execute(
                    "INSERT OR REPLACE INTO peak_models
               SELECT key,speed,at,?,? FROM peaks WHERE key=? AND speed=? AND at=?",
                    params![s.name, s.source, key, s.speed, s.at],
                )? == 1
            {
                written.insert(key.clone(), s.clone());
                wanted.remove(key);
            } else {
                wanted.insert(key.clone());
            }
        }
        let saved = if let Some(saved) = &self.saved {
            saved.clone()
        } else {
            let mut stmt = tx.prepare("SELECT model,speed,at,model,source FROM model_bests")?;
            let items = stmt
                .query_map([], row_score)?
                .collect::<rusqlite::Result<Scores>>()?;
            for s in items.values() {
                add(&mut self.settled, s);
                add(&mut self.models, s);
            }
            items
        };
        for key in saved.keys().filter(|k| !self.models.contains_key(*k)) {
            tx.execute("DELETE FROM model_bests WHERE model=?", [key])?;
        }
        for (key, s) in &self.models {
            if saved.get(key) != Some(s) {
                tx.execute(
                    "INSERT OR REPLACE INTO model_bests(model,speed,at,source) VALUES(?,?,?,?)",
                    params![key, s.speed, s.at, s.source],
                )?;
            }
        }
        let mut loaded = Scores::new();
        {
            let mut query = tx.prepare(&format!("{SELECT} WHERE p.key=?"))?;
            for k in wanted {
                let score = query
                    .query_row([&k], row_score)
                    .optional()?
                    .map(|(_, p)| p)
                    .unwrap_or_default();
                loaded.insert(k, score);
            }
        }
        let best = tx
            .query_row(
                &format!("{SELECT} ORDER BY p.speed DESC,p.at,p.key LIMIT 1"),
                [],
                row_score,
            )
            .optional()?;
        tx.commit()?;
        for key in loaded.keys() {
            if let Some(a) = self.active.get_mut(key) {
                a.owns = false;
            }
        }
        self.best = best;
        self.visible.extend(loaded);
        self.visible.extend(written);
        self.pending.clear();
        self.corrections.clear();
        self.saved = Some(self.models.clone());
        Ok(())
    }

    fn display(&self, rows: &mut [Value], value: &mut Value) {
        for row in rows {
            let key = text(row, "key");
            if let Some(score) = self.pending.get(key).or_else(|| self.visible.get(key))
                && score.speed > 0
            {
                row["peak"] = score.view();
            }
        }
        let mut best = self.best.as_ref().map(|(k, s)| (k, s));
        for (k, s) in &self.pending {
            if best.is_none_or(|(key, old)| {
                s.speed > old.speed || (k == key && self.corrections.contains(k))
            }) {
                best = Some((k, s));
            }
        }
        value["single"] = json!(best.map_or(0, |(_, s)| s.speed));
        value["singleKey"] = json!(best.map(|(key, _)| key));
        value["singleAt"] = json!(best.map(|(_, s)| s.at));
        if let Some((_, s)) = best
            && !s.source.is_empty()
        {
            value["singleModel"] = s.view()["model"].clone();
        }
        if !self.models.is_empty() {
            let mut scores = self.models.values().collect::<Vec<_>>();
            scores.sort_by_key(|s| (std::cmp::Reverse(s.speed), s.at, &s.name));
            value["byModel"] = Value::Array(
                scores
                    .into_iter()
                    .map(|score| {
                        let mut item = score.view();
                        item["family"] = json!(family(&score.name));
                        item
                    })
                    .collect(),
            );
        }
    }
}

pub struct Peaks {
    totals: Totals,
    path: PathBuf,
    db: PathBuf,
    damaged: bool,
    dirty: bool,
    singles: Singles,
    pub(crate) periods: periods::Archive,
}

impl Peaks {
    pub fn new(profile: &Path) -> Self {
        let path = profile.join("session-peaks.json");
        let totals = Totals::load(&path);
        Self {
            damaged: totals.is_err(),
            totals: totals.unwrap_or_default(),
            path,
            db: profile.join("session-speeds.sqlite3"),
            dirty: false,
            singles: Singles::default(),
            periods: periods::Archive::new(profile),
        }
    }

    pub fn observe(
        &mut self,
        display: &mut [Value],
        count: usize,
        windows: HashMap<String, Window>,
        now: f64,
    ) -> Value {
        let rows = &display[..count];
        self.dirty |= self.totals.observe(rows, now as u64);
        if self.dirty && !self.damaged {
            let write = || -> Result<()> { save(&self.path, &serde_json::to_vec(&self.totals)?) };
            self.dirty = write().is_err();
        }
        let mut value = json!(self.totals);
        value["storageError"] = json!(self.dirty || self.damaged);
        self.periods.start(now as i64);
        self.singles
            .update(rows, windows, now as u64, &mut self.periods);
        self.periods.observe(rows, &self.singles.active, now as u64);
        value["singleError"] = json!(self.singles.sync(&self.db, display).is_err());
        self.singles.display(display, &mut value);
        value
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row() -> Value {
        json!({"key":"test","minute_tokens":60,"rate":1.0,"finished":false})
    }
    fn measure(name: &str) -> HashMap<String, Window> {
        let w = Window {
            batches: vec![(1, 60, "a".into(), "b".into())],
            groups: BTreeMap::from([(name.into(), (60, "reported"))]),
        };
        HashMap::from([("test".into(), w)])
    }
    #[test]
    fn a_live_window_uses_the_first_actual_reading_after_midnight() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let at = 1_735_689_600;
        let mut peaks = Peaks::new(dir.path());
        for offset in [-3, 11, 13] {
            peaks.observe(&mut [row()], 1, measure("qwen-3"), (at + offset) as f64);
        }
        peaks.observe(&mut [], 0, HashMap::new(), (at + 70) as f64);
        let today = peaks.periods.snapshot().view("day", at);
        assert_eq!(today["singleAt"], at + 11);
        assert_eq!(today["byModel"][0]["at"], at + 11);
        Ok(())
    }
    #[test]
    fn smaller_observation_survives_utc_rollover_without_copying_a_lifetime_high() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let at = 1_735_689_600;
        let mut peaks = Peaks::new(dir.path());
        let mut earlier = row();
        earlier["minute_tokens"] = json!(600);
        earlier["rate"] = json!(10.0);
        peaks.observe(&mut [earlier], 1, measure("gpt-6"), (at - 1) as f64);
        let mut opened = Peaks::new(dir.path());
        opened.observe(&mut [], 0, HashMap::new(), at as f64);
        let current = opened.periods.snapshot();
        assert_eq!(current.view("day", at)["speed"], 0);
        assert_eq!(current.view("week", at)["speed"], 100);
        assert_eq!(current.view("year", at)["sessions"], 0);
        let total = opened.observe(&mut [row(), row()], 1, measure("qwen-3"), (at + 1) as f64);
        assert_eq!(total["single"], 100);
        let reloaded = Peaks::new(dir.path()).periods.snapshot();
        for op in ["day", "month", "quarter", "year"] {
            assert_eq!(reloaded.view(op, at)["single"], 10);
            assert_eq!(reloaded.view(op, at)["byModel"][0]["family"], "qwen");
        }
        assert_eq!(reloaded.view("prev-day", at)["single"], 100);
        assert_eq!(
            reloaded.view("week", at)["byModel"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
        Ok(())
    }

    #[test]
    fn a_broken_period_model_cannot_reach_the_model_list() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut peaks = Peaks::new(dir.path());
        peaks.observe(&mut [row()], 1, measure("qwen-3"), 100.);
        let path = dir.path().join("period-peaks.json");
        let mut data: Value = serde_json::from_slice(&std::fs::read(&path)?)?;
        data["records"]["day"]["0"]["models"]["qwen-3"]["source"] = json!("");
        std::fs::write(path, serde_json::to_vec(&data)?)?;
        let loaded = Peaks::new(dir.path()).periods.snapshot();
        assert!(loaded.failed);
        assert_eq!(loaded.view("day", 100)["byModel"], json!([]));
        Ok(())
    }
    #[test]
    fn unreadable_period_cache_does_not_replace_totals_or_overwrite_the_damaged_file() -> Result<()>
    {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("period-peaks.json");
        std::fs::write(&path, b"bad")?;
        let mut peaks = Peaks::new(dir.path());
        let result = peaks.observe(&mut [row()], 1, measure("gpt"), 100.);
        assert!(peaks.periods.snapshot().failed);
        assert_eq!(result["speed"], 10);
        assert_eq!(std::fs::read(path)?, b"bad");
        Ok(())
    }

    #[test]
    fn late_reply_corrects_winner_without_changing_time() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let mut peaks = Peaks::new(temp.path());
        peaks.observe(&mut [row()], 1, measure("gpt-6"), 100.);
        let item = peaks.observe(&mut [row()], 1, measure("claude-4"), 105.);
        assert_eq!(
            peaks.periods.snapshot().view("month", 105)["byModel"],
            item["byModel"]
        );
        let again = Peaks::new(temp.path()).observe(&mut [row()], 0, HashMap::new(), 109.);
        assert_eq!(
            item["byModel"],
            json!([{"at":100,"speed":10,"family":"claude","model":{"name":"claude-4","source":"reported"}}])
        );
        assert_eq!(item, again);
        Ok(())
    }
    #[test]
    fn period_observations_have_independent_storage() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut peaks = Peaks::new(dir.path());
        peaks.observe(&mut [row()], 1, measure("gpt"), 1_735_689_600.);
        assert!(dir.path().join("period-peaks.json").is_file());
        Ok(())
    }
    #[test]
    fn malformed_peaks_are_never_overwritten() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let path = temp.path().join("session-peaks.json");
        std::fs::write(&path, b"broken")?;
        let item = Peaks::new(temp.path()).observe(&mut [row()], 1, measure("gpt"), 100.);
        assert_eq!(
            (item["storageError"].as_bool(), std::fs::read(path)?),
            (Some(true), b"broken".to_vec())
        );
        Ok(())
    }
    #[test]
    fn family_uses_final_segment_only() {
        assert_eq!(
            [
                family("gpt/豆包-1"),
                family("gpt/other"),
                family("gpt5"),
                family("gptish")
            ],
            [Some("doubao"), None, Some("gpt"), None]
        );
    }
}
