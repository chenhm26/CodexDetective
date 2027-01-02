//! React 只能发送预先定义的动作。路径由原生文件对话框或本机索引提供。
use crate::{
    preferences::{Settings, valid_key},
    session::text,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};

pub const SSH_SETTINGS: &str = "codex://settings/connections/ssh";
pub fn external(url: &str) -> bool {
    matches!(
        url,
        SSH_SETTINGS
            | "https://learn.chatgpt.com/docs/pricing"
            | "https://developers.openai.com/api/docs/pricing/"
    )
}
pub fn hex(s: &str, size: usize) -> bool {
    s.len() == size
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn outline(s: &str) -> Option<Vec<u8>> {
    if s.is_empty() {
        return Some(vec![]);
    }
    if s.len() != 1280 {
        return None;
    }
    let bytes = STANDARD.decode(s).ok()?;
    if bytes.len() != 960 {
        return None;
    }
    for (i, &[a, b, c, d]) in bytes.as_chunks::<4>().0.iter().enumerate() {
        if a > b || b > 240 || !((c == 0 && d == 0) || (b <= c && c < d && d <= 240)) {
            return None;
        }
        if (110..148).contains(&i) && !(a..b).contains(&120) && !(c..d).contains(&120) {
            return None;
        }
    }
    Some(bytes)
}

fn fields(action: &str, data: &Value, checking: bool) -> Option<&'static [&'static str]> {
    if !cfg!(windows) && action.starts_with("window.rules.") {
        return None;
    }
    Some(match action {
        "checks.inspect"
        | "checks.refresh"
        | "checks.find"
        | "config.inspect"
        | "config.open"
        | "disk.inspect"
        | "window.minimize"
        | "window.toggle"
        | "window.close"
        | "window.drag"
        | "window.rules.inspect"
        | "quota.refresh"
        | "update.check"
        | "capture.cancel"
        | "import"
        | "ready" => &[],
        "local.read" => &["path", "base"],
        "report.save" => &["format", "encoded"],
        "checks.open" => &["selection"],
        "checks.probe" | "update.restart" | "capture.start" => &["confirm"],
        "protection.inspect" => &["topic"],
        "protection.apply" | "protection.undo" => &["topic", "selection", "revision", "confirm"],
        "config.enable" | "config.disable" | "config.undo" | "window.rules.apply"
        | "window.rules.undo" => &["revision", "confirm"],
        "config.restore" => &["selection", "revision", "confirm"],
        "disk.open" => &["location"],
        "window.resize" => &["edge"],
        "window.outline" => &["mask"],
        #[cfg(target_os = "linux")]
        "window.presented" => &[],
        "window.choose" => &["choice", "value"],
        "preferences" => &["value"],
        "sync.control" => &["op", "code"],
        "peaks.control" => &["op"],
        "notice" => &["kind"],
        "pin" | "compact" => &["enabled"],
        #[cfg(target_os = "linux")]
        "dual.signal" => &[],
        "mini.activity" => &["height"],
        "billing.day" => &["day"],
        "records" if data.get("page").is_some() => &["key", "page", "differences", "snapshot"],
        "records" => &["key"],
        "records.close" => &["key", "snapshot"],
        "export" if data.get("snapshot").is_some() => &["key", "differences", "snapshot"],
        "export" => &["key", "differences"],
        "probe" => &["key", "model", "confirm"],
        "selfcheck" if checking => &["stage", "ok"],
        _ => return None,
    })
}

pub fn valid_model(s: &str) -> bool {
    (1..=200).contains(&s.len())
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._:/+-".contains(&b))
}

pub struct Request {
    pub id: u64,
    pub action: String,
    pub data: Value,
}

impl Request {
    pub fn decode(raw: &str, secret: &str, checking: bool) -> Option<Self> {
        if raw.len() > 8 * 1024 * 1024 + 8192 {
            return None;
        }
        let mut packet: Value = serde_json::from_str(raw).ok()?;
        if packet["document"] != secret {
            return None;
        }
        let data = packet["body"].take();
        let action = text(&data, "action");
        if raw.len() > 8192 && action != "report.save" {
            return None;
        }
        let id = data["id"].as_u64()?;
        let allowed = fields(action, &data, checking)?;
        if !(1..(1 << 53)).contains(&id)
            || data.as_object()?.len() != allowed.len() + 2
            || allowed.iter().any(|f| data.get(f).is_none())
        {
            return None;
        }
        for field in allowed {
            let value = &data[*field];
            let s = value.as_str().unwrap_or_default();
            let valid = match *field {
                "enabled" | "differences" | "ok" => value.is_boolean(),
                "confirm" => value == true,
                "key" => valid_key(s),
                "model" => valid_model(s),
                "format" => matches!(s, "csv" | "xlsx"),
                "encoded" => !s.is_empty() && s.len() <= 8 * 1024 * 1024,
                "page" => value.as_u64().is_some_and(|n| (1..1 << 53).contains(&n)),
                "revision" => hex(s, 64),
                "snapshot" => {
                    hex(s, 32) || (value.is_null() && action == "records" && data["page"] == 1)
                }
                "day" => value.as_u64().is_some_and(|n| (1..=31).contains(&n)),
                "height" => matches!(value.as_u64(), Some(0 | 64..=380)),
                "mask" => value.is_string() && outline(s).is_some(),
                "edge" => matches!(s, "n" | "s" | "w" | "e" | "nw" | "sw" | "ne" | "se"),
                "kind" => matches!(
                    s,
                    "done"
                        | "stall"
                        | "compact"
                        | "disk"
                        | "diagnostic"
                        | "config"
                        | "diff"
                        | "slow"
                        | "low"
                        | "restored"
                        | "account"
                        | "many"
                ),
                "choice" => matches!(s, "tray" | "exit" | "cancel"),
                "value" if action == "window.choose" => {
                    value.is_null()
                        || (Settings::parse(value.clone()).is_ok()
                            && value["closeAction"] == data["choice"])
                }
                "value" => Settings::parse(value.clone()).is_ok(),
                "topic" => {
                    matches!(s, "mcp" | "compact")
                        || cfg!(windows) && matches!(s, "browser" | "encoding")
                }
                "selection" if action.starts_with("protection.") && data["topic"] != "mcp" => {
                    s == "default"
                }
                "selection" => hex(s, 32),
                "location" => {
                    (s.len() >= 3 && s.len() <= 12 && s.bytes().all(|c| c.is_ascii_lowercase()))
                        || s.strip_prefix("git-").is_some_and(valid_key)
                }
                "op" if action == "sync.control" => {
                    matches!(s, "create" | "join" | "show" | "off" | "refresh")
                }
                "op" => {
                    matches!(
                        s,
                        "status"
                            | "refresh"
                            | "join"
                            | "joinAll"
                            | "joinModels"
                            | "joinPeriods"
                            | "leave"
                    ) || crate::peaks::periods::allowed(s)
                }
                "code" if data["op"] == "join" => {
                    s.len() == 40
                        && s.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
                }
                "code" => value == "",
                "path" => {
                    matches!(s, "/sessions/1" | "/sessions/24")
                        || s.strip_prefix("/history?").is_some_and(|query| {
                            query.len() <= 4096 && !query.contains(['#', '\0'])
                        })
                }
                "base" => value.is_null() || hex(s, 32),
                "stage" => !s.is_empty() && s.len() <= 120,
                _ => false,
            };
            if !valid {
                return None;
            }
        }
        Some(Self {
            id,
            action: action.into(),
            data,
        })
    }
    pub fn result(&self, value: Value) -> Value {
        json!({"id":self.id,"result":value})
    }
    pub fn error(&self, reason: &str) -> Value {
        json!({"id":self.id,"error":reason})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn accept(body: Value) -> bool {
        let raw = json!({"document":"valid","body":body}).to_string();
        Request::decode(&raw, "valid", false).is_some()
    }
    #[test]
    fn only_linux_accepts_a_paint_ticket_without_payload() {
        assert_eq!(
            accept(json!({"id":7,"action":"window.presented"})),
            cfg!(target_os = "linux")
        );
        assert!(!accept(
            json!({"id":7,"action":"window.presented","height":0})
        ));
        assert!(!accept(json!({"id":0,"action":"window.presented"})));
    }
    #[test]
    fn only_linux_accepts_a_relay_signal_without_message_data() {
        assert_eq!(
            accept(json!({"id":1,"action":"dual.signal"})),
            cfg!(target_os = "linux")
        );
        assert!(!accept(
            json!({"id":1,"action":"dual.signal","data":"extra"})
        ));
        assert!(!accept(json!({"id":0,"action":"dual.signal"})));
    }
    #[test]
    fn board_only_accepts_fixed_period_choices_and_no_caller_scores_or_dates() {
        let request = |op: &str| json!({"id":1,"action":"peaks.control","op":op});
        for op in [
            "all",
            "day",
            "prev-week",
            "quarter",
            "prev-year",
            "joinPeriods",
        ] {
            assert!(accept(request(op)));
        }
        for op in ["prev-all", "prev-prev-day", "yesterday", "2025-01-01"] {
            assert!(!accept(request(op)));
        }
        for field in ["start", "days", "speed", "at", "token"] {
            let mut forged = request("day");
            forged[field] = json!(1);
            assert!(!accept(forged));
        }
    }
    #[test]
    fn bridge_rejects_wrong_document_unknown_fields_and_unconfirmed_actions() {
        let body = json!({"id":1,"action":"capture.start","confirm":true});
        assert!(accept(body.clone()));
        assert!(
            Request::decode(
                &json!({"document":"other","body":body}).to_string(),
                "valid",
                false
            )
            .is_none()
        );
        for packet in [
            json!({"id":1,"action":"capture.start","confirm":1}),
            json!({"id":1,"action":"import","path":"/tmp/test"}),
            json!({"id":1,"action":"update.restart","confirm":false}),
            json!({"id":1,"action":"sync.control","op":"join","code":"bad"}),
            json!({"id":1,"action":"local.read","path":"/sessions/2","base":null}),
            json!({"id":1,"action":"selfcheck","stage":"done","ok":true}),
            json!({"id":1,"action":"probe","key":"0123456789abcdef","model":"-arg","confirm":true}),
            json!({"id":1,"action":"notice","kind":"update"}),
            json!({"id":1,"action":"records","key":"0123456789abcdef","page":2,"snapshot":null,"differences":false}),
        ] {
            assert!(!accept(packet.clone()), "{packet}");
        }
    }
    #[test]
    fn protections_only_accept_fixed_supported_topics_and_confirmed_versions() {
        let revision = "a".repeat(64);
        let selection = "b".repeat(32);
        let mut body = json!({"id":7,"action":"protection.apply","topic":"mcp","confirm":true,"revision":revision,"selection":selection});
        assert!(accept(body.clone()));
        body["selection"] = json!("default");
        assert!(!accept(body.clone()));
        body["topic"] = json!("compact");
        assert!(accept(body.clone()));
        body["command"] = json!("example");
        assert!(!accept(body));
        assert_eq!(
            accept(json!({"id":1,"action":"window.rules.inspect"})),
            cfg!(windows)
        );
        assert!(!accept(
            json!({"id":1,"action":"window.rules.apply","revision":revision,"confirm":false})
        ));
    }
    #[test]
    fn outlines_cannot_hide_the_center_of_the_window() {
        assert!(outline(&STANDARD.encode([0; 960])).is_none());
        assert!(outline(&STANDARD.encode([0, 240, 0, 0].repeat(240))).is_some());
    }
}
