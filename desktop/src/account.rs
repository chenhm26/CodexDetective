//! Local read-only Windows account status. Never attempt a sign-in or return a user name.
use regex::Regex;
use serde_json::{Value, json};
use std::{collections::HashMap, ptr, sync::LazyLock};
use windows_sys::Win32::{
    Foundation::CloseHandle,
    NetworkManagement::NetManagement::{
        NERR_UserNotFound, NetApiBufferFree, NetUserGetInfo, NetUserModalsGet, UF_LOCKOUT,
        USER_INFO_4, USER_MODALS_INFO_3,
    },
    Security::{EqualSid, GetTokenInformation, PSID, TOKEN_QUERY, TOKEN_USER, TokenUser},
    System::{
        EventLog::{
            EvtClose, EvtNext, EvtQuery, EvtQueryChannelPath, EvtQueryReverseDirection, EvtRender,
            EvtRenderEventXml,
        },
        Threading::{GetCurrentProcess, OpenProcessToken},
        WindowsProgramming::{GetComputerNameW, GetUserNameW},
    },
};

struct Buffer(*mut u8);
impl Drop for Buffer {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: a successful NetAPI call allocated this buffer.
            unsafe {
                NetApiBufferFree(self.0.cast());
            }
        }
    }
}
fn policy() -> Option<u32> {
    let mut buf = Buffer(ptr::null_mut());
    // SAFETY: a null server specifies this computer. Level 3 returns USER_MODALS_INFO_3.
    unsafe {
        if NetUserModalsGet(ptr::null(), 3, &mut buf.0) != 0 || buf.0.is_null() {
            return None;
        }
        let threshold = (*buf.0.cast::<USER_MODALS_INFO_3>()).usrmod3_lockout_threshold;
        (threshold <= 999).then_some(threshold)
    }
}
fn matches_process(sid: PSID) -> Option<bool> {
    if sid.is_null() {
        return None;
    }
    let mut token = ptr::null_mut();
    let mut info = [0usize; 64];
    let mut used = 0;
    // SAFETY: info is pointer-aligned, owns the returned TOKEN_USER and its SID,
    // and the caller holds the NetAPI buffer throughout the comparison.
    unsafe {
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 {
            return None;
        }
        let ok = GetTokenInformation(
            token,
            TokenUser,
            info.as_mut_ptr().cast(),
            size_of_val(&info) as u32,
            &mut used,
        );
        CloseHandle(token);
        if ok == 0 || (used as usize) < size_of::<TOKEN_USER>() {
            return None;
        }
        let current = (*info.as_ptr().cast::<TOKEN_USER>()).User.Sid;
        if current.is_null() {
            return None;
        }
        Some(EqualSid(sid, current) != 0)
    }
}
fn browser(xml: &str, user: &str, machine: &str) -> Option<&'static str> {
    static FIELD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"<Data Name=['"]([A-Za-z]+)['"]>([^<]*)</Data>"#).unwrap());
    let fields = FIELD
        .captures_iter(xml)
        .map(|c| {
            let (_, [k, v]) = c.extract();
            (k, v)
        })
        .collect::<HashMap<_, _>>();
    let domain = fields.get("TargetDomainName")?;
    if !fields.get("TargetUserName")?.eq_ignore_ascii_case(user)
        || !(*domain == "." || domain.eq_ignore_ascii_case(machine))
        || *fields.get("LogonType")? != "2"
        || !fields.get("SubStatus")?.eq_ignore_ascii_case("0xc000006a")
    {
        return None;
    }
    match fields
        .get("ProcessName")?
        .rsplit(['\\', '/'])
        .next()?
        .to_ascii_lowercase()
        .as_str()
    {
        "chrome.exe" => Some("Chrome"),
        "msedge.exe" => Some("Edge"),
        "chromium.exe" => Some("Chromium"),
        "msedgewebview2.exe" => Some("WebView2"),
        _ => None,
    }
}
struct Event(isize);
impl Drop for Event {
    fn drop(&mut self) {
        // SAFETY: this is a non-null query or event handle owned by this scope.
        unsafe {
            EvtClose(self.0);
        }
    }
}
fn recent(user: &str) -> Option<&'static str> {
    let wide = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<_>>();
    let mut name = [0; 256];
    let mut size = name.len() as u32;
    let channel = wide("Security");
    let query = wide("*[System[EventID=4625 and TimeCreated[timediff(@SystemTime) <= 120000]]]");
    // Optional evidence. A standard user may not be allowed to read this log.
    // SAFETY: names are terminated, and EvtNext supplies at most one owned event per iteration.
    unsafe {
        if GetComputerNameW(name.as_mut_ptr(), &mut size) == 0 {
            return None;
        }
        let machine = String::from_utf16(&name[..size as usize]).ok()?;
        let result = EvtQuery(
            0,
            channel.as_ptr(),
            query.as_ptr(),
            EvtQueryChannelPath | EvtQueryReverseDirection,
        );
        if result == 0 {
            return None;
        }
        let result = Event(result);
        let mut buf = vec![0u16; 32768];
        for _ in 0..16 {
            let (mut raw, mut n) = (0, 0);
            if EvtNext(result.0, 1, &mut raw, 30, 0, &mut n) == 0 || n != 1 || raw == 0 {
                break;
            }
            let event = Event(raw);
            let (mut used, mut count) = (0, 0);
            if EvtRender(
                0,
                event.0,
                EvtRenderEventXml,
                (buf.len() * 2) as u32,
                buf.as_mut_ptr().cast(),
                &mut used,
                &mut count,
            ) != 0
                && let Ok(xml) = String::from_utf16(&buf[..used as usize / 2])
                && let Some(name) = browser(&xml, user, &machine)
            {
                return Some(name);
            }
        }
    }
    None
}

pub fn read(previous: Option<&Value>) -> Value {
    let unknown = json!({"state":"unknown"});
    let unsupported = json!({"state":"unsupported"});
    let mut name = [0u16; 257];
    let mut size = name.len() as u32;
    let mut buf = Buffer(ptr::null_mut());
    // SAFETY: the local account name lives until the optional evidence query completes.
    // Level 4 provides USER_INFO_4. The only fields used are SID, failure count and flags.
    let (count, locked) = unsafe {
        if GetUserNameW(name.as_mut_ptr(), &mut size) == 0 {
            return unknown;
        }
        let code = NetUserGetInfo(ptr::null(), name.as_ptr(), 4, &mut buf.0);
        if code == NERR_UserNotFound {
            return unsupported;
        }
        if code != 0 || buf.0.is_null() {
            return unknown;
        }
        let user = &*buf.0.cast::<USER_INFO_4>();
        match matches_process(user.usri4_user_sid) {
            None => return unknown,
            Some(false) => return unsupported,
            Some(true) => {}
        }
        (user.usri4_bad_pw_count, user.usri4_flags & UF_LOCKOUT != 0)
    };
    drop(buf);
    let failures = (count != u32::MAX).then_some(count);
    let mut view =
        json!({"state":"local","failures":failures,"locked":locked,"threshold":policy()});
    if locked || failures.is_some_and(|n| n > 0) {
        if let Some(old) =
            previous.filter(|p| p["locked"] == locked && p["failures"] == view["failures"])
        {
            if old["browser"].is_string() {
                view["browser"] = old["browser"].clone();
            }
        } else if let Ok(user) = String::from_utf16(&name[..size.saturating_sub(1) as usize])
            && let Some(app) = recent(&user)
        {
            view["browser"] = json!(app);
        }
    }
    view
}
pub fn safe(status: &Value) -> bool {
    status["state"] == "local"
        && status["locked"] == false
        && status["failures"].as_u64() == Some(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_browser_is_only_reported_for_a_matching_local_interactive_failure() {
        let data = r#"<Data Name='TargetUserName'>Alice</Data><Data Name='TargetDomainName'>PC</Data><Data Name='LogonType'>2</Data><Data Name='SubStatus'>0xC000006A</Data><Data Name='ProcessName'>C:\Program Files\msedgewebview2.exe</Data>"#;
        assert_eq!(browser(data, "alice", "pc"), Some("WebView2"));
        for bad in ["Alice", "PC", ">2<", "0xC000006A", "msedgewebview2.exe"] {
            assert_eq!(browser(&data.replace(bad, "other"), "alice", "pc"), None);
        }
    }
    #[test]
    fn unknown_or_nonzero_is_never_a_safe_launch_signal() {
        let ok = json!({"state":"local","failures":0,"locked":false});
        assert!(safe(&ok));
        for (k, v) in [
            ("state", json!("unknown")),
            ("locked", json!(true)),
            ("failures", json!(1)),
            ("failures", Value::Null),
            ("locked", Value::Null),
        ] {
            let mut bad = ok.clone();
            bad[k] = v;
            assert!(!safe(&bad));
        }
    }
    #[test]
    fn native_read_returns_only_count_policy_and_optional_evidence() {
        let status = read(None);
        assert!(status.as_object().unwrap().keys().all(|k| matches!(
            k.as_str(),
            "state" | "failures" | "locked" | "threshold" | "browser"
        )));
        eprintln!("本机只读账户自检 {status}");
    }
}
