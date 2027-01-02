//! Serialize manual actions, scheduled observations and backup writes on one background worker.
use super::{
    Activity, Issue, checks, config::Config, disk, processes, protection, public, storage,
};
use crate::{bridge::Request, files::Paths, preferences::Settings, session::text};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::path::Path;

pub fn action(name: &str) -> bool {
    [
        "checks.",
        "config.",
        "disk.",
        "protection.",
        "window.rules.",
    ]
    .iter()
    .any(|prefix| name.starts_with(prefix))
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Mode {
    disk: bool,
    monitor: bool,
}
impl From<&Settings> for Mode {
    fn from(settings: &Settings) -> Self {
        let enabled = |kind: &str| !settings.disabled.iter().any(|item| item == kind);
        Mode {
            disk: enabled("disk"),
            monitor: enabled("diagnostic"),
        }
    }
}
pub struct Service {
    paths: Paths,
    disk: disk::Watch,
    processes: processes::Watch,
    config: Config,
    simulated: bool,
}
impl Service {
    pub fn new(paths: Paths, simulated: bool) -> Self {
        Self {
            config: Config::new(&paths.home, &paths.profile),
            paths,
            disk: disk::Watch::default(),
            processes: processes::Watch::default(),
            simulated,
        }
    }
    fn inspect(&mut self, activity: &Activity, at: i64) -> Value {
        checks::inspect(
            &self.paths.home,
            activity,
            &mut self.processes,
            at,
            self.simulated,
        )
    }
    fn config(&self, op: &str, request: &Value, at: i64, activity: &Activity) -> Value {
        let running = if self.simulated {
            || Ok(true)
        } else {
            processes::running as fn() -> Result<bool>
        };
        self.config
            .run(op, request, at, activity.last_output, running)
    }
    fn storage(&mut self, at: i64, activity: &Activity, mode: Mode) -> Value {
        self.disk
            .sample(&self.paths, at, activity, mode.disk, !self.simulated)
    }
    pub fn poll(&mut self, at: i64, activity: &Activity, mode: Mode) -> Value {
        let disk = if mode.disk {
            self.storage(at, activity, mode)
        } else {
            self.disk.clear();
            Value::Null
        };
        // Backups have their own opt-in, independent of automatic diagnostics.
        let mut config = self.config("poll", &Value::Null, at, activity);
        if mode.monitor && config.is_null() {
            let status = self.config("inspect", &Value::Null, at, activity);
            if status["state"] != "missing"
                || status["versions"].as_array().is_some_and(|v| !v.is_empty())
            {
                config = status;
            }
        }
        let mut result = json!({"disk":disk,"config":config});
        if mode.monitor {
            result["checks"] = self.inspect(activity, at);
        } else {
            self.processes = processes::Watch::default();
        }
        result
    }
    pub fn request(&mut self, r: &Request, at: i64, activity: &Activity, mode: Mode) -> Value {
        public(self.execute(r, at, activity, mode))
    }
    fn execute(&mut self, r: &Request, at: i64, activity: &Activity, mode: Mode) -> Result<Value> {
        let name = r.action.as_str();
        let data = &r.data;
        if self.simulated && (name.ends_with(".open") || name == "checks.probe") {
            return Err(Issue("自检不打开本机目录或连接外部服务。").into());
        }
        let home = &self.paths.home;
        let op = name.rsplit('.').next().unwrap_or_default();
        Ok(match name {
            "checks.inspect" => self.inspect(activity, at),
            "checks.refresh" => {
                let mut checks = self.inspect(activity, at);
                checks["manual"] = json!(true);
                json!({"checks":checks,"disk":self.storage(at,activity,mode),"config":self.config("inspect",&Value::Null,at,activity)})
            }
            "checks.find" => checks::find(home),
            "checks.probe" => {
                ensure!(data["confirm"] == true, Issue("联网检查需要确认。"));
                checks::probe()
            }
            "checks.open" => {
                let unavailable = Issue("项目已变化或目录不可用，请重新检查。");
                let project = activity
                    .folders
                    .iter()
                    .take(8)
                    .find(|folder| checks::selection(&folder.path) == data["selection"])
                    .context(unavailable)?;
                open(&project.path).context(unavailable)?
            }
            "disk.open" => {
                let unavailable = Issue("目录已变化或无法打开，请重新检查。");
                let path = self
                    .disk
                    .location(text(data, "location"))
                    .context(unavailable)?;
                open(path).context(unavailable)?
            }
            "disk.inspect" => self.storage(at, activity, mode),
            "config.open" => {
                open(home).context(Issue("无法打开配置所在文件夹，请检查本机目录权限。"))?
            }
            _ if name.starts_with("config.") => self.config(op, data, at, activity),
            _ if name.starts_with("window.rules.") && cfg!(windows) => {
                protection::run(home, "rules", op, data)
            }
            _ if name.starts_with("protection.") => {
                protection::run(home, text(data, "topic"), op, data)
            }
            _ => anyhow::bail!(Issue("无法识别本机检查项目。")),
        })
    }
}
fn open(path: &Path) -> Result<Value> {
    storage::local(path)?;
    #[cfg(windows)]
    {
        use std::{os::windows::ffi::OsStrExt, ptr};
        use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
        let folder: Vec<_> = path.as_os_str().encode_wide().chain(Some(0)).collect();
        let verb: Vec<_> = "explore".encode_utf16().chain(Some(0)).collect();
        // SAFETY: the path is an existing, local, rechecked folder selected by a native token.
        let result = unsafe {
            ShellExecuteW(
                ptr::null_mut(),
                verb.as_ptr(),
                folder.as_ptr(),
                ptr::null(),
                ptr::null(),
                SW_SHOWNORMAL,
            )
        };
        ensure!(result as isize > 32, "无法打开目录");
    }
    #[cfg(unix)]
    {
        use crate::process;
        let opener = if cfg!(target_os = "macos") {
            "/usr/bin/open"
        } else {
            "/usr/bin/xdg-open"
        };
        process::output(
            process::command(opener).arg(path),
            8,
            &std::sync::atomic::AtomicBool::new(false),
        )?;
    }
    Ok(json!({"opened":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::files::normal;
    use std::fs;
    fn request(action: &str, data: Value) -> Request {
        Request {
            id: 1,
            action: action.into(),
            data,
        }
    }
    #[test]
    fn manual_refresh_and_opt_in_backups_work_with_automatic_checks_off() -> Result<()> {
        let folder = tempfile::tempdir()?;
        let root = normal(&folder.path().canonicalize()?);
        let paths = Paths::new(root.join("codex"), root.join("profile"))?;
        fs::create_dir(&paths.home)?;
        fs::write(paths.home.join("config.toml"), "model='private'")?;
        let mut service = Service::new(paths, true);
        let input = Activity::default();
        let mode = Mode {
            disk: false,
            monitor: false,
        };
        let at = chrono::Utc::now().timestamp() + 90;
        assert_eq!(
            service.poll(at, &input, mode),
            json!({"disk":null,"config":null})
        );
        let status = service.request(&request("checks.refresh", Value::Null), at, &input, mode);
        assert_eq!(status["checks"]["manual"], true);
        assert!(status["disk"]["rows"].is_array());
        assert!(!status.to_string().contains("private"));
        let enable = request(
            "config.enable",
            json!({"confirm":true,"revision":status["config"]["revision"]}),
        );
        assert_eq!(service.request(&enable, at, &input, mode)["enabled"], true);
        let after = service.poll(at + 60, &input, mode);
        assert_eq!(after["config"]["versions"].as_array().unwrap().len(), 1);
        assert!(after.get("checks").is_none() && after["disk"].is_null());
        for cmd in ["disk.open", "config.open", "checks.open", "checks.probe"] {
            assert!(
                service.request(&request(cmd, json!({"confirm":true})), at, &input, mode)["error"]
                    .is_string()
            );
        }
        Ok(())
    }
    #[test]
    fn a_project_name_or_an_arbitrary_path_cannot_be_used_as_an_open_token() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let root = normal(&temp.path().canonicalize()?);
        let mut service = Service::new(Paths::new(root.clone(), root.join("profile"))?, false);
        let mode = Mode::from(&Settings::default());
        for cmd in ["checks.open", "disk.open", "checks.probe"] {
            let data = json!({"selection":root,"location":root});
            assert!(
                service.request(&request(cmd, data), 1, &Activity::default(), mode)["error"]
                    .is_string()
            );
        }
        Ok(())
    }
}
