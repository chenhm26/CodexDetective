//! The marked blocks and revision match the previous desktop client, including the line endings.
use super::*;
use anyhow::Context;
use sha2::{Digest, Sha256};
use storage::Image;

const MAX: u64 = 32 * 1024;
const RULE: &str = r#"## Windows 浏览器自动化与账户保护

- 自动化测试优先复用 Playwright 自带的 Chromium Headless Shell（headless: true，省略 channel 和 executablePath），用独立上下文隔离用例。
- 不用工作账户反复以临时配置启动完整的 Chrome、Edge 或 Chromium。不自动回退到系统浏览器，不使用个人浏览器配置。
- 启动前、启动后和测试期间只读检查本机账户锁定状态及密码验证失败计数。账户已锁定、次数非零或状态不明时，停止自己的浏览器测试并报告，禁止自动重试。
- 不关闭用户的浏览器，不试密码、不改密码、不减弱锁定策略。"#;

const ENCODING: &str = r#"## Windows 中文文件保护

- 先核对文件的编码和换行。读取已知为 UTF-8 的文件时，在 Windows PowerShell 5.1 中显式指定 -Encoding UTF8。
- 出现乱码时先用正确编码重新读取并对照原文，无法确认时停止写入并报告。不要根据乱码重写内容或批量转码。
- 修改时保留文件原编码、字节顺序标记和换行，写入后重新读取核对。"#;

fn read_text(image: &Image) -> Result<&str> {
    let data = image.bytes.as_deref().unwrap_or_default();
    let invalid = Issue("规则文件不是 UTF-8 文本，请手动核对。");
    ensure!(!data.contains(&0), invalid);
    std::str::from_utf8(data).context(invalid)
}
fn active(home: &Path) -> Result<(&'static str, Image)> {
    let file = "AGENTS.override.md";
    let other = storage::read(&home.join(file), MAX, false)?;
    if !read_text(&other)?
        .trim_start_matches('\u{feff}')
        .trim()
        .is_empty()
    {
        return Ok((file, other));
    }
    Ok((
        "AGENTS.md",
        storage::read(&home.join("AGENTS.md"), MAX, false)?,
    ))
}
struct Rule {
    text: &'static str,
    marker: &'static str,
    terms: [&'static str; 4],
}
fn rule(topic: &str) -> Rule {
    if topic == "encoding" {
        Rule {
            text: ENCODING,
            marker: "CodexDetective:windows-encoding",
            terms: ["Windows 中文文件保护", "UTF-8", "乱码", "原编码"],
        }
    } else {
        Rule {
            text: RULE,
            marker: "CodexDetective:windows-browser",
            terms: [
                "Windows 浏览器自动化与账户保护",
                "Chromium Headless Shell",
                "密码验证失败计数",
                "禁止自动重试",
            ],
        }
    }
}
impl Rule {
    fn block(&self, created: bool, nl: &str) -> String {
        let (prefix, mode) = if created {
            (String::new(), "create")
        } else {
            (nl.repeat(2), "append")
        };
        let body = self.text.replace('\n', nl);
        let marker = self.marker;
        format!("{prefix}<!-- {marker}:v1:{mode} -->{nl}{body}{nl}<!-- /{marker} -->{nl}")
    }
    fn remove(&self, data: &str) -> Result<Option<String>> {
        if data.matches(self.marker).count() == 2 {
            for created in [false, true] {
                for nl in ["\n", "\r\n"] {
                    let part = self.block(created, nl);
                    if let Some((head, tail)) = data.split_once(&part) {
                        let rest = format!("{head}{tail}");
                        return Ok((!created || !rest.is_empty()).then_some(rest));
                    }
                }
            }
        }
        anyhow::bail!(Issue("侦探姬添加的规则已被编辑，请手动核对。"))
    }
}
pub(super) fn edit(home: &Path, topic: &str, op: &str, revision: &str) -> Result<Value> {
    let rule = rule(topic);
    let (file, before) = active(home)?;
    let data = read_text(&before)?;
    let create = before.bytes.is_none();
    let mut sha = Sha256::new();
    sha.update(file);
    sha.update([u8::from(!create)]);
    sha.update(data);
    let key = format!("{:x}", sha.finalize());
    let mut view = json!({"file":file,"create":create,"revision":key,"rule":rule.text});
    let result = if data.contains(rule.marker) {
        let remaining = rule.remove(data)?;
        view["state"] = json!("installed");
        view["delete"] = json!(remaining.is_none());
        remaining
    } else if rule.terms.iter().all(|s| data.contains(s)) {
        view["state"] = json!("existing");
        None
    } else {
        let nl = if data.contains("\r\n") { "\r\n" } else { "\n" };
        let updated = data.to_owned() + &rule.block(create, nl);
        ensure!(
            updated.len() <= MAX as usize,
            Issue("添加后将超过 Codex 默认的 32 KiB 指令限制，请手动核对。")
        );
        view["state"] = json!("available");
        Some(updated)
    };
    if op == "inspect" {
        return Ok(view);
    }
    let required = if op == "apply" {
        "available"
    } else {
        "installed"
    };
    ensure!(
        view["state"] == required && key == revision && active(home)?.0 == file,
        CONFLICT
    );
    let after = storage::write(
        &home.join(file),
        result.as_deref().map(str::as_bytes),
        &before,
        MAX,
    )?;
    ensure!(active(home)? == (file, after), CONFLICT);
    edit(home, topic, "inspect", "")
}
