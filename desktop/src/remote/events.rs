use crate::{
    files::{next_line, tail_start},
    session::{Session, text},
};
use anyhow::Result;
use chrono::DateTime;
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    fs::File,
    io::{BufReader, Read, Seek, SeekFrom},
};

#[derive(PartialEq, Eq, Clone, Copy)]
enum Source {
    Direct,
    Notice,
    Counter(u64),
}

pub(super) struct Event {
    at: f64,
    source: Source,
    usage: bool,
    line: Value,
}

impl Event {
    fn turn(&self) -> &str {
        text(&self.line["payload"], "turn_id")
    }
    fn stamp(&self) -> (u64, &str) {
        (self.at.to_bits(), self.turn())
    }
    fn total(&self) -> u64 {
        if let Source::Counter(n) = self.source {
            n
        } else {
            0
        }
    }
    fn has_accounting(&self) -> bool {
        let data = &self.line["payload"]["usage"];
        let inputs = data["input_tokens"]
            .as_u64()
            .or(data["prompt_tokens"].as_u64());
        let cached = data["cached_input_tokens"]
            .as_u64()
            .or(data["input_tokens_details"]["cached_tokens"].as_u64());
        let writes = data["cache_write_input_tokens"].as_u64().unwrap_or(0);
        inputs
            .zip(cached)
            .is_some_and(|(i, c)| i < 1 << 53 && c.saturating_add(writes) <= i)
    }
}

fn matches(data: &Value, thread: &str) -> bool {
    data.get("thread_id").is_none_or(|id| id == thread)
}
fn output(v: &Value) -> Option<u64> {
    v.get("output_tokens")
        .unwrap_or(&v["completion_tokens"])
        .as_u64()
        .filter(|n| *n < 1 << 53)
}

/// The ledger also holds conversation events. Select only the numeric counters and their metadata.
pub(super) fn parse(raw: &[u8], thread: &str) -> Option<Event> {
    if raw.len() >= 65536 {
        return None;
    }
    let record: Value = serde_json::from_slice(raw).ok()?;
    if !matches(&record, thread) {
        return None;
    }
    let timestamp = text(&record, "timestamp");
    let at = DateTime::parse_from_rfc3339(timestamp)
        .ok()?
        .timestamp_micros() as f64
        / 1e6;
    let mut source = Source::Direct;
    let mut kind = text(&record, "type");
    let data = &record["payload"];
    let mut projected = if record["method"] == "thread/tokenUsage/updated" {
        let p = &record["params"];
        if p["threadId"] != thread {
            return None;
        }
        kind = "token_usage_record";
        source = Source::Notice;
        let last = &p["tokenUsage"]["last"];
        let total = p["tokenUsage"]["total"]["outputTokens"].as_u64();
        let turn = p["turnId"].as_str().unwrap_or("None");
        let id = total
            .map(|n| format!("usage:{turn}:{n}"))
            .unwrap_or_else(|| format!("usage:{turn}:at:{at:?}"));
        json!({"thread_id":thread,"turn_id":p["turnId"],"response_id":id,"usage":{"output_tokens":last["outputTokens"],
             "input_tokens":last["inputTokens"],"cached_input_tokens":last["cachedInputTokens"]}})
    } else if !data.is_object() || !matches(data, thread) {
        return None;
    } else if kind == "event_msg" && data["type"] == "token_count" {
        let info = &data["info"];
        if !matches(info, thread) {
            return None;
        }
        let last = &info["last_token_usage"];
        let total = output(&info["total_token_usage"])?;
        if output(last)? > total {
            return None;
        }
        kind = "token_usage_record";
        source = Source::Counter(total);
        json!({"thread_id":thread,"turn_id":data["turn_id"],"response_id":format!("counter:{total}"),"usage":last})
    } else if kind == "token_usage_record" && data["thread_id"] == thread {
        if data.get("response_id").is_some_and(|v| !v.is_string())
            || data.get("model").is_some_and(|v| !v.is_string())
        {
            return None;
        }
        json!({"thread_id":thread,"turn_id":data["turn_id"],"response_id":data["response_id"],"model":data["model"],
               "usage":data["usage"],"turn_token_usage":data["turn_token_usage"]})
    } else if kind == "turn_context" {
        json!({"turn_id":data["turn_id"],"model":data["model"],"effort":data["effort"]})
    } else if kind == "event_msg"
        && matches!(
            text(data, "type"),
            "task_started" | "task_complete" | "turn_aborted"
        )
    {
        json!({"type":data["type"],"turn_id":data["turn_id"]})
    } else {
        return None;
    };
    if ["turn_id", "model", "effort"]
        .iter()
        .any(|k| !projected[k].is_null() && !projected[k].is_string())
    {
        return None;
    }
    let usage = kind == "token_usage_record";
    if usage {
        output(&projected["usage"])?;
        // Discard unknown fields, including any free text attached to a usage event.
        for key in ["usage", "turn_token_usage"] {
            if let Some(obj) = projected[key].as_object_mut() {
                obj.retain(|k, _| {
                    matches!(
                        k.as_str(),
                        "input_tokens"
                            | "output_tokens"
                            | "prompt_tokens"
                            | "completion_tokens"
                            | "cached_input_tokens"
                            | "input_tokens_details"
                            | "prompt_tokens_details"
                            | "cache_write_input_tokens"
                    )
                });
            }
        }
    }
    Some(Event {
        at,
        source,
        usage,
        line: json!({"timestamp":timestamp,"type":kind,"payload":projected}),
    })
}

pub(super) fn log(
    mut file: File,
    len: u64,
    cutoff: f64,
    thread: &str,
    events: &mut Vec<Event>,
) -> Result<()> {
    let start = tail_start(&mut file, len, cutoff)?;
    file.seek(SeekFrom::Start(start))?;
    let mut input = BufReader::with_capacity(128 * 1024, file.take(len - start));
    let mut line = Vec::new();
    loop {
        let (count, complete) = next_line(&mut input, &mut line)?;
        if !complete {
            break;
        }
        if count < 65536
            && let Some(event) = parse(&line, thread)
        {
            events.push(event);
        }
    }
    Ok(())
}

pub(super) struct Reading {
    pub session: Session,
    pub activity: f64,
    pub next: f64,
    pub counter: bool,
}

pub(super) fn replay(
    thread: &str,
    mut events: Vec<Event>,
    now: f64,
    since: Option<f64>,
) -> Result<Reading> {
    let mut session = Session::new(thread);
    let mut next = events
        .iter()
        .filter(|e| e.at > now)
        .map(|e| e.at)
        .fold(f64::INFINITY, f64::min);
    events.retain(|e| e.at <= now);
    events.sort_by(|a, b| {
        a.at.total_cmp(&b.at)
            .then_with(|| a.total().cmp(&b.total()))
            .then_with(|| b.has_accounting().cmp(&a.has_accounting()))
    });
    let mut activity = 0.;
    let direct: HashSet<_> = events
        .iter()
        .filter(|e| e.usage && e.source == Source::Direct)
        .map(Event::stamp)
        .collect();
    let primary: HashSet<_> = events
        .iter()
        .filter(|e| e.usage && !matches!(e.source, Source::Counter(_)))
        .map(Event::turn)
        .collect();
    let mut seen = HashSet::new();
    let mut last = None;
    let mut counter = false;
    for event in &events {
        let at = event.at;
        let data = &event.line["payload"];
        if data["type"] == "task_started" {
            activity = at;
        }
        if let Source::Counter(total) = event.source {
            if !primary.is_empty()
                && (event.turn().is_empty()
                    || primary.contains("")
                    || primary.contains(event.turn()))
            {
                if !direct.is_empty() {
                    session.mark_notice(event.turn(), at);
                }
                last = Some(total.max(last.unwrap_or(0)));
                continue;
            }
            if let Some(prior) = last
                && (total <= prior || total - prior < output(&data["usage"]).unwrap_or_default())
            {
                continue;
            }
            last = Some(total);
        }
        if event.usage {
            let id = text(data, "response_id");
            let identity = if id.is_empty() {
                format!("stamp:{at:?}\0{}", event.turn())
            } else {
                format!("id:{id}")
            };
            if !seen.insert(identity)
                || event.source == Source::Notice && direct.contains(&event.stamp())
            {
                continue;
            }
        }
        let in_window = since.map_or(at > now - 60., |start| at >= start);
        if in_window || event.line["type"] == "event_msg" {
            let before = session.calls.len();
            session.feed(&event.line.to_string())?;
            if let Source::Counter(total) = event.source
                && session.calls.len() > before
            {
                session.calls[before].counter = Some(total);
                counter = true;
            }
            if since.is_none() && event.line["type"] != "event_msg" {
                next = next.min(at + 60.);
            }
        }
    }
    Ok(Reading {
        session,
        activity,
        next,
        counter,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn event(seconds: u32, id: &str) -> Event {
        let v = json!({"type":"token_usage_record","timestamp":format!("1970-01-01T00:01:{seconds:02}Z"),
            "payload":{"thread_id":"p","turn_id":"t","response_id":id,"usage":{"output_tokens":120}}});
        parse(v.to_string().as_bytes(), "p").unwrap()
    }
    #[test]
    fn future_and_repeated_events_do_not_inflate_speed() -> Result<()> {
        let r = replay(
            "p",
            vec![event(41, "one"), event(12, "one"), event(51, "two")],
            110.,
            None,
        )?;
        assert_eq!((r.session.minute_tokens(110.), r.next), (Some(120), 111.));
        Ok(())
    }
    #[test]
    fn a_late_notification_cannot_move_a_batch_into_the_minute() -> Result<()> {
        let raw = r#"{"timestamp":"1970-01-01T00:02:00Z","type":"event_msg","payload":{"type":"token_count","turn_id":"t","info":{"total_token_usage":{"output_tokens":120},"last_token_usage":{"output_tokens":120}}}}"#;
        let r = replay(
            "p",
            vec![event(0, "one"), parse(raw.as_bytes(), "p").unwrap()],
            122.,
            None,
        )?;
        assert!(r.session.calls.is_empty());
        Ok(())
    }
}
