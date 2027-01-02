//! Select by parsed TOML spans. Never mistake example headers inside long strings for services.
use super::*;
use crate::{digest, health::config::parse};
use anyhow::Context;
use regex::Regex;
use serde::Serialize;
use std::{ops::Range, sync::LazyLock};
use toml_edit::Document;

const ADDED: &str = "enabled = false  # CodexDetective:paused-added";
const PAUSED: &str = "false  # CodexDetective:paused-true;";
const INVALID: Issue = Issue("无法单独更新这项服务，请手动检查 config.toml。");
static HEADER: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"^[ \t]*\[mcp_servers\.(?:"[\w.-]+"|'[\w.-]+'|[\w-]+)\][ \t]*(?:#[^\r\n]*)?$"#)
        .unwrap()
});
static KEY: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[ \t]*enabled[ \t]*=[ \t]*$").unwrap());

#[derive(Serialize, Debug)]
pub(super) struct Service {
    name: String,
    pub selection: String,
    pub paused: bool,
    #[serde(skip)]
    replace: Range<usize>,
    #[serde(skip)]
    replacement: String,
    #[serde(skip)]
    remove: bool,
}

fn line(text: &str, offset: usize) -> Option<(usize, &str, &str)> {
    let start = text.get(..offset)?.rfind('\n').map_or(0, |p| p + 1);
    let raw = text[start..].split_inclusive('\n').next()?;
    let body = raw.trim_end_matches(['\n', '\r']);
    Some((start, body, &raw[body.len()..]))
}

fn locate(text: &str, name: &str, table: &toml_edit::Table) -> Option<Service> {
    if table.is_implicit()
        || name.chars().count() > 96
        || table
            .get("required")
            .is_some_and(|v| v.as_bool() != Some(false))
    {
        return None;
    }
    let (start, header, ending) = line(text, table.span()?.start)?;
    if !HEADER.is_match(header) {
        return None;
    }
    let mut item = Service {
        name: name.into(),
        selection: digest(name)[..32].into(),
        paused: false,
        replace: 0..0,
        replacement: String::new(),
        remove: false,
    };
    if let Some(switch) = table.get("enabled") {
        let span = switch.span()?;
        let (at, body, ending) = line(text, span.start)?;
        if !KEY.is_match(body.get(..span.start - at)?) {
            return None;
        }
        if switch.as_bool()? {
            item.replace = span;
            item.replacement = PAUSED.into();
        } else {
            item.paused = true;
            if body == ADDED {
                item.replace = at..at + body.len() + ending.len();
                item.remove = true;
            } else if body.get(span.start - at..)?.starts_with(PAUSED) {
                item.replace = span.start..span.start + PAUSED.len();
                item.replacement = "true".into();
            } else {
                return None;
            }
        }
    } else {
        if ending.is_empty() {
            return None;
        }
        let pos = start + header.len() + ending.len();
        item.replace = pos..pos;
        item.replacement = format!("{ADDED}{ending}");
    }
    Some(item)
}
pub(super) fn items(raw: &[u8]) -> Result<Vec<Service>> {
    let raw = std::str::from_utf8(raw).context(INVALID)?;
    let text = raw.strip_prefix('\u{feff}').unwrap_or(raw);
    let doc = Document::parse(text).context(INVALID)?;
    let Some(servers) = doc.as_table().get("mcp_servers") else {
        return Ok(vec![]);
    };
    if servers.is_inline_table() {
        return Ok(vec![]);
    }
    let servers = servers.as_table().context(INVALID)?;
    Ok(servers
        .iter()
        .filter_map(|(name, value)| value.as_table().and_then(|s| locate(text, name, s)))
        .take(64)
        .collect())
}
impl Service {
    pub fn update(&self, raw: &[u8]) -> Result<Vec<u8>> {
        let mut expected = parse(raw).context(INVALID)?;
        let server = expected
            .get_mut("mcp_servers")
            .and_then(|x| x.get_mut(&self.name))
            .and_then(toml::Value::as_table_mut)
            .context(INVALID)?;
        if self.remove {
            server.remove("enabled");
        } else {
            server.insert("enabled".into(), toml::Value::Boolean(self.paused));
        }
        let mut updated = String::from_utf8(raw.to_vec())?;
        let offset = if updated.starts_with('\u{feff}') {
            3
        } else {
            0
        };
        updated.replace_range(
            self.replace.start + offset..self.replace.end + offset,
            &self.replacement,
        );
        ensure!(
            parse(updated.as_bytes()).context(INVALID)? == expected,
            INVALID
        );
        Ok(updated.into_bytes())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn example_headers_and_boolean_lines_inside_strings_are_never_changed() -> Result<()> {
        let raw=b"description = '''\n[mcp_servers.demo]\nenabled = true\n'''\n[mcp_servers.demo]\ncommand = '''\nenabled = true\n'''\n";
        let options = items(raw)?;
        assert_eq!(options.len(), 1);
        let result = options[0].update(raw)?;
        assert_eq!(
            String::from_utf8(result)?.matches("enabled = true").count(),
            2
        );
        Ok(())
    }
}
