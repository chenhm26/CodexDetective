//! Only fixed service endpoints may receive app statistics. No redirects.
use crate::{
    bridge::hex,
    files::{create_private, read_small},
    token,
};
use anyhow::{Context, Result, bail, ensure};
use flate2::bufread::GzDecoder;
use std::{io::Read, path::Path, time::Duration};
use ureq::Agent;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Route {
    Forecast,
    Sync,
    Board,
    CalendarBoard,
    PreviousBoard,
}
impl Route {
    fn url(self) -> &'static str {
        match self {
            Self::Forecast => "https://codex.1-08.com/v2/resets.json",
            Self::Sync => "https://codex.1-08.com/v1/sync",
            Self::Board => "https://codex.1-08.com/v3/peaks",
            Self::CalendarBoard => "https://codex.1-08.com/v4/peaks",
            Self::PreviousBoard => "https://codex.1-08.com/v2/peaks",
        }
    }
    fn limit(self) -> u64 {
        match self {
            Self::Sync => 20480,
            Self::PreviousBoard => 8192,
            Self::CalendarBoard => 32768,
            _ => 16384,
        }
    }
}

pub fn agent(seconds: u64) -> Agent {
    Agent::config_builder()
        .https_only(true)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(seconds)))
        .timeout_connect(Some(Duration::from_secs(8)))
        .timeout_recv_body(Some(Duration::from_secs(12)))
        .user_agent(concat!("CodexDetective/", env!("CARGO_PKG_VERSION")))
        .build()
        .into()
}

pub fn activity_id(profile: &Path, enabled: bool) -> Result<Option<String>> {
    if !enabled {
        return Ok(None);
    }
    let path = profile
        .parent()
        .context("无设备数据目录")?
        .join("activity-id.txt");
    if !path.try_exists()? {
        create_private(&path, token()?.as_bytes())?;
    }
    let id = String::from_utf8(read_small(&path, 32)?)?;
    ensure!(hex(&id, 32), "设备统计编号无效");
    Ok(Some(format!("{id}/{}", std::env::consts::OS)))
}

pub fn unzip(data: &[u8], limit: u64) -> Result<Vec<u8>> {
    let mut gz = GzDecoder::new(data);
    let mut out = Vec::new();
    gz.by_ref().take(limit + 1).read_to_end(&mut out)?;
    ensure!(
        out.len() as u64 <= limit && gz.get_ref().is_empty(),
        "压缩响应无效"
    );
    Ok(out)
}

pub trait Transport {
    fn request(&self, route: Route, body: Option<&[u8]>, activity: Option<&str>)
    -> Result<Vec<u8>>;
}
impl Transport for Agent {
    fn request(
        &self,
        route: Route,
        body: Option<&[u8]>,
        activity: Option<&str>,
    ) -> Result<Vec<u8>> {
        let mime = if route == Route::Sync {
            "application/octet-stream"
        } else {
            "application/json"
        };
        let mut headers = vec![("Accept", mime), ("Accept-Encoding", "gzip")];
        if let Some(value) = activity {
            ensure!(
                matches!(route, Route::Sync | Route::Forecast),
                "此请求不发送设备统计"
            );
            headers.push(("X-Detective-Activity", value));
        }
        let mut response = if let Some(data) = body {
            ensure!(route != Route::Forecast && data.len() <= 4096, "请求过大");
            let mut req = self.post(route.url()).header("Content-Type", mime);
            for (name, value) in headers {
                req = req.header(name, value)
            }
            req.send(data)?
        } else {
            ensure!(route != Route::Sync, "缺少同步数据");
            let mut req = self.get(route.url());
            for (name, value) in headers {
                req = req.header(name, value)
            }
            req.call()?
        };
        ensure!(response.status().as_u16() == 200, "操作未完成");
        let limit = route.limit();
        let bytes = response
            .body_mut()
            .with_config()
            .limit(limit)
            .read_to_vec()?;
        match response
            .headers()
            .get("Content-Encoding")
            .map(|h| h.to_str())
            .transpose()?
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str()
        {
            "gzip" => unzip(&bytes, limit),
            "" | "identity" => Ok(bytes),
            _ => bail!("不支持的响应编码"),
        }
    }
}
pub fn reason(e: &anyhow::Error) -> &'static str {
    match e.downcast_ref::<ureq::Error>() {
        Some(ureq::Error::StatusCode(_)) => "service",
        Some(ureq::Error::Tls(_) | ureq::Error::Rustls(_)) => "tls",
        Some(ureq::Error::BodyExceedsLimit(_)) | None => "data",
        _ => "network",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    #[test]
    fn disabling_activity_never_creates_an_id_or_sends_one_to_the_board() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let p = dir.path().join("profile");
        assert_eq!(activity_id(&p, false)?, None);
        assert!(!dir.path().join("activity-id.txt").exists());
        let id = activity_id(&p, true)?;
        assert_eq!(id, activity_id(&p, true)?);
        assert_eq!(activity_id(&p, false)?, None);
        assert!(agent(1).request(Route::Board, None, id.as_deref()).is_err());
        Ok(())
    }
    #[test]
    fn bounded_gzip_rejects_truncation_trailing_data_and_expansion() -> Result<()> {
        let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        gz.write_all(&[42; 2048])?;
        let mut packet = gz.finish()?;
        assert_eq!(unzip(&packet, 2048)?, [42; 2048]);
        assert!(unzip(&packet, 2047).is_err());
        assert!(unzip(&packet[..packet.len() - 1], 2048).is_err());
        packet.push(0);
        assert!(unzip(&packet, 2048).is_err());
        Ok(())
    }
}
