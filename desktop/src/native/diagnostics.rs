//! Take an activity snapshot on the sampler thread and perform all filesystem work off it.
use super::{Event, Proxy, now};
use anyhow::Result;
use codex_detective::{
    bridge::Request,
    files::Paths,
    health::{Activity, Mode, Service},
    live::Monitor,
    preferences::Settings,
};
use serde_json::json;
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, SyncSender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

#[derive(Clone, Default)]
pub struct Control(Arc<Mutex<Option<Mode>>>);
impl Control {
    pub fn update(&self, settings: &Settings) {
        *self.0.lock().unwrap_or_else(|e| e.into_inner()) = Some(Mode::from(settings));
    }
    fn mode(&self) -> Option<Mode> {
        *self.0.lock().unwrap_or_else(|e| e.into_inner())
    }
}
struct Job {
    request: Option<Request>,
    mode: Mode,
    activity: Activity,
}
pub struct Feed {
    send: SyncSender<Job>,
    control: Control,
    last: Option<Mode>,
    next: Instant,
}

impl Feed {
    pub fn start(
        paths: Paths,
        proxy: Proxy,
        checking: bool,
        closed: Arc<AtomicBool>,
    ) -> Result<(Control, Self, JoinHandle<()>)> {
        let (send, read) = mpsc::sync_channel::<Job>(8);
        let control = Control::default();
        let current = control.clone();
        let handle = thread::Builder::new()
            .name("diagnostics".into())
            .spawn(move || {
                let mut service = Service::new(paths, checking);
                for job in read {
                    if closed.load(Ordering::Acquire) {
                        break;
                    }
                    let time = now() as i64;
                    let body = if let Some(r) = job.request {
                        let mode = current.mode().unwrap_or(job.mode);
                        let backup = (checking && r.action == "config.enable").then(Instant::now);
                        let result = service.request(&r, time, &job.activity, mode);
                        if let Some(start) = backup {
                            eprintln!(
                                "窗口验收 写入备份耗时 {} ms，与当前配置相同 {}",
                                start.elapsed().as_millis(),
                                result["versions"][0]["same"]
                            );
                        }
                        r.result(result)
                    } else {
                        if current.mode() != Some(job.mode) {
                            continue;
                        }
                        let status = service.poll(time, &job.activity, job.mode);
                        if current.mode() != Some(job.mode) {
                            continue;
                        }
                        json!({"healthStatus":status})
                    };
                    if proxy
                        .send_event(Event::Reply { local: false, body })
                        .is_err()
                    {
                        break;
                    }
                }
            })?;
        let feed = Self {
            send,
            control: control.clone(),
            last: None,
            next: Instant::now(),
        };
        Ok((control, feed, handle))
    }
    pub fn submit(&mut self, request: Request, monitor: &Monitor, proxy: &Proxy) {
        let error = request.error("本机检查正在进行，请稍后再试。");
        let changes =
            request.action.starts_with("protection.") && !request.action.ends_with(".inspect");
        let job = self.control.mode().map(|mode| Job {
            request: Some(request),
            mode,
            activity: monitor.activity(),
        });
        if job.is_none_or(|job| self.send.try_send(job).is_err()) {
            let _ = proxy.send_event(Event::Reply {
                local: false,
                body: error,
            });
        } else if changes {
            self.next = Instant::now();
        }
    }
    pub fn tick(&mut self, monitor: &Monitor) {
        let Some(mode) = self.control.mode() else {
            return;
        };
        let time = Instant::now();
        if time < self.next && self.last == Some(mode) {
            return;
        }
        let job = Job {
            request: None,
            mode,
            activity: monitor.activity(),
        };
        if self.send.try_send(job).is_ok() {
            self.last = Some(mode);
            self.next = time + Duration::from_secs(60);
        }
    }
}
