//! Incremental rollout reader. Keep counters and correlation IDs, never conversation text.
use std::collections::{HashMap, HashSet, VecDeque};

use anyhow::{Result, bail, ensure};
use chrono::DateTime;
use serde::Deserialize;
use serde_json::{Value, json, value::RawValue};

use crate::{digest, pricing};

#[derive(Deserialize)]
struct Event<'a> {
    #[serde(rename = "type")]
    kind: &'a str,
    timestamp: &'a str,
    #[serde(borrow)]
    payload: &'a RawValue,
}

#[derive(Default, Deserialize)]
#[serde(from = "Value")]
struct Counts {
    input_tokens: Option<u64>,
    output_tokens: Option<u64>,
    cached_input_tokens: Option<u64>,
    cache_write_input_tokens: Option<u64>,
}

impl From<Value> for Counts {
    fn from(v: Value) -> Self {
        let field = |key: &str, alias: &str| v.get(key).unwrap_or(&v[alias]);
        let number = |n: &Value| n.as_u64().filter(|n| valid(*n));
        let details = field("input_tokens_details", "prompt_tokens_details");
        Self {
            input_tokens: number(field("input_tokens", "prompt_tokens")),
            output_tokens: number(field("output_tokens", "completion_tokens")),
            cached_input_tokens: number(
                v.get("cached_input_tokens")
                    .unwrap_or(&details["cached_tokens"]),
            ),
            cache_write_input_tokens: v.get("cache_write_input_tokens").map_or(Some(0), number),
        }
    }
}

#[derive(Deserialize)]
struct Usage {
    thread_id: String,
    turn_id: Option<String>,
    response_id: Option<String>,
    model: Option<String>,
    usage: Counts,
    turn_token_usage: Option<Counts>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Accounting {
    pub inputs: u64,
    pub cached: u64,
    pub writes: u64,
}

fn valid(n: u64) -> bool {
    n < 1 << 53
}

impl Counts {
    fn accounting(&self) -> Option<Accounting> {
        let inputs = self.input_tokens?;
        let cached = self.cached_input_tokens?;
        let writes = self.cache_write_input_tokens?;
        (valid(inputs) && cached.checked_add(writes)? <= inputs).then_some(Accounting {
            inputs,
            cached,
            writes,
        })
    }
    fn output(&self) -> Option<u64> {
        self.output_tokens.filter(|n| valid(*n))
    }
    fn fields(&self) -> [Option<u64>; 3] {
        [
            self.input_tokens,
            self.cached_input_tokens,
            self.cache_write_input_tokens,
        ]
    }
}

#[derive(Clone, Debug, Default)]
pub struct Call {
    pub at: f64,
    pub turn: String,
    pub response: String,
    pub selected: String,
    pub requested: String,
    pub effort: String,
    pub output: u64,
    pub rate: Option<f64>,
    pub counts: Option<Accounting>,
    pub raw_counts: [Option<u64>; 3],
    pub counter: Option<u64>,
}

impl Call {
    /// Same identities as preview.history.identity, including Python's integral float spelling.
    pub fn uid(&self, key: &str, provider: &str) -> String {
        let id = if let Some(counter) = self.counter {
            format!("counter\0{key}\0{}\0{counter}", self.turn)
        } else if self.response.is_empty() {
            format!(
                "event\0{key}\0{}\0{:?}\0{}",
                self.turn, self.at, self.output
            )
        } else {
            format!("id\0{provider}\0{}", self.response)
        };
        digest(&id)
    }
}

#[derive(Default)]
struct Compaction {
    at: f64,
    marker: bool,
    id: String,
    trigger: String,
}

#[derive(Default)]
struct Turn {
    id: String,
    response: String,
    selected: String,
    effort: String,
    ready: Option<f64>,
    started: Option<f64>,
    ended: Option<(f64, &'static str)>,
    latest: Option<f64>,
    last_output: Option<f64>,
    last_usage: Option<f64>,
    batches: u64,
    total: Option<u64>,
    nano: Option<i64>,
    unpriced: bool,
    tools: HashMap<String, &'static str>,
    compactions: VecDeque<Compaction>,
    provisional: Vec<Call>,
}

#[derive(Clone)]
pub struct Replay {
    cursor: crate::files::Cursor,
    turn: String,
    response: String,
    at: Option<f64>,
    output: u64,
    cost: Option<f64>,
    partial: bool,
    compression: Option<Value>,
}

#[derive(Default)]
pub struct Session {
    pub thread: String,
    turn: Turn,
    seen: VecDeque<String>,
    last_counter: Option<u64>,
    pub calls: Vec<Call>,
    pub superseded: Vec<Call>,
    pub limits: Vec<(f64, Value)>,
    pub reroutes: HashMap<String, HashSet<String>>,
    pub invalid: usize,
}

pub fn text<'a>(data: &'a Value, key: &str) -> &'a str {
    data[key].as_str().unwrap_or_default()
}

fn agrees(data: &Value, key: &str, id: &str) -> bool {
    data[key].is_null() || data[key] == id
}

fn usage_kind(kind: &str) -> bool {
    kind.starts_with("token_usage") || kind.starts_with("token_count")
}

fn has_counters(data: &Value) -> bool {
    data.get("last_token_usage").is_some()
        || data.get("total_token_usage").is_some()
        || data["usage"].get("output_tokens").is_some()
        || data["usage"].get("completion_tokens").is_some()
}

fn check_unknown(kind: &str, data: &Value, thread: &str) -> Result<()> {
    let info = &data["info"];
    if agrees(data, "thread_id", thread) && agrees(info, "thread_id", thread) {
        ensure!(
            !usage_kind(kind) && !has_counters(data) && !has_counters(info),
            "无法识别用量事件格式"
        );
    }
    Ok(())
}

impl Session {
    pub fn new(thread: &str) -> Self {
        Self {
            thread: thread.into(),
            ..Self::default()
        }
    }

    fn begin(&mut self, id: String, at: Option<f64>) {
        self.turn = Turn {
            id,
            started: at,
            ready: at,
            ..Turn::default()
        };
    }

    pub fn feed(&mut self, line: &str) -> Result<()> {
        let event: Event = serde_json::from_str(line)?;
        if !matches!(
            event.kind,
            "token_usage_record" | "event_msg" | "turn_context" | "compacted"
        ) {
            // Ignore ordinary metadata and conversation items without decoding their bodies.
            let raw = event.payload.get();
            if !matches!(event.kind, "response_item" | "session_meta")
                && (usage_kind(event.kind)
                    || raw.contains("\"usage\"")
                    || raw.contains("_token_usage\""))
            {
                return check_unknown(event.kind, &serde_json::from_str(raw)?, &self.thread);
            }
            return Ok(());
        }
        let stamp = DateTime::parse_from_rfc3339(event.timestamp)?;
        let at = stamp.timestamp_micros() as f64 / 1e6;
        if event.kind == "token_usage_record" {
            return self.usage(at, serde_json::from_str(event.payload.get())?);
        }
        let data: Value = serde_json::from_str(event.payload.get())?;
        ensure!(
            data.is_object() && (data["turn_id"].is_null() || data["turn_id"].is_string()),
            "无效的轮次"
        );
        let turn = text(&data, "turn_id");
        let same = turn.is_empty() || self.turn.id == turn;
        let kind = if event.kind == "event_msg" {
            text(&data, "type")
        } else {
            event.kind
        };
        match kind {
            "task_started" => self.begin(turn.into(), Some(at)),
            "turn_context" => {
                if !same {
                    self.begin(turn.into(), None);
                }
                self.turn.selected = text(&data, "model").into();
                self.turn.effort = text(&data, "effort").into();
            }
            "task_complete" | "turn_aborted" if same || self.turn.id.is_empty() => {
                self.turn.ended = Some((
                    at,
                    if kind == "task_complete" {
                        "complete"
                    } else {
                        "aborted"
                    },
                ));
                self.turn.tools.clear();
            }
            "token_count" if agrees(&data, "thread_id", &self.thread) => {
                if data["rate_limits"].is_object() {
                    self.limits.push((at, data["rate_limits"].clone()));
                }
                if (same || self.turn.id.is_empty()) && !self.finished() {
                    self.notice(at, &data)?;
                }
            }
            "compacted" | "context_compacted" => self.compaction(at, kind, &data),
            "model_reroute" => {
                let turn = if turn.is_empty() { &self.turn.id } else { turn };
                let model = text(&data, "to_model");
                if !model.is_empty() && !turn.is_empty() {
                    self.reroutes
                        .entry(turn.into())
                        .or_default()
                        .insert(model.into());
                }
            }
            _ if same && !self.finished() => {
                check_unknown(kind, &data, &self.thread)?;
                let id = text(&data, "call_id");
                if !id.is_empty() {
                    match kind {
                        "exec_command_begin" | "patch_apply_begin" | "mcp_tool_call_begin" => {
                            self.turn.tools.insert(id.into(), "tool");
                        }
                        "exec_approval_request" | "apply_patch_approval_request" => {
                            self.turn.tools.insert(id.into(), "approval");
                        }
                        "exec_command_end" | "patch_apply_end" | "mcp_tool_call_end" => {
                            self.turn.tools.remove(id);
                        }
                        _ => {}
                    }
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn usage(&mut self, at: f64, data: Usage) -> Result<()> {
        if data.thread_id != self.thread {
            return Ok(());
        }
        let Some(output) = data.usage.output() else {
            bail!("无效的输出计数")
        };
        let turn = data
            .turn_id
            .filter(|t| !t.is_empty())
            .unwrap_or_else(|| self.turn.id.clone());
        let response = data.response_id.unwrap_or_default();
        let identity = if response.is_empty() {
            format!("event\0{at}\0{turn}\0{output}")
        } else {
            format!("id\0{response}")
        };
        if self.seen.contains(&identity) {
            return Ok(());
        }
        if self.seen.len() == 128 {
            self.seen.pop_front();
        }
        self.seen.push_back(identity);
        if !self.turn.provisional.is_empty()
            && (turn == self.turn.id || (self.turn.id.is_empty() && !self.finished()))
        {
            // A token_count notice is only a fallback. Remove even a previously committed one.
            self.superseded.append(&mut self.turn.provisional);
            while self
                .calls
                .last()
                .is_some_and(|c| c.counter.is_some() && c.turn == self.turn.id)
            {
                self.calls.pop();
            }
            self.turn.id = turn;
            self.turn.ready = self.turn.started;
            self.turn.batches = 0;
            self.turn.nano = None;
            self.turn.unpriced = false;
            self.turn.last_output = None;
            self.turn.last_usage = None;
        } else if turn != self.turn.id {
            self.begin(turn, None);
        }
        let total = data
            .turn_token_usage
            .and_then(|c| c.output())
            .filter(|n| *n >= output);
        self.record(
            Call {
                at,
                output,
                response,
                requested: data.model.unwrap_or_default(),
                counts: data.usage.accounting(),
                raw_counts: data.usage.fields(),
                ..Call::default()
            },
            total,
        );
        Ok(())
    }

    fn notice(&mut self, at: f64, data: &Value) -> Result<()> {
        let info = &data["info"];
        // Quota-only notices may omit info or set it to null.
        if info.is_null() {
            ensure!(
                !has_counters(data)
                    && (data.get("rate_limits").is_some() || data.get("info").is_some()),
                "无法识别用量通知格式"
            );
            return Ok(());
        }
        if !agrees(info, "thread_id", &self.thread) {
            return Ok(());
        }
        let counts = Counts::from(info["last_token_usage"].clone());
        // Older notices following an official batch only marked the end of tool wait.
        let direct = self.turn.latest.is_some() && self.turn.provisional.is_empty();
        if direct && counts.output().is_some() && info.get("total_token_usage").is_none() {
            self.mark_notice(text(data, "turn_id"), at);
            return Ok(());
        }
        let all = Counts::from(info["total_token_usage"].clone());
        let (Some(output), Some(counter)) = (counts.output(), all.output()) else {
            bail!("无法识别用量通知的本次或累计输出计数");
        };
        ensure!(output <= counter, "本次输出超过累计输出");
        if direct {
            self.mark_notice(text(data, "turn_id"), at);
        }
        if self
            .last_counter
            .is_some_and(|n| counter <= n || counter - n < output)
        {
            return Ok(());
        }
        self.last_counter = Some(counter);
        if direct {
            return Ok(());
        }
        if self.turn.id.is_empty() {
            self.turn.id = text(data, "turn_id").into();
        }
        self.record(
            Call {
                at,
                output,
                counter: Some(counter),
                counts: counts.accounting(),
                raw_counts: counts.fields(),
                ..Call::default()
            },
            None,
        );
        Ok(())
    }

    fn record(&mut self, mut call: Call, total: Option<u64>) {
        let t = &mut self.turn;
        call.turn = t.id.clone();
        call.selected = t.selected.clone();
        call.effort = t.effort.clone();
        if let Some(start) = t.ready.filter(|start| *start < call.at) {
            call.rate = Some(call.output as f64 / (call.at - start));
        }
        t.tools.clear();
        t.total = total;
        t.latest = Some(call.at);
        t.response.clone_from(&call.response);
        t.ready = t.latest;
        t.batches = t.batches.saturating_add(call.output);
        if call.output > 0 {
            t.last_output = Some(t.last_output.unwrap_or_default().max(call.at));
        }
        if call.output > 0 || call.raw_counts[0].is_some_and(|n| n > 0) {
            t.last_usage = Some(t.last_usage.unwrap_or_default().max(call.at));
        }
        match pricing::price(&call).and_then(|nano| t.nano.unwrap_or_default().checked_add(nano)) {
            Some(amount) => t.nano = Some(amount),
            None => t.unpriced = true,
        }
        if call.counter.is_some() {
            t.provisional.push(call.clone());
        }
        self.calls.push(call);
    }

    fn compaction(&mut self, at: f64, kind: &str, data: &Value) {
        if self.finished() || self.turn.started.is_some_and(|start| at < start) {
            return;
        }
        let latest = &data["latest_token_usage_record"];
        let Some(turn) = [
            self.turn.id.as_str(),
            text(data, "turn_id"),
            text(latest, "turn_id"),
        ]
        .into_iter()
        .find(|id| !id.is_empty()) else {
            return;
        };
        if [data, latest]
            .iter()
            .any(|d| !agrees(d, "thread_id", &self.thread) || !agrees(d, "turn_id", turn))
        {
            return;
        }
        if self.turn.id.is_empty() {
            self.begin(turn.into(), None);
        }
        let marker = kind == "compacted";
        let id = data["compaction_response_id"]
            .as_str()
            .unwrap_or_else(|| text(data, "response_id"));
        let trigger = match text(data, "trigger") {
            "manual" => "manual",
            "auto" => "auto",
            _ => "",
        };
        let entries = &mut self.turn.compactions;
        for prior in entries.iter_mut() {
            let duplicate = if !id.is_empty() && !prior.id.is_empty() {
                id == prior.id
            } else {
                at == prior.at || (marker != prior.marker && (at - prior.at).abs() <= 2.)
            };
            if duplicate {
                if prior.id.is_empty() {
                    prior.id = id.into();
                }
                if prior.trigger.is_empty() || trigger == "manual" {
                    prior.trigger = trigger.into();
                }
                return;
            }
        }
        if entries.len() == 64 {
            entries.pop_front();
        }
        entries.push_back(Compaction {
            at,
            marker,
            id: id.into(),
            trigger: trigger.into(),
        });
    }

    fn compression(&self, now: f64) -> Option<Value> {
        let last = self.turn.last_usage?;
        let items: Vec<_> = self
            .turn
            .compactions
            .iter()
            .filter(|c| c.trigger != "manual" && (now - 600. ..=now).contains(&c.at))
            .collect();
        if self.finished() || items.len() < 3 || last > now || !items.iter().any(|i| i.at < last) {
            return None;
        }
        Some(
            json!({"count":items.len(),"auto":items.iter().all(|c|c.trigger=="auto"),"at":items.iter().map(|c|c.at).reduce(f64::max)}),
        )
    }

    pub fn finished(&self) -> bool {
        self.turn.ended.is_some()
    }

    pub(crate) fn last_output(&self) -> f64 {
        self.turn.last_output.unwrap_or_default()
    }

    pub(crate) fn continuing(&self, now: f64) -> bool {
        !self.finished()
            && self
                .turn
                .last_output
                .is_some_and(|at| (now - 3600.0..=now).contains(&at))
    }

    pub(crate) fn selected(&self) -> &str {
        &self.turn.selected
    }

    pub(crate) fn mark_notice(&mut self, turn: &str, at: f64) {
        if (turn.is_empty() || self.turn.id == turn)
            && self.turn.ready == self.turn.latest
            && self.turn.latest.is_some_and(|t| at > t)
        {
            self.turn.ready = Some(at);
        }
    }

    pub fn minute(&self, now: f64) -> impl Iterator<Item = &Call> {
        self.calls
            .iter()
            .filter(move |c| now - 60. < c.at && c.at <= now)
    }

    pub fn minute_tokens(&self, now: f64) -> Option<u64> {
        let mut calls = self.minute(now).peekable();
        if calls.peek().is_none() && self.turn.latest.is_none() {
            return None;
        }
        Some(calls.fold(0_u64, |n, c| n.saturating_add(c.output)))
    }

    pub fn trim_live(&mut self, now: f64) {
        let old = self.calls.len().saturating_sub(30);
        let mut index = 0;
        self.calls.retain(|c| {
            let keep = index >= old || c.at > now - 60.;
            index += 1;
            keep
        });
        self.limits.clear();
        self.superseded.clear();
        self.reroutes.clear();
    }

    pub fn state(&self, now: f64, indexed: f64) -> Value {
        let t = &self.turn;
        let minute = self.minute_tokens(now);
        let activity = if t.tools.values().any(|v| *v == "approval") {
            Some("approval")
        } else {
            t.tools.values().next().copied()
        };
        json!({
            "minute_tokens":minute,
            "rate":minute.map(|tokens| crate::history::tenth(tokens as f64/60.)),
            "total":t.total,"turn_usd":t.nano.map(pricing::usd),
            "turn_partial":t.unpriced || Some(t.batches)!=t.total,
            "finished":self.finished(),
            "active":!self.finished() && (indexed>=(now-3600.).floor() || self.continuing(now)) && (t.started.is_some() || t.latest.is_some() || activity.is_some()),
            "outcome":t.ended.map(|(_,s)|s),"endedAt":t.ended.map(|(at,_)|at),
            "startedAt":t.started,"activity":activity,"compaction":self.compression(now),"lastOutput":t.last_output
        })
    }

    pub fn latest(&self) -> Option<&Call> {
        self.turn.latest.and(self.calls.last())
    }

    pub fn replay(&self, cursor: &crate::files::Cursor, now: f64) -> Replay {
        let t = &self.turn;
        Replay {
            cursor: cursor.clone(),
            turn: t.id.clone(),
            response: t.response.clone(),
            at: t.latest,
            output: t.batches,
            cost: t.nano.map(pricing::usd),
            partial: t.unpriced,
            compression: self.compression(now),
        }
    }

    pub fn complete(&self, cursor: &crate::files::Cursor, full: &Replay, row: &mut Value) {
        let t = &self.turn;
        if full.cursor != *cursor || t.id != full.turn {
            return;
        }
        if t.latest.is_some()
            && full.at == t.latest
            && full.response == t.response
            && t.total == Some(full.output)
        {
            row["turn_usd"] = json!(full.cost);
            row["turn_partial"] = json!(full.partial);
        }
        if row["compaction"].is_null()
            && !self.finished()
            && let Some(value) = &full.compression
        {
            row["compaction"] = value.clone();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn emit(s: &mut Session, kind: &str, payload: Value) {
        let event = json!({"type":kind,"timestamp":"2026-12-30T00:00:00Z","payload":payload});
        s.feed(&event.to_string()).unwrap();
    }

    #[test]
    fn added_tool_metadata_does_not_change_activity() {
        let mut s = Session::new("t");
        emit(
            &mut s,
            "event_msg",
            json!({"type":"exec_command_begin","call_id":"a","usage":{"cpu":10}}),
        );
        assert_eq!(s.state(10., 10.)["activity"], "tool");
    }

    #[test]
    fn an_approval_is_active_until_a_matching_completion() {
        let mut s = Session::new("t");
        emit(
            &mut s,
            "event_msg",
            json!({"type":"task_started","turn_id":"a"}),
        );
        emit(
            &mut s,
            "event_msg",
            json!({"type":"exec_approval_request","turn_id":"a","call_id":"k"}),
        );
        emit(
            &mut s,
            "event_msg",
            json!({"type":"task_complete","turn_id":"b"}),
        );
        assert_eq!(s.state(10., 10.)["activity"], "approval");
        emit(
            &mut s,
            "event_msg",
            json!({"type":"turn_aborted","turn_id":"a"}),
        );
        assert_eq!(s.state(10., 10.)["active"], false);
    }

    #[test]
    fn official_usage_supersedes_a_previously_published_notice() {
        let mut s = Session::new("t");
        let notice = json!({"type":"token_count","info":{"last_token_usage":{"output_tokens":11},"total_token_usage":{"output_tokens":103}}});
        emit(&mut s, "event_msg", notice.clone());
        emit(&mut s, "event_msg", notice);
        assert_eq!(s.calls.len(), 1);
        emit(
            &mut s,
            "token_usage_record",
            json!({"thread_id":"t","turn_id":"a","usage":{"completion_tokens":15}}),
        );
        assert_eq!(s.superseded[0].counter, Some(103));
        assert_eq!(
            s.calls.iter().map(|c| c.output).collect::<Vec<_>>(),
            vec![15]
        );
    }

    #[test]
    fn a_malformed_record_does_not_consume_the_response_id() {
        let mut s = Session::new("t");
        let mut record = json!({"type":"token_usage_record","timestamp":"2026-12-30T00:00:00Z","payload":{"thread_id":"t","response_id":"r","usage":{"output_tokens":true}}});
        assert!(s.feed(&record.to_string()).is_err());
        record["payload"]["usage"]["output_tokens"] = json!(0);
        s.feed(&record.to_string()).unwrap();
        assert_eq!(s.latest().unwrap().output, 0);
    }

    #[test]
    fn the_chart_limit_does_not_truncate_the_measured_minute() {
        let mut s = Session::new("t");
        for n in 0..60 {
            emit(
                &mut s,
                "token_usage_record",
                json!({"thread_id":"t","response_id":n.to_string(),"usage":{"output_tokens":10}}),
            );
        }
        let now = s.calls[0].at;
        s.trim_live(now);
        assert_eq!(s.minute_tokens(now), Some(600));
        s.trim_live(now + 60.);
        assert_eq!(s.minute_tokens(now + 60.), Some(0));
    }

    #[test]
    fn only_current_threads_measured_output_belongs_to_the_last_minute() {
        let mut session = super::Session::new("thread");
        for (at, id, thread) in [
            (40, "old", "thread"),
            (92, "r", "thread"),
            (93, "r", "thread"),
            (95, "s", "other"),
            (101, "future", "thread"),
        ] {
            session.feed(&format!(r#"{{"timestamp":"1970-01-01T00:0{}:{:02}Z","type":"token_usage_record","payload":{{"thread_id":"{}","response_id":"{}","usage":{{"output_tokens":60}}}}}}"#,at/60,at%60,thread,id)).unwrap();
        }
        assert_eq!(session.minute_tokens(100.), Some(60));
    }
}
