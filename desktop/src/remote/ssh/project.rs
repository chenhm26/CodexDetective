//! Apply the usage allowlist a second time on the receiving desktop.
//! The field order is part of the previous client's JSONL replay format.
use crate::session::text;
use chrono::{DateTime, SecondsFormat, Utc};
use regex::Regex;
use serde::Serialize;
use serde_json::Value;
use std::sync::LazyLock;
static MODEL: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:[^\W_]|@cf/)[\w.:/@+()-]*$").unwrap());

#[derive(Serialize)]
pub struct Event<'a> {
    pub timestamp: String,
    #[serde(rename = "type")]
    kind: &'a str,
    payload: Payload<'a>,
}
#[derive(Serialize)]
#[serde(untagged)]
enum Payload<'a> {
    Usage {
        thread_id: &'a str,
        turn_id: &'a str,
        response_id: &'a str,
        model: &'a str,
        usage: Usage,
        #[serde(skip_serializing_if = "Option::is_none")]
        turn_token_usage: Option<Count>,
    },
    Context {
        turn_id: &'a str,
        model: &'a str,
        #[serde(skip_serializing_if = "Option::is_none")]
        effort: Option<&'a str>,
    },
    Message {
        #[serde(rename = "type")]
        event: &'a str,
        turn_id: &'a str,
        #[serde(skip_serializing_if = "Option::is_none")]
        info: Option<Notice>,
    },
}
#[derive(Serialize)]
struct Notice {
    last_token_usage: Usage,
    total_token_usage: Count,
}
#[derive(Serialize)]
struct Count {
    output_tokens: u64,
}
#[derive(Serialize)]
struct Usage {
    output_tokens: u64,
    #[serde(flatten)]
    input: Option<Inputs>,
}
#[derive(Serialize)]
struct Inputs {
    input_tokens: u64,
    cached_input_tokens: u64,
    cache_write_input_tokens: u64,
}

fn number(v: &Value) -> Option<u64> {
    v.as_u64().filter(|n| *n < 1 << 53)
}
fn inputs(v: &Value) -> Option<Inputs> {
    let input_tokens = number(&v["input_tokens"])?;
    let cached_input_tokens = number(&v["cached_input_tokens"])?;
    let cache_write_input_tokens = v.get("cache_write_input_tokens").map_or(Some(0), number)?;
    (cached_input_tokens + cache_write_input_tokens <= input_tokens).then_some(Inputs {
        input_tokens,
        cached_input_tokens,
        cache_write_input_tokens,
    })
}
fn usage(v: &Value) -> Option<Usage> {
    Some(Usage {
        output_tokens: number(&v["output_tokens"])?,
        input: inputs(v),
    })
}
fn tag(s: &str, response: bool) -> &str {
    if s.len() <= if response { 256 } else { 180 }
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:/-".contains(&b) || (response && b == b'+'))
        && (!response || !s.contains("://"))
    {
        s
    } else {
        ""
    }
}
fn model(s: &str) -> &str {
    if !s.contains("://") && s.chars().count() <= 200 && MODEL.is_match(s) {
        s
    } else {
        ""
    }
}
pub fn project<'a>(raw: &'a Value, id: &'a str, now: f64) -> Option<Event<'a>> {
    let data = &raw["payload"];
    if !data.is_object()
        || [raw, data]
            .iter()
            .any(|v| v.get("thread_id").is_some_and(|s| s != id))
    {
        return None;
    }
    let time = DateTime::parse_from_rfc3339(text(raw, "timestamp"))
        .ok()?
        .with_timezone(&Utc);
    if !(now - 15. * 86400. ..=now + 60.).contains(&(time.timestamp_micros() as f64 / 1e6)) {
        return None;
    }
    let timestamp = time.to_rfc3339_opts(
        if time.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        false,
    );
    let kind = text(raw, "type");
    let turn_id = tag(text(data, "turn_id"), false);
    let model = model(text(data, "model"));
    let payload = match kind {
        "turn_context" => {
            let effort = tag(text(data, "effort"), false);
            Payload::Context {
                turn_id,
                model,
                effort: (!effort.is_empty()).then_some(effort),
            }
        }
        "token_usage_record" if data["thread_id"] == id => {
            let usage = usage(&data["usage"])?;
            let total = number(&data["turn_token_usage"]["output_tokens"])
                .filter(|n| *n >= usage.output_tokens);
            Payload::Usage {
                thread_id: id,
                turn_id,
                response_id: tag(text(data, "response_id"), true),
                model,
                usage,
                turn_token_usage: total.map(|output_tokens| Count { output_tokens }),
            }
        }
        "event_msg" => {
            let event = text(data, "type");
            let info = match event {
                "task_started" | "task_complete" | "turn_aborted" => None,
                "token_count" => {
                    let fields = &data["info"];
                    if fields.get("thread_id").is_some_and(|s| s != id) {
                        return None;
                    }
                    let last = usage(&fields["last_token_usage"])?;
                    let total = number(&fields["total_token_usage"]["output_tokens"])
                        .filter(|n| *n >= last.output_tokens)?;
                    Some(Notice {
                        last_token_usage: last,
                        total_token_usage: Count {
                            output_tokens: total,
                        },
                    })
                }
                _ => return None,
            };
            Payload::Message {
                event,
                turn_id,
                info,
            }
        }
        _ => return None,
    };
    Some(Event {
        timestamp,
        kind,
        payload,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn old_reader_sees_identical_order_but_free_text_and_invalid_tokens_are_removed()
    -> anyhow::Result<()> {
        let mut row = json!({"timestamp":"2025-01-01T00:00:00Z","type":"token_usage_record","message":"secret","payload":{"thread_id":"abc","turn_id":"t","model":"a-b","response_id":"resp_123","quota":"secret","usage":{"output_tokens":9,"input_tokens":10,"cached_input_tokens":6,"comment":"secret"}}});
        let now = 1735689600.;
        let s = serde_json::to_string(&project(&row, "abc", now).unwrap())?;
        assert_eq!(
            s,
            r#"{"timestamp":"2025-01-01T00:00:00+00:00","type":"token_usage_record","payload":{"thread_id":"abc","turn_id":"t","response_id":"resp_123","model":"a-b","usage":{"output_tokens":9,"input_tokens":10,"cached_input_tokens":6,"cache_write_input_tokens":0}}}"#
        );
        row["payload"]["usage"]["cached_input_tokens"] = json!(11);
        row["payload"]["response_id"] = json!("https://example.org");
        let s = serde_json::to_string(&project(&row, "abc", now).unwrap())?;
        assert!(!s.contains("input_tokens") && !s.contains("secret") && !s.contains("https"));
        assert!(project(&row, "wrong", now).is_none());
        assert!(project(&row, "abc", now + 16. * 86400.).is_none());
        assert!(project(&row, "abc", now - 61.).is_none());
        row["payload"]["usage"]["output_tokens"] = json!(true);
        assert!(project(&row, "abc", now).is_none());
        Ok(())
    }
}
