//! Separate queues keep a replay, an export, or a query from delaying the gauge.
use super::poll::{Online, Poll, Writer};
use super::{Event, Proxy, diagnostics, now};
use anyhow::{Context, Result, ensure};
use codex_detective::{
    bridge::Request,
    db,
    evidence::Reports,
    files::{Paths, read_small},
    history::{History, Snapshot},
    index::Thread,
    live::Monitor,
    online::Services,
    query,
    records::Records,
    session::text,
};
use serde_json::{Value, json};
use std::{
    path::PathBuf,
    sync::{
        Arc, RwLock,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

type Shared = Arc<RwLock<Arc<Snapshot>>>;
type Job = (Request, Option<PathBuf>);
type Detail = (Request, Option<PathBuf>, Option<(Thread, Reports)>);
const SECOND: Duration = Duration::from_secs(1);
pub struct Workers {
    pub diagnostics: diagnostics::Control,
    services: Option<Services>,
    live: SyncSender<Job>,
    query: SyncSender<Request>,
    probe: SyncSender<Request>,
    finish: SyncSender<Writer>,
    closed: Arc<AtomicBool>,
    threads: Vec<JoinHandle<()>>,
}

fn reply(proxy: &Proxy, r: &Request, data: Result<Value>, description: &str) {
    let body = match data {
        Ok(v) => r.result(v),
        Err(error) => {
            eprintln!("{} {error}", r.action);
            r.error(description)
        }
    };
    let _ = proxy.send_event(Event::Reply {
        local: r.action == "local.read",
        body,
    });
}

fn snapshot(state: &Shared) -> Arc<Snapshot> {
    state.read().unwrap_or_else(|e| e.into_inner()).clone()
}

impl Workers {
    pub fn start(paths: Paths, proxy: Proxy, checking: bool, share: bool) -> Result<Self> {
        let (live, read) = mpsc::sync_channel(16);
        let (query, jobs) = mpsc::sync_channel(8);
        let (probe, tests) = mpsc::sync_channel::<Request>(0);
        let (actions, details) = mpsc::sync_channel(8);
        let (finish, stop) = mpsc::sync_channel(2);
        let closed = Arc::<AtomicBool>::default();
        let state: Shared = Arc::default();
        let services = if checking {
            None
        } else {
            let data = state.clone();
            Some(Services::start(&paths, share, move || snapshot(&data))?)
        };
        let mut threads = Vec::new();
        if !checking {
            let (home, proxy, closed) = (paths.home.clone(), proxy.clone(), closed.clone());
            threads.push(thread::Builder::new().name("probe".into()).spawn(move||{
                for r in tests{
                    let status=codex_detective::probe::run(&home,text(&r.data,"key"),text(&r.data,"model"),&closed,now()).map(Value::String);
                    reply(&proxy,&r,status,"无法完成独立检测，请确认会话仍在使用默认 OpenAI 线路和所选模型，或导入回包核对。");
                }
            })?);
        }
        let backend = if let Some(service) = services.clone() {
            let (quota, handle) = Poll::start(paths.home.clone(), finish.clone(), closed.clone())?;
            threads.push(handle);
            let (ssh, handle) =
                codex_detective::remote::ssh::Watch::start(paths.clone(), closed.clone())?;
            threads.push(handle);
            Some(Online {
                service,
                quota,
                ssh,
            })
        } else {
            None
        };
        let (diagnostics, feed, handle) =
            diagnostics::Feed::start(paths.clone(), proxy.clone(), checking, closed.clone())?;
        {
            let (paths, state, proxy) = (paths.clone(), state.clone(), proxy.clone());
            let online = backend.clone();
            threads.push(
                thread::Builder::new()
                    .name("live".into())
                    .spawn(move || sample(paths, state, read, actions, proxy, online, feed))?,
            );
        }
        threads.push(handle);
        {
            let (paths, state) = (paths.clone(), state.clone());
            let closed = closed.clone();
            threads.push(
                thread::Builder::new()
                    .name("history".into())
                    .spawn(move || write_history(paths, state, backend, closed, stop))?,
            );
        }
        {
            let (paths, proxy) = (paths.clone(), proxy.clone());
            threads.push(
                thread::Builder::new()
                    .name("statistics".into())
                    .spawn(move || {
                        for job in jobs {
                            let result = history_read(&paths, &snapshot(&state), &job);
                            reply(&proxy, &job, result, "无法读取历史记录，请稍后重试。");
                        }
                    })?,
            );
        }
        threads.push(
            thread::Builder::new()
                .name("details".into())
                .spawn(move || {
                    let mut saved = None;
                    for (r, path, session) in details {
                        let result = details_job(&paths, &r, path, session, &mut saved);
                        reply(
                            &proxy,
                            &r,
                            result,
                            "原始明细未能读取或保存，请刷新明细并检查文件权限。",
                        );
                    }
                })?,
        );
        Ok(Self {
            diagnostics,
            services,
            closed,
            live,
            query,
            probe,
            finish,
            threads,
        })
    }

    pub fn submit(&self, r: Request, path: Option<PathBuf>) -> Option<Value> {
        let busy = r.error("正在处理其他请求，请稍后再试。");
        let failed = if r.action == "probe" {
            self.probe.try_send(r).is_err()
        } else if r.action == "billing.day" || text(&r.data, "path").starts_with("/history?") {
            self.query.try_send(r).is_err()
        } else {
            self.live.try_send((r, path)).is_err()
        };
        failed.then_some(busy)
    }

    pub fn set_activity(&self, enabled: bool) {
        if let Some(s) = &self.services {
            s.set_activity(enabled)
        }
    }
    pub fn stop(self) {
        self.closed.store(true, Ordering::Release);
        if let Some(s) = &self.services {
            s.close()
        }
        let _ = self.finish.try_send(Writer::Stop);
        drop(self.live);
        drop(self.query);
        drop(self.probe);
        for worker in self.threads {
            if worker.join().is_err() {
                eprintln!("后台线程意外结束");
            }
        }
    }
}

fn write_history(
    paths: Paths,
    state: Shared,
    backend: Option<Online>,
    closed: Arc<AtomicBool>,
    stop: Receiver<Writer>,
) {
    let mut history = History::default();
    let mut pending = false;
    while !closed.load(Ordering::Acquire) {
        if let Some(online) = &backend {
            history.remote.paired = online.ssh.read();
        }
        let mut progress = None;
        let first = history.snapshot.synced == 0.;
        let result = history.sync_while(&paths, now(), |counts| {
            if first
                && progress.is_none_or(|last: Instant| last.elapsed() >= Duration::from_millis(240))
            {
                let mut guard = state.write().unwrap_or_else(|e| e.into_inner());
                Arc::make_mut(&mut *guard).progress = counts;
                progress = Some(Instant::now());
            }
            !closed.load(Ordering::Acquire)
        });
        if closed.load(Ordering::Acquire) {
            break;
        }
        if let Err(err) = result {
            history.snapshot.error = true;
            if pending {
                history.snapshot.quota_check = json!({"state":"failed","checked":null});
            }
            eprintln!("本机历史库同步失败 {err}");
        }
        *state.write().unwrap_or_else(|e| e.into_inner()) = Arc::new(history.snapshot.clone());
        if let Some(online) = &backend {
            if pending {
                online.quota.applied();
                pending = false
            }
            online.schedule(&paths.home, &history.snapshot, now());
        }
        match stop.recv_timeout(Duration::from_secs(5)) {
            Ok(Writer::Quota(answer)) => {
                history.quota.next = Some(*answer);
                pending = true
            }
            Err(RecvTimeoutError::Timeout) => continue,
            _ => break,
        }
    }
}

fn history_read(paths: &Paths, state: &Snapshot, r: &Request) -> Result<Value> {
    if r.action == "billing.day" {
        let day = r.data["day"].as_u64().context("缺少起算日")?;
        ensure!((1..=31).contains(&day), "起算日超出范围");
        db::writer(&paths.db())?.execute(
            "INSERT OR REPLACE INTO subscription_preferences VALUES(1,?)",
            [day],
        )?;
        return Ok(json!(day));
    }
    let query = text(&r.data, "path")
        .strip_prefix("/history?")
        .context("未知查询")?;
    query::read(paths, state, query, now())
}

fn sample(
    paths: Paths,
    state: Shared,
    read: Receiver<Job>,
    actions: SyncSender<Detail>,
    proxy: Proxy,
    services: Option<Online>,
    mut feed: diagnostics::Feed,
) {
    let mut monitor = Monitor::new(&paths);
    let checking = services.is_none();
    if !checking {
        monitor.remote.activity.enable();
    }
    let mut hours = 1;
    let mut fresh = true;
    loop {
        let incoming = read.recv_timeout(SECOND + Duration::from_millis(370));
        if let Some(online) = &services {
            monitor.remote.paired = online.ssh.read();
        }
        match incoming {
            Err(RecvTimeoutError::Disconnected) => break,
            Err(RecvTimeoutError::Timeout) => {
                match monitor.read(&paths, &snapshot(&state), hours, now(), None) {
                    Ok(data) => {
                        if let Some(s) = &services {
                            s.service.observe(&data, monitor.calendar())
                        }
                    }
                    Err(e) => eprintln!("后台采样失败 {e}"),
                }
            }
            Ok((r, path)) => match r.action.as_str() {
                action if codex_detective::health::action(action) => {
                    feed.submit(r, &monitor, &proxy)
                }
                "peaks.control" | "sync.control" | "quota.refresh" => {
                    let body = if let Some(s) = &services {
                        if r.action == "quota.refresh" {
                            s.quota.check(0);
                            r.result(s.quota.view(&snapshot(&state)))
                        } else {
                            s.service
                                .control(r.id, &r.action, &r.data, &snapshot(&state))
                        }
                    } else {
                        r.error("自检模式不连接外部服务。")
                    };
                    let _ = proxy.send_event(Event::Reply { local: false, body });
                }
                "local.read" => {
                    hours = if r.data["path"] == "/sessions/24" {
                        24
                    } else {
                        1
                    };
                    let history = snapshot(&state);
                    monitor.pending = fresh && !checking && history.synced == 0.;
                    fresh = false;
                    let time = now();
                    let mut result =
                        monitor.read(&paths, &history, hours, time, r.data["base"].as_str());
                    if let (Some(s), Ok(view)) = (&services, &mut result) {
                        s.service.observe(view, monitor.calendar());
                        view["resets"] = s.service.display(&history, time as i64);
                        view["quotaCheck"] = s.quota.view(&history);
                    }
                    reply(&proxy, &r, result, "会话索引暂时不可用。");
                    monitor.pending = false;
                }
                "import" => {
                    let result = (|| -> Result<Value> {
                        let file = path.context("未选择文件")?;
                        let bytes = read_small(&file, 64 * 1024 * 1024)?;
                        let count = monitor.reports.import(std::str::from_utf8(&bytes)?);
                        Ok(json!(count))
                    })();
                    reply(
                        &proxy,
                        &r,
                        result,
                        "请检查回包文件是否可读，并确认文件使用 UTF-8 编码。",
                    );
                }
                _ => {
                    let session = if r.action == "records" && r.data["snapshot"].is_null() {
                        monitor
                            .thread(text(&r.data, "key"))
                            .map(|t| (t.clone(), monitor.reports.imported()))
                    } else {
                        None
                    };
                    if let Err(err) = actions.try_send((r, path, session)) {
                        let (r, ..) = match err {
                            mpsc::TrySendError::Full(job)
                            | mpsc::TrySendError::Disconnected(job) => job,
                        };
                        reply(
                            &proxy,
                            &r,
                            Err(anyhow::anyhow!("明细请求过多")),
                            "请稍后重新打开明细。",
                        );
                    }
                }
            },
        }
        feed.tick(&monitor);
    }
}

fn details_job(
    paths: &Paths,
    r: &Request,
    path: Option<PathBuf>,
    session: Option<(Thread, Reports)>,
    saved: &mut Option<Records>,
) -> Result<Value> {
    let key = text(&r.data, "key");
    let id = text(&r.data, "snapshot");
    let differences = r.data["differences"] == true;
    let page = r.data["page"].as_u64().map(|p| p as usize);
    if r.action == "records" && r.data["snapshot"].is_null() {
        let (thread, mut reports) = session.context("会话已移出列表")?;
        reports.refresh(paths, now());
        let records = Records::load(paths, &thread, &reports)?;
        let view = records.view(page, differences)?;
        *saved = Some(records);
        return Ok(view);
    }
    let matched = saved.as_ref().filter(|s| s.matches(key, id));
    if r.action == "records.close" {
        if matched.is_none() {
            return Ok(json!(false));
        }
        *saved = None;
        return Ok(json!(true));
    }
    let current = matched.context("明细已更新")?;
    if r.action == "export" {
        let path = path.context("未选择位置")?;
        let parent = path.parent().context("未选择目录")?.canonicalize()?;
        let folder = codex_detective::files::normal(&parent);
        ensure!(!folder.starts_with(&paths.home), "不能写入 Codex 文件目录");
        Ok(json!(current.export(&path, differences)?))
    } else {
        current.view(page, differences)
    }
}
