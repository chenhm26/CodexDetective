//! Keep only supported bulletin fields. A public forecast cannot change an account's quota.
use crate::session::text;
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};

const DAY: i64 = 86_400;
const HOUR: i64 = 3600;
fn within(v: &Value, lo: i64, hi: i64) -> Option<i64> {
    v.as_i64().filter(|n| (lo..=hi).contains(n))
}
fn recent(events: &[Value]) -> Option<&Value> {
    events.iter().find(|e| e["kind"] != "credit")
}
fn event(v: &Value, checked: i64) -> Result<Value> {
    let at = within(&v["at"], checked - 14 * DAY, checked + 60).context("预告时间无效")?;
    let kind = text(v, "kind");
    ensure!(
        matches!(
            kind,
            "announcement" | "notice" | "signal" | "credit" | "withdrawn"
        ),
        "未知预告类型"
    );
    let mut item = json!({"kind":kind,"at":at});
    if let Some(plan) = v.get("plan") {
        ensure!(
            matches!(
                plan.as_str(),
                Some("plus" | "pro" | "free" | "business" | "enterprise" | "team" | "edu" | "go")
            ),
            "套餐无效"
        );
        item["plan"] = plan.clone();
    }
    if kind == "announcement" {
        let target = within(&v["target"], at + 1, at + 2 * DAY).context("预告时间超出范围")?;
        ensure!(v["deadline"].is_boolean(), "缺少预告时限");
        item["target"] = json!(target);
        item["deadline"] = v["deadline"].clone();
    }
    if v.get("dayStart").is_some() || v.get("dayEnd").is_some() {
        let start =
            within(&v["dayStart"], at - 25 * HOUR, at + 25 * HOUR).context("发放日期无效")?;
        let end =
            within(&v["dayEnd"], start + 23 * HOUR, start + 25 * HOUR).context("截止日期无效")?;
        ensure!(
            kind == "notice"
                && end > at
                && [start, end]
                    .iter()
                    .all(|t| matches!(t.rem_euclid(DAY), 25200 | 28800)),
            "日期与预告不符"
        );
        item["dayStart"] = json!(start);
        item["dayEnd"] = json!(end);
    }
    Ok(item)
}
fn window(v: &Value, bounds: (i64, i64), checked: i64, half_hours: bool) -> Option<Value> {
    let (lo, hi) = bounds;
    let start = within(&v["start"], lo, hi)?;
    let length = if half_hours { 2 } else { 3 };
    let end = within(&v["end"], start + HOUR, hi.min(start + length * HOUR))?;
    if end <= checked || half_hours && (start % 1800 != 0 || end % 1800 != 0) {
        return None;
    }
    Some(json!({"start":start,"end":end}))
}
fn forecast(data: &Value, events: &[Value], checked: i64) -> Result<Value> {
    let current = recent(events).unwrap_or(&Value::Null);
    let mut result = Value::Null;
    let (day, guess, estimate) = (&data["dayForecast"], &data["forecast"], &data["estimate"]);
    let mut bounds = None;
    if !day.is_null() {
        let end = current["dayEnd"].as_i64().context("缺少发放日期")?;
        let start = current["dayStart"].as_i64().context("缺少发放日期")?;
        ensure!(
            guess.is_null() && end > checked && day["dayStart"] == start && day["dayEnd"] == end,
            "日期缺少对应预告"
        );
        result = json!({"type":"day","dayStart":start,"dayEnd":end});
        bounds = Some((start, end));
    } else if !guess.is_null() {
        let target =
            within(&guess["time"], checked + 1, checked + 2 * DAY).context("预测时刻无效")?;
        result = match text(guess, "type") {
            "announced" if current["target"] == target => {
                json!({"type":"announced","time":target,"deadline":current["deadline"]})
            }
            "pattern"
                if target <= checked + DAY
                    && current["kind"] == "signal"
                    && events
                        .iter()
                        .filter(|e| e["kind"] == "announcement")
                        .count()
                        >= 2 =>
            {
                bounds = Some((target - 3 * HOUR, target + 3 * HOUR));
                json!({"type":"pattern","time":target})
            }
            _ => bail!("预测缺少对应预告"),
        }
    }
    if estimate["model"] == "gpt-6.3-astra" {
        if let Some(at) = estimate.get("signalAt") {
            if current["kind"] == "signal"
                && *at == current["at"]
                && (result.is_null() || result["type"] == "pattern")
                && let Some(t) = at.as_i64()
                && let Some(mut w) = window(estimate, (t + 20 * HOUR, t + 28 * HOUR), checked, true)
            {
                w["model"] = estimate["model"].clone();
                result = json!({"type":"signal","estimate":w});
            }
        } else if let Some(range) = bounds
            && let Some(mut w) = window(estimate, range, checked, false)
        {
            w["model"] = estimate["model"].clone();
            result["estimate"] = w;
        }
    }
    if result["type"] == "day"
        && result["estimate"].is_null()
        && let Some(range) = bounds
    {
        let reference = &data["referenceWindow"];
        if let Some(days) = within(&reference["days"], 2, 5)
            && let Some(mut w) = window(reference, range, checked, true)
        {
            w["days"] = json!(days);
            result["referenceWindow"] = w;
        }
    }
    if !result.is_null()
        && result["type"] != "pattern"
        && let Some(plan) = current.get("plan")
    {
        result["plan"] = plan.clone();
    }
    Ok(result)
}

#[derive(Clone)]
pub struct Feed(Value);
impl Default for Feed {
    fn default() -> Self {
        Self(json!({"state":"checking","checked":null,"events":[],"forecast":null}))
    }
}
impl Feed {
    pub fn decode(raw: &[u8], now: i64) -> Result<Self> {
        ensure!(raw.len() <= 16_384, "预告过大");
        let data: Value = serde_json::from_slice(raw)?;
        let checked = within(&data["checked"], 1, now + 120).context("预告检查时间无效")?;
        let events = data["events"].as_array().context("未提供预告列表")?;
        ensure!(data["schema"] == 2 && events.len() <= 8, "预告格式不支持");
        let events = events
            .iter()
            .map(|v| event(v, checked))
            .collect::<Result<Vec<_>>>()?;
        let forecast = forecast(&data, &events, checked)?;
        Ok(Self(
            json!({"state":"ok","checked":checked,"events":events,"forecast":forecast}),
        ))
    }

    pub fn failed(&mut self, reason: &str) {
        self.0["state"] = json!("offline");
        self.0["forecast"] = Value::Null;
        self.0["reason"] = json!(reason);
    }

    pub fn view(&self, now: i64, report: &Value) -> Value {
        let mut data = self.0.clone();
        if data["state"] == "ok"
            && !(-120..1800).contains(&(now - data["checked"].as_i64().unwrap_or_default()))
        {
            data["state"] = json!("stale");
            data["forecast"] = Value::Null;
        }
        let forecast = &mut data["forecast"];
        let kind = text(forecast, "type");
        let expires = match kind {
            "signal" => &forecast["estimate"]["end"],
            "day" => &forecast["dayEnd"],
            "announced" | "pattern" => &forecast["time"],
            _ => return data,
        };
        if expires.as_i64().is_none_or(|t| t <= now) {
            *forecast = Value::Null;
            return data;
        }
        if let Some(at) = report["earlyAt"].as_f64()
            && at > 0.
            && at <= now as f64
            && matches!(kind, "announced" | "day")
            && forecast.get("plan").is_none_or(|p| p == &report["plan"])
            && (kind != "day"
                || forecast["dayStart"]
                    .as_f64()
                    .is_some_and(|start| start <= at))
            && self.0["events"]
                .as_array()
                .and_then(|events| recent(events))
                .and_then(|e| e["at"].as_f64())
                .is_some_and(|when| at >= when)
        {
            *forecast = Value::Null;
            data["restoredAt"] = report["earlyAt"].clone();
        } else if let Some(obj) = forecast.as_object_mut() {
            obj.retain(|key, v| {
                !matches!(key.as_str(), "estimate" | "referenceWindow")
                    || v["end"].as_i64().is_some_and(|t| t > now)
            });
        }
        data
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const NOW: i64 = 1800000000;
    fn sample() -> Value {
        json!({"schema":2,"checked":NOW,"source":"do-not-display","events":[
            {"kind":"announcement","at":NOW-240,"target":NOW+1200,"deadline":true,"plan":"pro","account":"do-not-display"}],
            "forecast":{"time":NOW+1200,"type":"announced"}})
    }
    fn read(data: &Value) -> Result<Feed> {
        Feed::decode(&serde_json::to_vec(data)?, NOW)
    }
    #[test]
    fn hides_sources_and_withdraws_only_the_matching_account_notice() -> Result<()> {
        let data = read(&sample())?;
        let other = data.view(NOW, &json!({"plan":"plus","earlyAt":NOW-1}));
        assert_eq!(other["forecast"]["type"], "announced");
        assert!(!other.to_string().contains("do-not-display"));
        let matching = data.view(NOW, &json!({"plan":"pro","earlyAt":NOW-1}));
        assert!(matching["forecast"].is_null());
        assert_eq!(matching["restoredAt"], NOW - 1);
        assert_eq!(data.view(NOW + 1800, &Value::Null)["state"], "stale");
        Ok(())
    }
    #[test]
    fn a_credit_or_unverified_estimate_never_confirms_a_reset() {
        for kind in ["credit", "signal", "withdrawn", "notice"] {
            let mut raw = sample();
            raw["events"][0]["kind"] = json!(kind);
            assert!(read(&raw).is_err(), "{kind}");
        }
    }
    #[test]
    fn signal_needs_exact_evidence_and_a_live_window() -> Result<()> {
        let mut data = json!({"schema":2,"checked":NOW,"events":[{"kind":"signal","at":NOW}],
            "estimate":{"signalAt":NOW,"model":"gpt-6.3-astra","start":NOW+23*3600,"end":NOW+24*3600}});
        assert_eq!(
            read(&data)?.view(NOW, &Value::Null)["forecast"]["type"],
            "signal"
        );
        data["estimate"]["signalAt"] = json!(NOW - 1);
        assert!(read(&data)?.view(NOW, &Value::Null)["forecast"].is_null());
        Ok(())
    }
}
