//! All names, URLs and sizes come from the stable public client repository.
use crate::{bridge::hex, online::http, process::cancelled};
use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    io::{Read, Write},
    sync::atomic::AtomicBool,
};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
const FEED: &str = "https://api.github.com/repos/chenhm26/CodexDetective/releases/latest";
const BASE: &str = "https://github.com/chenhm26/CodexDetective/releases/download";
pub const MAX: u64 = 128 * 1024 * 1024;
pub const SETUP: &str = "CodexDetective-Setup-x64.exe";
pub const ZIP: &str = "CodexDetective-Windows-x64.zip";

#[derive(PartialEq, Eq, Debug, Clone, Copy)]
pub enum Kind {
    Installed,
    Portable,
    Deb,
    Dmg,
}
impl Kind {
    pub fn name(self, v: &str) -> String {
        match self {
            Self::Installed => SETUP.into(),
            Self::Portable => ZIP.into(),
            Self::Deb => format!("CodexDetective-{v}-Linux-amd64.deb"),
            Self::Dmg => format!("CodexDetective-{v}-macOS-arm64.dmg"),
        }
    }
}
#[derive(Clone, Debug, PartialEq)]
pub struct Asset {
    pub name: String,
    pub version: String,
    pub size: u64,
    pub sha: String,
}
impl Asset {
    fn url(&self) -> String {
        format!("{BASE}/v{}/{}", self.version, self.name)
    }
}
#[derive(Debug, PartialEq)]
pub enum Check {
    Current,
    Unavailable,
    Unpublished,
    Upgrade(Asset),
}
pub fn version(v: &str) -> Result<[u32; 3]> {
    let mut fields = [0; 3];
    let mut parts = v.split('.');
    for part in &mut fields {
        let p = parts.next().context("版本号不完整")?;
        ensure!(
            (1..=5).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_digit()),
            "无效的版本号"
        );
        *part = p.parse()?;
    }
    ensure!(parts.next().is_none(), "无效的版本号");
    Ok(fields)
}
fn release(info: &Value, kind: Kind) -> Result<Check> {
    let v = info["tag_name"]
        .as_str()
        .and_then(|s| s.strip_prefix('v'))
        .context("版本号丢失")?;
    ensure!(
        info["draft"] == false && info["prerelease"] == false,
        "仅接受正式版"
    );
    if version(v)? <= version(VERSION)? {
        return Ok(Check::Current);
    }
    let name = kind.name(v);
    let mut matches = info["assets"]
        .as_array()
        .context("附件列表丢失")?
        .iter()
        .filter(|item| item["name"] == name);
    let Some(row) = matches.next() else {
        return Ok(Check::Unavailable);
    };
    ensure!(matches.next().is_none(), "附件名称重复");
    let size = row["size"].as_u64().context("附件大小无效")?;
    let sha = row["digest"]
        .as_str()
        .and_then(|s| s.strip_prefix("sha256:"))
        .context("缺少校验码")?
        .to_owned();
    let asset = Asset {
        name,
        version: v.into(),
        size,
        sha,
    };
    ensure!(
        row["state"] == "uploaded"
            && row["browser_download_url"] == asset.url()
            && (1..=MAX).contains(&size)
            && hex(&asset.sha, 64),
        "附件信息不匹配"
    );
    Ok(Check::Upgrade(asset))
}
pub fn check(kind: Kind) -> Result<Check> {
    let mut response = match http::agent(15)
        .get(FEED)
        .header("Accept", "application/vnd.github+json")
        .call()
    {
        Err(ureq::Error::StatusCode(404)) => return Ok(Check::Unpublished),
        response => response?,
    };
    ensure!(response.status().as_u16() == 200, "没有收到发布清单");
    let data = response
        .body_mut()
        .with_config()
        .limit(512 * 1024)
        .read_to_vec()?;
    release(&serde_json::from_slice(&data)?, kind)
}

fn cdn(s: &str) -> bool {
    let Ok(url) = url::Url::parse(s) else {
        return false;
    };
    url.scheme() == "https"
        && url.username().is_empty()
        && url.password().is_none()
        && url.port().is_none()
        && url.fragment().is_none()
        && matches!(
            url.host_str(),
            Some(
                "release-assets.githubusercontent.com"
                    | "objects.githubusercontent.com"
                    | "github-releases.githubusercontent.com"
            )
        )
}
pub fn copy_verified(
    mut data: impl Read,
    mut file: impl Write,
    asset: &Asset,
    stop: &AtomicBool,
    mut progress: impl FnMut(u64),
) -> Result<()> {
    ensure!((1..=MAX).contains(&asset.size), "安装包大小无效");
    let mut hash = Sha256::new();
    let mut buf = vec![0u8; 128 * 1024];
    let mut received = 0;
    let mut last = 0;
    loop {
        ensure!(!cancelled(stop), "下载已取消");
        let n = data.read(&mut buf)?;
        if n == 0 {
            break;
        }
        received += n as u64;
        ensure!(received <= asset.size, "安装包超过指定大小");
        file.write_all(&buf[..n])?;
        hash.update(&buf[..n]);
        let percent = (received * 100 / asset.size).min(99);
        if last != percent {
            progress(percent);
            last = percent;
        }
    }
    ensure!(
        received == asset.size && format!("{:x}", hash.finalize()) == asset.sha,
        "安装包校验未通过"
    );
    file.flush()?;
    Ok(())
}
pub fn download(
    asset: &Asset,
    output: impl Write,
    stop: &AtomicBool,
    progress: impl FnMut(u64),
) -> Result<()> {
    let agent = ureq::Agent::config_builder()
        .https_only(true)
        .max_redirects(0)
        .user_agent(concat!("CodexDetective/", env!("CARGO_PKG_VERSION")))
        .timeout_global(Some(std::time::Duration::from_secs(300)))
        .timeout_connect(Some(std::time::Duration::from_secs(10)))
        .timeout_recv_response(Some(std::time::Duration::from_secs(20)))
        .build()
        .new_agent();
    let mut url = asset.url();
    for _ in 0..3 {
        ensure!(!cancelled(stop), "下载已取消");
        let mut response = agent
            .get(&url)
            .header("Accept-Encoding", "identity")
            .call()?;
        match response.status().as_u16() {
            200 => {
                return copy_verified(
                    response.body_mut().as_reader(),
                    output,
                    asset,
                    stop,
                    progress,
                );
            }
            301 | 302 | 303 | 307 | 308 => {
                let next = response
                    .headers()
                    .get("Location")
                    .context("缺少下载地址")?
                    .to_str()?;
                ensure!(cdn(next), "下载地址不属于发布站");
                url = next.into();
            }
            _ => bail!("更新包下载失败"),
        }
    }
    bail!("更新包重定向次数过多")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn info(v: &str, kind: Kind) -> Value {
        let name = kind.name(v);
        json!({"tag_name":format!("v{v}"),"draft":false,"prerelease":false,"assets":[
         {"name":name,"state":"uploaded","size":3,"digest":format!("sha256:{}",crate::digest("abc")),
          "browser_download_url":format!("{BASE}/v{v}/{name}")}
        ]})
    }
    #[test]
    fn platforms_never_cross_install_or_downgrade() -> Result<()> {
        for kind in [Kind::Installed, Kind::Portable, Kind::Deb, Kind::Dmg] {
            let mut latest = info("9.10.1", kind);
            for target in [Kind::Installed, Kind::Portable, Kind::Deb, Kind::Dmg] {
                if target == kind {
                    assert!(matches!(release(&latest, target)?, Check::Upgrade(_)));
                } else {
                    assert_eq!(release(&latest, target)?, Check::Unavailable);
                }
            }
            assert_eq!(release(&info(VERSION, kind), kind)?, Check::Current);
            let other = latest["assets"][0].clone();
            latest["assets"].as_array_mut().unwrap().push(other);
            assert!(release(&latest, kind).is_err());
        }
        Ok(())
    }
    #[test]
    fn stable_release_requires_exact_origin_type_and_digest() {
        for (field, wrong) in [
            ("state", json!("new")),
            ("size", json!(true)),
            ("size", json!(MAX + 1)),
            ("digest", json!("sha256:notvalid")),
            ("browser_download_url", json!("https://other.invalid/")),
        ] {
            let mut data = info("1.0.0", Kind::Deb);
            data["assets"][0][field] = wrong;
            assert!(release(&data, Kind::Deb).is_err());
        }
        for wrong in [
            "0.3.0-pre",
            "v1.0.0",
            "1.2",
            "1.2.3.4",
            "1.+2.3",
            "1.1.999999",
        ] {
            assert!(version(wrong).is_err());
        }
        assert!(cdn(
            "https://release-assets.githubusercontent.com/asset?token=1"
        ));
        for url in [
            "https://release-assets.githubusercontent.com.other.invalid/",
            "https://login@objects.githubusercontent.com/",
            "http://objects.githubusercontent.com/",
            "https://github.com/",
        ] {
            assert!(!cdn(url));
        }
    }
    #[test]
    fn changes_truncation_extra_bytes_and_stopping_never_complete() -> Result<()> {
        let Check::Upgrade(asset) = release(&info("8.0.0", Kind::Deb), Kind::Deb)? else {
            panic!("新版不可见")
        };
        for (s, cancel, expected) in [
            ("abc", false, true),
            ("abc", true, false),
            ("ab", false, false),
            ("abd", false, false),
            ("abcd", false, false),
        ] {
            let mut bytes = vec![];
            let mut n = 0;
            assert_eq!(
                copy_verified(
                    s.as_bytes(),
                    &mut bytes,
                    &asset,
                    &AtomicBool::new(cancel),
                    |p| n = p
                )
                .is_ok(),
                expected
            );
            if expected {
                assert_eq!((bytes, n), (b"abc".to_vec(), 99));
            }
        }
        Ok(())
    }
}
