//! Capture has an explicit, cancellable wait. Only a successful preflight can enter it.
use codex_detective::files::Paths;
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, TryRecvError},
    },
    time::{Duration, Instant},
};
#[derive(Default, Clone, Copy, PartialEq, Debug)]
enum Phase {
    #[default]
    Idle,
    Checking,
    Waiting,
    Starting,
    Connecting,
    Timeout,
    Unavailable,
    Error,
}
impl Phase {
    fn name(self) -> &'static str {
        match self {
            Self::Idle => "idle",
            Self::Checking => "checking",
            Self::Waiting => "waiting",
            Self::Starting => "starting",
            Self::Connecting => "connecting",
            Self::Timeout => "timeout",
            Self::Unavailable => "unavailable",
            Self::Error => "error",
        }
    }
}
fn execute(phase: Phase, paths: &Paths, cancel: &AtomicBool) -> Phase {
    use super::launch;
    match phase {
        Phase::Checking => match launch::target(cancel) {
            Ok(_) => Phase::Waiting,
            Err(_) => Phase::Unavailable,
        },
        Phase::Waiting => match launch::running(cancel) {
            Ok(true) => Phase::Waiting,
            Ok(false) => Phase::Starting,
            Err(_) => Phase::Error,
        },
        Phase::Starting => match launch::launch(paths, cancel) {
            Ok(()) => Phase::Connecting,
            Err(_) => Phase::Unavailable,
        },
        _ => Phase::Error,
    }
}

#[derive(Default)]
pub struct Flow {
    phase: Phase,
    pending: Option<Receiver<Phase>>,
    cancel: Arc<AtomicBool>,
    next: Option<Instant>,
}
impl Drop for Flow {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Release)
    }
}
impl Flow {
    fn reset(&mut self) {
        self.cancel.store(true, Ordering::Release);
        self.pending = None;
        self.phase = Phase::Idle;
        self.next = None;
    }
    pub fn action(&mut self, start: bool, active: bool) -> &'static str {
        if active || (!start && matches!(self.phase, Phase::Checking | Phase::Waiting)) {
            self.reset()
        } else if start
            && matches!(
                self.phase,
                Phase::Idle | Phase::Timeout | Phase::Error | Phase::Unavailable
            )
        {
            self.cancel = Arc::default();
            self.phase = Phase::Checking;
            self.next = None;
        }
        self.phase.name()
    }
    fn advance(&mut self, result: Phase, now: Instant) {
        self.next = match (self.phase, result) {
            (Phase::Waiting, Phase::Waiting) => Some(now + Duration::from_millis(1500)),
            (_, Phase::Connecting) => Some(now + Duration::from_secs(45)),
            _ => None,
        };
        self.phase = result
    }
    pub fn tick(&mut self, active: bool, paths: &Paths) -> Option<&'static str> {
        let before = self.phase;
        let now = Instant::now();
        if active {
            self.reset()
        } else if let Some(receiver) = &self.pending {
            match receiver.try_recv() {
                Err(TryRecvError::Empty) => return None,
                result => {
                    self.pending = None;
                    self.advance(result.unwrap_or(Phase::Error), now);
                }
            }
        } else if self.next.is_none_or(|next| now >= next) {
            match self.phase {
                Phase::Checking | Phase::Waiting | Phase::Starting => {
                    let (tx, rx) = mpsc::sync_channel(1);
                    let cancel = self.cancel.clone();
                    let paths = paths.clone();
                    let spawned =
                        std::thread::Builder::new()
                            .name("capture".into())
                            .spawn(move || {
                                if !cancel.load(Ordering::Acquire) {
                                    let _ = tx.send(execute(before, &paths, &cancel));
                                }
                            });
                    if spawned.is_ok() {
                        self.pending = Some(rx)
                    } else {
                        self.phase = Phase::Error
                    }
                }
                Phase::Connecting => self.phase = Phase::Timeout,
                _ => {}
            }
        }
        (before != self.phase).then_some(self.phase.name())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cancellation_discards_an_inflight_running_check_and_prevents_launch() {
        let mut flow = Flow::default();
        assert_eq!(flow.action(true, false), "checking");
        flow.advance(Phase::Waiting, Instant::now());
        let (tx, rx) = mpsc::sync_channel(1);
        flow.pending = Some(rx);
        assert_eq!(flow.action(false, false), "idle");
        assert!(tx.send(Phase::Starting).is_err());
        assert!(flow.cancel.load(Ordering::Acquire));
    }
    #[test]
    fn unavailable_alias_does_not_enter_waiting_and_active_capture_blocks_restart() {
        let mut flow = Flow::default();
        assert_eq!(flow.action(true, true), "idle");
        assert_eq!(flow.action(true, false), "checking");
        flow.advance(Phase::Unavailable, Instant::now());
        assert_eq!(flow.phase.name(), "unavailable");
        assert!(flow.pending.is_none());
    }
}
