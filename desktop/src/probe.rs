//! A separate, explicitly confirmed one-turn test with a fixed prompt and no session resume.
use crate::{
    bridge, cli,
    evidence::{self, Fields},
    index::{self, Route, Thread},
    process,
    session::text,
};
use anyhow::{Result, ensure};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    process::Command,
    sync::atomic::AtomicBool,
    time::Duration,
};

pub fn allowed(t: &Thread, home: &Path, model: &str) -> bool {
    t.provider == "openai"
        && t.route == Route("default", "index")
        && model == t.model
        && bridge::valid_model(model)
        && index::probe_allowed(home)
}
fn prepare(binary: &Path, home: &Path, dir: &Path, requested: &str) -> Result<Command> {
    ensure!(bridge::valid_model(requested), "模型名称无效");
    let mut cmd = cli::isolated(binary, home)?;
    cmd.current_dir(dir).env(
        "RUST_LOG",
        "off,codex_api::sse::responses=trace,codex_core::session=info",
    );
    cmd.args([
        "exec",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--ephemeral",
        "--no-subagents",
        "--sandbox",
        "read-only",
        "--color",
        "never",
        "--json",
        "--model",
        requested,
    ]);
    for option in [
        r#"model_provider="speed_probe""#,
        r#"model_providers.speed_probe.name="OpenAI""#,
        r#"model_providers.speed_probe.wire_api="responses""#,
        "model_providers.speed_probe.requires_openai_auth=true",
        "model_providers.speed_probe.supports_websockets=false",
        "model_providers.speed_probe.request_max_retries=0",
        "model_providers.speed_probe.stream_max_retries=0",
        "project_doc_max_bytes=0",
        "analytics.enabled=false",
        r#"web_search="disabled""#,
        "features.shell_tool=false",
        "features.memories=false",
        "features.apps=false",
    ] {
        cmd.args(["-c", option]);
    }
    let root = cli::path_string(dir)?;
    cmd.arg("-c")
        .arg(format!("sqlite_home={root}"))
        .arg("-c")
        .arg(format!("log_dir={root}"));
    cmd.arg("Reply with only OK. Do not call any tools.");
    Ok(cmd)
}

fn describe(requested: &str, raw: &str, success: bool) -> String {
    let mut headers = BTreeSet::<String>::new();
    let mut begun = BTreeMap::<String, Fields>::new();
    let mut completed = BTreeMap::<String, Fields>::new();
    for line in raw.lines() {
        if let Some((prefix, data)) = line.split_once("SSE event: ")
            && prefix.contains("codex_api::sse::responses:")
        {
            if let Ok(item) = serde_json::from_str::<Value>(data)
                && let Some((id, mut fields)) = evidence::fields(&item)
                && id.len() <= 256
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"-_./:+".contains(&b))
            {
                match text(&item, "type") {
                    "response.created" => {
                        begun.insert(id.into(), fields);
                    }
                    "response.completed" => {
                        fields.extend(begun.remove(id).unwrap_or_default());
                        completed.insert(id.into(), fields);
                    }
                    _ => {}
                }
            }
        } else if line.contains("codex_core::session: server reported model ")
            && let Some(name) = evidence::server_notice(line)
        {
            headers.insert(name.into());
        }
    }
    let mut lines = vec![format!("独立请求    {requested}")];
    let mut names: BTreeSet<_> = headers.iter().map(|s| s.to_lowercase()).collect();
    for (id, items) in completed {
        for (name, field) in items {
            names.insert(name.to_lowercase());
            lines.push(format!("{field}    {name}"));
        }
        lines.push(format!("响应 ID    {id:.100}"));
    }
    if !headers.is_empty() {
        lines.push(format!(
            "服务端响应头    {}",
            headers.into_iter().collect::<Vec<_>>().join(" / ")
        ));
    }
    lines.push(
        if !success {
            "请求未正常完成，请检查 Codex 登录、网络和模型权限。"
        } else if names.is_empty() {
            "未知，未捕获服务端模型字段。"
        } else if names.len() > 1 {
            "回报有差异，请核对响应头和正文。"
        } else if names.contains(&requested.to_lowercase()) {
            "模型同名。"
        } else {
            "模型名称不同，可能涉及别名、快照或路由。"
        }
        .into(),
    );
    lines.join("\n")
}

pub fn run(home: &Path, key: &str, requested: &str, stop: &AtomicBool, now: f64) -> Result<String> {
    ensure!(bridge::valid_model(requested), "模型名称无效");
    let binary = cli::package(stop)?.binary;
    let temp = tempfile::Builder::new()
        .prefix("detective-model-")
        .tempdir()?;
    let mut cmd = prepare(&binary, home, temp.path(), requested)?;
    let (threads, _) = index::threads(home, now - 86400.)?;
    ensure!(
        threads
            .iter()
            .any(|t| t.key() == key && allowed(t, home, requested)),
        "会话模型或线路已变更"
    );
    let (data, status) = process::interact(
        &mut cmd,
        process::Pipe::Errors,
        Duration::from_secs(65),
        stop,
        |stdin, output| {
            drop(stdin);
            process::capped(output, 4 * 1024 * 1024)
        },
    )?;
    Ok(describe(
        requested,
        &String::from_utf8_lossy(&data),
        status.is_some_and(|s| s.success()),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn command_cannot_resume_a_session_pass_options_as_models_or_enable_tools() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let cmd = |m: &str| prepare(&dir.path().join("fixture"), dir.path(), dir.path(), m);
        assert!(cmd("--other").is_err());
        let cmd = cmd("gpt-test")?;
        let args = cmd
            .get_args()
            .map(|s| s.to_str().unwrap())
            .collect::<Vec<_>>();
        assert!(
            args.contains(&"--ephemeral")
                && args.contains(&"features.shell_tool=false")
                && args.contains(&"--ignore-user-config")
        );
        assert_eq!(
            args.last(),
            Some(&"Reply with only OK. Do not call any tools.")
        );
        assert!(!args.contains(&"resume"));
        std::fs::write(
            dir.path().join("config.toml"),
            "openai_base_url='http://localhost:1234'",
        )?;
        assert!(!index::probe_allowed(dir.path()));
        Ok(())
    }
    #[test]
    fn ignores_unfinished_and_untrusted_trace_entries_and_does_not_return_text() {
        let raw = r#"codex_api::sse::responses: SSE event: {"type":"response.created","response":{"id":"lost","model":"ignore"}}
tool: SSE event: {"type":"response.completed","response":{"id":"other","model":"ignore"}}
codex_api::sse::responses: SSE event: {"type":"response.created","response":{"id":"sample","model":"model-one"}}
codex_api::sse::responses: SSE event: {"type":"response.completed","response":{"id":"sample","output":"private"}}
codex_core::session: server reported model model-two while requested model was model-one"#;
        let result = describe("model-one", raw, true);
        assert!(result.contains("response.model    model-one") && result.contains("回报有差异"));
        assert!(!result.contains("private") && !result.contains("ignore"));
    }
}
