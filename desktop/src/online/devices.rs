//! Consent is the presence of a valid local pairing, independent of all other preferences.
use super::{
    http::{Route, Transport},
    wire::{Device, Keys, Marker, Record, Reply, device, invite, random},
};
use crate::{
    files::{Paths, create_private, read_only, read_small},
    history::Snapshot,
};
use anyhow::{Context, Result, ensure};
use rusqlite::params;
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
};

fn account(snapshot: &Snapshot) -> Option<&str> {
    let scope = snapshot.scope.as_deref()?;
    (!snapshot.error
        && snapshot.report["identified"] == true
        && snapshot.owners.values().any(|v| v == scope))
    .then_some(scope)
}
fn device_id(profile: &Path, code: &str) -> Result<Device> {
    let file = profile.join("device-sync-id.key");
    if !file.try_exists()? {
        create_private(&file, &random::<32>()?)?;
    }
    device(&read_small(&file, 32)?, code)
}
fn midnight(now: i64) -> Option<u32> {
    (crate::db::midnight(now as f64, 0).ok()? as i64)
        .try_into()
        .ok()
}
fn make_record(paths: &Paths, snapshot: &Snapshot, scope: &str, now: i64) -> Result<Record> {
    let report = &snapshot.report;
    let at = report["at"].as_f64().context("缺少额度时间")? as u32;
    let window = |length: u64| -> Option<(f64, u32)> {
        let w = report["windows"]
            .as_array()?
            .iter()
            .find(|w| w["minutes"] == length)?;
        let reset = w["reset"].as_f64()? as u32;
        (reset > at).then_some((w["used"].as_f64()?, reset))
    };
    let mut r = Record {
        at,
        short: window(300),
        week: window(10080),
        balance: report["balance"].as_f64(),
        ..Record::default()
    };
    if snapshot.synced > 0. {
        r.day = midnight(now).context("本机日期无效")?;
        let start = f64::from(r.day).max(report["since"].as_f64().unwrap_or_default());
        let db = read_only(&paths.db())?;
        let mut sql=db.prepare("SELECT session,count(*),sum(tokens) FROM local_batches WHERE at>=? AND at<=? GROUP BY session")?;
        let mut rows = sql.query(params![start, now])?;
        while let Some(row) = rows.next()? {
            let key = row.get::<_, String>(0)?;
            if snapshot
                .owners
                .get(&key)
                .is_some_and(|owner| owner == scope)
                && !snapshot.custom.contains_key(&key)
            {
                r.batches = r.batches.checked_add(row.get(1)?).context("批数超出范围")?;
                r.output = r.output.checked_add(row.get(2)?).context("输出超出范围")?;
            }
        }
    }
    Ok(r)
}
struct Pair {
    code: String,
    id: Device,
}

fn load(profile: &Path, file: &Path) -> Result<Option<Pair>> {
    if !file.try_exists()? {
        return Ok(None);
    }
    let code = String::from_utf8(read_small(file, 40)?)?;
    ensure!(
        code.len() == 40
            && code
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b)),
        "无效配对"
    );
    Ok(Some(Pair {
        id: device_id(profile, &code)?,
        code,
    }))
}

#[derive(Default)]
struct Session {
    checked: i64,
    marker: Marker,
    local: Option<Record>,
    sent: Option<Record>,
    peers: Vec<Record>,
    offline: bool,
}
pub struct DeviceSync {
    path: PathBuf,
    pair: Option<Pair>,
    invalid: bool,
    epoch: u64,
    session: Session,
}
pub struct Exchange {
    id: Device,
    epoch: u64,
    scope: String,
    seen: Marker,
    sent: Option<Record>,
    keys: Keys,
}
impl Exchange {
    pub fn request(&self, paths: &Paths, state: &Snapshot, now: i64) -> Result<(Record, Vec<u8>)> {
        ensure!(account(state) == Some(self.scope.as_str()), "账号已更换");
        let r = make_record(paths, state, &self.scope, now)?;
        let bytes = self
            .keys
            .packet(&self.id, &self.seen, r.changed(self.sent).then_some(&r))?;
        Ok((r, bytes))
    }
    pub fn send(
        &self,
        client: &impl Transport,
        payload: (Record, Vec<u8>),
        activity: Option<&str>,
        now: i64,
    ) -> Result<(Record, Reply)> {
        let data = client.request(Route::Sync, Some(&payload.1), activity)?;
        Ok((payload.0, self.keys.reply(&data, &self.id, self.seen, now)?))
    }
}

impl DeviceSync {
    pub fn new(profile: &Path) -> Self {
        let path = profile.join("device-sync.key");
        let pair = load(profile, &path);
        Self {
            path,
            invalid: pair.is_err(),
            pair: pair.unwrap_or_default(),
            epoch: 0,
            session: Session::default(),
        }
    }
    fn join(&mut self, code: String) -> Result<()> {
        let id = device_id(self.path.parent().context("无配对目录")?, &code)?;
        create_private(&self.path, code.as_bytes())?;
        self.pair = Some(Pair { code, id });
        self.invalid = false;
        self.epoch += 1;
        self.session = Session::default();
        Ok(())
    }
    pub fn control(
        &mut self,
        op: &str,
        code: &str,
        snapshot: &Snapshot,
        now: i64,
    ) -> (Value, bool) {
        let fail = |error: &str| (json!({"error":error}), false);
        let mut refresh = false;
        match op {
            "off" => {
                self.pair = None;
                self.epoch += 1;
                self.session = Session::default();
                self.invalid = false;
                if let Err(e) = fs::remove_file(&self.path)
                    && e.kind() != std::io::ErrorKind::NotFound
                {
                    self.invalid = true;
                    return fail("本次已暂停同步。请检查权限，在重启前清除本机配对。");
                }
            }
            "create" | "join" => {
                if self.pair.is_some() {
                    return fail("请先关闭当前设备的同步。");
                }
                let Some(scope) = account(snapshot) else {
                    return fail("尚未确认账号。请先在本机使用 Codex，等到出现额度回报。");
                };
                let value = if op == "create" {
                    let Ok(invite) = invite(scope) else {
                        return fail("暂时不能生成配对码。");
                    };
                    invite
                } else {
                    code.to_owned()
                };
                if Keys::new(&value, scope).is_err() {
                    return fail("配对码无效，或两台设备的 Codex 账号不同。");
                }
                if self.join(value).is_err() {
                    return fail("无法保存同步设置，请检查数据目录及写入权限。");
                }
                refresh = true;
            }
            "refresh" if self.pair.is_some() && now - self.session.checked > 30 => refresh = true,
            _ => {}
        }
        let mut status = self.status(snapshot, now);
        if matches!(op, "create" | "show")
            && let Some(pair) = &self.pair
            && status["state"] != "account"
            && status["state"] != "waiting"
        {
            status["code"] = json!(pair.code);
        }
        (status, refresh)
    }
    pub fn prepare(&self, state: &Snapshot) -> Option<Exchange> {
        let pair = self.pair.as_ref()?;
        let scope = account(state)?;
        Some(Exchange {
            id: pair.id,
            epoch: self.epoch,
            scope: scope.to_owned(),
            seen: self.session.marker,
            sent: self.session.sent,
            keys: Keys::new(&pair.code, scope).ok()?,
        })
    }
    pub fn matches(&self, job: &Exchange, state: &Snapshot) -> bool {
        self.pair.is_some() && self.epoch == job.epoch && account(state) == Some(job.scope.as_str())
    }
    pub fn finish(
        &mut self,
        job: &Exchange,
        state: &Snapshot,
        result: Result<(Record, Reply)>,
        now: i64,
    ) -> Option<Vec<u8>> {
        if !self.matches(job, state) {
            return None;
        }
        let s = &mut self.session;
        let Ok((local, reply)) = result else {
            s.offline = true;
            return None;
        };
        s.offline = false;
        s.checked = now;
        s.local = Some(local);
        s.sent = reply.stored.then_some(local);
        if let Some(peers) = reply.records {
            s.marker = reply.marker;
            s.peers = peers;
        }
        Some(reply.bulletin)
    }
    pub fn status(&self, snapshot: &Snapshot, now: i64) -> Value {
        let Some(pair) = &self.pair else {
            return if self.invalid {
                json!({"enabled":false,"state":"invalid"})
            } else {
                json!({"enabled":false})
            };
        };
        let Some(scope) = account(snapshot) else {
            return json!({"enabled":true,"state":"waiting"});
        };
        if Keys::new(&pair.code, scope).is_err() {
            return json!({"enabled":true,"state":"account"});
        }
        let s = &self.session;
        let state = if s.offline {
            "offline"
        } else if s.checked == 0 {
            "connecting"
        } else {
            "ok"
        };
        let mut status = json!({"enabled":true,"state":state,"checked":s.checked});
        let Some(local) = s.local else { return status };
        let mut latest = local;
        let mut totals = (0, 0_u64, 0_u128);
        for r in std::iter::once(&local).chain(&s.peers) {
            if r.at > latest.at {
                latest = *r
            }
            if r.day == local.day {
                totals.0 += 1;
                totals.1 += u64::from(r.batches);
                totals.2 += u128::from(r.output);
            }
        }
        if f64::from(latest.at) > snapshot.report["at"].as_f64().unwrap_or_default()
            && (0..=900).contains(&(now - i64::from(latest.at)))
        {
            let used = |w: Option<(f64, u32)>| w.filter(|p| i64::from(p.1) > now).map(|p| p.0);
            status["at"] = json!(latest.at);
            status["short"] = json!(used(latest.short));
            status["weekly"] = json!(used(latest.week));
            status["balance"] = json!(latest.balance);
        }
        if local.day != 0 && midnight(now) == Some(local.day) && totals.2 < 1 << 53 {
            status["devices"] = json!(totals.0);
            status["batches"] = json!(totals.1);
            status["output"] = json!(totals.2);
        }
        status
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;

    fn known(owner: &str) -> Snapshot {
        Snapshot {
            scope: Some(owner.into()),
            owners: [("A".into(), owner.into())].into(),
            report: json!({"at":1800000000.0,"identified":true,"windows":[{"minutes":10080,"reset":1800000500.0,"used":23.5}]}),
            ..Snapshot::default()
        }
    }
    const NOW: i64 = 1800000060;
    #[test]
    fn pairing_requires_explicit_authorization_and_off_discards_inflight_replies() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut sync = DeviceSync::new(dir.path());
        let who = known("person");
        assert!(sync.prepare(&who).is_none());
        assert!(sync.control("create", "", &Snapshot::default(), NOW).0["error"].is_string());
        assert!(!sync.control("refresh", "", &who, NOW).1);
        assert_eq!(fs::read_dir(dir.path())?.count(), 0);
        let (reply, refresh) = sync.control("create", "", &who, NOW);
        assert!(refresh);
        let code = reply["code"].as_str().unwrap();
        assert!(sync.status(&who, NOW).get("code").is_none());
        let mut restored = DeviceSync::new(dir.path());
        let wrong = known("someone else");
        assert!(restored.prepare(&wrong).is_none());
        assert!(
            restored
                .control("show", "", &wrong, NOW)
                .0
                .get("code")
                .is_none()
        );
        let old = restored.prepare(&who).unwrap();
        assert_eq!(
            restored.control("off", "", &who, NOW).0,
            json!({"enabled":false})
        );
        assert!(restored.prepare(&who).is_none());
        assert!(DeviceSync::new(dir.path()).prepare(&who).is_none());
        assert!(restored.control("join", code, &wrong, NOW).0["error"].is_string());
        assert!(restored.control("join", code, &who, NOW).1);
        assert_eq!(old.id, restored.prepare(&who).unwrap().id);
        assert!(!restored.matches(&old, &who));
        assert!(
            restored
                .finish(&old, &who, Err(anyhow::anyhow!("late")), NOW)
                .is_none()
        );
        assert_eq!(restored.status(&who, NOW)["state"], "connecting");
        Ok(())
    }
    #[test]
    fn daily_count_excludes_other_accounts_custom_routes_and_paired_devices() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let paths = Paths::new(dir.path().join("home"), dir.path().join("profile"))?;
        let mut who = known("same");
        who.synced = NOW as f64;
        who.owners.insert("B".into(), "other".into());
        who.owners.insert("C".into(), "same".into());
        who.custom.insert("C".into(), "custom".into());
        let conn = Connection::open(paths.db())?;
        conn.execute_batch("CREATE TABLE local_batches(session TEXT,at REAL,tokens INTEGER);
        INSERT INTO local_batches VALUES('A',1800000060,43),('B',1800000060,25),('C',1800000060,901),('A',100,1),('D',1800000060,66);
        CREATE TABLE paired_batches(session TEXT,at REAL,tokens INTEGER);
        INSERT INTO paired_batches VALUES('A',1800000060,33);")?;
        let r = make_record(&paths, &who, "same", NOW)?;
        assert_eq!(
            (r.batches, r.output, r.week),
            (1, 43, Some((23.5, 1800000500)))
        );
        Ok(())
    }
}
