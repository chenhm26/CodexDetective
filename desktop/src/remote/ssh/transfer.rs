use super::{
    cache::{self, Cache, Page, Positions},
    channel::Channel,
    targets::Target,
};
use std::{
    collections::HashMap,
    time::{Duration, Instant},
};

pub struct Transfer {
    pub target: Target,
    pub state: &'static str,
    pub owners: HashMap<String, String>,
    pub issues: HashMap<String, String>,
    channel: Option<Channel>,
    position: Positions,
    sent: Option<Vec<String>>,
    address: usize,
    next: Instant,
    delay: u64,
}
impl Transfer {
    pub fn new(target: &Target) -> Self {
        Self {
            target: target.clone(),
            state: "connecting",
            owners: HashMap::new(),
            issues: HashMap::new(),
            channel: None,
            position: Positions::new(),
            sent: None,
            address: 0,
            next: Instant::now(),
            delay: 10,
        }
    }
    fn failed(&mut self, state: &'static str) {
        self.channel = None;
        self.sent = None;
        self.state = state;
        self.issues.clear();
        if state == "offline" && self.address + 1 < self.target.addresses.len() {
            self.next = Instant::now();
            self.address += 1;
        } else {
            self.address = 0;
            let seconds = if matches!(state, "unsupported" | "untrusted") {
                300
            } else {
                self.delay
            };
            self.next = Instant::now() + Duration::from_secs(seconds);
            self.delay = (self.delay * 2).min(180);
        }
    }
    fn step(
        &mut self,
        device: &str,
        ids: &[String],
        cache: &Cache,
        now: f64,
    ) -> Result<bool, &'static str> {
        let mut changed = false;
        if self.channel.is_none() {
            if Instant::now() < self.next {
                return Ok(false);
            }
            self.state = "connecting";
            self.position = cache.positions(device).map_err(|_| "storage")?;
            self.channel =
                Some(Channel::open(&self.target, self.address).map_err(|_| "unsupported")?);
            changed = true;
        }
        let channel = self.channel.as_mut().expect("已连接");
        if let Some(data) = channel.poll()? {
            // A page can arrive after Codex has removed a thread. Commit only the intersection.
            let mut allowed = self.sent.take().ok_or("unsupported")?;
            allowed.retain(|id| ids.binary_search(id).is_ok());
            let page = Page::parse(data, &allowed, now).map_err(|_| "unsupported")?;
            cache
                .apply(device, &self.position, &page)
                .map_err(|_| "storage")?;
            self.state = page.state;
            self.position = page.positions;
            self.owners = page.owners;
            self.issues = page.issues;
            self.delay = 10;
            self.next = Instant::now()
                + Duration::from_millis(if self.state == "catchingUp" {
                    150
                } else {
                    3000
                });
            changed = true;
        }
        if self.sent.is_none() && Instant::now() >= self.next {
            if !channel.send(cache::request(ids, self.position.clone())) {
                return Err("offline");
            }
            self.sent = Some(ids.to_vec());
        }
        Ok(changed)
    }
    pub fn tick(&mut self, device: &str, ids: &[String], cache: &Cache, now: f64) -> bool {
        match self.step(device, ids, cache, now) {
            Ok(changed) => changed,
            Err(state) => {
                self.failed(state);
                true
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn an_authentication_failure_never_tries_another_host() {
        let target = Target {
            addresses: vec!["host".into(), "other".into()],
            port: 22,
            alias: false,
            windows: false,
            identity: None,
        };
        let mut t = Transfer::new(&target);
        t.failed("untrusted");
        assert_eq!(t.address, 0);
        assert!(t.next > Instant::now() + Duration::from_secs(200));
        t.failed("offline");
        assert_eq!(t.address, 1);
    }
}
