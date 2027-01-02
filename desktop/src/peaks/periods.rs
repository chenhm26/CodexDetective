//! UTC calendar records are sampled independently of the all-time highs.
use super::{Active, Score, Scores, Totals, add, family};
use crate::files::{read_small, save};
use anyhow::{Result, ensure};
use chrono::{DateTime, Datelike, Days, Months};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::{Path, PathBuf},
    sync::Arc,
};

pub const DAY: i64 = 86400;
const UNITS: [&str; 5] = ["day", "week", "month", "quarter", "year"];
const LIMIT: u64 = 2 * 1024 * 1024;

pub fn allowed(op: &str) -> bool {
    op == "all" || UNITS.contains(&op.strip_prefix("prev-").unwrap_or(op))
}

pub fn bounds(choice: &str, at: i64) -> Option<(i64, i64)> {
    if choice == "all" {
        return Some((0, 0));
    }
    let date = DateTime::from_timestamp(at, 0)?.date_naive();
    let unit = choice.strip_prefix("prev-").unwrap_or(choice);
    let (start, end) = match unit {
        "day" => (date, date.succ_opt()?),
        "week" => {
            let start =
                date.checked_sub_days(Days::new(date.weekday().num_days_from_monday().into()))?;
            (start, start.checked_add_days(Days::new(7))?)
        }
        "month" | "quarter" | "year" => {
            let months = match unit {
                "month" => 1,
                "quarter" => 3,
                _ => 12,
            };
            let start = date
                .with_day(1)?
                .with_month0(date.month0() / months * months)?;
            (start, start.checked_add_months(Months::new(months))?)
        }
        _ => return None,
    };
    let begin = start.and_hms_opt(0, 0, 0)?.and_utc().timestamp();
    if unit != choice {
        return bounds(unit, begin - 1);
    }
    Some((begin, end.and_hms_opt(0, 0, 0)?.and_utc().timestamp()))
}

#[derive(Default, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    totals: Totals,
    single: Score,
    models: Scores,
}
impl Record {
    fn include(&mut self, active: &Active) {
        let mut score = active.score.clone();
        // A live 60-second window may straddle midnight. Its first reading
        // in the new day must never carry yesterday's timestamp.
        score.at = active.period_at;
        if score.speed > self.single.speed
            || (score.speed == self.single.speed && score.at < self.single.at)
        {
            self.single = score.clone();
        }
        active.window.contribute(&mut self.models, &score);
    }
    fn combine(&mut self, other: &Self) {
        if other.totals.speed > self.totals.speed {
            self.totals.speed = other.totals.speed;
            self.totals.speed_at = other.totals.speed_at;
            self.totals.at_speed = other.totals.at_speed;
        }
        if other.totals.sessions > self.totals.sessions {
            self.totals.sessions = other.totals.sessions;
            self.totals.sessions_at = other.totals.sessions_at;
        }
        if other.single.speed > self.single.speed {
            self.single = other.single.clone()
        }
        for model in other.models.values() {
            add(&mut self.models, model)
        }
        self.limit();
    }
    fn sorted(&self) -> Vec<&Score> {
        let mut models = self.models.values().collect::<Vec<_>>();
        models.sort_by_key(|s| (std::cmp::Reverse(s.speed), s.at, &s.name));
        models
    }
    fn limit(&mut self) {
        // Preserve the winner of every family even when a gateway generates
        // many dynamic aliases. Keep detailed names only in the local file.
        if self.single.name.len() > 1024 {
            self.single.name.clear();
            self.single.source.clear();
        }
        self.models.retain(|name, _| name.len() <= 512);
        if self.models.len() <= 64 {
            return;
        }
        let mut seen = HashSet::new();
        let mut keep = HashSet::new();
        for score in self.sorted() {
            if seen.insert(family(&score.name)) {
                keep.insert(score.name.clone());
            }
        }
        for item in self.sorted() {
            if keep.len() >= 64 {
                break;
            }
            keep.insert(item.name.clone());
        }
        self.models.retain(|name, _| keep.contains(name));
    }
    fn view(&self) -> Value {
        let mut v = json!(self.totals);
        v["single"] = json!(self.single.speed);
        if self.single.speed > 0 {
            v["singleAt"] = json!(self.single.at);
            v["singleModel"] = self.single.view()["model"].clone();
        }
        v["byModel"] = Value::Array(
            self.sorted()
                .into_iter()
                .map(|s| {
                    let mut item = s.view();
                    item["family"] = json!(family(&s.name));
                    item
                })
                .collect(),
        );
        v
    }
}

#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Calendar {
    records: BTreeMap<String, BTreeMap<i64, Record>>,
    #[serde(skip)]
    pub failed: bool,
}
impl Calendar {
    fn load(path: &Path) -> Result<Self> {
        if !path.try_exists()? {
            return Ok(Self::default());
        }
        let data: Self = serde_json::from_slice(&read_small(path, LIMIT)?)?;
        for (unit, items) in &data.records {
            ensure!(
                UNITS.contains(&unit.as_str()) && items.len() <= if unit == "day" { 7 } else { 2 },
                "周期数量无效"
            );
            for (&at, record) in items {
                let end = bounds(unit, at)
                    .filter(|b| b.0 == at)
                    .ok_or_else(|| anyhow::anyhow!("周期起点无效"))?
                    .1;
                let valid = |x: u64| (at..end).contains(&(x as i64));
                let totals = &record.totals;
                ensure!(
                    totals.sessions > 0
                        && totals.sessions < 1 << 53
                        && totals.speed < 1 << 53
                        && totals.sessions_at.is_some_and(valid)
                        && totals.at_speed <= totals.sessions
                        && if totals.speed > 0 {
                            totals.speed_at.is_some_and(valid)
                        } else {
                            totals.speed_at.is_none()
                        },
                    "周期纪录无效"
                );
                ensure!(
                    record.models.len() <= 64
                        && record.single.speed < 1 << 53
                        && record.single.name.len() <= 1024
                        && (record.single.speed == 0 || valid(record.single.at))
                        && record.models.iter().all(|(name, s)| name == &s.name
                            && !name.is_empty()
                            && !s.source.is_empty()
                            && name.len() <= 512
                            && s.speed > 0
                            && s.speed <= record.single.speed
                            && valid(s.at)),
                    "周期型号无效"
                );
            }
        }
        Ok(data)
    }
    pub fn view(&self, choice: &str, at: i64) -> Value {
        let unit = choice.strip_prefix("prev-").unwrap_or(choice);
        bounds(choice, at)
            .and_then(|(start, _)| self.records.get(unit)?.get(&start))
            .map_or_else(|| Record::default().view(), Record::view)
    }
    pub fn days(&self, today: i64) -> impl Iterator<Item = (i64, Value)> + '_ {
        self.records
            .get("day")
            .into_iter()
            .flat_map(move |records| {
                records
                    .range(today - 6 * DAY..=today)
                    .map(|(&at, s)| (at, s.view()))
            })
    }
}

pub(crate) struct Archive {
    path: PathBuf,
    snapshot: Arc<Calendar>,
    base: Calendar,
    day: Option<i64>,
    settled: Record,
    last: Option<Record>,
    damaged: bool,
    dirty: bool,
}
impl Archive {
    pub(super) fn new(profile: &Path) -> Self {
        let path = profile.join("period-peaks.json");
        let saved = Calendar::load(&path);
        let damaged = saved.is_err();
        let snapshot = Arc::new(saved.unwrap_or_else(|_| Calendar {
            failed: true,
            ..Default::default()
        }));
        Self {
            path,
            snapshot,
            base: Calendar::default(),
            day: None,
            settled: Record::default(),
            last: None,
            damaged,
            dirty: false,
        }
    }
    pub(crate) fn snapshot(&self) -> Arc<Calendar> {
        self.snapshot.clone()
    }
    pub(super) fn start(&mut self, at: i64) {
        let day = at.div_euclid(DAY) * DAY;
        if self.day == Some(day) {
            return;
        }
        self.day = Some(day);
        self.last = None;
        self.settled = Record::default();
        let current = Arc::make_mut(&mut self.snapshot);
        for (unit, records) in &mut current.records {
            let first = if unit == "day" {
                day - 6 * DAY
            } else {
                bounds(&format!("prev-{unit}"), day).unwrap().0
            };
            let old = records.len();
            records.retain(|&k, _| k >= first && k <= day);
            self.dirty |= records.len() != old;
        }
        self.base = current.clone();
    }
    pub(super) fn settle(&mut self, old: &Active) {
        if let Some(day) = self.day
            && (day..day + DAY).contains(&(old.period_at as i64))
        {
            self.settled.include(old);
            self.settled.limit();
        }
    }
    pub(super) fn observe(&mut self, rows: &[Value], active: &HashMap<String, Active>, at: u64) {
        let Some(day) = self.day else { return };
        self.settled.totals.observe(rows, at);
        // Keep active model evidence provisional, as Singles does. A late
        // response can replace a request alias in the same observed window.
        let mut sample = self.settled.clone();
        for current in active.values() {
            sample.include(current)
        }
        sample.limit();
        if sample.totals.sessions > 0 && self.last.as_ref() != Some(&sample) {
            let data = Arc::make_mut(&mut self.snapshot);
            for unit in UNITS {
                let Some((start, _)) = bounds(unit, day) else {
                    continue;
                };
                let mut record = self
                    .base
                    .records
                    .get(unit)
                    .and_then(|r| r.get(&start))
                    .cloned()
                    .unwrap_or_default();
                record.combine(&sample);
                let records = data.records.entry(unit.to_string()).or_default();
                if records.get(&start) != Some(&record) {
                    records.insert(start, record);
                    self.dirty = true;
                }
            }
            self.last = Some(sample);
        }
        if self.dirty && !self.damaged {
            let persist = || -> Result<()> {
                let bytes = serde_json::to_vec(self.snapshot.as_ref())?;
                ensure!(bytes.len() <= LIMIT as usize, "周期纪录过大");
                save(&self.path, &bytes)
            };
            self.dirty = persist().is_err();
            Arc::make_mut(&mut self.snapshot).failed = self.dirty;
        }
    }
}
