//! Only manage our two fixed command definitions. Other handlers are never executed or shown.
use super::*;
use crate::files::normal;
use anyhow::Context;
use serde::{
    Deserialize, Deserializer, Serialize,
    de::{MapAccess, Visitor},
};
use serde_json::value::{RawValue, to_raw_value};
use std::{collections::BTreeMap, fmt};

const INVALID: Issue = Issue("钩子格式异常或有重复字段，请检查 hooks.json。");
const CHANGED: Issue = Issue("发现重复或经过修改的侦探姬钩子，请在 Codex 中核对。");

pub(super) struct Edit {
    pub installed: bool,
    pub previous: Option<&'static str>,
    pub command: String,
    pub data: Option<Vec<u8>>,
}

// Preserve raw field values even if a third-party handler uses high precision JSON numbers.
type Fields = BTreeMap<String, Box<RawValue>>;
struct Unique(Fields);
impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(de: D) -> std::result::Result<Self, D::Error> {
        struct Object;
        impl<'de> Visitor<'de> for Object {
            type Value = Unique;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("JSON object")
            }
            fn visit_map<A: MapAccess<'de>>(
                self,
                mut map: A,
            ) -> std::result::Result<Unique, A::Error> {
                let mut out = Fields::new();
                while let Some((key, value)) = map.next_entry()? {
                    if out.insert(key, value).is_some() {
                        return Err(serde::de::Error::custom("duplicate key"));
                    }
                }
                Ok(Unique(out))
            }
        }
        de.deserialize_map(Object)
    }
}
fn object(text: &str) -> Result<Fields> {
    Ok(serde_json::from_str::<Unique>(text).context(INVALID)?.0)
}
fn verify(raw: &RawValue, depth: usize) -> Result<()> {
    ensure!(depth <= 48, INVALID);
    let text = raw.get();
    if text.starts_with('{') {
        for child in object(text)?.values() {
            verify(child, depth + 1)?;
        }
    } else if text.starts_with('[') {
        for child in serde_json::from_str::<Vec<&RawValue>>(text).context(INVALID)? {
            verify(child, depth + 1)?;
        }
    }
    Ok(())
}
fn command(topic: &str) -> Result<String> {
    let path = normal(&std::env::current_exe()?);
    let invalid = Issue("应用所在路径含有特殊字符，无法安全添加钩子。");
    let path = path.to_str().context(invalid)?;
    ensure!(!path.chars().any(char::is_control), invalid);
    #[cfg(windows)]
    let path = {
        ensure!(
            !path.contains(['%', '^', '!', '&', '|', '<', '>', '"']),
            invalid
        );
        if path.contains(' ') {
            format!("\"{path}\"")
        } else {
            path.to_owned()
        }
    };
    #[cfg(unix)]
    let path = if path
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        path.to_owned()
    } else {
        format!("'{}'", path.replace('\'', "'\"'\"'"))
    };
    Ok(format!("{path} --detective-{topic}"))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Handler<'a> {
    r#type: &'static str,
    command: &'a str,
    status_message: &'a str,
    timeout: u8,
}
#[derive(Serialize)]
struct Definition<'a> {
    matcher: &'static str,
    hooks: [Handler<'a>; 1],
}
// The former DEB used the distribution's interpreter and a fixed, now-removed launcher.
// A different path or a user-edited definition must continue to trigger CHANGED.
const PREVIOUS: &str =
    "/usr/bin/python3 -E -s -B /usr/share/codex-detective/tokki.py --detective-compact";

fn standalone(event: &str, definition: Definition<'_>) -> Result<Vec<u8>> {
    let root = BTreeMap::from([("hooks", BTreeMap::from([(event, [definition])]))]);
    let mut bytes = serde_json::to_vec_pretty(&root)?;
    bytes.push(b'\n');
    Ok(bytes)
}

pub(super) fn plan(raw: Option<&[u8]>, topic: &str, applying: bool) -> Result<Edit> {
    let (event, matcher, label) = match topic {
        "compact" => ("PostCompact", "^auto$", "自动压缩检查"),
        "browser" => ("PreToolUse", "^Bash$", "浏览器启动检查"),
        _ => anyhow::bail!(INVALID),
    };
    let command = command(topic)?;
    let title = format!("Codex 侦探姬 · {label}");
    let created = format!("{title} · 独立配置");
    let define = |msg| Definition {
        matcher,
        hooks: [Handler {
            r#type: "command",
            command: &command,
            status_message: msg,
            timeout: 8,
        }],
    };
    let bytes = standalone(event, define(&created))?;
    let Some(raw) = raw else {
        return Ok(Edit {
            installed: false,
            previous: None,
            command,
            data: Some(bytes),
        });
    };
    if raw == bytes {
        return Ok(Edit {
            installed: true,
            previous: None,
            command,
            data: None,
        });
    }
    let linux_compact = cfg!(target_os = "linux") && topic == "compact";
    if linux_compact {
        let mut legacy = define(&created);
        legacy.hooks[0].command = PREVIOUS;
        if raw == standalone(event, legacy)? {
            return Ok(Edit {
                installed: true,
                previous: Some(PREVIOUS),
                command,
                data: applying.then_some(bytes),
            });
        }
    }
    let source = std::str::from_utf8(raw).context(INVALID)?;
    let clean = source.strip_prefix('\u{feff}').unwrap_or(source);
    let mut root = object(clean)?;
    for v in root.values() {
        verify(v, 0)?;
    }
    let mut hooks = object(root.get("hooks").map_or("{}", |v| v.get()))?;
    let mut entries: Vec<Box<RawValue>> =
        serde_json::from_str(hooks.get(event).map_or("[]", |v| v.get())).context(INVALID)?;
    let regular = serde_json::to_value(define(&title))?;
    let single = serde_json::to_value(define(&created))?;
    let arg = format!("--detective-{topic}");
    let mut own = None;
    let mut previous = None;
    let mut replacement = None;
    for (i, raw) in entries.iter().enumerate() {
        let mut entry: Value = serde_json::from_str(raw.get()).context(INVALID)?;
        let old = linux_compact && entry["hooks"][0]["command"] == PREVIOUS;
        if old {
            entry["hooks"][0]["command"] = json!(command);
        }
        if entry == regular || entry == single {
            ensure!(own.replace(i).is_none(), CHANGED);
            if old {
                previous = Some(PREVIOUS);
                if applying {
                    replacement = Some(to_raw_value(&entry)?);
                }
            }
            continue;
        }
        ensure!(entry.is_object(), INVALID);
        if let Some(list) = entry.get("hooks") {
            for handler in list.as_array().context(INVALID)? {
                ensure!(handler.is_object(), INVALID);
                let message = text(handler, "statusMessage");
                ensure!(
                    message != title
                        && message != created
                        && !text(handler, "command").contains(&arg),
                    CHANGED
                );
            }
        }
    }
    if let Some(index) = own {
        if let Some(item) = replacement {
            entries[index] = item;
        } else {
            entries.remove(index);
        }
    } else {
        entries.push(to_raw_value(&define(&title))?);
    }
    if entries.is_empty() {
        hooks.remove(event);
    } else {
        hooks.insert(event.to_owned(), to_raw_value(&entries)?);
    }
    if hooks.is_empty() {
        root.remove("hooks");
    } else {
        root.insert("hooks".into(), to_raw_value(&hooks)?);
    }
    let mut result = if source.starts_with('\u{feff}') {
        vec![0xef, 0xbb, 0xbf]
    } else {
        vec![]
    };
    result.extend(serde_json::to_vec_pretty(&root)?);
    result.push(b'\n');
    ensure!(
        result.len() <= LIMIT as usize,
        Issue("更新后文件过大，请手动核对。")
    );
    Ok(Edit {
        installed: own.is_some(),
        previous,
        command,
        data: Some(result),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inspect_planned_bytes_preserve_user_json() -> Result<()> {
        for source in [
            r#"{}"#,
            r#"{"hooks":{"PostCompact":[{"hooks":[{"type":"command","command":"private"}]}]}}"#,
            r#"{"hooks":{},"meta":9007199254740993123456}"#,
        ] {
            let added = plan(Some(source.as_bytes()), "compact", true)?
                .data
                .unwrap();
            let after = plan(Some(&added), "compact", false)?;
            assert!(after.installed);
            let restored = String::from_utf8(after.data.unwrap())?;
            if source.contains("meta") {
                assert!(restored.contains("9007199254740993123456"));
            } else {
                assert_eq!(
                    serde_json::from_str::<Value>(&restored)?,
                    serde_json::from_str::<Value>(source)?
                );
            }
        }
        Ok(())
    }
}
