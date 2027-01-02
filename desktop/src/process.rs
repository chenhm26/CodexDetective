//! Bounded pipes and cancellation for child processes launched by this client.
use anyhow::{Context, Result, bail, ensure};
use std::{
    io::{BufReader, Read},
    path::Path,
    process::{Child, ChildStdin, Command, ExitStatus, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};

pub fn command(path: impl AsRef<Path>) -> Command {
    let mut cmd = Command::new(path.as_ref());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    cmd
}
pub fn cancelled(cancel: &AtomicBool) -> bool {
    cancel.load(Ordering::Acquire)
}
pub enum Pipe {
    Standard,
    Errors,
}
pub type Reader = BufReader<Box<dyn Read + Send>>;

struct ChildGuard(Child);
impl Drop for ChildGuard {
    fn drop(&mut self) {
        if !matches!(self.0.try_wait(), Ok(Some(_))) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

pub fn interact<T: Send + 'static>(
    cmd: &mut Command,
    pipe: Pipe,
    timeout: Duration,
    cancel: &AtomicBool,
    exchange: impl FnOnce(ChildStdin, Reader) -> Result<T> + Send + 'static,
) -> Result<(T, Option<ExitStatus>)> {
    ensure!(!cancelled(cancel), "操作已取消");
    match pipe {
        Pipe::Standard => cmd.stdout(Stdio::piped()),
        Pipe::Errors => cmd.stderr(Stdio::piped()),
    };
    let mut guard = ChildGuard(cmd.stdin(Stdio::piped()).spawn()?);
    let child = &mut guard.0;
    let input = child.stdin.take().context("无法连接辅助程序输入")?;
    let output: Box<dyn Read + Send> = match pipe {
        Pipe::Standard => Box::new(child.stdout.take().context("无法连接标准输出")?),
        Pipe::Errors => Box::new(child.stderr.take().context("无法连接诊断输出")?),
    };
    let (send, receive) = mpsc::sync_channel(1);
    thread::Builder::new()
        .name("cli-pipe".into())
        .spawn(move || {
            let _ = send.send(exchange(input, BufReader::new(output)));
        })?;
    let deadline = Instant::now() + timeout;
    let result = loop {
        ensure!(
            !cancelled(cancel) && Instant::now() < deadline,
            "操作已取消或超时"
        );
        match receive.recv_timeout(Duration::from_millis(60)) {
            Ok(answer) => break answer?,
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(_) => bail!("辅助程序通信中断"),
        }
    };
    // app-server may stay open after a successful read. Never wait indefinitely for it.
    let finish = deadline.min(Instant::now() + Duration::from_secs(1));
    while !cancelled(cancel) && Instant::now() < finish {
        if let Some(status) = child.try_wait()? {
            return Ok((result, Some(status)));
        }
        thread::sleep(Duration::from_millis(15));
    }
    Ok((result, None))
}

pub fn capped(reader: impl Read, limit: u64) -> Result<Vec<u8>> {
    let mut data = vec![];
    reader.take(limit + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 <= limit, "辅助程序回报过大");
    Ok(data)
}

pub fn output(cmd: &mut Command, seconds: u64, cancel: &AtomicBool) -> Result<Vec<u8>> {
    let (bytes, status) = interact(
        cmd,
        Pipe::Standard,
        Duration::from_secs(seconds),
        cancel,
        |stdin, stdout| {
            drop(stdin);
            capped(stdout, 1024 * 1024)
        },
    )?;
    ensure!(status.is_some_and(|s| s.success()), "辅助程序未正常退出");
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_cancelled_job_never_spawns_and_a_response_has_a_size_limit() {
        assert!(
            output(
                &mut command("missing-test-helper"),
                1,
                &AtomicBool::new(true)
            )
            .unwrap_err()
            .to_string()
            .contains("取消")
        );
        assert_eq!(capped(&b"hello"[..], 5).unwrap(), b"hello");
        assert!(capped(&b"hello!"[..], 5).is_err());
    }
    #[test]
    fn command_uses_a_private_pipe_and_waits_for_exit() -> Result<()> {
        let bytes = output(
            command(std::env::current_exe()?).arg("--list"),
            8,
            &AtomicBool::new(false),
        )?;
        assert!(String::from_utf8(bytes)?.contains("command_uses_a_private_pipe"));
        Ok(())
    }
}
