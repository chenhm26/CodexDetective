//! Codex 侦探姬的本地数据和桌面协议。核心测试无需图形会话。
#[cfg(windows)]
pub mod account;
pub mod bridge;
pub mod cli;
pub mod db;
pub mod evidence;
pub mod files;
pub mod health;
pub mod history;
pub mod index;
pub mod live;
pub mod meters;
pub mod online;
pub mod peaks;
pub mod preferences;
pub mod pricing;
pub mod probe;
pub mod process;
pub mod projects;
pub mod query;
pub mod quota;
pub mod records;
pub mod remote;
pub mod session;
pub mod subscription;
pub mod update;

use sha2::{Digest, Sha256};

pub fn digest(value: &str) -> String {
    format!("{:x}", Sha256::digest(value.as_bytes()))
}

pub fn key(value: &str) -> String {
    digest(value)[..16].to_owned()
}

pub fn token() -> anyhow::Result<String> {
    let mut bytes = [0; 16];
    getrandom::fill(&mut bytes)?;
    Ok(format!("{:032x}", u128::from_le_bytes(bytes)))
}
