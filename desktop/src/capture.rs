//! Optional helper. Connect Codex directly to the CLI's original stdin/stdout.
//! Retain only each response's digest, model fields, and protocol.
use anyhow::{Context, Result, ensure};
use codex_detective::{
    digest,
    evidence::fields,
    files::{env_dir, next_line},
    session::text,
};
use serde_json::{Value, json};
use std::{
    ffi::OsString,
    fs::{self, File, OpenOptions},
    io::{self, BufRead, BufReader, Write},
    path::Path,
    process::{Command, ExitStatus, Stdio},
    sync::mpsc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
const TRACE: &str = "warn,tungstenite::protocol=trace,tungstenite::protocol::frame=off,codex_api::sse::responses=trace";

fn app_server(mut args: &[OsString]) -> bool {
    while args.len() > 1 && (args[0] == "-c" || args[0] == "--config") {
        args = &args[2..]
    }
    args.first().is_some_and(|s| s == "app-server")
        && !args[1..].iter().any(|s| {
            matches!(
                s.to_str(),
                Some(
                    "daemon"
                        | "proxy"
                        | "generate-ts"
                        | "generate-json-schema"
                        | "--startup-oauth"
                        | "--print-startup-config"
                        | "--help"
                )
            )
        })
}
fn metadata(line: &Value) -> Option<Value> {
    if line["level"] != "TRACE" {
        return None;
    }
    let (prefix, protocol) = match text(line, "target") {
        "tungstenite::protocol" => ("Received message ", "WS"),
        "codex_api::sse::responses" => ("SSE event: ", "SSE"),
        _ => return None,
    };
    let raw = text(&line["fields"], "message").strip_prefix(prefix)?;
    let response: Value = serde_json::from_str(raw).ok()?;
    let (id, pairs) = fields(&response)?;
    if id.len() > 256
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:/+-".contains(&b))
    {
        return None;
    }
    let mut out = json!({"protocol":protocol,"sha256":digest(id)});
    for (name, key) in pairs {
        let field = if key.ends_with(".model") {
            "model"
        } else {
            "header"
        };
        if out.get(field).is_none() {
            out[field] = json!(name)
        }
    }
    Some(out)
}
fn filter(mut input: impl BufRead, mut file: impl Write, mut errors: impl Write) -> io::Result<()> {
    let mut buf = vec![];
    let mut failure = None;
    loop {
        let (len, complete) = next_line(&mut input, &mut buf)?;
        if !complete {
            break;
        }
        if len != buf.len() || len > 4 * 1024 * 1024 {
            continue;
        }
        let Ok(raw) = std::str::from_utf8(&buf) else {
            continue;
        };
        if raw.contains(r#""level":"TRACE""#)
            && ![
                "response.created",
                "response.completed",
                "response.incomplete",
                "chat.completion",
                r#"\"object\""#,
            ]
            .iter()
            .any(|s| raw.contains(s))
        {
            continue;
        }
        let Ok(line) = serde_json::from_str::<Value>(raw) else {
            if !raw.contains("TRACE") {
                let _ = errors.write_all(&buf);
            }
            continue;
        };
        if matches!(text(&line, "level"), "WARN" | "ERROR") {
            let _ = errors.write_all(&buf);
        } else if failure.is_none()
            && let Some(report) = metadata(&line)
            && let Err(e) = writeln!(file, "{report}")
        {
            // Keep draining stderr. A full disk must not suspend the active Codex session.
            failure = Some(e);
            let _ = writeln!(errors, "Codex Detective: could not save response metadata");
        }
    }
    failure.map_or(Ok(()), Err)
}

fn private_file(path: &Path) -> Result<File> {
    let mut options = OpenOptions::new();
    options.create_new(true).write(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    Ok(options.open(path)?)
}
fn observe(cmd: &mut Command, dir: &Path) -> Result<ExitStatus> {
    ensure!(dir.symlink_metadata()?.is_dir(), "数据目录无效");
    let base = dir.join(format!(
        "{}-{}",
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis(),
        std::process::id()
    ));
    let file = private_file(&base.with_extension("jsonl"))?;
    let mut child = cmd
        .env("LOG_FORMAT", "json")
        .env("RUST_LOG", TRACE)
        .stderr(Stdio::piped())
        .spawn()?;
    let pipe = child.stderr.take().context("无法读取回包诊断")?;
    let marker = base.with_extension("active");
    let pulse = private_file(&marker);
    let active = pulse.is_ok();
    let result = std::thread::scope(|scope| {
        let (tx, rx) = mpsc::channel::<()>();
        if let Ok(file) = pulse {
            scope.spawn(move || {
                while matches!(
                    rx.recv_timeout(Duration::from_secs(5)),
                    Err(mpsc::RecvTimeoutError::Timeout)
                ) {
                    if file.set_modified(SystemTime::now()).is_err() {
                        break;
                    }
                }
            });
        } else {
            eprintln!("Codex Detective: cannot signal capture status")
        }
        if let Err(err) = filter(BufReader::new(pipe), file, io::stderr()) {
            eprintln!("Codex Detective: 采集已中断 {}", err.kind());
        }
        let result = child.wait();
        drop(tx);
        result
    });
    if active && let Err(err) = fs::remove_file(marker) {
        eprintln!("采集状态未清除 {}", err.kind())
    }
    Ok(result?)
}

fn run() -> Result<ExitStatus> {
    let cli = env_dir("CODEX_SPEED_CLI").context("请从侦探姬启动采集")?;
    let dir = env_dir("CODEX_SPEED_STORE").context("缺少应用目录")?;
    let name = cli.file_name().and_then(|s| s.to_str()).unwrap_or_default();
    ensure!(
        cli.is_absolute()
            && dir.is_absolute()
            && (cfg!(windows) && name.eq_ignore_ascii_case("codex.exe")
                || cfg!(target_os = "macos") && name == "codex"),
        "无法验证命令行程序"
    );
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let mut cmd = Command::new(&cli);
    cmd.args(&args)
        .env_remove("CODEX_SPEED_CLI")
        .env_remove("CODEX_SPEED_STORE")
        .env_remove("CODEX_CLI_PATH")
        .env("CODEX_APP_RUNTIME_CLI_PATH", &cli)
        .stdin(Stdio::inherit())
        .stdout(Stdio::inherit());
    if app_server(&args) {
        observe(&mut cmd, &dir)
    } else {
        Ok(cmd.status()?)
    }
}
fn main() {
    match run() {
        Ok(status) => std::process::exit(status.code().unwrap_or(1)),
        Err(err) => {
            eprintln!("Codex Detective: {err}");
            std::process::exit(1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn line(target: &str, message: &str) -> String {
        format!(
            "{}\n",
            json!({"level":"TRACE","target":target,"fields":{"message":message}})
        )
    }
    #[test]
    fn filters_private_conversation_content_and_handles_large_trace_records() -> Result<()> {
        for (target, prefix, protocol) in [
            ("tungstenite::protocol", "Received message ", "WS"),
            ("codex_api::sse::responses", "SSE event: ", "SSE"),
        ] {
            let raw = json!({"type":"response.completed","response":{"id":"resp_123","model":"vendor/千问+tools@v1:free","output":[{"text":"PRIVATE"}],"headers":{"x-OpenAI-Model":["actual"]}}});
            let valid = line(target, &format!("{prefix}{raw}"));
            let data = format!(
                "{}\n{}{}{}",
                "x".repeat(4 * 1024 * 1024 + 1),
                line("tool", &format!("{prefix}{raw}")),
                line(target, "TRACE response.completed broken"),
                valid
            );
            let mut file = Vec::new();
            let mut errors = Vec::new();
            filter(data.as_bytes(), &mut file, &mut errors)?;
            assert!(errors.is_empty());
            assert_eq!(
                serde_json::from_slice::<Value>(&file)?,
                json!({"sha256":digest("resp_123"),"protocol":protocol,"header":"actual","model":"vendor/千问+tools@v1:free"})
            );
        }
        Ok(())
    }
    #[test]
    fn trace_is_enabled_only_for_the_desktop_app_server() {
        let should = |args: &str| {
            app_server(
                &args
                    .split_whitespace()
                    .map(OsString::from)
                    .collect::<Vec<_>>(),
            )
        };
        assert!(should(
            "-c example=true app-server --analytics-default-enabled"
        ));
        for name in [
            "exec app-server",
            "exec-server --remote",
            "app-server daemon",
            "app-server --startup-oauth",
            "app-server --help",
            "-c option",
        ] {
            assert!(!should(name));
        }
    }
    #[test]
    fn startup_failures_pass_through_while_unstructured_trace_is_withheld() -> Result<()> {
        let mut error = Vec::new();
        filter(
            &b"failure\nTRACE private\n{\"level\":\"ERROR\"}\n"[..],
            io::sink(),
            &mut error,
        )?;
        assert_eq!(error, b"failure\n{\"level\":\"ERROR\"}\n");
        Ok(())
    }
}
