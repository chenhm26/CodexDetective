use super::{Event, Proxy};
use anyhow::Result;
use codex_detective::{account, preferences::Settings};
use serde_json::json;
use std::{
    sync::mpsc::{self, RecvTimeoutError, Sender},
    thread::{self, JoinHandle},
    time::Duration,
};

pub fn enabled(settings: &Settings) -> bool {
    !settings.disabled.iter().any(|k| k == "account")
}
pub struct Watch {
    on: bool,
    channel: Option<Sender<bool>>,
    task: Option<JoinHandle<()>>,
}
impl Watch {
    pub fn new(proxy: Proxy, settings: &Settings) -> Result<Self> {
        let (tx, rx) = mpsc::channel();
        let on = enabled(settings);
        let worker = thread::Builder::new()
            .name("local-account".into())
            .spawn(move || {
                let mut watch = on;
                let mut previous = None;
                loop {
                    if !watch {
                        previous = None;
                        let Ok(value) = rx.recv() else {
                            break;
                        };
                        watch = value;
                        continue;
                    }
                    let status = account::read(previous.as_ref());
                    let body = json!({"accountStatus":status});
                    if proxy
                        .send_event(Event::Reply { local: false, body })
                        .is_err()
                    {
                        break;
                    }
                    previous = Some(status);
                    match rx.recv_timeout(Duration::from_secs(2)) {
                        Ok(value) => watch = value,
                        Err(RecvTimeoutError::Timeout) => {}
                        Err(RecvTimeoutError::Disconnected) => break,
                    }
                }
            })?;
        Ok(Self {
            on,
            channel: Some(tx),
            task: Some(worker),
        })
    }
    pub fn update(&mut self, settings: &Settings) -> Result<()> {
        let on = enabled(settings);
        if on != self.on
            && let Some(channel) = &self.channel
        {
            channel.send(on)?;
            self.on = on;
        }
        Ok(())
    }
}
impl Drop for Watch {
    fn drop(&mut self) {
        self.channel.take();
        if let Some(task) = self.task.take()
            && task.join().is_err()
        {
            eprintln!("本机账户监控意外终止");
        }
    }
}
