//! 原始明细固定在打开时的调用和回包上，翻页和导出不会混入新一批数据。
use crate::{
    evidence::{Reports, Verdict, nonempty},
    files::{Cursor, Paths},
    index::Thread,
    pricing,
    session::{Call, Session},
    token,
};
use anyhow::{Context, Result, ensure};
use chrono::{DateTime, Local};
use serde_json::{Value, json};
use std::{collections::HashMap, io::Write, path::Path};
use tempfile::NamedTempFile;

const COLUMNS: [(&str, &str); 16] = [
    ("time", "请求完成时间"),
    ("selected", "轮次选择"),
    ("requested", "请求模型"),
    ("reported", "回包模型"),
    ("status", "请求与回包"),
    ("source", "回包依据"),
    ("notice", "该轮另有报告"),
    ("effort", "推理强度"),
    ("output", "输出量"),
    ("rate", "上批 tok/s"),
    ("inputs", "输入量（含缓存）"),
    ("cached", "缓存读取"),
    ("writes", "缓存写入"),
    ("usd", "API 等值 USD"),
    ("response", "响应 ID"),
    ("turn", "轮次 ID"),
];
const PAGE: usize = 25;

struct Record {
    call: Call,
    verdict: Verdict,
    difference: bool,
}
impl Record {
    fn fields(&self, notice: &str) -> Result<Value> {
        let c = &self.call;
        let v = &self.verdict;
        let date = DateTime::from_timestamp(c.at.floor() as i64, 0)
            .context("请求时间超出范围")?
            .with_timezone(&Local);
        let status = if v.category == "missing" {
            "未知"
        } else {
            v.status
        };
        Ok(
            json!({"time":date.format("%Y-%m-%d %H:%M:%S").to_string(),"selected":nonempty(&c.selected,"未知"),
            "requested":nonempty(&c.requested,"未知"),"reported":v.reported,"status":status,"source":nonempty(&v.source,"—"),
            "notice":notice,"effort":nonempty(&c.effort,"—"),"output":c.output,
            "rate":c.rate.map(|r|format!("{r:.1}")).unwrap_or_else(||"—".to_string()),
            "inputs":c.raw_counts[0],"cached":c.raw_counts[1],"writes":c.raw_counts[2],
            "usd":pricing::price(c).map(pricing::usd),"response":c.response,"turn":c.turn,"difference":self.difference}),
        )
    }
}

pub struct Records {
    pub key: String,
    pub snapshot: String,
    provider: String,
    items: Vec<Record>,
    notices: HashMap<String, String>,
    different: Vec<usize>,
    missing: usize,
    no_model: usize,
}

impl Records {
    pub fn load(paths: &Paths, thread: &Thread, reports: &Reports) -> Result<Self> {
        let mut session = Session::new(&thread.id);
        let file = paths.rollout(&thread.path, false)?;
        Cursor::default().read(&file, &mut session, None)?;
        let mut records = Self {
            key: thread.key(),
            snapshot: token()?,
            provider: nonempty(&thread.provider, "—").into(),
            items: Vec::with_capacity(session.calls.len()),
            notices: HashMap::new(),
            different: vec![],
            missing: 0,
            no_model: 0,
        };
        for (i, c) in session.calls.into_iter().rev().enumerate() {
            let verdict = reports.lookup(&c, true);
            records.notices.entry(c.turn.clone()).or_insert_with(|| {
                let mut names = reports.notices(&thread.id, &c.turn);
                if let Some(routes) = session.reroutes.get(&c.turn) {
                    names.extend(routes.iter().cloned());
                }
                if names.is_empty() {
                    "—".into()
                } else {
                    names.into_iter().collect::<Vec<_>>().join(" / ")
                }
            });
            records.missing += usize::from(verdict.category == "missing");
            records.no_model += usize::from(verdict.status == "未返回模型");
            let difference = verdict.category == "diff"
                || (!c.selected.is_empty()
                    && !c.requested.is_empty()
                    && c.selected.to_lowercase() != c.requested.to_lowercase());
            if difference {
                records.different.push(i);
            }
            records.items.push(Record {
                call: c,
                verdict,
                difference,
            });
        }
        Ok(records)
    }
    pub fn matches(&self, key: &str, snapshot: &str) -> bool {
        self.key == key && self.snapshot == snapshot
    }
    fn count(&self, differences: bool) -> usize {
        if differences {
            self.different.len()
        } else {
            self.items.len()
        }
    }
    fn fields(&self, n: usize, differences: bool) -> Result<Value> {
        let index = if differences { self.different[n] } else { n };
        let r = &self.items[index];
        r.fields(&self.notices[&r.call.turn])
    }
    pub fn view(&self, page: Option<usize>, differences: bool) -> Result<Value> {
        let count = self.count(differences);
        let mut result = json!({"key":self.key,"provider":self.provider});
        let range = if let Some(page) = page {
            let pages = count.div_ceil(PAGE).max(1);
            ensure!((1..=pages).contains(&page), "明细页码超出范围");
            result = json!({"key":self.key,"provider":self.provider,"snapshot":self.snapshot,"page":page,"pages":pages,
              "differences":differences,"total":self.items.len(),"filtered":count,
              "missing":self.missing,"noModel":self.no_model,"different":self.different.len()});
            (page - 1) * PAGE..(page * PAGE).min(count)
        } else {
            0..count
        };
        result["rows"] = Value::Array(
            range
                .map(|i| self.fields(i, differences))
                .collect::<Result<_>>()?,
        );
        Ok(result)
    }
    pub fn export(&self, path: &Path, differences: bool) -> Result<usize> {
        ensure!(
            path.extension()
                .is_some_and(|s| s.eq_ignore_ascii_case("csv")),
            "请选择 CSV 文件"
        );
        let mut temp = NamedTempFile::new_in(path.parent().context("找不到导出目录")?)?;
        temp.write_all(b"\xef\xbb\xbf")?;
        let count = self.count(differences);
        {
            let mut out = csv::WriterBuilder::new()
                .terminator(csv::Terminator::CRLF)
                .from_writer(temp.as_file_mut());
            out.write_record(COLUMNS.map(|(_, title)| title))?;
            for i in 0..count {
                let row = self.fields(i, differences)?;
                out.write_record(COLUMNS.map(|(field, _)| csv_field(&row[field])))?;
            }
            out.flush()?;
        }
        temp.as_file().sync_all()?;
        temp.persist(path)?;
        Ok(count)
    }
}

fn csv_field(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(s) if s.trim_start().starts_with(['=', '+', '-', '@']) => format!("'{s}"),
        Value::String(s) => s.clone(),
        _ => value.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::index;
    use std::fs;
    #[test]
    fn pages_and_exports_keep_the_same_calls_after_new_log_lines() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let home = crate::files::normal(&tmp.path().canonicalize()?);
        let paths = Paths::new(home.clone(), home.join("profile"))?;
        fs::create_dir(home.join("sessions"))?;
        let log = home.join("sessions/s.jsonl");
        let mut lines = String::new();
        for n in 0..28 {
            let event = json!({"timestamp":format!("2026-01-01T00:00:{n:02}Z"),"type":"token_usage_record",
                "payload":{"thread_id":"t","turn_id":"a","response_id":format!(" =SUM(A{n})"),"model":"m",
                 "usage":{"output_tokens":10}}});
            lines.push_str(&format!("{event}\n"));
        }
        fs::write(&log, &lines)?;
        let thread = Thread {
            id: "t".into(),
            path: log.clone(),
            name: String::new(),
            model: "m".into(),
            provider: "openai".into(),
            updated: 1.,
            created: 1.,
            cwd: String::new(),
            scope: None,
            account: None,
            route: index::Route("default", "index"),
        };
        let saved = Records::load(&paths, &thread, &Reports::default())?;
        fs::write(&log, "")?;
        let last = saved.view(Some(2), false)?;
        assert_eq!(last["rows"].as_array().unwrap().len(), 3);
        assert!(saved.view(Some(3), false).is_err());
        let csv = home.join("out.csv");
        assert_eq!(saved.export(&csv, false)?, 28);
        assert!(fs::read_to_string(csv)?.contains("' =SUM(A27)"));
        Ok(())
    }
}
