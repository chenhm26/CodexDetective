//! Attribute model evidence to a specific response. Turn notices alone never prove a match.
use crate::{
    digest,
    files::{Paths, Version, open_regular, read_only},
    pricing,
    session::{Call, text},
};
use anyhow::{Result, ensure};
use regex::Regex;
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    fs,
    io::{BufRead, BufReader, Read, Seek, SeekFrom},
    path::PathBuf,
    sync::LazyLock,
    time::UNIX_EPOCH,
};

pub type Fields = BTreeSet<(String, String)>;

pub fn model(name: &str) -> bool {
    static PATTERN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:[\pL\pN]|@cf/)[\pL\pN_.:/@+()-]*$").unwrap());
    !name.contains("://") && name.chars().count() <= 200 && PATTERN.is_match(name)
}

pub fn server_notice(raw: &str) -> Option<&str> {
    static NOTICE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"server reported model (\S+) (?:\(matches requested model\)|while requested model was \S+)\s*$").unwrap()
    });

    let name = NOTICE.captures(raw)?.get(1)?.as_str();
    model(name).then_some(name)
}
pub fn fields(data: &Value) -> Option<(&str, Fields)> {
    let event = match text(data, "object") {
        "response" | "chat.completion" | "chat.completion.chunk" => data,
        _ if matches!(
            text(data, "type"),
            "response.created" | "response.completed" | "response.incomplete"
        ) =>
        {
            &data["response"]
        }
        _ => return None,
    };
    let id = text(event, "id");
    if id.is_empty() {
        return None;
    }

    let mut fields = Fields::new();
    let mut add = |name: &str, key: &str| {
        if model(name) {
            fields.insert((name.into(), key.into()));
        }
    };
    let source = if text(event, "object").starts_with("chat.") {
        "chat.model"
    } else {
        "response.model"
    };
    add(text(event, "model"), source);
    for headers in [event, data]
        .iter()
        .filter_map(|v| v["headers"].as_object())
    {
        for (raw, v) in headers {
            let key = raw.to_ascii_lowercase();
            if matches!(key.as_str(), "openai-model" | "x-openai-model") {
                add(
                    v.as_str().or_else(|| v[0].as_str()).unwrap_or_default(),
                    &key,
                );
            }
        }
    }

    Some((id, fields))
}

pub fn nonempty<'a>(name: &'a str, fallback: &'a str) -> &'a str {
    if name.is_empty() { fallback } else { name }
}

#[derive(Default)]
pub struct Reports {
    records: HashMap<String, Fields>,
    imports: HashMap<String, Fields>,
    pub changes: HashSet<String>,
    notices: HashMap<(String, String), BTreeSet<String>>,
    positions: HashMap<PathBuf, (Version, u64)>,
    logs: Option<((u64, u64), i64)>,
    pub active: bool,
}

pub struct Verdict {
    pub reported: String,
    pub source: String,
    pub status: &'static str,
    pub category: &'static str,
}

impl Verdict {
    pub fn item(&self, c: &Call) -> Value {
        json!({"reported":self.reported,"status":self.status,"source":self.source,
            "requested":nonempty(&c.requested,"—"),"at":c.at,"tokens":c.output,"batch":c.rate,
            "usd":pricing::price(c).map(pricing::usd)})
    }
    pub fn best_model<'a>(&'a self, c: &'a Call) -> (&'a str, &'static str) {
        match self.status {
            "回报有差异" => ("", "conflict"),
            "同名" | "名称不同" | "缺请求名" => (
                self.reported.split(" / ").next().unwrap_or_default(),
                "reported",
            ),
            _ if model(&c.requested) => (&c.requested, "requested"),
            _ if model(&c.selected) => (&c.selected, "selected"),
            _ => ("", "unknown"),
        }
    }
}

impl Reports {
    pub fn lookup(&self, c: &Call, live: bool) -> Verdict {
        let receipt = if c.response.is_empty() {
            String::new()
        } else {
            digest(&c.response)
        };
        self.compare(&receipt, &c.requested, live)
    }

    pub fn compare(&self, receipt: &str, requested: &str, live: bool) -> Verdict {
        let local = self.records.get(receipt);
        let imported = if live {
            self.imports.get(receipt)
        } else {
            None
        };
        let fields = local.into_iter().chain(imported).flatten();
        let mut names = BTreeSet::new();
        let mut sources = BTreeSet::new();
        for (model, source) in fields {
            names.insert(model.as_str());
            sources.insert(source.as_str());
        }
        if names.is_empty() {
            if local.is_some() {
                return Verdict {
                    reported: "未返回模型".into(),
                    source: "已收到响应".into(),
                    status: "未返回模型",
                    category: "unknown",
                };
            }
            return Verdict {
                reported: "未采集".into(),
                source: String::new(),
                status: "未采集",
                category: "missing",
            };
        }
        let first = names.first().unwrap().to_lowercase();
        let (status, category) = if names.iter().any(|n| n.to_lowercase() != first) {
            ("回报有差异", "diff")
        } else if requested.is_empty() || requested == "—" {
            ("缺请求名", "unknown")
        } else if requested.to_lowercase() == first {
            ("同名", "matched")
        } else {
            ("名称不同", "diff")
        };
        Verdict {
            reported: names.into_iter().collect::<Vec<_>>().join(" / "),
            source: sources.into_iter().collect::<Vec<_>>().join("、"),
            status,
            category,
        }
    }

    pub fn notices(&self, thread: &str, turn: &str) -> BTreeSet<String> {
        self.notices
            .get(&(thread.into(), turn.into()))
            .cloned()
            .unwrap_or_default()
    }

    fn response(&mut self, data: &Value, import: bool) -> Option<String> {
        let (id, observed) = fields(data)?;
        let origin = if import { "导入 " } else { "日志 " };
        let fields: Fields = observed
            .into_iter()
            .map(|(value, key)| (value, format!("{origin}{key}")))
            .collect();
        if fields.is_empty() {
            return None;
        }
        let key = digest(id);
        let records = if import {
            &mut self.imports
        } else {
            &mut self.records
        };
        let dest = records.entry(key.clone()).or_default();
        if !fields.is_subset(dest) {
            dest.extend(fields);
            self.changes.insert(key.clone());
        }
        Some(key)
    }

    pub fn imported(&self) -> Self {
        Self {
            imports: self.imports.clone(),
            ..Self::default()
        }
    }
    pub fn import(&mut self, raw: &str) -> usize {
        let raw = raw.trim_start_matches('\u{feff}');
        let mut ids = HashSet::new();
        let mut add = |event: &Value| {
            if let Some(id) = self.response(event, true) {
                ids.insert(id);
            }
        };
        match serde_json::from_str(raw) {
            Ok(Value::Array(events)) => events.iter().for_each(add),
            Ok(event) => add(&event),
            Err(_) => {
                for line in raw.lines() {
                    let trimmed = line.strip_prefix("data:").unwrap_or(line).trim();
                    if trimmed.starts_with('{')
                        && let Ok(event) = serde_json::from_str(trimmed)
                    {
                        add(&event);
                    }
                }
            }
        }
        ids.len()
    }

    pub fn capture(&mut self, data: &Value) {
        let receipt = text(data, "sha256");
        let protocol = text(data, "protocol");
        if !matches!(protocol, "WS" | "SSE")
            || receipt.len() != 64
            || !receipt
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            return;
        }
        if !self.records.contains_key(receipt) {
            self.changes.insert(receipt.into());
        }
        let dest = self.records.entry(receipt.into()).or_default();
        for (key, source) in [("model", "response.model"), ("header", "响应头")] {
            let value = text(data, key);
            if model(value) && dest.insert((value.into(), format!("{protocol} {source}"))) {
                self.changes.insert(receipt.into());
            }
        }
    }

    fn read_captures(&mut self, paths: &Paths, now: f64) -> Result<()> {
        self.active = false;
        let mut present = HashSet::new();
        let mut invalid = false;
        for item in fs::read_dir(&paths.profile)? {
            let path = item?.path();
            if path.extension().is_some_and(|s| s == "active") {
                if let Ok(meta) = path.symlink_metadata()
                    && meta.is_file()
                {
                    let stamp = meta.modified()?.duration_since(UNIX_EPOCH)?.as_secs_f64();
                    self.active |= (0. ..18.).contains(&(now - stamp));
                }
                continue;
            }
            if path.extension().is_none_or(|s| s != "jsonl") {
                continue;
            }
            let (mut file, version) = open_regular(&path)?;
            present.insert(path.clone());
            let mut pos = self
                .positions
                .get(&path)
                .filter(|(old, _)| version.appended_to(old))
                .map_or(0, |(_, offset)| *offset);
            if version.len == pos {
                continue;
            }
            file.seek(SeekFrom::Start(pos))?;
            let mut reader = BufReader::new(file.take(version.len - pos));
            let mut line = Vec::new();
            loop {
                line.clear();
                let n = reader.by_ref().take(65537).read_until(b'\n', &mut line)?;
                if n > 65536 {
                    invalid = true;
                    if line.last() != Some(&b'\n') {
                        pos += reader.skip_until(b'\n')? as u64;
                    }
                } else if line.last() != Some(&b'\n') {
                    break;
                } else if let Ok(item) = serde_json::from_slice(&line) {
                    self.capture(&item);
                } else {
                    invalid = true;
                }
                pos += n as u64;
            }
            self.positions.insert(path, (version, pos));
        }
        self.positions.retain(|path, _| present.contains(path));
        ensure!(!invalid, "采集日志包含损坏的回包");
        Ok(())
    }

    fn read_logs(&mut self, paths: &Paths) -> Result<()> {
        static TURN: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r#"\bturn[._]id="?([a-zA-Z0-9_-]+)"#).unwrap());
        let path = paths.home.join("logs_2.sqlite");
        if !path.try_exists()? {
            self.logs = None;
            return Ok(());
        }
        let (_, info) = open_regular(&path)?;
        let db = read_only(&path)?;
        db.execute_batch("BEGIN")?;
        let high: i64 = db.query_row("SELECT coalesce(max(id),0) FROM logs", [], |r| r.get(0))?;
        let start = self
            .logs
            .filter(|(id, old)| *id == info.identity && *old <= high)
            .map_or(0, |(_, n)| n);
        if high > start {
            let mut query=db.prepare("SELECT thread_id,target,feedback_log_body FROM logs WHERE id>?1 AND id<=?2 AND
                ((target='codex_api::sse::responses' AND instr(feedback_log_body,'SSE event: ') AND (instr(feedback_log_body,'\"response\"') OR instr(feedback_log_body,'chat.completion') OR instr(feedback_log_body,'\\u')))
                OR (target='codex_core::session' AND instr(feedback_log_body,'server reported model ')))")?;
            let mut rows = query.query([start, high])?;
            while let Some(row) = rows.next()? {
                let Ok(raw) = row.get::<_, String>(2) else {
                    continue;
                };
                if row.get::<_, String>(1)? == "codex_core::session" {
                    let turns = TURN
                        .captures_iter(&raw)
                        .map(|c| c[1].to_string())
                        .collect::<HashSet<_>>();
                    if turns.len() == 1
                        && let Ok(thread) = row.get::<_, String>(0)
                        && let Some(name) = server_notice(&raw)
                    {
                        self.notices
                            .entry((thread, turns.into_iter().next().unwrap()))
                            .or_default()
                            .insert(name.into());
                    }
                } else if let Some((_, event)) = raw.split_once("SSE event: ")
                    && let Ok(value) = serde_json::from_str(event)
                {
                    self.response(&value, false);
                }
            }
        }
        self.logs = Some((info.identity, high));
        Ok(())
    }

    pub fn refresh(&mut self, paths: &Paths, now: f64) -> usize {
        let mut skipped = 0;
        for result in [self.read_logs(paths), self.read_captures(paths, now)] {
            if let Err(e) = result {
                eprintln!("无法读取本机回包证据 {e}");
                skipped += 1;
            }
        }
        skipped
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn imported_sse_is_live_only_and_does_not_parse_conversation_text() {
        let mut reports = Reports::default();
        let data = r#"data: {"type":"response.completed","response":{"id":"a","model":"one"}}
data: {"type":"output_text","response":{"id":"b","model":"two"}}"#;
        assert_eq!(reports.import(data), 1);
        assert_eq!(
            reports.compare(&digest("a"), "one", true).category,
            "matched"
        );
        assert_eq!(
            reports.compare(&digest("a"), "one", false).category,
            "missing"
        );
    }

    #[test]
    fn missing_evidence_is_not_an_issue_but_conflicting_headers_are() {
        let mut reports = Reports::default();
        let receipt = digest("id");
        assert_eq!(reports.compare(&receipt, "one", false).category, "missing");
        reports.capture(&json!({"protocol":"WS","sha256":receipt}));
        assert_eq!(reports.compare(&receipt, "one", false).category, "unknown");
        reports.capture(&json!({"protocol":"WS","sha256":receipt,"model":"one","header":"two"}));
        assert_eq!(reports.compare(&receipt, "one", false).status, "回报有差异");
    }
}
