//! Find the registered desktop CLI, never an arbitrary helper selected by the WebView.
use crate::{
    process::{self, command},
    quota::{self, Failure, Reading},
};
use anyhow::{Context, Result, ensure};
use std::{
    path::{Path, PathBuf},
    process::Command,
    sync::atomic::AtomicBool,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

pub struct Package {
    pub binary: PathBuf,
    #[cfg(windows)]
    pub family: String,
    #[cfg(target_os = "macos")]
    pub app: PathBuf,
}
#[cfg(windows)]
pub fn system(exe: &str) -> Result<PathBuf> {
    let root = crate::files::env_dir("SystemRoot")
        .filter(|p| p.is_absolute())
        .context("找不到 Windows 系统目录")?;
    Ok(root.join("System32").join(exe))
}
#[cfg(windows)]
pub fn powershell(script: &'static str) -> Result<Command> {
    let mut cmd = command(system(r"WindowsPowerShell\v1.0\powershell.exe")?);
    cmd.args(["-NoLogo","-NoProfile","-NonInteractive","-Command"])
        .arg(format!("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; {script}"));
    Ok(cmd)
}
#[cfg(windows)]
pub fn package(cancel: &AtomicBool) -> Result<Package> {
    let mut cmd = powershell(
        "$app = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1; $app.InstallLocation; $app.PackageFamilyName",
    )?;
    let response = String::from_utf8(process::output(&mut cmd, 12, cancel)?)?;
    let mut lines = response.trim_start_matches('\u{feff}').trim().lines();
    let root = PathBuf::from(lines.next().context("找不到 Codex 应用包")?);
    let family = lines.next().context("Codex 未注册")?;
    ensure!(
        lines.next().is_none()
            && family
                .strip_prefix("OpenAI.Codex_")
                .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric())),
        "Codex 注册信息无效"
    );
    let binary = root.join(r"app\resources\codex.exe");
    ensure!(
        binary.is_absolute() && binary.is_file(),
        "找不到 Codex 命令行程序"
    );
    Ok(Package {
        binary,
        family: family.into(),
    })
}

#[cfg(target_os = "macos")]
pub fn appkit(script: &'static str, cancel: &AtomicBool) -> Result<String> {
    let raw = process::output(
        command("/usr/bin/osascript").args(["-l", "JavaScript", "-e", script]),
        12,
        cancel,
    )?;
    Ok(String::from_utf8(raw)?.trim().to_owned())
}
#[cfg(target_os = "macos")]
pub fn package(cancel: &AtomicBool) -> Result<Package> {
    let path = appkit(
        r#"ObjC.import('AppKit'); const app=$.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier('com.openai.codex'); ObjC.unwrap(app.path)"#,
        cancel,
    )?;
    let app = PathBuf::from(path);
    ensure!(app.is_absolute(), "未找到 Codex 桌面版");
    let app = app.canonicalize()?;
    process::output(command("/usr/bin/codesign").args(["--verify","--strict",r#"-R=identifier "com.openai.codex" and anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2""#]).arg(&app),15,cancel)?;
    let resources = app.join("Contents/Resources");
    let binary = ["codex-cli/CodexCLI.app/Contents/MacOS/codex", "codex"]
        .into_iter()
        .filter_map(|name| resources.join(name).canonicalize().ok())
        .find(|p| p.starts_with(&app) && executable(p))
        .context("未找到已验证的内置命令行程序")?;
    Ok(Package { binary, app })
}

#[cfg(unix)]
pub fn executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata()
        .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}
#[cfg(target_os = "linux")]
pub fn package(cancel: &AtomicBool) -> Result<Package> {
    ensure!(!process::cancelled(cancel), "已取消");
    let env = std::env::var_os("PATH").context("找不到命令行程序")?;
    let binary = std::env::split_paths(&env)
        .filter(|p| p.is_absolute())
        .map(|p| p.join("codex"))
        .find(|p| executable(p))
        .context("未在 PATH 中找到 Codex CLI")?;
    Ok(Package { binary })
}

pub fn path_string(path: &Path) -> Result<String> {
    let raw = path.to_str().context("目录不是有效的 Unicode")?;
    Ok(serde_json::to_string(&raw.replace('\\', "/"))?)
}
pub fn isolated(binary: &Path, home: &Path) -> Result<Command> {
    ensure!(binary.is_absolute() && home.is_absolute(), "需要绝对路径");
    let mut cmd = command(binary);
    cmd.current_dir(binary.parent().context("CLI 路径无效")?)
        .env("CODEX_HOME", home);
    for k in [
        "CODEX_CLI_PATH",
        "CODEX_SPEED_CLI",
        "CODEX_SPEED_STORE",
        "RUST_LOG",
    ] {
        cmd.env_remove(k);
    }
    Ok(cmd)
}
fn quota_command(binary: &Path, home: &Path, logs: &Path) -> Result<Command> {
    let mut cmd = isolated(binary, home)?;
    cmd.args(["app-server", "--listen", "stdio://", "-c"])
        .arg(format!("log_dir={}", path_string(logs)?));
    for flag in [
        "analytics.enabled=false",
        "features.apps=false",
        "features.memories=false",
        "mcp_servers={}",
    ] {
        cmd.args(["-c", flag]);
    }
    Ok(cmd)
}

pub fn read_quota(home: &Path, cancel: &AtomicBool) -> Result<Reading, Failure> {
    if !home.is_dir() {
        return Err(Failure::Missing);
    }
    let registered = package(cancel).map_err(|_| Failure::Missing)?;
    let read = || -> Result<Reading> {
        let folder = tempfile::Builder::new().prefix("codex-quota-").tempdir()?;
        let mut cmd = quota_command(&registered.binary, home, folder.path())?;
        let (data, _) = process::interact(
            &mut cmd,
            process::Pipe::Standard,
            Duration::from_secs(12),
            cancel,
            quota::exchange,
        )?;
        Reading::decode(
            &data,
            SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64(),
        )
    };
    read().map_err(|_| Failure::Failed)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn quota_is_stdio_only_and_does_not_inherit_capture_overrides() -> Result<()> {
        let home = tempfile::tempdir()?;
        let command = quota_command(&home.path().join("test"), home.path(), home.path())?;
        let args = command
            .get_args()
            .map(|s| s.to_string_lossy().into_owned())
            .collect::<Vec<_>>();
        assert_eq!(&args[..3], ["app-server", "--listen", "stdio://"]);
        assert!(!args.iter().any(|s| s == "exec" || s.contains("thread")));
        for name in [
            "CODEX_CLI_PATH",
            "CODEX_SPEED_CLI",
            "CODEX_SPEED_STORE",
            "RUST_LOG",
        ] {
            assert!(
                command
                    .get_envs()
                    .any(|(key, value)| key == name && value.is_none())
            )
        }
        Ok(())
    }
}
