//! One account read remains pending until the history writer has reconciled it.
use anyhow::Result;
use codex_detective::{
    cli,
    history::Snapshot,
    online::Services,
    quota::{self, Failure, Reading},
};
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, SyncSender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

pub enum Writer {
    Stop,
    Quota(Box<Result<Reading, Failure>>),
}
#[derive(Clone)]
pub struct Online {
    pub service: Services,
    pub quota: Poll,
    pub ssh: codex_detective::remote::ssh::Watch,
}

#[derive(Default)]
struct Status {
    pending: bool,
    started: Option<Instant>,
    automatic: bool,
}
#[derive(Clone)]
pub struct Poll {
    request: SyncSender<()>,
    status: Arc<Mutex<Status>>,
    closed: Arc<AtomicBool>,
}
impl Poll {
    pub fn start(
        home: PathBuf,
        events: SyncSender<Writer>,
        closed: Arc<AtomicBool>,
    ) -> Result<(Self, JoinHandle<()>)> {
        let (request, receive) = mpsc::sync_channel(1);
        let poll = Self {
            request,
            status: Arc::default(),
            closed: closed.clone(),
        };
        poll.automatic(&home, 0);
        let running = thread::Builder::new()
            .name("account".into())
            .spawn(move || {
                while receive.recv().is_ok() && !closed.load(Ordering::Acquire) {
                    let answer = cli::read_quota(&home, &closed);
                    if closed.load(Ordering::Acquire)
                        || events.send(Writer::Quota(Box::new(answer))).is_err()
                    {
                        break;
                    }
                }
            })?;
        Ok((poll, running))
    }

    fn automatic(&self, home: &Path, interval: u64) {
        // Even read-only app-server commands initialize a new CODEX_HOME.
        let ready = home.join("state_5.sqlite").is_file() || home.join("auth.json").is_file();
        self.status.lock().unwrap().automatic = ready;
        if ready {
            self.check(interval);
        }
    }

    pub fn check(&self, interval: u64) -> bool {
        let mut s = self.status.lock().unwrap();
        if self.closed.load(Ordering::Acquire)
            || s.pending
            || s.started
                .is_some_and(|start| start.elapsed() < Duration::from_secs(interval))
        {
            return false;
        }
        if self.request.try_send(()).is_err() {
            return false;
        }
        s.pending = true;
        s.started = Some(Instant::now());
        true
    }
    pub fn applied(&self) {
        self.status.lock().unwrap().pending = false;
    }
    pub fn view(&self, snapshot: &Snapshot) -> Value {
        let status = self.status.lock().unwrap();
        let mut view = if status.pending {
            json!({"state":"checking","checked":snapshot.quota_check["checked"]})
        } else if snapshot.quota_check.is_null() {
            json!({"state":"waiting","checked":null})
        } else {
            snapshot.quota_check.clone()
        };
        if !status.automatic {
            view["automatic"] = json!(false);
        }
        view
    }
}

impl Online {
    pub fn schedule(&self, home: &Path, snapshot: &Snapshot, at: f64) {
        let feed = self.service.forecast(snapshot, at as i64);
        self.quota
            .automatic(home, quota::interval(&snapshot.report, &feed, at));
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn empty_home_skips_background_checks_but_allows_manual_refresh() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let home = dir.path().join("codex");
        let (request, receive) = mpsc::sync_channel(1);
        let poll = Poll {
            request,
            status: Arc::default(),
            closed: Arc::default(),
        };
        let snapshot = Snapshot::default();
        poll.automatic(&home, 0);
        assert!(!home.exists());
        std::fs::create_dir(&home)?;
        poll.automatic(&home, 300);
        assert!(receive.try_recv().is_err());
        assert_eq!(poll.view(&snapshot)["automatic"], false);
        assert!(poll.check(0));
        receive.try_recv()?;
        poll.applied();
        std::fs::write(home.join("state_5.sqlite"), [])?;
        poll.automatic(&home, 0);
        receive.try_recv()?;
        assert_eq!(poll.view(&snapshot)["state"], "checking");
        Ok(())
    }

    #[test]
    fn manual_and_timed_checks_cannot_race_or_run_after_shutdown() {
        let (request, receive) = mpsc::sync_channel(1);
        let poll = Poll {
            request,
            status: Arc::default(),
            closed: Arc::default(),
        };
        assert!(poll.check(0));
        receive.recv().unwrap();
        assert!(!poll.check(0));
        poll.applied();
        assert!(!poll.check(300));
        assert!(poll.check(0));
        receive.recv().unwrap();
        poll.applied();
        poll.closed.store(true, Ordering::Release);
        assert!(!poll.check(0));
        assert!(receive.try_recv().is_err());
    }
}
