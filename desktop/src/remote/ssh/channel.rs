//! One noninteractive channel per enabled device. No paths, titles or IDs go into the command.
use super::targets::Target;
use crate::process;
use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver, SyncSender, TryRecvError},
    thread,
    time::{Duration, Instant},
};

const READER: &str = include_str!("../../../../preview/usage_stream.py");
const LIMIT: u64 = 6 * 1024 * 1024;

fn command(target: &Target, index: usize) -> Result<Command> {
    #[cfg(windows)]
    let mut cmd = process::command(crate::cli::system("OpenSSH/ssh.exe")?);
    #[cfg(unix)]
    let mut cmd = process::command("/usr/bin/ssh");
    let address = target
        .addresses
        .get(index)
        .context("未匹配已授权的 SSH 主机")?;
    cmd.arg("-T");
    if !target.alias {
        cmd.args(["-F", "none", "-p", &target.port.to_string()]);
    }
    if let Some(path) = &target.identity {
        cmd.args(["-o", "IdentitiesOnly=yes", "-i"]).arg(path);
    }
    if index != 0 {
        let primary = target.addresses[0]
            .rsplit('@')
            .next()
            .context("缺少 SSH 主机")?;
        cmd.arg("-o").arg(format!("HostKeyAlias={primary}"));
    }
    for opt in [
        "BatchMode=yes",
        "PreferredAuthentications=publickey",
        "StrictHostKeyChecking=yes",
        "UpdateHostKeys=no",
        "ForwardAgent=no",
        "ForwardX11=no",
        "ClearAllForwardings=yes",
        "PermitLocalCommand=no",
        "ControlMaster=no",
        "ControlPath=none",
        "AddKeysToAgent=no",
        "ConnectTimeout=5",
        "ConnectionAttempts=1",
        "ServerAliveInterval=10",
        "ServerAliveCountMax=2",
    ] {
        cmd.args(["-o", opt]);
    }
    let interpreter = if target.windows { "python" } else { "python3" };
    cmd.args(["--", address]).arg(format!(
        r#"{interpreter} -IBu -c "import sys,json;exec(json.loads(sys.stdin.buffer.readline()))""#
    ));
    Ok(cmd)
}
fn classify(bytes: &[u8]) -> &'static str {
    let error = String::from_utf8_lossy(bytes).to_ascii_lowercase();
    if [
        "permission denied",
        "verification failed",
        "identification has changed",
        "too many authentication failures",
    ]
    .iter()
    .any(|s| error.contains(s))
    {
        "untrusted"
    } else if error.contains("traceback") || error.contains("python") {
        "unsupported"
    } else {
        "offline"
    }
}
fn conversation(
    input: impl Write,
    output: impl Read,
    requests: Receiver<Value>,
    responses: SyncSender<Value>,
) -> Result<()> {
    let mut write = input;
    let mut read = BufReader::new(output);
    serde_json::to_writer(&mut write, READER)?;
    write.write_all(b"\n")?;
    for request in requests {
        serde_json::to_writer(&mut write, &request)?;
        write.write_all(b"\n")?;
        write.flush()?;
        let mut line = vec![];
        read.by_ref().take(LIMIT).read_until(b'\n', &mut line)?;
        ensure!(!line.is_empty(), "远端已断开");
        if !line.ends_with(b"\n") {
            let _ = responses.send(Value::Null);
            break;
        }
        let value = serde_json::from_slice(&line).unwrap_or(Value::Null);
        if responses.send(value).is_err() {
            break;
        }
    }
    Ok(())
}

pub struct Channel {
    child: Child,
    requests: SyncSender<Value>,
    responses: Receiver<Value>,
    errors: Receiver<&'static str>,
    deadline: Option<Instant>,
}
impl Channel {
    pub fn open(target: &Target, index: usize) -> Result<Self> {
        Self::spawn(command(target, index)?)
    }
    pub(super) fn spawn(mut cmd: Command) -> Result<Self> {
        let child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()?;
        let (requests, rx) = mpsc::sync_channel(1);
        let (tx, responses) = mpsc::sync_channel(1);
        let (report, errors) = mpsc::sync_channel(1);
        let mut channel = Self {
            child,
            requests,
            responses,
            errors,
            deadline: None,
        };
        let input = channel.child.stdin.take().context("无法连接远程请求")?;
        let output = channel.child.stdout.take().context("无法接收远程计数")?;
        let err = channel.child.stderr.take().context("无法检查连接状态")?;
        thread::Builder::new()
            .name("paired-status".into())
            .spawn(move || {
                let mut message = vec![];
                let state = if err.take(8192).read_to_end(&mut message).is_ok() {
                    classify(&message)
                } else {
                    "offline"
                };
                let _ = report.send(state);
            })?;
        thread::Builder::new()
            .name("paired-pipe".into())
            .spawn(move || {
                // Closing the response channel tells poll() to classify the bounded SSH error.
                let _ = conversation(input, output, rx, tx);
            })?;
        Ok(channel)
    }
    pub fn send(&mut self, value: Value) -> bool {
        if self.deadline.is_some() || self.requests.try_send(value).is_err() {
            return false;
        }
        self.deadline = Some(Instant::now() + Duration::from_secs(15));
        true
    }
    pub fn poll(&mut self) -> std::result::Result<Option<Value>, &'static str> {
        match self.responses.try_recv() {
            Ok(value) => {
                self.deadline = None;
                Ok(Some(value))
            }
            Err(TryRecvError::Empty) if self.deadline.is_none_or(|t| t > Instant::now()) => {
                Ok(None)
            }
            Err(TryRecvError::Empty) => Err("offline"),
            Err(TryRecvError::Disconnected) => Err(self
                .errors
                .recv_timeout(Duration::from_millis(150))
                .unwrap_or("offline")),
        }
    }
}
impl Drop for Channel {
    fn drop(&mut self) {
        if !matches!(self.child.try_wait(), Ok(Some(_))) {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn connection_uses_pinned_hosts_without_passwords_or_forwarding() -> Result<()> {
        let mut target = Target {
            addresses: vec!["fixture@192.0.2.1".into(), "fixture@192.0.2.2".into()],
            identity: None,
            alias: false,
            port: 22,
            windows: false,
        };
        assert!(command(&target, 2).is_err());
        let args = command(&target, 1)?
            .get_args()
            .map(|s| s.to_string_lossy().to_string())
            .collect::<Vec<_>>();
        for s in [
            "HostKeyAlias=192.0.2.1",
            "BatchMode=yes",
            "PreferredAuthentications=publickey",
            "StrictHostKeyChecking=yes",
            "ForwardAgent=no",
            "ClearAllForwardings=yes",
        ] {
            assert!(args.iter().any(|arg| arg == s));
        }
        assert_eq!(args[args.len() - 2], "fixture@192.0.2.2");
        assert!(args.last().unwrap().starts_with("python3 -IBu "));
        target.windows = true;
        assert!(
            command(&target, 0)?
                .get_args()
                .last()
                .unwrap()
                .to_string_lossy()
                .starts_with("python -IBu ")
        );
        assert_eq!(classify(b"Host key verification failed."), "untrusted");
        assert_eq!(classify(b"Permission denied (publickey)."), "untrusted");
        Ok(())
    }
    #[test]
    fn fixed_bootstrap_and_each_request_have_one_line_and_no_interpolation() -> Result<()> {
        let mut written = vec![];
        let (tx, rx) = mpsc::sync_channel(2);
        let (out, responses) = mpsc::sync_channel(2);
        tx.send(json!(["thread"]))?;
        tx.send(json!({"offsets":{}}))?;
        drop(tx);
        conversation(&mut written, &b"{\"a\":1}\n{\"b\":2}\n"[..], rx, out)?;
        assert_eq!(
            responses.iter().collect::<Vec<_>>(),
            [json!({"a":1}), json!({"b":2})]
        );
        let lines = std::str::from_utf8(&written)?.lines().collect::<Vec<_>>();
        assert_eq!(lines.len(), 3);
        assert_eq!(serde_json::from_str::<String>(lines[0])?, READER);
        assert_eq!(lines[1], r#"["thread"]"#);
        Ok(())
    }
}
