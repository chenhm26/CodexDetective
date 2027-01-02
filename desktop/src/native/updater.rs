//! Only the UI thread changes state. A completed download never implies consent to install it.
use anyhow::{Context, Result, ensure};
use codex_detective::{
    process::cancelled,
    update::{
        self, Applied, Staged,
        feed::{self, Check},
    },
};
use serde_json::{Value, json};
use std::{
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

enum Finished {
    Status(&'static str),
    Ready(Staged),
    Retry(Staged),
    Exit(Option<PathBuf>),
}
struct Work {
    applying: bool,
    manual: bool,
    stop: Arc<AtomicBool>,
    progress: mpsc::Receiver<Value>,
    task: JoinHandle<Result<Finished>>,
}
pub struct Flow {
    previous_error: bool,
    enabled: bool,
    automatic: bool,
    next: Instant,
    stage: Option<Staged>,
    work: Option<Work>,
    pub state: Value,
    pub restart: Option<PathBuf>,
    pub should_exit: bool,
    pub pending: Option<String>,
}
fn download(stop: &AtomicBool, progress: mpsc::Sender<Value>) -> Result<Finished> {
    let Some(target) = update::installation()? else {
        return Ok(Finished::Status("unavailable"));
    };
    let asset = match feed::check(target.kind)? {
        Check::Current => return Ok(Finished::Status("current")),
        Check::Unavailable => return Ok(Finished::Status("unavailable")),
        Check::Unpublished => return Ok(Finished::Status("unpublished")),
        Check::Upgrade(asset) => asset,
    };
    ensure!(!cancelled(stop), "更新已取消");
    let version = asset.version.clone();
    let record = |percent| {
        let _ = progress.send(json!({"state":"preparing","version":version,"progress":percent}));
    };
    record(0);
    let ready = Staged::prepare(target, asset, stop, record)?;
    Ok(Finished::Ready(ready))
}
impl Flow {
    pub fn new(checking: bool, automatic: bool) -> Self {
        #[cfg(windows)]
        let previous_error = !checking && update::previous_failure();
        #[cfg(not(windows))]
        let previous_error = false;
        let state = if previous_error {
            json!({"state":"failed","error":"上次更新未完成，请检查程序目录的写入权限后重试。"})
        } else {
            json!({})
        };
        Self {
            enabled: !checking,
            previous_error,
            automatic,
            next: Instant::now(),
            stage: None,
            work: None,
            state,
            pending: None,
            restart: None,
            should_exit: false,
        }
    }
    pub fn automatic(&mut self, on: bool) {
        if on == self.automatic {
            return;
        }
        self.automatic = on;
        self.next = Instant::now();
        if !on {
            self.pending = None;
            if let Some(work) = &self.work
                && !work.manual
                && !work.applying
            {
                work.stop.store(true, Ordering::Release);
            }
        }
    }
    pub fn applying(&self) -> bool {
        self.work.as_ref().is_some_and(|work| work.applying)
    }
    pub fn request(&mut self, apply: bool) -> Result<()> {
        if !self.enabled {
            ensure!(!apply, "自检期间无法安装更新");
            self.state = json!({"state":"unavailable"});
            return Ok(());
        }
        ensure!(!self.applying(), "正在应用更新，请稍候。");
        self.previous_error = false;
        if !apply {
            if let Some(work) = &mut self.work {
                ensure!(!cancelled(&work.stop), "正在停止自动更新，请稍后重试。");
                work.manual = true;
                return Ok(());
            }
            if self.stage.is_some() {
                return Ok(());
            }
        }
        self.start(apply, true)
    }
    fn start(&mut self, apply: bool, manual: bool) -> Result<()> {
        let stop = Arc::new(AtomicBool::new(false));
        let (sender, progress) = mpsc::channel();
        let cancel = stop.clone();
        let task = thread::Builder::new().name("desktop-update".into());
        let (task, state) = if apply {
            let mut staged = self.stage.take().context("更新尚未就绪，请稍后再试。")?;
            let state = json!({"state":"applying","version":staged.asset.version});
            self.pending = None;
            let handle = task.spawn(move || {
                Ok(match staged.apply()? {
                    Applied::Restart(path) => Finished::Exit(Some(path)),
                    Applied::HandedOff => Finished::Exit(None),
                    Applied::AuthorizationDenied => Finished::Retry(staged),
                })
            })?;
            (handle, state)
        } else {
            (
                task.spawn(move || download(&cancel, sender))?,
                json!({"state":"checking"}),
            )
        };
        self.work = Some(Work {
            applying: apply,
            manual,
            stop,
            progress,
            task,
        });
        self.state = state;
        Ok(())
    }
    pub fn tick(&mut self) -> bool {
        if !self.enabled || self.should_exit {
            return false;
        }
        let old = self.state.clone();
        if let Some(work) = &self.work {
            if !cancelled(&work.stop)
                && let Some(p) = work.progress.try_iter().last()
            {
                self.state = p;
            }
            if work.task.is_finished() {
                let work = self.work.take().expect("活动更新");
                let finished = work
                    .task
                    .join()
                    .unwrap_or_else(|_| Err(anyhow::anyhow!("更新线程意外停止")));
                self.next = Instant::now() + Duration::from_secs(3600);
                if cancelled(&work.stop) {
                    self.state = json!({});
                    self.next = Instant::now();
                } else {
                    self.finish(finished, work.applying, work.manual);
                }
            }
        } else if self.automatic
            && !self.previous_error
            && self.stage.is_none()
            && Instant::now() >= self.next
            && let Err(err) = self.start(false, false)
        {
            self.next = Instant::now() + Duration::from_secs(3600);
            self.finish(Err(err), false, false);
        }
        self.state != old
    }
    fn finish(&mut self, value: Result<Finished>, applying: bool, manual: bool) {
        match value {
            Ok(Finished::Status(state)) => self.state = json!({"state":state}),
            Ok(Finished::Ready(s)) => {
                self.state = json!({"state":"ready","version":s.asset.version});
                if !manual && self.automatic {
                    self.pending = Some(s.asset.version.clone());
                }
                self.stage = Some(s);
            }
            Ok(Finished::Retry(s)) => {
                self.state = json!({"state":"ready","version":s.asset.version,"error":"未获得系统授权，可再次确认重启。"});
                self.stage = Some(s);
            }
            Ok(Finished::Exit(path)) => {
                self.should_exit = true;
                self.restart = path;
            }
            Err(err) => {
                let message = if applying {
                    "更新未完成，请检查磁盘空间和程序目录权限后重试。"
                } else if err
                    .downcast_ref::<std::io::Error>()
                    .is_some_and(|e| e.kind() == std::io::ErrorKind::PermissionDenied)
                {
                    "无法写入程序目录，请检查权限后重试。"
                } else if self.state["state"] == "preparing" {
                    "更新下载或校验失败，当前版本仍可使用。"
                } else {
                    "暂时无法检查更新，请稍后重试。"
                };
                self.state = json!({"state":"failed","error":message});
            }
        }
    }
}
impl Drop for Flow {
    fn drop(&mut self) {
        if let Some(work) = &self.work
            && !work.applying
        {
            work.stop.store(true, Ordering::Release);
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_self_check_never_connects_even_when_requested() -> Result<()> {
        let mut flow = Flow::new(true, true);
        assert!(!flow.tick());
        flow.request(false)?;
        assert!(flow.request(true).is_err());
        assert_eq!(flow.state["state"], "unavailable");
        assert!(flow.work.is_none());
        Ok(())
    }
    #[test]
    fn restart_needs_a_verified_package_and_auto_check_can_be_cancelled() -> Result<()> {
        let mut flow = Flow::new(true, true);
        flow.enabled = true;
        assert!(flow.request(true).is_err());
        let stop = Arc::new(AtomicBool::new(false));
        let (_, progress) = mpsc::channel();
        flow.work = Some(Work {
            stop: stop.clone(),
            applying: false,
            manual: false,
            progress,
            task: thread::spawn(|| Ok(Finished::Status("current"))),
        });
        flow.automatic(false);
        assert!(cancelled(&stop));
        while flow.work.is_some() {
            flow.tick();
            thread::yield_now();
        }
        assert_eq!(flow.state, json!({}));
        assert!(!flow.tick());
        Ok(())
    }
}
