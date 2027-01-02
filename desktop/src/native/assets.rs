use anyhow::{Result, ensure};
use codex_detective::{preferences::Settings, token};
use std::borrow::Cow;
use wry::http::{Request, Response};

pub const URL: &str = "detective://localhost/";
#[cfg(windows)]
pub const ORIGIN: &str = "https://detective.localhost/";
#[cfg(not(windows))]
pub const ORIGIN: &str = URL;
const HTML: &str = include_str!("../../../preview/exports/desktop.html");
const ROOT: &str = r#"<div id="root""#;
pub const ICON: &[u8] = include_bytes!("../../../preview/public/detective.png");

macro_rules! art {
    ($($name:literal),*) => {
        const ART:&[(&str,&[u8])]=&[
            $((concat!("/",$name),include_bytes!(concat!("../../../preview/public/",$name)))),*
        ];
    }
}
art!(
    "monitor.png",
    "dragon.png",
    "detective.png",
    "lens-frame.webp",
    "lens-expressions.webp",
    "cloud-base.webp",
    "cloud-heads.webp",
    "cloud-parts.webp",
    "cloud-detail.webp",
    "cloud-collar.webp",
    "week-cloud.webp",
    "week-sun.webp"
);

pub fn verify() -> Result<()> {
    ensure!(
        HTML.matches(ROOT).count() == 1
            && HTML.contains("detectiveHost")
            && HTML.contains("codex-data")
            && HTML.contains("实时监控")
            && HTML.contains("悬浮窗")
            && !HTML.contains("src=\"/assets/"),
        "React 资源未更新，请重新构建界面"
    );
    for (name, data) in ART {
        let ok = if name.ends_with(".png") {
            data.starts_with(b"\x89PNG\r\n\x1a\n")
        } else {
            data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP")
        };
        ensure!(ok, "图集文件无效 {name}");
    }
    Ok(())
}

pub struct Page {
    html: String,
    policy: String,
}

impl Page {
    #[cfg(target_os = "linux")]
    pub fn restored(settings: &Settings, compact: bool, pinned: bool) -> Result<Self> {
        let mut page = Self::new(settings, false)?;
        let root = format!(r#"{ROOT} data-compact="{compact}" data-pinned="{pinned}""#);
        page.html = page.html.replacen(ROOT, &root, 1);
        Ok(page)
    }

    pub fn new(settings: &Settings, checking: bool) -> Result<Self> {
        verify()?;
        let platform = match std::env::consts::OS {
            "linux" => r#" data-platform="linux""#,
            "macos" => r#" data-platform="macos""#,
            _ => r#" data-frame="1""#,
        };
        let extras = if checking {
            ""
        } else {
            r#" data-activity="1" data-sync="1""#
        };
        let prefs = serde_json::to_string(settings)?
            .replace('&', "&amp;")
            .replace('"', "&quot;")
            .replace('<', "&lt;")
            .replace('>', "&gt;");
        let version = env!("CARGO_PKG_VERSION");
        let nonce = token()?;
        let html=HTML.replacen(ROOT,&format!(r#"{ROOT} data-runtime="rust" data-version="{version}" data-live="1" data-desktop="1"{platform}{extras} data-settings="{prefs}""#),1)
            .replacen("<script type=\"module\">",&format!("<script nonce=\"{nonce}\" type=\"module\">"),1);
        let policy = format!(
            "default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src 'self' detective: data: blob:; font-src 'self' data:; connect-src 'none'; object-src 'none'; frame-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        );
        Ok(Self { html, policy })
    }

    pub fn respond(&self, req: Request<Vec<u8>>) -> Response<Cow<'static, [u8]>> {
        let url = req.uri();
        let ok = req.method() == "GET"
            && url.scheme_str() == Some("detective")
            && url.authority().is_some_and(|v| v.as_str() == "localhost")
            && url.query().is_none();
        let (status, mime, body) = if ok && url.path() == "/" {
            (
                200,
                "text/html; charset=utf-8",
                Cow::Owned(self.html.as_bytes().to_vec()),
            )
        } else if ok && let Some((name, bytes)) = ART.iter().find(|(path, _)| *path == url.path()) {
            (
                200,
                if name.ends_with(".png") {
                    "image/png"
                } else {
                    "image/webp"
                },
                Cow::Borrowed(*bytes),
            )
        } else {
            (404, "text/plain", Cow::Borrowed(&b""[..]))
        };
        Response::builder()
            .status(status)
            .header("Content-Type", mime)
            .header("Cache-Control", "no-store")
            .header("X-Content-Type-Options", "nosniff")
            .header("Content-Security-Policy", &self.policy)
            .body(body)
            .expect("常量资源头格式错误")
    }
}

pub fn init(secret: &str, checking: bool) -> String {
    let script = include_str!("init.js");
    script
        .replace("__DOCUMENT__", secret)
        .replace("__ORIGIN__", ORIGIN)
        .replace("__CHECKING__", if checking { "true" } else { "false" })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(target_os = "linux")]
    #[test]
    fn reloading_the_renderer_keeps_the_floating_window_and_current_favorites() -> Result<()> {
        let settings = Settings {
            pins: vec!["session-123".into()],
            ..Settings::default()
        };
        let page = Page::restored(&settings, true, true)?;
        assert!(
            page.html
                .contains(r#"data-compact="true" data-pinned="true""#)
        );
        assert!(
            page.html
                .contains("&quot;pins&quot;:[&quot;session-123&quot;]")
        );
        Ok(())
    }

    #[test]
    fn only_the_app_document_and_known_artwork_can_load() -> Result<()> {
        let page = Page::new(&Settings::default(), true)?;
        for (url, status) in [
            (URL, 200),
            ("detective://localhost/monitor.png", 200),
            ("detective://localhost/?raw=1", 404),
            ("detective://other/", 404),
            ("detective://localhost/index.html", 404),
            ("detective://localhost/../config.toml", 404),
        ] {
            let req = Request::builder().uri(url).body(vec![])?;
            assert_eq!(page.respond(req).status(), status);
        }
        assert!(!page.html.contains("data-sync=\"1\""));
        Ok(())
    }
}
