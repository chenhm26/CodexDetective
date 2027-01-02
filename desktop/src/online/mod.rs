//! Network requests never hold a settings, board or history lock.
pub mod board;
pub mod devices;
pub mod forecast;
pub mod http;
mod wire;

use crate::{files::Paths, history::Snapshot, session::text};
use anyhow::Result;
use board::Board;
use devices::DeviceSync;
use forecast::Feed;
use http::{Route, Transport};
use serde_json::{Value, json};
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64
}

/// The explicit command-line check has no profile, device ID or sync credentials.
pub fn check_forecast() -> Result<()> {
    check_public_feed(&http::agent(12), now())
}

fn check_public_feed(client: &impl Transport, at: i64) -> Result<()> {
    let bytes = client.request(Route::Forecast, None, None)?;
    let feed = Feed::decode(&bytes, at)?;
    anyhow::ensure!(feed.view(at, &Value::Null)["state"] == "ok", "预告已过期");
    Ok(())
}

struct State {
    paths: Paths,
    feed: Mutex<Feed>,
    board: Mutex<Board>,
    devices: Mutex<DeviceSync>,
    share: AtomicBool,
    closed: AtomicBool,
}
impl State {
    fn new(paths: &Paths, share: bool) -> Self {
        Self {
            paths: paths.clone(),
            feed: Mutex::default(),
            devices: Mutex::new(DeviceSync::new(&paths.profile)),
            board: Mutex::new(Board::new(&paths.profile)),
            share: AtomicBool::new(share),
            closed: AtomicBool::new(false),
        }
    }
    fn activity(&self) -> Option<String> {
        match http::activity_id(&self.paths.profile, self.share.load(Ordering::Acquire)) {
            Ok(id) => id,
            Err(_) => {
                eprintln!("设备统计编号不可用，本次跳过统计");
                None
            }
        }
    }
    fn closed(&self) -> bool {
        self.closed.load(Ordering::Acquire)
    }
    fn refresh(
        &self,
        client: &impl Transport,
        snapshot: &impl Fn() -> Arc<Snapshot>,
        at: i64,
    ) -> bool {
        let history = snapshot();
        let job = self.devices.lock().unwrap().prepare(&history);
        let bulletin = job.and_then(|job| {
            let payload = job.request(&self.paths, &history, at);
            let id = self.activity();
            if self.closed() || !self.devices.lock().unwrap().matches(&job, &snapshot()) {
                return None;
            }
            let result = payload.and_then(|data| job.send(client, data, id.as_deref(), at));
            if self.closed() {
                return None;
            }
            self.devices
                .lock()
                .unwrap()
                .finish(&job, &snapshot(), result, at)
        });
        if self.closed() {
            return false;
        }
        let result = match bulletin {
            Some(raw) => Ok(raw),
            None => client.request(Route::Forecast, None, self.activity().as_deref()),
        }
        .and_then(|bytes| Feed::decode(&bytes, at));
        let mut feed = self.feed.lock().unwrap();
        match result {
            Ok(data) => {
                let fresh = data.view(at, &Value::Null)["state"] == "ok";
                *feed = data;
                fresh
            }
            Err(e) => {
                feed.failed(http::reason(&e));
                false
            }
        }
    }
    fn forecasts(&self, wake: Receiver<()>, snapshot: impl Fn() -> Arc<Snapshot>) {
        let agent = http::agent(12);
        let mut failures = 0;
        let mut delay = Duration::from_secs(1);
        const RETRY: [u64; 5] = [5, 15, 45, 120, 300];
        while !matches!(
            wake.recv_timeout(delay),
            Err(RecvTimeoutError::Disconnected)
        ) && !self.closed()
        {
            let began = Instant::now();
            if self.refresh(&agent, &snapshot, now()) {
                failures = 0;
                delay = Duration::from_secs(600)
                    .saturating_sub(began.elapsed())
                    .max(Duration::from_secs(1));
            } else {
                delay = Duration::from_secs(RETRY[failures]);
                failures = (failures + 1).min(RETRY.len() - 1);
            }
        }
    }
    fn ranking(&self, wake: Receiver<()>) {
        let agent = http::agent(12);
        while !self.closed() {
            let delay = self.board.lock().unwrap().delay();
            let shutdown = match delay {
                None => wake.recv().is_err(),
                Some(d) => matches!(wake.recv_timeout(d), Err(RecvTimeoutError::Disconnected)),
            };
            if shutdown || self.closed() {
                break;
            }
            let job = self.board.lock().unwrap().prepare(Instant::now());
            if let Some(job) = job {
                let result = job.send(&agent);
                if self.closed() {
                    break;
                }
                self.board.lock().unwrap().finish(job, result, now());
            }
        }
    }
}
#[derive(Clone)]
pub struct Services {
    shared: Arc<State>,
    reset: SyncSender<()>,
    board: SyncSender<()>,
}
impl Services {
    pub fn start(
        paths: &Paths,
        share: bool,
        snapshot: impl Fn() -> Arc<Snapshot> + Send + 'static,
    ) -> Result<Self> {
        let shared = Arc::new(State::new(paths, share));
        let (reset, refresh) = mpsc::sync_channel(1);
        let (board, rank) = mpsc::sync_channel(1);
        let feed = shared.clone();
        thread::Builder::new()
            .name("forecast".into())
            .spawn(move || feed.forecasts(refresh, snapshot))?;
        let scores = shared.clone();
        thread::Builder::new()
            .name("ranking".into())
            .spawn(move || scores.ranking(rank))?;
        Ok(Self {
            shared,
            reset,
            board,
        })
    }
    pub fn set_activity(&self, enabled: bool) {
        self.shared.share.store(enabled, Ordering::Release);
    }
    pub fn close(&self) {
        self.shared.closed.store(true, Ordering::Release);
        let _ = self.reset.try_send(());
        let _ = self.board.try_send(());
    }
    pub fn control(&self, id: u64, action: &str, data: &Value, snapshot: &Snapshot) -> Value {
        let op = text(data, "op");
        if action == "sync.control" {
            let (status, wake) = self.shared.devices.lock().unwrap().control(
                op,
                text(data, "code"),
                snapshot,
                now(),
            );
            if wake {
                let _ = self.reset.try_send(());
            }
            json!({"id":id,"deviceSync":status})
        } else {
            let mut board = self.shared.board.lock().unwrap();
            let status = board.control(op);
            if op != "status" || board.delay() == Some(Duration::ZERO) {
                let _ = self.board.try_send(());
            }
            json!({"id":id,"leaderboard":status})
        }
    }
    pub fn observe(&self, view: &Value, records: Arc<crate::peaks::periods::Calendar>) {
        let mut board = self.shared.board.lock().unwrap();
        let changed = board.observe(&view["peaks"]);
        let dated =
            board.observe_calendar(records, view["time"].as_f64().unwrap_or_default() as i64);
        if changed || dated {
            let _ = self.board.try_send(());
        }
    }
    pub fn forecast(&self, snapshot: &Snapshot, at: i64) -> Value {
        self.shared.feed.lock().unwrap().view(at, &snapshot.report)
    }
    pub fn display(&self, snapshot: &Snapshot, at: i64) -> Value {
        let mut feed = self.forecast(snapshot, at);
        feed["deviceSync"] = self.shared.devices.lock().unwrap().status(snapshot, at);
        feed
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    const NOW: i64 = 1800000050;
    #[derive(Default)]
    struct Mock(RefCell<Vec<Route>>);
    impl Transport for Mock {
        fn request(
            &self,
            route: Route,
            body: Option<&[u8]>,
            activity: Option<&str>,
        ) -> Result<Vec<u8>> {
            self.0.borrow_mut().push(route);
            assert_eq!(activity, None);
            let data = serde_json::to_vec(&json!({"schema":2,"checked":NOW,"events":[]}))?;
            if route == Route::Forecast {
                assert!(body.is_none());
                return Ok(data);
            }
            assert_eq!(route, Route::Sync);
            let body = body.unwrap();
            assert!(body.len() >= 53);
            assert!(!String::from_utf8_lossy(body).contains("synthetic"));
            let mut out = vec![0; 8];
            out.push(1);
            out.extend((data.len() as u16).to_be_bytes());
            out.extend(data);
            Ok(out)
        }
    }
    #[test]
    fn explicit_check_only_reads_the_public_feed_and_rejects_stale_data() -> Result<()> {
        let client = Mock::default();
        check_public_feed(&client, NOW)?;
        assert!(check_public_feed(&client, NOW + 1800).is_err());
        assert_eq!(*client.0.borrow(), [Route::Forecast, Route::Forecast]);
        Ok(())
    }

    #[test]
    fn public_forecast_is_independent_and_no_private_request_survives_off() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let paths = Paths::new(dir.path().join("codex"), dir.path().join("app"))?;
        let shared = State::new(&paths, false);
        let client = Mock::default();
        let snapshot = || {
            Arc::new(Snapshot {
                scope: Some("synthetic".into()),
                owners: [("A".into(), "synthetic".into())].into(),
                report: json!({"at":1800000000,"identified":true}),
                ..Snapshot::default()
            })
        };
        assert!(shared.refresh(&client, &snapshot, NOW));
        assert!(
            shared
                .devices
                .lock()
                .unwrap()
                .control("create", "", &snapshot(), NOW)
                .1
        );
        assert!(shared.refresh(&client, &snapshot, NOW));
        assert_eq!(
            shared.devices.lock().unwrap().status(&snapshot(), NOW)["state"],
            "ok"
        );
        shared
            .devices
            .lock()
            .unwrap()
            .control("off", "", &snapshot(), NOW);
        assert!(shared.refresh(&client, &snapshot, NOW));
        assert_eq!(
            &*client.0.borrow(),
            &[Route::Forecast, Route::Sync, Route::Forecast]
        );
        Ok(())
    }
}
