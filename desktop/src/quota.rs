//! The read-only account protocol has no thread, turn, prompt, or tool invocation.
use crate::{
    digest,
    history::Snapshot,
    meters::{Meters, SKEW, WEEK},
    session::text,
};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    io::{BufRead, Read, Write},
};

fn receive(input: &mut impl BufRead, id: u8) -> Result<Value> {
    let mut line = Vec::new();
    for _ in 0..32 {
        line.clear();
        input.by_ref().take(131072).read_until(b'\n', &mut line)?;
        ensure!(line.last() == Some(&b'\n'), "额度回报不完整");
        let mut event: Value =
            serde_json::from_slice(&line).map_err(|_| anyhow::anyhow!("无法解析额度回报"))?;
        ensure!(event.is_object(), "缺少额度数据");
        if event.get("method").is_some() || event["id"] != id {
            continue;
        }
        ensure!(
            event.get("error").is_none() && event["result"].is_object(),
            "本机 Codex 未返回额度"
        );
        return Ok(event["result"].take());
    }
    bail!("额度请求未收到对应回报")
}
pub fn exchange(mut out: impl Write, mut input: impl BufRead) -> Result<Value> {
    let client = json!({"name":"codex_detective","title":"Codex Detective","version":env!("CARGO_PKG_VERSION")});
    writeln!(
        out,
        "{}",
        json!({"method":"initialize","id":1,"params":{"clientInfo":client}})
    )?;
    out.flush()?;
    receive(&mut input, 1)?;
    writeln!(out, "{}", json!({"method":"initialized","params":{}}))?;
    writeln!(
        out,
        "{}",
        json!({"method":"account/rateLimits/read","id":2})
    )?;
    out.flush()?;
    receive(&mut input, 2)
}

#[derive(Clone)]
pub struct Reading {
    owner: String,
    at: f64,
    raw: Value,
    report: Value,
}
impl Reading {
    pub fn decode(result: &Value, at: f64) -> Result<Self> {
        ensure!(at.is_finite() && at > 0., "额度时间无效");
        let account = text(result, "accountId");
        ensure!(
            !account.trim().is_empty() && account.chars().count() <= 256,
            "额度缺少账号"
        );
        let source = &result["rateLimitsByLimitId"];
        let b = if source.is_null() {
            &result["rateLimits"]
        } else {
            &source["codex"]
        };
        ensure!(
            b.is_object() && (b["limitId"].is_null() || b["limitId"] == "codex"),
            "未找到 Codex 额度"
        );
        let mut raw = json!({"limit_id":"codex","plan_type":b["planType"]});
        if b["credits"].is_object() {
            raw["credits"] =
                json!({"unlimited":b["credits"]["unlimited"],"balance":b["credits"]["balance"]})
        }
        for name in ["primary", "secondary"] {
            let w = &b[name];
            if w.is_object() {
                raw[name] = json!({"used_percent":w["usedPercent"],"window_minutes":w["windowDurationMins"],"resets_at":w["resetsAt"]});
            }
        }
        let month = &b["individualLimit"];
        if month.is_object() {
            raw["individual_limit"] = json!({"unit":month["unit"],"used":month["used"],"limit":month["limit"],
                "resets_at":month["resetsAt"],"remaining_percent":month["remainingPercent"]});
        }
        let mut meters = Meters::default();
        meters.add(at, &raw, None);
        meters.rebuild(0., at);
        let report = meters.report;
        let windows = report["windows"].as_array().context("缺少额度周期")?;
        ensure!(
            report["plan"].is_string() && !windows.is_empty(),
            "未确认额度套餐"
        );
        let mut seen = HashSet::new();
        for w in windows {
            let minutes = w["minutes"].as_u64().context("缺少周期时长")?;
            let reset = w["reset"].as_f64().context("缺少重置时间")?;
            ensure!(
                seen.insert(minutes) && at < reset && reset <= at + (minutes * 60 + 120) as f64,
                "额度周期无效"
            );
        }
        Ok(Self {
            owner: digest(account),
            raw,
            at,
            report,
        })
    }
    fn matches(&self, snapshot: &Snapshot, scope: Option<&str>) -> bool {
        let Some(scope) = scope else { return false };
        if self.owner == scope {
            return true;
        }
        let owners = snapshot
            .accounts
            .iter()
            .filter(|(_, acct)| **acct == self.owner)
            .filter_map(|(key, _)| snapshot.owners.get(key))
            .collect::<HashSet<_>>();
        owners.len() == 1 && owners.into_iter().all(|item| item == scope)
    }
    fn older_than(&self, report: &Value, now: f64) -> bool {
        if self.report["plan"] != report["plan"] {
            return false;
        }
        let fresh = self.report["windows"].as_array().unwrap();
        let weekly = fresh.iter().any(|w| w["minutes"] == WEEK);
        report["windows"].as_array().into_iter().flatten().any(|w| {
            let end = w["reset"].as_f64().unwrap_or_default();
            if end <= now {
                return false;
            }
            if let Some(new) = fresh.iter().find(|f| f["minutes"] == w["minutes"]) {
                new["reset"].as_f64().unwrap_or_default() < end - SKEW
            } else {
                !weekly || w["minutes"] == WEEK
            }
        })
    }
}
pub fn interval(report: &Value, feed: &Value, now: f64) -> u64 {
    let forecast = &feed["forecast"];
    if feed["state"] == "ok"
        && matches!(text(forecast, "type"), "announced" | "day")
        && forecast.get("plan").is_none_or(|s| s == &report["plan"])
        && report["windows"].as_array().into_iter().flatten().any(|w| {
            w["used"].as_f64().is_some_and(|n| n >= 90.)
                && w["reset"].as_f64().is_some_and(|n| n > now)
        })
    {
        30
    } else {
        300
    }
}

#[derive(Clone, Copy)]
pub enum Failure {
    Missing,
    Failed,
}
#[derive(Default)]
pub struct Reconcile {
    pub next: Option<Result<Reading, Failure>>,
    state: Option<&'static str>,
    checked: Option<f64>,
    verified: Option<String>,
    isolated: Option<Reading>,
}
impl Reconcile {
    fn lost(&mut self) {
        self.state = Some("account");
        self.checked = None;
        self.verified = None;
    }
    pub fn view(&self) -> Value {
        json!({"state":self.state.unwrap_or("waiting"),"checked":self.checked})
    }

    /// Called by the only history writer, before saving weekly totals in its transaction.
    pub fn update(&mut self, meters: &mut Meters, snapshot: &mut Snapshot, since: f64, now: f64) {
        if self.verified.is_some() && self.verified != meters.scope {
            self.lost()
        }
        let mut reading = self.next.take().and_then(|r| match r {
            Ok(v) => Some(v),
            Err(reason) => {
                self.state = Some(match reason {
                    Failure::Missing => "unavailable",
                    Failure::Failed => "failed",
                });
                None
            }
        });
        if let (Some(new), Some(old)) = (&reading, &self.isolated)
            && new.owner == old.owner
            && new.older_than(&old.report, now)
        {
            self.state = Some("delayed");
            reading = None;
        }
        if !meters.report.is_null() {
            reading = reading.or(self.isolated.take())
        }
        if let Some(item) = reading {
            if item.at < since || item.at > now + 60. {
                self.state = Some("delayed");
            } else if meters.report.is_null() {
                self.checked = Some(item.at);
                self.state = Some("ok");
                self.isolated = Some(item);
            } else if !item.matches(snapshot, meters.scope.as_deref()) {
                self.lost();
            } else if item.older_than(&meters.report, now) {
                self.state = Some("delayed");
            } else {
                self.verified = meters.scope.clone();
                meters.add(item.at, &item.raw, self.verified.clone());
                meters.rebuild(since, now);
                self.checked = Some(item.at);
                self.state = Some("ok");
            }
        }
        snapshot.report = self
            .isolated
            .as_ref()
            .map_or_else(|| meters.report.clone(), |v| v.report.clone());
        snapshot.scope = meters.scope.clone();
        snapshot.quota_check = self.view();
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn sample(name: &str, used: u8, reset: u64, at: u64) -> Reading {
        let raw = json!({"accountId":name,"rateLimitsByLimitId":{"codex":{
            "limitId":"codex","planType":"pro","credits":{"balance":"23.40"},"primary":{
                "windowDurationMins":10080,"usedPercent":used,"resetsAt":reset}
        }},"rateLimits":{"limitId":"other"},"private":"redacted"});
        Reading::decode(&raw, at as f64).unwrap()
    }
    #[test]
    fn fixed_protocol_ignores_notifications_and_stops_on_initialization_error() -> Result<()> {
        let mut out = vec![];
        let input=b"{\"id\":1,\"result\":{}}\n{\"method\":\"push\"}\n{\"id\":2,\"result\":{\"ok\":true}}\n";
        assert_eq!(exchange(&mut out, &input[..])?, json!({"ok":true}));
        let data = String::from_utf8(out)?;
        let methods = data
            .lines()
            .map(serde_json::from_str::<Value>)
            .collect::<serde_json::Result<Vec<_>>>()?;
        assert_eq!(
            methods
                .iter()
                .map(|v| text(v, "method"))
                .collect::<Vec<_>>(),
            ["initialize", "initialized", "account/rateLimits/read"]
        );
        assert_eq!(
            methods[2],
            json!({"id":2,"method":"account/rateLimits/read"})
        );
        let mut out = vec![];
        let err = exchange(
            &mut out,
            &b"{\"id\":1,\"error\":{\"message\":\"private\"}}\n"[..],
        )
        .unwrap_err();
        assert!(!err.to_string().contains("private"));
        assert_eq!(String::from_utf8(out)?.lines().count(), 1);
        Ok(())
    }
    #[test]
    fn one_owner_cannot_claim_ambiguous_profiles_or_create_history_from_a_standalone_check() {
        let fresh = sample("team", 0, 605000, 201);
        let mut state = Snapshot::default();
        let mut meters = Meters::default();
        let mut q = Reconcile {
            next: Some(Ok(fresh.clone())),
            ..Default::default()
        };
        q.update(&mut meters, &mut state, 0., 202.);
        assert!(meters.cycles.is_empty());
        assert_eq!(state.report["identified"], false);
        assert!(!state.report.to_string().contains("team"));
        state.accounts.insert("t1".into(), digest("team"));
        state.owners.insert("t1".into(), "p1".into());
        assert!(fresh.matches(&state, Some("p1")));
        state.accounts.insert("t2".into(), digest("team"));
        state.owners.insert("t2".into(), "p2".into());
        assert!(!fresh.matches(&state, Some("p1")));
        q.next = Some(Ok(sample("team", 94, 604800, 203)));
        q.update(&mut meters, &mut state, 0., 204.);
        assert_eq!(state.quota_check, json!({"checked":201.,"state":"delayed"}));
        assert_eq!(state.report["windows"][0]["used"], 0.);
    }
    #[test]
    fn delayed_first_log_preserves_early_week_but_switching_account_clears_verification() {
        let mut state = Snapshot::default();
        let mut meters = Meters::default();
        let mut q = Reconcile {
            next: Some(Ok(sample("first", 0, 605000, 201))),
            ..Default::default()
        };
        q.update(&mut meters, &mut state, 0., 202.);
        meters.add(
            205.,
            &sample("first", 94, 604800, 205).raw,
            Some(digest("first")),
        );
        meters.rebuild(0., 206.);
        q.update(&mut meters, &mut state, 0., 206.);
        assert_eq!(state.report["windows"][0]["used"], 0.);
        assert_eq!(state.quota_check["state"], "ok");
        meters.add(
            208.,
            &sample("other", 44, 604802, 208).raw,
            Some(digest("other")),
        );
        meters.rebuild(0., 209.);
        q.update(&mut meters, &mut state, 0., 209.);
        assert_eq!(state.quota_check, json!({"checked":null,"state":"account"}));
    }
    #[test]
    fn merge_before_writing_weekly_rows_preserves_verified_remaining_on_restart() -> Result<()> {
        let root = tempfile::tempdir()?;
        let db = crate::db::writer(&root.path().join("history.db"))?;
        let mut state = Snapshot::default();
        let mut meters = Meters::default();
        let add = |m: &mut Meters, used, reset, at| {
            m.add(
                at as f64,
                &sample("person", used, reset, at).raw,
                Some(digest("person")),
            );
            m.rebuild(0., at as f64 + 1.);
        };
        add(&mut meters, 94, 604800, 100);
        let mut q = Reconcile {
            next: Some(Ok(sample("person", 98, 604800, 180))),
            ..Default::default()
        };
        q.update(&mut meters, &mut state, 0., 181.);
        q.next = Some(Ok(sample("person", 1, 605000, 201)));
        q.update(&mut meters, &mut state, 0., 202.);
        assert_eq!(state.report["earlyAt"], 200.);
        meters.save_cycles(&db, 0., 202., 0., &[])?;
        let mut reopened = Meters::default();
        add(&mut reopened, 94, 604800, 100);
        add(&mut reopened, 1, 605006, 210);
        reopened.save_cycles(&db, 0., 211., 0., &[])?;
        let saved = db.query_row(
            "SELECT remainingAtReset,remainingReportedAt FROM weekly_unused WHERE start=0",
            [],
            |row| Ok((row.get::<_, f64>(0)?, row.get::<_, f64>(1)?)),
        )?;
        assert_eq!(saved, (2., 180.));
        Ok(())
    }
    #[test]
    fn polling_accelerates_only_for_matching_actual_notice_and_low_active_window() {
        let report = sample("account", 90, 604800, 100).report;
        for (kind, plan, expected) in [
            ("signal", "pro", 300),
            ("day", "plus", 300),
            ("announced", "pro", 30),
        ] {
            let feed = json!({"state":"ok","forecast":{"type":kind,"plan":plan}});
            assert_eq!(interval(&report, &feed, 200.), expected);
            assert_eq!(interval(&report, &feed, 604800.), 300);
        }
    }
}
