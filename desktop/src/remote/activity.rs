//! 仅为已配对的会话保留最近一次任务活动时间。
use crate::files::{Version, next_line, normal, open_regular};
use anyhow::Result;
use chrono::{DateTime, Local};
use regex::Regex;
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::{BufReader, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    sync::LazyLock,
    time::UNIX_EPOCH,
};

fn task(line: &str) -> Option<(&str, f64)> {
    static ROUTED: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r" conversationId=([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}) ").unwrap()
    });
    static SUMMARY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r" summaryPartCount=\d+ threadId=([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}) turnId=\S+\s*$").unwrap()
    });
    let msg = line.get(24..)?;
    let id = if msg.starts_with(" info [AppServerConnection] response_routed ")
        && msg.contains(" errorCode=null ")
        && msg.contains(" method=turn/start ")
    {
        ROUTED.captures(msg)?
    } else if msg.starts_with(" info [host-app-server-manager] Reasoning summary item completed ") {
        SUMMARY.captures(msg)?
    } else {
        return None;
    };
    let at = DateTime::parse_from_rfc3339(&line[..24])
        .ok()?
        .timestamp_millis() as f64
        / 1000.;
    Some((id.get(1)?.as_str(), at))
}

#[derive(Default)]
pub struct Activity {
    root: Option<PathBuf>,
    known: HashSet<String>,
    positions: HashMap<PathBuf, (Version, u64)>,
    latest: HashMap<String, f64>,
}

impl Activity {
    pub fn enable(&mut self) {
        #[cfg(windows)]
        {
            self.root = crate::files::env_dir("LOCALAPPDATA").map(|p| p.join("Codex/Logs"));
        }
        #[cfg(target_os = "macos")]
        {
            self.root = std::env::home_dir().map(|p| p.join("Library/Logs/com.openai.codex"));
        }
    }
    pub fn times(&mut self, ids: &HashSet<String>, now: f64) -> Option<&HashMap<String, f64>> {
        let root = self.root.clone()?;
        if !ids.is_subset(&self.known) {
            self.positions.clear();
        }
        self.known.clone_from(ids);
        self.latest
            .retain(|id, t| ids.contains(id) && (now - 86400. ..=now).contains(t));
        let mut dates = HashSet::new();
        for t in [now - 86400., now] {
            let time = DateTime::from_timestamp(t as i64, 0)?;
            dates.insert(time.format("%Y/%m/%d").to_string());
            dates.insert(time.with_timezone(&Local).format("%Y/%m/%d").to_string());
        }
        let mut positions = HashMap::new();
        for date in dates {
            let dir = root.join(date);
            if dir.canonicalize().is_ok_and(|p| normal(&p) == dir)
                && let Ok(files) = fs::read_dir(dir)
            {
                for file in files.flatten() {
                    let path = file.path();
                    let name = file.file_name();
                    let name = name.to_string_lossy();
                    if name.starts_with("codex-desktop-")
                        && name.ends_with(".log")
                        && let Ok(Some(mark)) = self.read(&path, now)
                    {
                        positions.insert(path, mark);
                    }
                }
            }
        }
        self.positions = positions;
        Some(&self.latest)
    }
    fn read(&mut self, path: &Path, now: f64) -> Result<Option<(Version, u64)>> {
        let (mut file, stamp) = open_regular(path)?;
        if stamp.modified.duration_since(UNIX_EPOCH)?.as_secs_f64() < now - 86400. {
            return Ok(None);
        }
        let mut start = self
            .positions
            .get(path)
            .filter(|(old, _)| stamp.appended_to(old))
            .map_or(0, |(_, p)| *p);
        file.seek(SeekFrom::Start(start))?;
        let mut reader = BufReader::new(file.take(stamp.len - start));
        let mut line = vec![];
        loop {
            let (size, complete) = next_line(&mut reader, &mut line)?;
            if !complete {
                break;
            }
            start += size as u64;
            if size <= 65536
                && let Ok(raw) = std::str::from_utf8(&line)
                && let Some((id, at)) = task(raw)
                && self.known.contains(id)
                && (now - 86400. ..=now).contains(&at)
            {
                let t = self.latest.entry(id.into()).or_default();
                *t = t.max(at);
            }
        }
        Ok(Some((stamp, start)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn opening_a_chat_does_not_start_a_turn() {
        let line = "2026-02-02T00:00:01.000Z info [AppServerConnection] response_routed conversationId=11111111-1111-1111-1111-111111111111 errorCode=null method=turn/start done";
        assert!(
            task(line).is_some() && task(&line.replace("turn/start", "thread/resume")).is_none()
        );
    }
}
