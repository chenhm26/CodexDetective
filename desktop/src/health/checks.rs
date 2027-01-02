//! Results have the same field names used by the React diagnostic panel.
mod database;
mod network;
mod projects;
#[cfg(test)]
mod tests;
use super::{Activity, config, finding, processes, storage, unavailable};
use anyhow::{Result, ensure};
pub use database::find;
pub use network::probe;
pub use projects::selection;
use serde_json::{Value, json};
use std::{fs, io, path::Path};

fn missing(e: &anyhow::Error) -> bool {
    e.downcast_ref::<io::Error>()
        .is_some_and(|e| e.kind() == io::ErrorKind::NotFound)
}
fn config(home: &Path) -> Result<toml::Table> {
    storage::local(home)?;
    let data = storage::read(&home.join("config.toml"), storage::LIMIT, false)?;
    config::parse(data.bytes.as_deref().unwrap_or_default())
}
pub fn inspect(
    home: &Path,
    activity: &Activity,
    processes: &mut processes::Watch,
    at: i64,
    simulated: bool,
) -> Value {
    let settings = config(home).unwrap_or_default();
    let (rules, trees, names) = projects::inspect(home, activity, &settings).unwrap_or_else(|_| {
        let unknown = unavailable("暂时无法检查", vec![]);
        (unknown.clone(), unknown, vec![])
    });
    let (mut git, mcp) = processes.read(at, activity.busy, simulated);
    if let Some(lines) = git["lines"].as_array_mut() {
        lines.extend(names.iter().map(|name| json!(format!("近期项目 · {name}"))));
    }
    let history = database::history(home, &settings);
    let (network, sandbox) = database::logs(home, at).unwrap_or_else(|_| {
        let unknown = unavailable("暂无可用日志", vec![]);
        (unknown.clone(), unknown)
    });
    let mut items = json!({"rules":rules,"trees":trees,"git":git,"mcp":mcp,"history":history,"network":network});
    if cfg!(windows) {
        items["sandbox"] = sandbox;
        items["encoding"] = finding("查看保护规则", vec![], false);
    }
    json!({"at":at,"items":items,"projects":projects::projects(activity)})
}
