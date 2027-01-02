//! User-initiated connectivity checks. No credentials, session data, redirects or custom targets.
use super::*;
use std::time::Duration;

#[cfg(windows)]
fn system_proxy() -> bool {
    use windows_sys::Win32::{
        Foundation::ERROR_SUCCESS,
        System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_DWORD, RegGetValueW},
    };
    let wide = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<_>>();
    let subkey = wide(r"Software\Microsoft\Windows\CurrentVersion\Internet Settings");
    let name = wide("ProxyEnable");
    let mut enabled = 0u32;
    let mut len = 4;
    // SAFETY: only the DWORD switch is read. No proxy address or password is queried.
    let result = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            subkey.as_ptr(),
            name.as_ptr(),
            RRF_RT_REG_DWORD,
            std::ptr::null_mut(),
            (&mut enabled as *mut u32).cast(),
            &mut len,
        )
    };
    result == ERROR_SUCCESS && len == 4 && enabled != 0
}
#[cfg(target_os = "macos")]
fn system_proxy() -> bool {
    use crate::process;
    let mut cmd = process::command("/usr/sbin/scutil");
    cmd.arg("--proxy");
    process::output(&mut cmd, 2, &std::sync::atomic::AtomicBool::new(false)).is_ok_and(|bytes| {
        String::from_utf8_lossy(&bytes).lines().any(|line| {
            matches!(
                line.trim(),
                "HTTPEnable : 1" | "HTTPSEnable : 1" | "SOCKSEnable : 1"
            )
        })
    })
}
#[cfg(target_os = "linux")]
fn system_proxy() -> bool {
    false
}

fn describe(proxy: bool, chat: Option<u16>, status: Result<Vec<u8>>) -> Value {
    let first = if proxy {
        "系统代理 · 已检测到"
    } else {
        "系统代理 · 未检测到"
    };
    let chat = chat.map_or_else(
        || "ChatGPT 网页 · 未能建立 HTTPS 连接".to_owned(),
        |code| format!("ChatGPT 网页 · 收到 HTTP {code}，未验证登录或流式连接"),
    );
    let overall = match status {
        Ok(bytes) => {
            let body = serde_json::from_slice::<Value>(&bytes).unwrap_or_default();
            match body["status"]["indicator"].as_str() {
                Some("none") => "未报告异常",
                Some("minor") => "部分服务异常",
                Some("major") => "较大范围异常",
                Some("critical") => "严重异常",
                _ => "无法确认",
            }
        }
        Err(_) => "暂时无法读取",
    };
    json!({"lines":[first,chat,format!("OpenAI 整体状态 · {overall}")]})
}
pub fn probe() -> Value {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .https_only(true)
        .max_redirects(0)
        .http_status_as_error(false)
        .timeout_global(Some(Duration::from_secs(4)))
        .build()
        .into();
    let proxy = ureq::Proxy::try_from_env().is_some() || system_proxy();
    let chat = agent
        .head("https://chatgpt.com/")
        .call()
        .ok()
        .map(|r| r.status().as_u16());
    let status = (|| -> Result<Vec<u8>> {
        let mut r = agent
            .get("https://status.openai.com/api/v2/status.json")
            .call()?;
        if r.status().as_u16() != 200 {
            return Ok(vec![]);
        }
        Ok(r.body_mut().with_config().limit(8192).read_to_vec()?)
    })();
    describe(proxy, chat, status)
}

#[cfg(test)]
#[test]
fn returns_only_http_status_and_known_labels() {
    let result = describe(
        true,
        Some(403),
        Ok(br#"{"status":{"indicator":"minor"},"extra":"secret"}"#.to_vec()),
    );
    assert!(result.to_string().contains("403"));
    assert!(result.to_string().contains("部分服务异常"));
    assert!(!result.to_string().contains("secret"));
    let result = describe(false, None, Err(anyhow::anyhow!("private")));
    assert!(!result.to_string().contains("private"));
    assert!(result.to_string().contains("暂时无法读取"));
}
