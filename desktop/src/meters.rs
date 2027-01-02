//! Only observations for the official provider can establish a subscription window.
use crate::{db, digest, index::Thread, pricing::EDITIONS, session::text};
use anyhow::Result;
use rusqlite::{Connection, OptionalExtension, params};
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;

pub(crate) const WEEK: u64 = 10_080;
pub(crate) const SKEW: f64 = 10.;

#[derive(Debug, Clone, Serialize)]
pub struct Window {
    pub minutes: u64,
    pub reset: f64,
    pub used: f64,
}

#[derive(Debug, Clone)]
struct Observation {
    at: f64,
    scope: Option<String>,
    plan: Option<String>,
    windows: Vec<Window>,
    balance: Option<f64>,
    unlimited: bool,
    monthly: Option<Value>,
}

#[derive(Debug, Clone)]
pub struct Cycle {
    pub start: f64,
    pub end: f64,
    pub reset: f64,
    pub first: f64,
    pub last: f64,
    pub used: f64,
    pub early: bool,
    pub partial: bool,
    pub renewed: bool,
}

#[derive(Clone, Default)]
pub struct Meters {
    observations: BTreeMap<i64, Observation>,
    pub cycles: Vec<Cycle>,
    pub report: Value,
    pub scope: Option<String>,
}

fn amount(value: &Value) -> Option<f64> {
    let raw = if let Some(s) = value.as_str() {
        s.to_owned()
    } else {
        value.to_string()
    };
    let (first, second) = raw.split_once('.').unwrap_or((&raw, "0"));
    if !(1..=16).contains(&first.len())
        || second.is_empty()
        || !first
            .bytes()
            .chain(second.bytes())
            .all(|c| c.is_ascii_digit())
    {
        return None;
    }
    raw.parse().ok()
}

fn percent(value: &Value) -> Option<f64> {
    value.as_f64().filter(|n| (0. ..=100.).contains(n))
}

fn reset(raw: &Value) -> Option<f64> {
    raw["resets_at"]
        .as_u64()
        .filter(|n| (1..100_000_000_000).contains(n))
        .map(|n| n as f64)
}

fn window(raw: &Value) -> Option<Window> {
    Some(Window {
        minutes: raw["window_minutes"]
            .as_u64()
            .filter(|n| (1..=525600).contains(n))?,
        used: percent(&raw["used_percent"])?,
        reset: reset(raw)?,
    })
}

fn monthly(raw: &Value) -> Option<Value> {
    let unit = raw["unit"].as_str().unwrap_or("credit");
    if !matches!(unit, "credit" | "usd") {
        return None;
    }
    let used = amount(&raw["used"])?;
    let reset = reset(raw)?;
    if raw["limit"] == "unlimited" {
        return Some(
            json!({"unit":unit,"limit":null,"remaining":null,"used":used,"reset":reset,"unlimited":true}),
        );
    }
    Some(
        json!({"unit":unit,"limit":amount(&raw["limit"])?,"remaining":percent(&raw["remaining_percent"])?,"used":used,"reset":reset}),
    )
}

fn observation(at: f64, raw: &Value, scope: Option<String>) -> Option<Observation> {
    if !raw.is_object() || !(raw["limit_id"].is_null() || raw["limit_id"] == "codex") {
        return None;
    }
    let plan = raw["plan_type"]
        .as_str()
        .filter(|p| {
            (1..=32).contains(&p.len())
                && p.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        })
        .map(str::to_string);
    let windows: Vec<_> = ["primary", "secondary"]
        .iter()
        .filter_map(|&key| window(&raw[key]))
        .collect();
    let credits = &raw["credits"];
    let unlimited = credits["unlimited"] == true;
    let balance = if unlimited {
        None
    } else {
        amount(&credits["balance"])
    };
    let monthly = monthly(&raw["individual_limit"]);
    if windows.is_empty()
        && plan.is_none()
        && monthly.is_none()
        && credits.as_object().is_none_or(|o| o.is_empty())
    {
        return None;
    }
    Some(Observation {
        at,
        scope,
        plan,
        windows,
        balance,
        unlimited,
        monthly,
    })
}

impl Meters {
    pub fn observe(&mut self, thread: &Thread, at: f64, raw: &Value) {
        if thread.route.0 == "custom" {
            return;
        }
        let id = text(raw, "account_id");
        let scope = if !id.is_empty() && thread.account.as_deref() != Some(&digest(id)) {
            Some(digest(id))
        } else {
            thread.scope.clone()
        };
        self.add(at, raw, scope);
    }

    pub fn add(&mut self, at: f64, raw: &Value, scope: Option<String>) {
        if let Some(item) = observation(at, raw, scope) {
            self.observations.insert((at * 1e6).round() as i64, item);
        }
    }

    pub fn rebuild(&mut self, since: f64, now: f64) {
        self.observations
            .retain(|_, o| o.at >= since && o.at <= now + 60.);
        self.cycles = weekly(self.observations.values());
        let Some(latest) = self.observations.last_key_value().map(|(_, v)| v) else {
            self.report = Value::Null;
            self.scope = None;
            return;
        };
        self.scope = latest.scope.clone();
        let owner = self
            .observations
            .values()
            .rev()
            .take_while(|o| o.scope == latest.scope)
            .collect::<Vec<_>>();
        let first = owner.last().unwrap().at;
        let mut windows = Vec::new();
        for mut w in latest.windows.clone() {
            let mut lower = w.reset - (w.minutes * 60) as f64;
            if w.minutes == WEEK
                && let Some(c) = self.cycles.last().filter(|c| c.last >= first)
            {
                lower = c.first;
                w.reset = c.reset;
                w.used = c.used;
            }
            let (start, end, delta) = measurement(&owner, &w, lower);
            windows.push(json!({"minutes":w.minutes,"reset":w.reset,"used":w.used,"start":start,"end":end,"delta":delta}));
        }
        let mut report = json!({"at":latest.at,"plan":latest.plan,"windows":windows,"unlimited":latest.unlimited,
            "monthly":latest.monthly,"balance":latest.balance,"identified":self.scope.is_some(),
            "since":(owner.len()<self.observations.len()).then_some(first)});
        if let Some(c) = self.cycles.last()
            && c.renewed
            && self.scope.is_some()
            && windows
                .iter()
                .any(|w| w["minutes"] == WEEK && w["reset"] == c.reset)
        {
            report["weekConfirmedAt"] = json!(c.first);
            if self.cycles[self.cycles.len() - 2].early {
                report["earlyAt"] = json!(c.start);
            }
        }
        self.report = report;
    }

    pub fn save_cycles(
        &self,
        db: &Connection,
        since: f64,
        now: f64,
        changed: f64,
        skipped: &[f64],
    ) -> Result<()> {
        for cycle in &self.cycles {
            let Cycle {
                mut start,
                mut end,
                mut reset,
                first,
                last,
                mut early,
                partial,
                ..
            } = *cycle;
            if end <= since {
                continue;
            }
            let prior=db.query_row("SELECT start,end,reset,last,early FROM weekly_usage
                WHERE start=?1 OR (?3=0 AND abs(start-?1)<=10 AND abs(reset-?2)<=10) ORDER BY abs(start-?1) LIMIT 1",
                params![start,reset,partial],|row|Ok((row.get::<_,f64>(0)?,row.get::<_,f64>(1)?,row.get::<_,f64>(2)?,row.get::<_,f64>(3)?,row.get::<_,bool>(4)?))).optional()?;
            if let Some((prior_start, prior_end, prior_reset, _, closed)) = prior {
                start = prior_start;
                if end == reset {
                    end = prior_reset;
                }
                reset = prior_reset;
                if closed && prior_end <= end {
                    end = prior_end;
                    early = true;
                }
                if start < since && prior_end != end {
                    continue;
                }
            } else if start < since
                && db.query_row(
                    "SELECT EXISTS(SELECT 1 FROM weekly_usage WHERE abs(reset-?)<=10 AND end>?)",
                    [reset, start],
                    |r| r.get::<_, bool>(0),
                )?
            {
                continue;
            }
            if end <= now && (early || end == reset) {
                let before = self
                    .observations
                    .values()
                    .rev()
                    .filter(|o| o.at >= first && o.at < end)
                    .find_map(|o| {
                        o.windows
                            .iter()
                            .find(|w| {
                                w.minutes == WEEK
                                    && (w.reset - reset).abs() <= SKEW
                                    && o.at < w.reset
                            })
                            .map(|w| (o.at, w.used))
                    });
                if let Some((at, used)) = before
                    && at >= start
                {
                    db.execute("INSERT INTO weekly_unused VALUES(?,?,?,?) ON CONFLICT(start) DO UPDATE SET
                        end=excluded.end,remainingReportedAt=excluded.remainingReportedAt,remainingAtReset=excluded.remainingAtReset
                        WHERE excluded.end<>weekly_unused.end OR excluded.remainingReportedAt>=weekly_unused.remainingReportedAt",
                        [start,end,at,((100.-used)*1e6).round()/1e6])?;
                }
            }
            if prior.is_some_and(|(_, old_end, _, old_last, _)| {
                start < since || (last == old_last && end == old_end && changed >= end)
            }) {
                continue;
            }
            let partial =
                partial || start < since || skipped.iter().any(|&at| start <= at && at < end);
            let until = end.min(now + 0.001);
            db.execute(
                &format!(
                    "INSERT OR REPLACE INTO weekly_usage SELECT ?,?,?,?,?,?,{},sum(nano)/1e9
                    FROM priced WHERE at>=? AND at<?",
                    db::SUMS
                ),
                params![start, end, reset, last, early, partial, start, until],
            )?;
            db.execute("INSERT OR REPLACE INTO weekly_days SELECT ?,count(DISTINCT date(CAST(at AS INTEGER),'unixepoch','localtime')) FROM measured_batches WHERE at>=? AND at<?",[start,start,until])?;
        }
        Ok(())
    }
}

fn weekly<'a>(items: impl Iterator<Item = &'a Observation>) -> Vec<Cycle> {
    let mut out: Vec<Cycle> = Vec::new();
    let mut previous = None;
    let mut active = false;
    let mut boundary = 0_f64;
    for item in items {
        let owner = (&item.scope, &item.plan);
        if previous.is_some_and(|old| old != owner) {
            if active
                && let Some(old) = out.last_mut()
                && item.at < old.end
            {
                old.end = item.at;
                old.partial = true;
            }
            boundary = item.at;
            active = false;
        }
        previous = Some(owner);
        let Some(week) = item
            .windows
            .iter()
            .find(|w| w.minutes == WEEK && w.reset > item.at)
        else {
            continue;
        };
        let expected = (week.reset - 604800.).max(0.);
        let mut start = boundary.max(expected.min(item.at));
        if active && let Some(old) = out.last_mut() {
            let shift = week.reset - old.reset;
            if shift < -SKEW {
                continue;
            }
            if shift <= SKEW {
                old.last = item.at;
                old.used = week.used;
                continue;
            }
            if start <= old.start {
                start = item.at;
            }
            if (start - old.end).abs() <= SKEW {
                start = old.end;
            } else if start < old.end {
                old.end = start;
                old.early = true;
            }
        }
        out.push(Cycle {
            start,
            end: week.reset,
            reset: week.reset,
            first: item.at,
            last: item.at,
            used: week.used,
            early: false,
            partial: boundary > expected,
            renewed: active,
        });
        active = true;
    }
    out
}

pub fn credit_start() -> Option<i64> {
    EDITIONS
        .windows(2)
        .rev()
        .find(|pair| {
            pair[0].models.iter().any(|(name, rate)| {
                pair[1]
                    .models
                    .get(name)
                    .is_none_or(|other| rate.credits != other.credits)
            })
        })
        .map(|pair| pair[1].start)
}

fn measurement(owner: &[&Observation], w: &Window, lower: f64) -> (Option<f64>, Option<f64>, f64) {
    let mut points = Vec::new();
    let limit = lower.max(credit_start().unwrap_or_default() as f64);
    for o in owner {
        if o.at < limit || o.plan != owner[0].plan {
            break;
        }
        let prev = o.windows.iter().find(|p| p.minutes == w.minutes);
        if w.minutes == WEEK && prev.is_none_or(|p| p.reset < w.reset - SKEW) {
            continue;
        }
        let Some(p) = prev else { break };
        if (p.reset - w.reset).abs() > if w.minutes == WEEK { SKEW } else { 2. } {
            break;
        }
        points.push((o.at, p.used));
    }
    points.reverse();
    let mut steps: Vec<(f64, f64)> = Vec::new();
    for (i, &(at, level)) in points.iter().enumerate() {
        if let Some(&(last, prior)) = steps.last() {
            if level == prior {
                continue;
            }
            if level < prior {
                if points
                    .get(i + 1)
                    .is_some_and(|&(t, n)| t - at <= 90. && n == prior)
                    || (prior - level <= 1. && at - last <= 90.)
                {
                    continue;
                }
                steps.clear();
            }
        }
        steps.push((at, level));
    }
    if let Some(&(last, level)) = steps.last()
        && steps.len() >= 3
        && level == w.used
    {
        return (
            Some(steps[1].0),
            Some(last),
            ((level - steps[1].1) * 1e6).round() / 1e6,
        );
    }
    (None, None, 0.)
}

pub fn live(report: &Value, now: f64) -> (Value, Vec<Value>) {
    let mut meters = Vec::new();
    let mut highest = -1.;
    let mut meter = Value::Null;
    for w in report["windows"].as_array().into_iter().flatten() {
        if w["reset"].as_f64().unwrap_or_default() <= now {
            continue;
        }
        let mut v = json!({"at":report["at"],"plan":report["plan"],"minutes":w["minutes"],"used":w["used"]});
        let used = w["used"].as_f64().unwrap_or_default();
        if used > highest {
            highest = used;
            meter = v.clone();
        }
        v["identified"] = report["identified"].clone();
        v["since"] = report["since"].clone();
        if w["minutes"] == WEEK && !report["weekConfirmedAt"].is_null() {
            v["weekConfirmedAt"] = report["weekConfirmedAt"].clone();
        }
        meters.push(v);
    }
    (meter, meters)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn week(used: f64, reset: u64) -> Value {
        json!({"limit_id":"codex","plan_type":"pro","secondary":{"window_minutes":WEEK,"used_percent":used,"resets_at":reset}})
    }
    #[test]
    fn back_to_back_early_resets_keep_the_last_valid_remaining_amount() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let conn = db::writer(&temp.path().join("history.sqlite3"))?;
        let mut m = Meters::default();
        for (start, used) in [(1_000_000, 78.), (1_050_000, 35.), (1_100_000, 0.)] {
            m.add(
                (start + 2) as f64,
                &week(used, start + 604800),
                Some("same".into()),
            );
        }
        m.rebuild(0., 1_100_010.);
        m.save_cycles(&conn, 0., 1_100_010., 0., &[])?;
        assert_eq!(
            db::rows(
                &conn,
                "SELECT remainingAtReset FROM weekly_unused ORDER BY start",
                []
            )?,
            vec![
                json!({"remainingAtReset":22.}),
                json!({"remainingAtReset":65.})
            ]
        );
        assert_eq!(m.report["weekConfirmedAt"], 1_100_002.);
        assert!(m.report.get("scope").is_none());
        Ok(())
    }

    #[test]
    fn a_different_account_cannot_trigger_the_reset_celebration() {
        let mut m = Meters::default();
        m.add(1e6, &week(98., 1_100_000), Some("a".into()));
        m.add(1e6 + 1., &week(2., 1_200_000), Some("b".into()));
        m.rebuild(0., 1e6 + 5.);
        assert!(m.report["weekConfirmedAt"].is_null());
        assert_eq!(m.report["since"], 1e6 + 1.);
    }
}
