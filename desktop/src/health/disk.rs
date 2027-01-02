//! Measure only fixed local folders. Retain ten minutes of observations, never delete anything.
mod platform;
#[cfg(test)]
mod tests;
use super::{Activity, storage};
use crate::{
    files::{Paths, normal},
    key,
};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet, VecDeque},
    fs, io,
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

const MIB: u64 = 1024 * 1024;
const INTERVAL: i64 = 60;
const MAX: usize = 16_000;
struct Target {
    key: String,
    label: String,
    folder: PathBuf,
}
impl Target {
    fn new(key: &str, label: &str, folder: PathBuf) -> Self {
        Self {
            key: key.to_owned(),
            label: label.to_owned(),
            folder,
        }
    }
    fn includes(&self, name: &str) -> bool {
        #[cfg(windows)]
        let lower = name.to_ascii_lowercase();
        #[cfg(windows)]
        let name = lower.as_str();
        match self.key.as_str() {
            "database" => [".sqlite", ".sqlite-shm", ".sqlite-wal"]
                .iter()
                .any(|ext| name.ends_with(ext)),
            "sessions" => name.ends_with(".jsonl") || name.ends_with(".jsonl.zst"),
            "logs" => name.contains(".log"),
            "history" => name.starts_with("history.sqlite3"),
            "staging" => true,
            "trace" => name.ends_with(".etl"),
            "crash" if cfg!(windows) => {
                (name.starts_with("codex") || name.starts_with("chatgpt")) && name.ends_with(".dmp")
            }
            "crash" => name.ends_with(".dmp") || name.ends_with("_sidecar.json"),
            _ => name.starts_with("tmp_"),
        }
    }
}
fn targets(paths: &Paths, now: i64, activity: &Activity, system: bool) -> Vec<Target> {
    let home = &paths.home;
    let mut list = vec![
        Target::new("database", "Codex 数据库和写入日志", home.clone()),
        Target::new("logs", "Codex 日志", home.join("log")),
        Target::new("history", "侦探姬本机历史", paths.profile.clone()),
        Target::new(
            "staging",
            "插件安装暂存",
            home.join(".tmp/marketplaces/.staging"),
        ),
    ];
    if let Ok(date) = crate::db::date(now as f64) {
        list.insert(
            2,
            Target::new(
                "sessions",
                "今天的会话文件",
                home.join("sessions")
                    .join(date.format("%Y/%m/%d").to_string()),
            ),
        );
    }
    let user = system.then(std::env::home_dir).flatten();
    #[cfg(windows)]
    if system && let Some(base) = crate::files::env_dir("LOCALAPPDATA") {
        list.push(Target::new(
            "trace",
            "远程桌面跟踪（含 WSLg）",
            base.join("Temp/DiagOutputDir/RdClientAutoTrace"),
        ));
        list.push(Target::new(
            "crash",
            "应用崩溃转储",
            base.join("CrashDumps"),
        ));
    }
    #[cfg(target_os = "macos")]
    if let Some(base) = &user {
        list.push(Target::new(
            "crash",
            "应用崩溃转储",
            base.join("Library/Application Support/com.openai.codex/web/Crashpad/pending"),
        ));
    }
    let mut seen = HashSet::new();
    for folder in user
        .iter()
        .chain(activity.folders.iter().take(8).map(|w| &w.path))
    {
        let root = normal(folder);
        if !storage::candidate(&root) || !seen.insert(root.clone()) {
            continue;
        }
        let name = if user.as_ref() == Some(&root) {
            "用户主目录".into()
        } else {
            root.file_name().unwrap_or_default().to_string_lossy()
        };
        list.push(Target::new(
            &format!("git-{}", key(&root.to_string_lossy())),
            &format!("Git 临时包 · {name}"),
            root.join(".git/objects/pack"),
        ));
    }
    list
}

#[derive(Default, Clone, Copy, Debug)]
struct Reading {
    volume: u64,
    size: u64,
    free: u64,
    total: u64,
    modified: Option<u64>,
}
fn measure(target: &Target, limit: usize) -> Result<Reading> {
    let volume = storage::local(&target.folder)?;
    let mut size = 0u64;
    let mut latest = 0;
    let mut count = 0;
    let nested = target.key == "staging";
    let mut pending = vec![(target.folder.clone(), 0)];
    while let Some((folder, depth)) = pending.pop() {
        if depth > 0 {
            ensure!(storage::local(&folder)? == volume, "目录已变化");
        }
        for entry in fs::read_dir(folder)? {
            count += 1;
            ensure!(count <= limit, "检查目录超过数量限制");
            let entry = entry?;
            if !target.includes(&entry.file_name().to_string_lossy()) {
                continue;
            }
            let meta = entry.metadata()?;
            if !storage::ordinary(&meta) {
                continue;
            }
            #[cfg(unix)]
            {
                use std::os::unix::fs::MetadataExt;
                if meta.dev() != volume {
                    continue;
                }
            }
            if meta.is_dir() && nested {
                ensure!(depth < 6, "超过暂存目录检查深度");
                pending.push((entry.path(), depth + 1));
            } else if meta.is_file() && platform::unique(&entry.path(), &meta)? {
                size = size.checked_add(meta.len()).context("大小超限")?;
                latest = latest.max(
                    meta.modified()?
                        .duration_since(UNIX_EPOCH)
                        .unwrap_or_default()
                        .as_secs(),
                );
            }
        }
    }
    let (free, total) = platform::space(&target.folder)?;
    Ok(Reading {
        volume,
        size,
        free,
        total,
        modified: (latest > 0).then_some(latest),
    })
}

#[derive(Clone, Copy)]
struct Point {
    at: i64,
    reading: Reading,
}
#[derive(Default)]
struct Trend(VecDeque<Point>);
impl Trend {
    fn observe(&mut self, at: i64, r: Reading) -> (bool, i64, Option<i64>) {
        let points = &mut self.0;
        if let Some(prev) = points.back()
            && (prev.reading.volume != r.volume || !(0..=2 * INTERVAL).contains(&(at - prev.at)))
        {
            points.clear();
        }
        while points.front().is_some_and(|x| x.at < at - 600) {
            points.pop_front();
        }
        if points.back().is_none_or(|x| at - x.at >= INTERVAL) {
            points.push_back(Point { at, reading: r });
        }
        let first = points[0];
        let seconds = at - first.at;
        let growth =
            (seconds > 0).then(|| (r.size as i64).saturating_sub(first.reading.size as i64));
        let threshold = if r.free <= 2048 * MIB {
            64 * MIB
        } else {
            256 * MIB
        };
        let risk = if points.len() >= 3
            && growth.is_some_and(|n| n >= threshold as i64)
            && first.reading.free > r.free
        {
            let n = points.len();
            let (a, b, c) = (
                points[n - 3].reading,
                points[n - 2].reading,
                points[n - 1].reading,
            );
            a.size < b.size
                && b.size < c.size
                && c.size <= r.size
                && a.free > b.free
                && b.free > c.free
                && c.free >= r.free
        } else {
            false
        };
        (risk, seconds, growth)
    }
}
#[derive(Default)]
pub struct Watch {
    locations: HashMap<String, PathBuf>,
    samples: HashMap<String, Trend>,
}
impl Watch {
    pub fn clear(&mut self) {
        self.samples.clear();
    }
    pub fn location(&self, key: &str) -> Option<&Path> {
        self.locations.get(key).map(PathBuf::as_path)
    }
    pub fn sample(
        &mut self,
        paths: &Paths,
        at: i64,
        activity: &Activity,
        track: bool,
        system: bool,
    ) -> Value {
        let targets = targets(paths, at, activity, system);
        self.collect(targets, at, track, |t| measure(t, MAX))
    }
    fn collect(
        &mut self,
        targets: Vec<Target>,
        at: i64,
        track: bool,
        measure: impl Fn(&Target) -> Result<Reading>,
    ) -> Value {
        let mut rows = vec![];
        let mut locations = HashMap::new();
        let mut samples = HashMap::new();
        for t in targets {
            let r = match measure(&t) {
                Ok(r) => r,
                Err(e)
                    if e.downcast_ref::<io::Error>()
                        .is_some_and(|e| e.kind() == io::ErrorKind::NotFound) =>
                {
                    continue;
                }
                Err(_) => {
                    rows.push(json!({"key":t.key,"label":t.label,"risk":false,"unavailable":true}));
                    continue;
                }
            };
            let mut trend = if track && self.location(&t.key) == Some(&t.folder) {
                self.samples.remove(&t.key).unwrap_or_default()
            } else {
                Trend::default()
            };
            let (risk, seconds, growth) = trend.observe(at, r);
            rows.push(
                json!({"key":t.key,"label":t.label,"risk":risk,"seconds":seconds,"growth":growth,
                "size":r.size,"free":r.free,"total":r.total,"modified":r.modified}),
            );
            if track {
                samples.insert(t.key.clone(), trend);
            }
            locations.insert(t.key, t.folder);
        }
        self.locations = locations;
        self.samples = samples;
        rows.sort_by_key(|row| {
            std::cmp::Reverse((row["risk"] == true, row["growth"].as_i64().unwrap_or(0)))
        });
        json!({"at":at,"rows":rows})
    }
}
