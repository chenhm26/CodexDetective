//! Count descendants of Codex only. Never read process arguments, accounts, or terminate tasks.
use super::{finding, unavailable};
use anyhow::{Result, ensure};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};

#[derive(Debug)]
struct Process {
    pid: u32,
    parent: u32,
    name: String,
    cpu: Option<f64>,
}
impl Process {
    fn codex(&self) -> bool {
        matches!(self.name.as_str(), "chatgpt" | "codex")
            || self.name.starts_with("codex-x86_64-")
            || self.name.starts_with("codex-aarch64-")
    }
}

#[cfg(windows)]
mod os {
    use super::*;
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::{
        Foundation::{ERROR_NO_MORE_FILES, FILETIME, GetLastError, INVALID_HANDLE_VALUE},
        System::{
            Diagnostics::ToolHelp::{
                CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
                TH32CS_SNAPPROCESS,
            },
            Threading::{GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION},
        },
    };

    pub(super) fn list() -> Result<Vec<Process>> {
        let mut rows = vec![];
        // SAFETY: the snapshot handle is owned for the scan. Each call gets a full-sized entry.
        unsafe {
            let handle = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            ensure!(handle != INVALID_HANDLE_VALUE, "无法核对进程");
            let handle = OwnedHandle::from_raw_handle(handle);
            let mut entry = PROCESSENTRY32W {
                dwSize: size_of::<PROCESSENTRY32W>() as u32,
                ..Default::default()
            };
            let mut ok = Process32FirstW(handle.as_raw_handle(), &mut entry);
            while ok != 0 {
                let len = entry
                    .szExeFile
                    .iter()
                    .position(|&v| v == 0)
                    .unwrap_or(entry.szExeFile.len());
                let name = String::from_utf16_lossy(&entry.szExeFile[..len]).to_ascii_lowercase();
                let name = name.strip_suffix(".exe").unwrap_or(&name).to_string();
                rows.push(Process {
                    pid: entry.th32ProcessID,
                    parent: entry.th32ParentProcessID,
                    name,
                    cpu: None,
                });
                ok = Process32NextW(handle.as_raw_handle(), &mut entry);
            }
            ensure!(
                GetLastError() == ERROR_NO_MORE_FILES && !rows.is_empty(),
                "进程列表不完整"
            );
        }
        Ok(rows)
    }
    pub(super) fn time(pid: u32) -> Option<f64> {
        let mut created = FILETIME::default();
        let mut exit = FILETIME::default();
        let mut kernel = FILETIME::default();
        let mut user = FILETIME::default();
        // SAFETY: only a read-only handle is requested and all four time buffers are live.
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle.is_null() {
                return None;
            }
            let handle = OwnedHandle::from_raw_handle(handle);
            if GetProcessTimes(
                handle.as_raw_handle(),
                &mut created,
                &mut exit,
                &mut kernel,
                &mut user,
            ) == 0
            {
                return None;
            }
        }
        let units = |t: FILETIME| (u64::from(t.dwHighDateTime) << 32) | u64::from(t.dwLowDateTime);
        Some((units(kernel) + units(user)) as f64 / 1e7)
    }
}
#[cfg(unix)]
mod os {
    use super::*;
    use crate::process;
    use anyhow::Context;
    use std::{path::Path, sync::atomic::AtomicBool};

    fn parse(line: &str) -> Result<Process> {
        let mut rest = line.trim();
        let mut field = || -> Result<&str> {
            let (value, next) = rest
                .split_once(char::is_whitespace)
                .context("进程字段缺失")?;
            rest = next.trim_start();
            Ok(value)
        };
        let pid = field()?.parse()?;
        let parent = field()?.parse()?;
        let time = field()?;
        let (days, clock) = time.rsplit_once('-').unwrap_or(("0", time));
        let mut cpu = 0.;
        for number in clock.split(':') {
            cpu = cpu * 60. + number.parse::<f64>()?;
        }
        cpu += days.parse::<f64>()? * 86400.;
        let name = Path::new(rest)
            .file_name()
            .context("缺少进程名")?
            .to_string_lossy()
            .to_ascii_lowercase();
        Ok(Process {
            pid,
            parent,
            name,
            cpu: Some(cpu),
        })
    }
    pub(super) fn list() -> Result<Vec<Process>> {
        let ps = if cfg!(target_os = "macos") {
            "/bin/ps"
        } else {
            "/usr/bin/ps"
        };
        let mut cmd = process::command(ps);
        cmd.env_clear()
            .env("LC_ALL", "C")
            .env("PATH", "/usr/bin:/bin")
            .args(["-A", "-o", "pid=,ppid=,time=,comm="]);
        let bytes = process::output(&mut cmd, 4, &AtomicBool::new(false))?;
        let rows = String::from_utf8_lossy(&bytes)
            .lines()
            .filter(|s| !s.trim().is_empty())
            .map(parse)
            .collect::<Result<Vec<_>>>()?;
        ensure!(!rows.is_empty(), "进程列表为空");
        Ok(rows)
    }
    #[cfg(test)]
    #[test]
    fn handles_a_day_prefix_and_spaces_in_mac_paths() -> Result<()> {
        let row = parse("123  14 1-03:11:09.5 /A B/Contents/MacOS/Codex")?;
        assert!(row.codex());
        assert_eq!(row.cpu, Some(97869.5));
        Ok(())
    }
}

pub fn running() -> Result<bool> {
    Ok(os::list()?.iter().any(Process::codex))
}
#[derive(Default)]
struct Sample {
    at: i64,
    git: HashMap<u32, Option<f64>>,
    nodes: usize,
    busy: bool,
}
impl Sample {
    fn collect(rows: &[Process], at: i64, busy: bool) -> Self {
        let mut sample = Sample {
            at,
            busy,
            ..Default::default()
        };
        let mut pending = vec![];
        let mut children: HashMap<u32, Vec<&Process>> = HashMap::new();
        for row in rows {
            if row.codex() {
                pending.push(row.pid);
            }
            children.entry(row.parent).or_default().push(row);
        }
        let mut seen = HashSet::new();
        while let Some(pid) = pending.pop() {
            if !seen.insert(pid) {
                continue;
            }
            for row in children.get(&pid).into_iter().flatten() {
                pending.push(row.pid);
                match row.name.as_str() {
                    "node" => sample.nodes += 1,
                    "git" | "git-lfs" => {
                        #[cfg(windows)]
                        let cpu = row.cpu.or_else(|| os::time(row.pid));
                        #[cfg(unix)]
                        let cpu = row.cpu;
                        sample.git.insert(row.pid, cpu);
                    }
                    _ => (),
                }
            }
        }
        sample
    }
}

#[derive(Default, Clone, Copy)]
struct Alert {
    high: bool,
    many: bool,
    crowded: bool,
}
#[derive(Default)]
pub struct Watch {
    prior: Option<Sample>,
    alert: Alert,
}
impl Watch {
    pub fn read(&mut self, now: i64, busy: bool, simulated: bool) -> (Value, Value) {
        if simulated {
            return self.compare(Sample::collect(&[], now, busy));
        }
        match os::list() {
            Ok(rows) => self.compare(Sample::collect(&rows, now, busy)),
            Err(_) => {
                *self = Self::default();
                let unknown = unavailable("暂时无法检查", vec![]);
                (unknown.clone(), unknown)
            }
        }
    }
    fn compare(&mut self, current: Sample) -> (Value, Value) {
        let count = current.git.len();
        let nodes = current.nodes;
        let mut alert = Alert::default();
        let mut lines = vec![format!("Codex 进程树内 · {count} 个 Git 进程")];
        let mut replace = true;
        if let Some(prev) = &self.prior {
            let seconds = current.at - prev.at;
            let idle = !(current.busy || prev.busy);
            if (30..=150).contains(&seconds) {
                let growth = current
                    .git
                    .iter()
                    .filter_map(|(id, cpu)| Some(((*cpu)? - (*prev.git.get(id)?)?).max(0.)))
                    .sum::<f64>();
                let load = growth / seconds as f64;
                if load > 0. {
                    lines.push(format!(
                        "近 {seconds} 秒 · 持续运行的 Git 平均占单核 CPU 的 {:.0}%",
                        load * 100.
                    ));
                }
                alert.high = idle && load >= 0.5;
                alert.many = idle && count.min(prev.git.len()) >= 6;
                alert.crowded = idle && nodes.min(prev.nodes) >= 24;
            } else if (0..30).contains(&seconds) {
                replace = false;
                alert.high = idle
                    && self.alert.high
                    && current.git.keys().any(|id| prev.git.contains_key(id));
                alert.many = idle && self.alert.many && count >= 6;
                alert.crowded = idle && self.alert.crowded && nodes >= 24;
                if alert.high {
                    lines.push("上次采样时 CPU 偏高，距上次采样不足 30 秒。".into());
                }
            }
            if alert.many {
                lines.push(format!(
                    "空闲时连续两次检测到多个进程 · {} → {count}",
                    prev.git.len()
                ));
            }
        }
        let git = finding(
            if alert.high {
                "空闲时 CPU 偏高".to_owned()
            } else {
                format!("{count} 个进程")
            },
            lines,
            alert.high || alert.many,
        );
        let mut mcp = finding(
            format!("{nodes} 个 Node 进程"),
            vec!["数量包含其他 Node 任务，无法仅凭数量确认是哪项服务。".into()],
            alert.crowded,
        );
        if nodes >= 24 && !alert.crowded && !current.busy {
            mcp["pending"] = json!(true);
        }
        if replace {
            self.prior = Some(current);
        }
        self.alert = alert;
        (git, mcp)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row(pid: u32, parent: u32, name: &str, cpu: f64) -> Process {
        Process {
            pid,
            parent,
            name: name.into(),
            cpu: Some(cpu),
        }
    }
    #[test]
    fn two_distinct_idle_samples_ignore_unrelated_processes_and_fast_rechecks() {
        let mut watch = Watch::default();
        let mut rows = vec![
            row(1, 0, "codex", 0.),
            row(2, 1, "sh", 0.),
            row(3, 0, "git", 0.),
            row(4, 0, "node", 0.),
        ];
        rows.extend((5..30).map(|id| row(id, 2, "node", 0.)));
        rows.extend((30..36).map(|id| row(id, 1, "git", 2.)));
        for (at, expected) in [(0, false), (3, false), (60, true), (65, true), (89, true)] {
            let (git, mcp) = watch.compare(Sample::collect(&rows, at, false));
            assert_eq!(git["summary"], "6 个进程");
            assert_eq!(mcp["summary"], "25 个 Node 进程");
            assert_eq!(
                (git["risk"] == true, mcp["risk"] == true),
                (expected, expected)
            );
        }
        assert_eq!(
            watch.compare(Sample::collect(&rows, 120, true)).0["risk"],
            false
        );
    }
    #[test]
    fn cpu_deltas_require_the_same_git_process_and_observation_window() {
        let mut watch = Watch::default();
        let mut sample = |at, id, cpu| {
            watch
                .compare(Sample::collect(
                    &[row(1, 0, "chatgpt", 0.), row(id, 1, "git-lfs", cpu)],
                    at,
                    false,
                ))
                .0
        };
        assert_eq!(sample(0, 3, 0.)["risk"], false);
        assert_eq!(sample(60, 4, 100.)["risk"], false);
        let high = sample(120, 4, 143.);
        assert_eq!(high["risk"], true);
        assert!(high.to_string().contains("72%"));
        assert_eq!(sample(122, 4, 143.)["risk"], true);
        assert_eq!(sample(540, 4, 540.)["risk"], false);
    }
    #[test]
    fn platform_can_read_a_nonempty_process_list_without_arguments() -> Result<()> {
        let rows = os::list()?;
        assert!(rows.iter().any(|row| row.pid == std::process::id()));
        Ok(())
    }
}
