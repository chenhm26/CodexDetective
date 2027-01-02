//! Only Codex-managed, explicitly enabled SSH connections matched to a paired thread.
use crate::{
    files::{normal, open_regular, read_only, read_small},
    session::text,
};
use anyhow::{Context, Result, ensure};
use regex::Regex;
use serde_json::Value;
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    net::Ipv4Addr,
    path::{Path, PathBuf},
    sync::LazyLock,
};

const CONNECTIONS: &str = "codex-managed-remote-connections";
const MEMBERSHIP: &str = "thread-project-membership-host-ids";
const ENABLED: &str =
    "electron-account-remote-preference:remote-connection-auto-connect-by-host-id:";
static THREAD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$").unwrap());
static ADDRESS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*$").unwrap()
});
static WINDOWS: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:\\\\\?\\)?[A-Za-z]:[\\/]").unwrap());

pub fn valid_id(id: &str) -> bool {
    THREAD.is_match(id)
}
#[derive(Clone, PartialEq, Debug)]
pub struct Target {
    pub addresses: Vec<String>,
    pub port: u16,
    pub alias: bool,
    pub identity: Option<PathBuf>,
    pub windows: bool,
}
#[derive(Default)]
pub struct Plan {
    pub members: BTreeMap<String, (String, f64)>,
    pub targets: BTreeMap<String, Target>,
}
impl Plan {
    pub fn threads(&self, device: &str) -> Vec<String> {
        self.members
            .iter()
            .filter(|(_, (d, _))| d == device)
            .map(|(id, _)| id.clone())
            .collect()
    }
}
fn private(s: &str) -> bool {
    s.parse::<Ipv4Addr>().is_ok_and(|ip| ip.is_private())
}
fn alternate(address: &str, known: &Path) -> Option<String> {
    let host = address.rsplit('@').next()?;
    if !private(host) {
        return None;
    }
    let lines = String::from_utf8(read_small(known, 4 * 1024 * 1024).ok()?).ok()?;
    let mut names = vec![];
    let mut keys = HashMap::<&str, HashSet<(&str, &str)>>::new();
    for line in lines.lines() {
        let mut parts = line.split_ascii_whitespace();
        if let (Some(list), Some(kind), Some(key)) = (parts.next(), parts.next(), parts.next()) {
            for ip in list.split(',').filter(|ip| private(ip)) {
                if !keys.contains_key(ip) {
                    names.push(ip);
                }
                keys.entry(ip).or_default().insert((kind, key));
            }
        }
    }
    let pinned = keys.get(host)?;
    names
        .into_iter()
        .rev()
        .find(|ip| *ip != host && keys[ip].is_subset(pinned))
        .map(|ip| format!("{}{ip}", &address[..address.len() - host.len()]))
}
fn identity(user: &Path, raw: &Value) -> Result<Option<PathBuf>> {
    if raw.is_null() || raw == "" {
        return Ok(None);
    }
    let raw = raw.as_str().context("密钥路径无效")?;
    let path = user.join(raw.strip_prefix("~/").unwrap_or(raw));
    let dir = user.join(".ssh");
    ensure!(
        dir.symlink_metadata()?.is_dir() && path.is_file(),
        "找不到已配置的身份文件"
    );
    let full = path.canonicalize()?;
    ensure!(
        full.starts_with(dir.canonicalize()?),
        "身份文件超出 SSH 目录"
    );
    Ok(Some(normal(&full)))
}

fn config(home: &Path) -> Result<(Value, Value, Vec<Value>)> {
    let path = home.join(".codex-global-state.sqlite");
    if !path.try_exists()? {
        return Ok((Value::Null, Value::Null, vec![]));
    }
    open_regular(&path)?;
    let db = read_only(&path)?;
    let mut stmt = db.prepare(
        "SELECT key,value FROM settings WHERE scope='global' AND (key=?1 OR key=?2 OR key LIKE ?3)",
    )?;
    let mut rows = stmt.query([CONNECTIONS, MEMBERSHIP, &format!("{ENABLED}%")])?;
    let (mut links, mut members, mut flags) = (Value::Null, Value::Null, vec![]);
    while let Some(row) = rows.next()? {
        let key = row.get_ref(0)?.as_str()?;
        let bytes = row.get_ref(1)?.as_bytes()?;
        ensure!(bytes.len() <= 16 * 1024 * 1024, "配对设置过大");
        let item: Value = serde_json::from_slice(bytes)?;
        match key {
            CONNECTIONS => links = item,
            MEMBERSHIP => members = item,
            k if k.starts_with(ENABLED) => {
                ensure!(item.is_object(), "自动连接设置格式错误");
                flags.push(item);
            }
            _ => {}
        }
    }
    Ok((links, members, flags))
}
#[derive(Default)]
struct Binding {
    devices: HashSet<String>,
    platforms: HashSet<bool>,
}
fn bindings(home: &Path, plan: &Plan, membership: &Value) -> Result<HashMap<String, Binding>> {
    let db = read_only(&home.join("sqlite/codex.db"))?;
    let ssh = db
        .prepare("SELECT host_id FROM local_thread_catalog_hosts WHERE host_kind='ssh'")?
        .query_map([], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<HashSet<_>>>()?;
    let mut stmt=db.prepare("SELECT host_id,host_kind,thread_id,cwd FROM local_thread_catalog JOIN local_thread_catalog_hosts USING(host_id) WHERE host_kind IN ('ssh','remote-control') AND coalesce(missing_candidate,0)=0")?;
    let mut rows = stmt.query([])?;
    let mut result = HashMap::<String, Binding>::new();
    while let Some(row) = rows.next()? {
        let val = |i| row.get::<_, String>(i).unwrap_or_default();
        let thread = val(2);
        let Some((device, _)) = plan.members.get(&thread) else {
            continue;
        };
        let mut host = val(0);
        if val(1) == "remote-control" {
            if &host != device {
                continue;
            }
            host = text(membership, &thread).into();
            if !ssh.contains(&host) {
                continue;
            }
        }
        let path = val(3);
        let windows = WINDOWS.is_match(&path);
        if !windows && !path.starts_with('/') {
            continue;
        }
        let slot = result.entry(host).or_default();
        slot.devices.insert(device.clone());
        slot.platforms.insert(windows);
    }
    Ok(result)
}
pub fn load(home: &Path, user: &Path, now: f64) -> Result<Plan> {
    let entries = super::super::catalog(home, now, false)?;
    let mut plan = Plan::default();
    for e in entries {
        if valid_id(&e.thread.id) {
            plan.members.insert(e.thread.id, (e.host, e.thread.updated));
        }
    }
    if plan.members.is_empty() {
        return Ok(plan);
    }
    let (links, membership, flags) = config(home)?;
    if links.is_null() || flags.is_empty() {
        return Ok(plan);
    }
    let map = bindings(home, &plan, &membership)?;
    for link in links.as_array().context("缺少连接清单")? {
        let host = text(link, "hostId");
        let Some(binding) = map.get(host) else {
            continue;
        };
        if binding.devices.len() != 1
            || binding.platforms.len() != 1
            || !flags
                .iter()
                .all(|flag| flag.get(host).is_some_and(|v| v == true))
        {
            continue;
        }
        let alias = match text(link, "source") {
            "discovered" => true,
            "codex-managed" => false,
            _ => continue,
        };
        let address = text(link, if alias { "alias" } else { "hostname" });
        let port = if link["sshPort"].is_null() {
            22
        } else {
            link["sshPort"].as_u64().unwrap_or_default()
        };
        if address.len() > 320 || !ADDRESS.is_match(address) || !(1..=65535).contains(&port) {
            continue;
        }
        let Ok(identity) = identity(user, &link["identity"]) else {
            continue;
        };
        let mut addresses = vec![address.to_owned()];
        if !alias
            && port == 22
            && let Some(other) = alternate(address, &user.join(".ssh/known_hosts"))
        {
            addresses.push(other);
        }
        let device = binding
            .devices
            .iter()
            .next()
            .expect("仅一个配对设备")
            .clone();
        plan.targets.entry(device).or_insert(Target {
            addresses,
            alias,
            identity,
            port: port as u16,
            windows: binding.platforms.contains(&true),
        });
    }
    Ok(plan)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::{Connection, params};
    use serde_json::json;
    use std::fs;
    const ID: &str = "12345678-1111-2222-3333-555555555551";
    const SECOND: &str = "12345678-1111-2222-3333-555555555552";
    #[test]
    fn only_paired_hosts_with_all_accounts_enabled_are_used() -> Result<()> {
        let user = tempfile::tempdir()?;
        let home = user.path().join(".codex");
        fs::create_dir_all(home.join("sqlite"))?;
        fs::create_dir(user.path().join(".ssh"))?;
        // Synthetic private addresses are needed for alternate() to compare pinned keys.
        let local = |last| Ipv4Addr::new(10, 247, 219, last);
        let (primary, backup, unrelated) = (local(11), local(12), local(13));
        let address = format!("fixture@{primary}");
        fs::write(
            user.path().join(".ssh/known_hosts"),
            format!(
                "{primary} ssh-ed25519 keyA\n{backup} ssh-ed25519 keyA\n{unrelated} ssh-ed25519 keyB\nexample.org ssh-ed25519 keyA\n"
            ),
        )?;
        let db = Connection::open(home.join("sqlite/codex.db"))?;
        db.execute_batch("CREATE TABLE local_thread_catalog_hosts(host_id,host_kind);
     CREATE TABLE local_thread_catalog(host_id,thread_id,display_title,source_updated_at,missing_candidate DEFAULT 0,cwd DEFAULT '/project');
     INSERT INTO local_thread_catalog_hosts VALUES ('a','ssh'),('paired','remote-control'),('unused','ssh');")?;
        for (id, host) in [(ID, "a"), (ID, "paired"), (SECOND, "paired")] {
            db.execute("INSERT INTO local_thread_catalog(host_id,thread_id,display_title,source_updated_at) VALUES(?,?,'same',100)",[host,id])?;
        }
        let config = Connection::open(home.join(".codex-global-state.sqlite"))?;
        config.execute_batch("CREATE TABLE settings(scope,key PRIMARY KEY,value)")?;
        let set = |k: &str, v: Value| {
            config.execute(
                "INSERT OR REPLACE INTO settings VALUES ('global',?,?)",
                params![k, v.to_string()],
            )
        };
        set(
            CONNECTIONS,
            json!([{"hostId":"a","source":"codex-managed","hostname":address},{"hostId":"unused","source":"codex-managed","hostname":"fixture@other"}]),
        )?;
        let plan = || load(&home, user.path(), 200.);
        assert!(plan()?.targets.is_empty());
        set(&format!("{ENABLED}one"), json!({"a":true,"unused":true}))?;
        assert_eq!(plan()?.targets.len(), 1);
        assert_eq!(
            plan()?.targets["paired"].addresses,
            [address, format!("fixture@{backup}")]
        );
        assert_eq!(plan()?.threads("paired"), [ID, SECOND]);
        set(&format!("{ENABLED}two"), json!({"a":false}))?;
        assert!(plan()?.targets.is_empty());
        set(&format!("{ENABLED}two"), json!({"a":true}))?;
        db.execute("DELETE FROM local_thread_catalog WHERE host_id='a'", [])?;
        assert!(plan()?.targets.is_empty());
        set(MEMBERSHIP, json!({ID:"a"}))?;
        assert_eq!(plan()?.targets.len(), 1);
        db.execute(
            "UPDATE local_thread_catalog SET cwd='C:\\work' WHERE thread_id=?",
            [ID],
        )?;
        assert!(plan()?.targets["paired"].windows);
        set(
            CONNECTIONS,
            json!([{"hostId":"a","source":"discovered","alias":"-o option"}]),
        )?;
        assert!(plan()?.targets.is_empty());
        Ok(())
    }
    #[test]
    fn identities_cannot_escape_the_user_ssh_folder() -> Result<()> {
        let dir = tempfile::tempdir()?;
        std::fs::create_dir(dir.path().join(".ssh"))?;
        std::fs::write(dir.path().join("other"), "test")?;
        std::fs::write(dir.path().join(".ssh/id"), "test")?;
        assert!(identity(dir.path(), &json!("~/.ssh/../other")).is_err());
        assert!(identity(dir.path(), &json!("~/.ssh/id"))?.is_some());
        Ok(())
    }
}
