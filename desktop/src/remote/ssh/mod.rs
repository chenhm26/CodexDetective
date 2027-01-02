//! Re-read opt-in separately from history. A stopped or changed pairing closes the old pipe.
mod cache;
mod channel;
mod project;
#[cfg(test)]
mod replay;
mod targets;
mod transfer;

use super::Paired;
use crate::{digest, files::Paths, history::Snapshot, key, process::cancelled};
use anyhow::{Context, Result};
use cache::Cache;
use serde_json::json;
use std::{
    collections::{HashMap, HashSet},
    path::Path,
    sync::{Arc, RwLock, atomic::AtomicBool},
    thread::{self, JoinHandle},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use targets::Plan;
use transfer::Transfer;

#[derive(Clone, Default)]
pub struct Watch(Arc<RwLock<Arc<Paired>>>);
impl Watch {
    pub fn start(paths: Paths, stop: Arc<AtomicBool>) -> Result<(Self, JoinHandle<()>)> {
        let user = std::env::home_dir().context("无法定位用户目录")?;
        let watch = Self::default();
        let output = watch.clone();
        let handle = thread::Builder::new()
            .name("paired-usage".into())
            .spawn(move || {
                let mut state = Supervisor::default();
                let mut refresh = Instant::now();
                while !cancelled(&stop) {
                    let now = SystemTime::now()
                        .duration_since(UNIX_EPOCH)
                        .unwrap_or_default()
                        .as_secs_f64();
                    let mut changed = false;
                    if Instant::now() >= refresh {
                        state.refresh(&paths, &user, now);
                        refresh = Instant::now() + Duration::from_secs(12);
                        changed = true;
                    }
                    if state.state == "ready"
                        && let Some(cache) = &state.cache
                    {
                        for (name, transfer) in &mut state.active {
                            if cancelled(&stop) {
                                return;
                            }
                            changed |= transfer.tick(name, &state.threads[name], cache, now);
                        }
                    }
                    if changed {
                        let view = state.view(now);
                        *output.0.write().unwrap_or_else(|e| e.into_inner()) = Arc::new(view);
                    }
                    thread::sleep(Duration::from_millis(if state.active.is_empty() {
                        250
                    } else {
                        100
                    }));
                }
            })?;
        Ok((watch, handle))
    }
    pub fn read(&self) -> Arc<Paired> {
        self.0.read().unwrap_or_else(|e| e.into_inner()).clone()
    }
}

#[derive(Default)]
struct Supervisor {
    state: &'static str,
    cache: Option<Cache>,
    plan: Plan,
    active: HashMap<String, Transfer>,
    threads: HashMap<String, Vec<String>>,
}
impl Supervisor {
    fn refresh(&mut self, paths: &Paths, user: &Path, now: f64) {
        let Ok(plan) = targets::load(&paths.home, user, now) else {
            self.state = "unavailable";
            self.plan = Plan::default();
            self.active.clear();
            self.threads.clear();
            return;
        };
        self.plan = plan;
        self.reconcile();
        if !self.plan.targets.is_empty() && self.cache.is_none() {
            match Cache::open(paths) {
                Ok(cache) => self.cache = Some(cache),
                Err(_) => {
                    self.active.clear();
                    self.state = "storage";
                    return;
                }
            }
        }
        self.state = "ready";
    }
    fn reconcile(&mut self) {
        self.active
            .retain(|device, transfer| self.plan.targets.get(device) == Some(&transfer.target));
        self.threads.clear();
        for (device, target) in &self.plan.targets {
            self.threads
                .insert(device.clone(), self.plan.threads(device));
            self.active
                .entry(device.clone())
                .or_insert_with(|| Transfer::new(target));
        }
    }
    fn view(&mut self, now: f64) -> Paired {
        let mut view = Paired::default();
        if !self.active.is_empty()
            && let Some(cache) = &self.cache
        {
            match cache.files(&self.plan, now) {
                Ok(files) => view.files = files,
                Err(_) => {
                    self.state = "storage";
                    self.active.clear();
                    self.cache = None;
                }
            }
        }
        let mut states = vec![];
        let mut issues = HashMap::<String, usize>::new();
        let mut online = 0;
        let mut hosts = HashSet::new();
        for device in self.plan.targets.keys() {
            let t = self.active.get(device);
            let state = t.map_or(self.state, |s| s.state);
            if matches!(state, "online" | "catchingUp" | "empty" | "partial") {
                online += 1;
            }
            if !matches!(state, "online" | "partial" | "empty")
                || (state == "partial" && t.is_none_or(|v| v.issues.is_empty()))
            {
                view.gap = f64::INFINITY;
            }
            states.push(state);
        }
        if self.state != "ready" {
            view.gap = f64::INFINITY;
        }
        states.sort();
        for (id, (device, updated)) in &self.plan.members {
            hosts.insert(device);
            view.devices.insert(id.clone(), device.clone());
            let mut state = "local";
            if self.plan.targets.contains_key(device) {
                state = self.state;
                if let Some(t) = self.active.get(device) {
                    state = t.state;
                    if let Some(owner) = t.owners.get(id) {
                        view.owners.insert(id.clone(), owner.clone());
                    }
                    if let Some(reason) = t.issues.get(id) {
                        *issues.entry(reason.clone()).or_default() += 1;
                        view.missing.insert(id.clone(), *updated);
                        if state == "partial" {
                            state = reason;
                        }
                    } else if state == "partial" && !t.issues.is_empty() {
                        state = "online";
                    }
                }
            }
            view.states.insert(id.clone(), state.into());
        }
        view.summary = Some(
            json!({"known":hosts.len(),"enabled":self.plan.targets.len(),"online":online,
    "fallback":self.cache.as_ref().is_some_and(|c|c.fallback),"state":self.state,"states":states,"issues":issues}),
        );
        view
    }
}
impl Paired {
    pub(super) fn current(&self, id: &str, device: &str) -> bool {
        self.devices.get(id).is_some_and(|d| d == device)
    }
    pub(super) fn recent(file: &Path, since: f64) -> bool {
        cache::current(file, since)
    }
    pub fn account(&self, snapshot: &mut Snapshot) {
        let Some(scope) = snapshot.scope.as_deref() else {
            return;
        };
        snapshot.remote_gap = self.gap;
        for (id, tag) in &self.owners {
            let k = key(id);
            if !self.devices.get(id).is_some_and(|d| {
                snapshot.labels.get(&k).is_some_and(|label| {
                    label["origin"] == "remote-control" && label["device"] == super::device(d)
                })
            }) {
                continue;
            }
            snapshot
                .remote_owners
                .insert(k, *tag == digest(&format!("{id}\0{scope}")));
        }
        for (id, at) in &self.missing {
            let k = key(id);
            if snapshot.remote_owners.get(&k) != Some(&false) && !snapshot.custom.contains_key(&k) {
                snapshot.remote_gap = snapshot.remote_gap.max(*at);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use targets::Target;
    const ID: &str = "12345678-1111-2222-3333-555555555551";
    #[test]
    fn disabling_a_pairing_drops_transfers_and_unverified_owners_before_the_next_read() {
        let mut s = Supervisor {
            state: "ready",
            ..Default::default()
        };
        s.plan.members.insert(ID.into(), ("pair".into(), 300.));
        s.plan.targets.insert(
            "pair".into(),
            Target {
                addresses: vec!["host".into()],
                identity: None,
                windows: false,
                alias: true,
                port: 22,
            },
        );
        s.reconcile();
        let t = s.active.get_mut("pair").unwrap();
        t.state = "partial";
        t.issues.insert(ID.into(), "missing".into());
        t.owners.insert(ID.into(), digest(&format!("{ID}\0ours")));
        let paired = s.view(350.);
        let mut snapshot = Snapshot {
            scope: Some("ours".into()),
            ..Default::default()
        };
        snapshot.labels.insert(
            key(ID),
            json!({"origin":"remote-control","device":super::super::device("pair")}),
        );
        paired.account(&mut snapshot);
        assert!(snapshot.remote_owners[&key(ID)]);
        assert_eq!(snapshot.remote_gap, 300.);
        snapshot.scope = Some("other".into());
        paired.account(&mut snapshot);
        assert!(!snapshot.remote_owners[&key(ID)]);
        assert_eq!(snapshot.remote_gap, 0.);
        assert_eq!(paired.states[ID], "missing");
        assert!(
            !paired
                .summary
                .as_ref()
                .unwrap()
                .to_string()
                .contains("pair")
        );
        s.plan.targets.clear();
        s.reconcile();
        let paired = s.view(350.);
        assert!(s.active.is_empty() && paired.owners.is_empty());
        assert_eq!(paired.states[ID], "local");
    }
}
