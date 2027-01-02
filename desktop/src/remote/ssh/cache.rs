//! Only persist filtered counters. Advance the checkpoint after every changed day is durable.
use super::{
    project::project,
    targets::{Plan, valid_id},
};
use crate::{
    bridge::hex,
    files::{Paths, read_small, save},
    key,
};
use anyhow::{Context, Result, ensure};
use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
};

pub type Positions = BTreeMap<String, (String, u64)>;
pub type Batch = BTreeMap<String, Vec<Vec<u8>>>;
pub struct Page {
    pub state: &'static str,
    pub owners: HashMap<String, String>,
    pub issues: HashMap<String, String>,
    pub positions: Positions,
    changes: Batch,
}
fn offsets(v: &Value) -> Result<Positions> {
    let entries: Positions = serde_json::from_value(v.clone())?;
    ensure!(
        entries
            .iter()
            .all(|(t, (hash, n))| valid_id(t) && hex(hash, 64) && *n < 1 << 63),
        "无效的 SSH 读取进度"
    );
    Ok(entries)
}
impl Page {
    pub fn parse(data: Value, allowed: &[String], now: f64) -> Result<Self> {
        let permitted = allowed
            .iter()
            .map(String::as_str)
            .filter(|s| valid_id(s))
            .collect::<HashSet<_>>();
        let progress = &data["_progress"];
        let failed = progress["failed"].as_u64().context("缺少同步状态")?;
        let mut positions = offsets(&progress["offsets"])?;
        positions.retain(|t, _| permitted.contains(t.as_str()));
        let mut owners = HashMap::new();
        let mut issues = HashMap::new();
        for (id, v) in progress["owners"].as_object().context("缺少归属状态")? {
            if permitted.contains(id.as_str())
                && let Some(tag) = v.as_str().filter(|s| hex(s, 64))
            {
                owners.insert(id.clone(), tag.into());
            }
        }
        for (id, v) in progress["issues"].as_object().context("缺少异常清单")? {
            if permitted.contains(id.as_str())
                && let Some(reason @ ("missing" | "outside" | "unreadable" | "invalid")) =
                    v.as_str()
            {
                issues.insert(id.clone(), reason.into());
            }
        }
        let state = if progress["more"] == true {
            "catchingUp"
        } else if failed > 0 {
            "partial"
        } else if progress["readable"] == 0 {
            "empty"
        } else {
            "online"
        };
        let mut changes = Batch::new();
        let mut records = 0;
        for (id, events) in data.as_object().context("远程计数格式不受支持")? {
            if !permitted.contains(id.as_str()) {
                continue;
            }
            for item in events.as_array().context("缺少会话计数")? {
                records += 1;
                ensure!(records <= 2048, "同步页过大");
                if let Some(event) = project(item, id, now) {
                    let day = &event.timestamp[..10];
                    let name = format!("rollout-{day}T00-00-00-{id}_tokki.jsonl");
                    let mut line = serde_json::to_vec(&event)?;
                    line.push(b'\n');
                    changes.entry(name).or_default().push(line);
                }
            }
        }
        Ok(Self {
            state,
            owners,
            issues,
            positions,
            changes,
        })
    }
}
fn folder(path: &Path) -> Result<()> {
    let meta = path.symlink_metadata()?;
    ensure!(meta.is_dir(), "同步目录不能使用链接");
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(
            meta.file_attributes() & 0x441400 == 0,
            "同步目录不能使用重解析点或离线文件"
        );
    }
    Ok(())
}
fn safe_root(path: &Path) -> Result<()> {
    for part in path.ancestors().take(3) {
        folder(part)?;
    }
    Ok(())
}
fn stamp(line: &[u8]) -> Result<i64> {
    let raw = line
        .strip_prefix(br#"{"timestamp":""#)
        .context("缓存格式错误")?;
    let end = raw.iter().position(|b| *b == b'"').context("缺少时间戳")?;
    Ok(DateTime::parse_from_rfc3339(std::str::from_utf8(&raw[..end])?)?.timestamp_micros())
}
fn merge(path: &Path, lines: &[Vec<u8>]) -> Result<()> {
    let bytes = if path.try_exists()? {
        read_small(path, 128 * 1024 * 1024)?
    } else {
        vec![]
    };
    ensure!(
        bytes.is_empty() || bytes.ends_with(b"\n"),
        "计数文件末尾不完整"
    );
    let mut all = Vec::new();
    let mut seen = HashSet::new();
    for line in bytes.split_inclusive(|c| *c == b'\n') {
        all.push((stamp(line)?, line));
        seen.insert(line);
    }
    let previous = all.len();
    for line in lines {
        if seen.insert(line) {
            all.push((stamp(line)?, line));
        }
    }
    if previous == all.len() {
        return Ok(());
    }
    all.sort_by_key(|(time, _)| *time);
    let mut result = Vec::with_capacity(bytes.len());
    for (_, line) in all {
        result.extend_from_slice(line);
    }
    save(path, &result)
}
pub struct Cache {
    folder: PathBuf,
    pub fallback: bool,
}
impl Cache {
    pub fn open(paths: &Paths) -> Result<Self> {
        let fallback = paths.profile.join("sync");
        #[cfg(windows)]
        let primary = std::env::current_exe()?
            .parent()
            .context("缺少应用目录")?
            .join("sync");
        #[cfg(not(windows))]
        let primary = fallback.clone();
        Self::choose(&primary, &fallback)
    }
    pub(super) fn choose(primary: &Path, fallback: &Path) -> Result<Self> {
        let prepare = |root: &Path| -> Result<Self> {
            folder(root.parent().context("缺少同步目录")?)?;
            if !root.try_exists()? {
                fs::create_dir(root)?;
            }
            folder(root)?;
            let dir = root.join("Tokki-SSH");
            if !dir.try_exists()? {
                fs::create_dir(&dir)?;
            }
            safe_root(&dir)?;
            tempfile::tempfile_in(&dir)?;
            Ok(Self {
                folder: dir,
                fallback: root == fallback,
            })
        };
        match prepare(primary) {
            Err(_) if primary != fallback => prepare(fallback),
            r => r,
        }
    }
    fn checkpoint(&self, device: &str) -> Result<PathBuf> {
        safe_root(&self.folder)?;
        Ok(self
            .folder
            .join(format!(".progress-v2-{}.json", key(device))))
    }
    pub fn positions(&self, device: &str) -> Result<Positions> {
        let path = self.checkpoint(device)?;
        if !path.try_exists()? {
            return Ok(Positions::default());
        }
        let data = read_small(&path, 16 * 1024 * 1024)?;
        match serde_json::from_slice(&data)
            .map_err(anyhow::Error::from)
            .and_then(|v| offsets(&v))
        {
            Ok(offsets) => Ok(offsets),
            Err(_) => {
                eprintln!("SSH 读取进度不完整，将按计数记录去重重放");
                Ok(Positions::default())
            }
        }
    }
    pub fn apply(&self, device: &str, previous: &Positions, page: &Page) -> Result<()> {
        safe_root(&self.folder)?;
        for (name, lines) in &page.changes {
            merge(&self.folder.join(name), lines)?;
        }
        if previous != &page.positions {
            let path = self.checkpoint(device)?;
            if path.try_exists()? {
                crate::files::open_regular(&path)?;
            }
            save(&path, &serde_json::to_vec(&page.positions)?)?;
        }
        Ok(())
    }
    pub fn files(&self, plan: &Plan, now: f64) -> Result<HashMap<String, Vec<PathBuf>>> {
        safe_root(&self.folder)?;
        let mut map = HashMap::<String, Vec<PathBuf>>::new();
        let first = date(now - 15. * 86400.);
        let last = date(now);
        for item in fs::read_dir(&self.folder)? {
            let item = item?;
            let name = item.file_name();
            let Some(raw) = name
                .to_str()
                .and_then(|s| s.strip_prefix("rollout-"))
                .and_then(|s| s.strip_suffix("_tokki.jsonl"))
            else {
                continue;
            };
            let Some((day, id)) = raw.split_once("T00-00-00-") else {
                continue;
            };
            if day.len() != 10
                || day < first.as_str()
                || day > last.as_str()
                || !item.file_type()?.is_file()
            {
                continue;
            }
            if let Some((host, _)) = plan.members.get(id)
                && plan.targets.contains_key(host)
            {
                map.entry(id.into()).or_default().push(item.path());
            }
        }
        for paths in map.values_mut() {
            paths.sort();
        }
        Ok(map)
    }
}
fn date(now: f64) -> String {
    DateTime::<Utc>::from_timestamp(now as i64, 0)
        .unwrap_or_default()
        .format("%Y-%m-%d")
        .to_string()
}
pub fn current(file: &Path, since: f64) -> bool {
    file.file_name()
        .and_then(|f| f.to_str())
        .and_then(|s| s.get(8..18))
        .is_some_and(|day| day >= date(since).as_str())
}
pub fn request(ids: &[String], mut positions: Positions) -> Value {
    let known = ids.iter().collect::<HashSet<_>>();
    positions.retain(|k, _| known.contains(k));
    if positions.is_empty() {
        json!(ids)
    } else {
        json!({"threads":ids,"offsets":positions})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ID: &str = "12345678-1111-2222-3333-555555555551";
    const OTHER: &str = "12345678-1111-2222-3333-555555555552";
    fn page() -> Result<Page> {
        let event = |s: u8| json!({"type":"turn_context","timestamp":format!("2025-01-01T00:00:{s:02}Z"),"payload":{"turn_id":s.to_string(),"model":"test","text":"secret"}});
        Page::parse(
            json!({ID:[event(4),event(3),event(4)],OTHER:[event(5)],"_progress":{"offsets":{ID:["d".repeat(64),12],OTHER:["e".repeat(64),9]},"owners":{ID:"a".repeat(64),OTHER:"b".repeat(64)},"issues":{OTHER:"missing"},"readable":1,"failed":0}}),
            &[ID.into()],
            1735689610.,
        )
    }
    #[test]
    fn resume_and_replay_keep_only_allowed_ordered_counters() -> Result<()> {
        let root = tempfile::tempdir()?;
        let dir = root.path().join("sync");
        let cache = Cache::choose(&dir, &dir)?;
        let page = page()?;
        assert_eq!(page.owners.len(), 1);
        assert!(page.issues.is_empty());
        for _ in 0..2 {
            cache.apply("device", &cache.positions("device")?, &page)?;
        }
        let file = cache.folder.join(page.changes.keys().next().unwrap());
        let s = fs::read_to_string(file)?;
        assert!(!s.contains("secret") && !s.contains(OTHER) && !s.contains(&"a".repeat(64)));
        assert_eq!(s.lines().count(), 2);
        assert!(s.find(":03+").unwrap() < s.find(":04+").unwrap());
        let positions = cache.positions("device")?;
        assert_eq!(positions.len(), 1);
        assert_eq!(request(&[OTHER.into()], positions), json!([OTHER]));
        assert!(current(
            &cache
                .folder
                .join(format!("rollout-2025-01-01T00-00-00-{ID}_tokki.jsonl")),
            1735689610.
        ));
        Ok(())
    }
    #[test]
    fn linked_cache_file_never_advances_the_checkpoint_or_changes_the_target() -> Result<()> {
        let root = tempfile::tempdir()?;
        let dir = root.path().join("sync");
        let cache = Cache::choose(&dir, &dir)?;
        let page = page()?;
        let original = root.path().join("source");
        fs::write(&original, "untouched")?;
        fs::hard_link(
            &original,
            cache.folder.join(page.changes.keys().next().unwrap()),
        )?;
        assert!(cache.apply("device", &Positions::new(), &page).is_err());
        assert!(cache.positions("device")?.is_empty());
        assert_eq!(fs::read_to_string(original)?, "untouched");
        Ok(())
    }
}
