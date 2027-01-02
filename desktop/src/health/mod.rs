//! Native-only diagnostics. Never forward raw OS errors, file contents or credentials to React.
pub mod checks;
pub mod config;
pub mod disk;
pub mod hook;
pub mod processes;
pub mod protection;
mod service;
mod storage;
use anyhow::Result;
use serde_json::{Value, json};
pub use service::{Mode, Service, action};
use std::path::PathBuf;

#[derive(Default, Clone, Debug, PartialEq)]
pub struct Activity {
    pub folders: Vec<Workspace>,
    pub busy: bool,
    pub last_output: f64,
}
#[derive(Clone, Debug, PartialEq)]
pub struct Workspace {
    pub path: PathBuf,
    pub count: usize,
    pub active: usize,
}

fn finding(summary: impl Into<String>, lines: Vec<String>, risk: bool) -> Value {
    json!({"summary":summary.into(),"lines":lines,"risk":risk,"unavailable":false})
}
fn unavailable(summary: &str, lines: Vec<String>) -> Value {
    json!({"summary":summary,"lines":lines,"risk":false,"unavailable":true})
}

#[derive(Debug, Clone, Copy)]
struct Issue(&'static str);
impl std::fmt::Display for Issue {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for Issue {}
fn reason(e: &anyhow::Error) -> &'static str {
    e.downcast_ref::<Issue>().map_or(
        "操作未完成，请重新检查本机文件、目录权限和剩余空间。",
        |issue| issue.0,
    )
}
fn public(value: Result<Value>) -> Value {
    value.unwrap_or_else(|err| json!({"error":reason(&err)}))
}
