//! Read only the thread metadata needed to attribute a measurement.
use crate::{
    digest,
    files::{read_only, read_small},
    key,
};
use anyhow::{Context, Result, ensure};
use rusqlite::Connection;
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

#[derive(Clone, Debug)]
pub struct Thread {
    pub id: String,
    pub name: String,
    pub model: String,
    pub path: PathBuf,
    pub provider: String,
    pub updated: f64,
    pub created: f64,
    pub cwd: String,
    pub scope: Option<String>,
    pub account: Option<String>,
    pub route: Route,
}

impl Thread {
    pub fn key(&self) -> String {
        key(&self.id)
    }
    pub fn project(&self) -> &str {
        basename(&self.cwd)
    }
}

pub fn basename(path: &str) -> &str {
    path.trim_end_matches(['/', '\\'])
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or_default()
}

pub fn columns(db: &Connection, table: &str) -> Result<HashSet<String>> {
    let mut sql = db.prepare("SELECT name FROM pragma_table_info(?)")?;
    Ok(sql
        .query_map([table], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?)
}

pub fn threads(home: &Path, since: f64) -> Result<(Vec<Thread>, usize)> {
    threads_including(home, since, &[])
}

pub(crate) fn threads_including(
    home: &Path,
    since: f64,
    continuing: &[&str],
) -> Result<(Vec<Thread>, usize)> {
    let index = home.join("state_5.sqlite");
    if !index.try_exists()? {
        return Ok((Vec::new(), 0));
    }
    let db = read_only(&index)?;
    let fields = columns(&db, "threads")?;
    let optional = [
        "model_provider",
        "created_at",
        "cwd",
        "creator_account_id",
        "creator_user_id",
        "model",
        "name",
    ]
    .map(|name| if fields.contains(name) { name } else { "NULL" });
    // Always recheck the current archive flag and path, including for long-running turns.
    let time_filter = if continuing.is_empty() {
        "updated_at>=?1"
    } else {
        "(updated_at>=?1 OR id IN (SELECT value FROM json_each(?2)))"
    };
    let mut stmt = db.prepare(&format!(
        "SELECT id,rollout_path,updated_at,{} FROM threads WHERE archived=0 AND {time_filter} ORDER BY updated_at DESC,id DESC",
        optional.join(",")
    ))?;
    let settings = Routes::read(home).unwrap_or_else(|_| Routes {
        invalid: true,
        ..Routes::default()
    });
    let mut rows = if continuing.is_empty() {
        stmt.query([since.floor()])?
    } else {
        stmt.query(rusqlite::params![
            since.floor(),
            serde_json::to_string(continuing)?
        ])?
    };
    let mut result = Vec::new();
    let mut seen = HashSet::new();
    let mut skipped = 0;
    while let Some(row) = rows.next()? {
        let string = |n| row.get::<_, String>(n).unwrap_or_default();
        let id = string(0);
        let raw = string(1);
        let updated = row.get::<_, f64>(2).unwrap_or(f64::NAN);
        if id.is_empty() || raw.is_empty() || !updated.is_finite() || !seen.insert(id.clone()) {
            skipped += 1;
            continue;
        }
        let provider = string(3);
        let created = row.get(4).unwrap_or(updated);
        let owner = string(6);
        let scope = (!owner.is_empty()).then(|| digest(&format!("{owner}\0{}", string(7))));
        let name = string(9);
        let display = if name.is_empty() || name == id.chars().take(8).collect::<String>() {
            "未命名会话".into()
        } else {
            name.chars().take(100).collect()
        };
        let route = settings.resolve(&provider, created);
        let account = scope.as_ref().map(|_| digest(&owner));
        result.push(Thread {
            id,
            name: display,
            model: string(8),
            path: PathBuf::from(raw),
            provider,
            updated,
            created,
            cwd: string(5),
            scope,
            account,
            route,
        });
    }
    Ok((result, skipped))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Route(pub &'static str, pub &'static str);

pub fn recorded_route(provider: &str) -> Route {
    match provider {
        "" | "—" => Route("unknown", "missing"),
        "ollama" | "lmstudio" => Route("custom", "local"),
        "openai" => Route("default", "index"),
        _ => Route("custom", "index"),
    }
}

/// Never retain the URL, headers or secrets in a session snapshot.
fn endpoint(raw: &str) -> Result<&'static str> {
    ensure!(!raw.contains(['\\', '\n', '\r', ' ', '\t']), "地址无效");
    let url = url::Url::parse(raw)?;
    ensure!(
        matches!(url.scheme(), "http" | "https")
            && url.username().is_empty()
            && url.password().is_none(),
        "地址无效"
    );
    let host = url.host_str().context("缺少主机")?;
    let path = url.path().trim_end_matches('/');
    if url.scheme() == "https"
        && url.port().is_none()
        && url.query().is_none()
        && url.fragment().is_none()
    {
        if matches!(
            (host, path),
            ("api.openai.com", "/v1") | ("chatgpt.com", "/backend-api/codex")
        ) {
            return Ok("standard");
        }
        if path == "/v1"
            && matches!(
                host.strip_suffix(".api.openai.com"),
                Some("us" | "eu" | "au" | "ca" | "jp" | "in" | "sg" | "kr" | "gb" | "ae")
            )
        {
            return Ok("regional");
        }
    }
    if host.trim_end_matches('.') == "localhost"
        || host
            .trim_matches(['[', ']'])
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| ip.is_loopback())
    {
        Ok("loopback")
    } else {
        Ok("address")
    }
}

#[derive(Default)]
struct Routes {
    selected: String,
    addresses: HashMap<String, &'static str>,
    modified: f64,
    invalid: bool,
}

impl Routes {
    fn read(home: &Path) -> Result<Self> {
        let path = home.join("config.toml");
        if !path.try_exists()? {
            return Ok(Self::default());
        }
        let data = read_small(&path, 2 * 1024 * 1024)?;
        let doc = std::str::from_utf8(&data)?
            .trim_start_matches('\u{feff}')
            .parse::<toml::Table>()?;
        let selected = match doc.get("model_provider") {
            Some(s) => s.as_str().context("服务商无效")?,
            None => "",
        };
        let modified = path
            .metadata()?
            .modified()?
            .duration_since(UNIX_EPOCH)?
            .as_secs() as f64;
        let mut addresses = HashMap::new();
        if let Some(list) = doc.get("model_providers") {
            for (name, item) in list.as_table().context("服务商列表无效")? {
                if let Some(raw) = item.get("base_url").and_then(|v| v.as_str()) {
                    let mut class = endpoint(raw).unwrap_or("invalid");
                    let label = item.get("name").and_then(|v| v.as_str()).unwrap_or("");
                    if name != "openai"
                        && class == "address"
                        && [name.as_str(), label].iter().any(|s| {
                            s.contains("中转")
                                || s.split([' ', '-', '_', '.'])
                                    .any(|part| part.eq_ignore_ascii_case("relay"))
                        })
                    {
                        class = "declared";
                    }
                    addresses.insert(name.clone(), class);
                } else if name == "openai" {
                    addresses.insert(name.clone(), "invalid");
                }
            }
        }
        if let Some(raw) = doc.get("openai_base_url") {
            addresses.insert(
                "openai".into(),
                endpoint(raw.as_str().context("默认地址无效")?)?,
            );
        }
        Ok(Self {
            selected: selected.into(),
            addresses,
            modified,
            invalid: false,
        })
    }

    fn resolve(&self, provider: &str, created: f64) -> Route {
        let recorded = recorded_route(provider);
        let selected = if recorded.0 != "unknown" {
            provider
        } else if self.selected.is_empty() {
            "openai"
        } else {
            &self.selected
        };
        let addr = self.addresses.get(selected).copied().unwrap_or("");
        let older = created < self.modified;
        if recorded.0 == "custom" {
            return if !older && matches!(addr, "loopback" | "address" | "declared" | "regional") {
                Route("custom", addr)
            } else {
                recorded
            };
        }
        if self.invalid || addr == "invalid" {
            return Route("unknown", "invalid");
        }
        if selected != "openai" || matches!(addr, "loopback" | "address" | "regional") {
            if older {
                return Route("unknown", "changed");
            }
            return Route(
                "custom",
                match addr {
                    "loopback" | "declared" | "regional" => addr,
                    _ if selected != "openai" => "configured",
                    _ => "override",
                },
            );
        }
        if std::env::var_os("OPENAI_BASE_URL").is_some_and(|v| !v.is_empty()) {
            return Route("unknown", "environment");
        }
        if !addr.is_empty() {
            Route(recorded.0, "explicit")
        } else {
            recorded
        }
    }
}

pub fn probe_allowed(home: &Path) -> bool {
    std::env::var_os("OPENAI_BASE_URL").is_none_or(|v| v.is_empty())
        && Routes::read(home)
            .is_ok_and(|routes| !routes.invalid && !routes.addresses.contains_key("openai"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_empty_home_does_not_create_codex_data() -> Result<()> {
        let temp = tempfile::tempdir()?;
        assert!(threads(temp.path(), 0.)?.0.is_empty());
        assert_eq!(temp.path().read_dir()?.count(), 0);
        Ok(())
    }

    #[test]
    fn a_newer_override_is_not_evidence_about_an_older_session() {
        let config = Routes {
            modified: 42.,
            addresses: [("openai".into(), "address")].into(),
            ..Default::default()
        };
        assert_eq!(config.resolve("openai", 40.), Route("unknown", "changed"));
        assert_eq!(config.resolve("openai", 44.), Route("custom", "override"));
    }
}
