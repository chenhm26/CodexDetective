//! User-initiated capture. Preflight and launch revalidate the registered app separately.
use anyhow::{Context, Result, ensure};
use codex_detective::{cli, files::Paths, process};
use std::{path::PathBuf, sync::atomic::AtomicBool};

pub fn helper() -> Result<PathBuf> {
    let exe = std::env::current_exe()?;
    let dir = exe.parent().context("无法确定程序目录")?;
    #[cfg(windows)]
    let helper = dir.join("_internal/capture-rust/CodexSpeedCapture.exe");
    #[cfg(target_os = "macos")]
    let helper = dir
        .parent()
        .context("缺少应用包")?
        .join("Helpers/CodexSpeedCapture");
    ensure!(helper.symlink_metadata()?.is_file(), "缺少回包采集助手");
    #[cfg(target_os = "macos")]
    ensure!(cli::executable(&helper), "采集助手不可执行");
    Ok(helper)
}

pub struct Target {
    pub package: cli::Package,
    pub helper: PathBuf,
    #[cfg(windows)]
    pub alias: PathBuf,
}
pub fn target(cancel: &AtomicBool) -> Result<Target> {
    let helper = helper()?;
    let package = cli::package(cancel)?;
    #[cfg(windows)]
    let alias = windows::registered_alias(&package, cancel)?;
    Ok(Target {
        package,
        helper,
        #[cfg(windows)]
        alias,
    })
}
#[cfg(windows)]
pub fn running(cancel: &AtomicBool) -> Result<bool> {
    let raw = process::output(
        process::command(cli::system("tasklist.exe")?).args([
            "/fi",
            "IMAGENAME eq ChatGPT.exe",
            "/fo",
            "csv",
            "/nh",
        ]),
        8,
        cancel,
    )?;
    ensure!(!raw.is_empty(), "无法确认 Codex 是否已退出");
    Ok(String::from_utf8_lossy(&raw)
        .to_lowercase()
        .contains("\"chatgpt.exe\""))
}
#[cfg(target_os = "macos")]
pub fn running(cancel: &AtomicBool) -> Result<bool> {
    let n = cli::appkit(
        r#"ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationsWithBundleIdentifier('com.openai.codex').count.toString()"#,
        cancel,
    )?;
    Ok(n.parse::<usize>()? > 0)
}

pub fn launch(paths: &Paths, cancel: &AtomicBool) -> Result<()> {
    let checked = target(cancel)?;
    ensure!(
        !running(cancel)? && !process::cancelled(cancel),
        "Codex 已打开或已取消"
    );
    #[cfg(windows)]
    windows::open_alias(&checked, paths)?;
    #[cfg(target_os = "macos")]
    {
        use std::ffi::OsString;
        let mut cmd = process::command("/usr/bin/open");
        for (key, path) in [
            ("CODEX_CLI_PATH=", &checked.helper),
            ("CODEX_SPEED_CLI=", &checked.package.binary),
            ("CODEX_SPEED_STORE=", &paths.profile),
        ] {
            let mut arg = OsString::from(key);
            arg.push(path);
            cmd.arg("--env").arg(arg);
        }
        cmd.arg(&checked.package.app);
        process::output(&mut cmd, 15, cancel)?;
    }
    Ok(())
}

#[cfg(windows)]
mod windows {
    use super::*;
    use codex_detective::files::{env_dir, read_small};
    use std::{
        collections::BTreeMap,
        ffi::{OsStr, OsString},
        io,
        os::windows::ffi::OsStrExt,
        path::Path,
        ptr,
    };
    use windows_sys::Win32::{
        Foundation::{CloseHandle, INVALID_HANDLE_VALUE},
        Storage::FileSystem::{FindClose, FindFirstFileW, WIN32_FIND_DATAW},
        System::Threading::{
            CREATE_UNICODE_ENVIRONMENT, CreateProcessW, PROCESS_INFORMATION, STARTUPINFOW,
        },
    };
    fn wide(raw: &OsStr) -> Vec<u16> {
        raw.encode_wide().chain(Some(0)).collect()
    }
    fn alias(path: &Path) -> bool {
        let name = wide(path.as_os_str());
        let mut info = WIN32_FIND_DATAW::default();
        // SAFETY: the string is terminated, and a successful search handle is closed once.
        unsafe {
            let h = FindFirstFileW(name.as_ptr(), &mut info);
            if h == INVALID_HANDLE_VALUE {
                return false;
            }
            FindClose(h);
        }
        info.dwReserved0 == 0x8000001b
    }
    fn valid_alias(name: &str) -> bool {
        name.len() <= 128
            && name
                .to_ascii_lowercase()
                .strip_suffix(".exe")
                .is_some_and(|stem| {
                    !stem.is_empty()
                        && stem
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
                })
    }
    pub fn registered_alias(package: &cli::Package, cancel: &AtomicBool) -> Result<PathBuf> {
        const CHECK: &str = r#"
$p=Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
$doc=Get-AppxPackageManifest -Package $p.PackageFullName
$app=$doc.Package.Applications.Application | Where-Object { $_.Id -eq 'App' } | Select-Object -First 1
$ext=$app.Extensions.Extension | Where-Object { $_.Category -eq 'windows.appExecutionAlias' } | Select-Object -First 1
if (-not $ext) {exit 2}
$exe=if($ext.Executable){$ext.Executable}else{$app.Executable}
if ($exe.Replace('/','\') -ine 'app\ChatGPT.exe') {exit 3}
$p.PackageFamilyName
$p.InstallLocation
($ext.AppExecutionAlias.ExecutionAlias | Select-Object -First 1).Alias"#;
        let info = String::from_utf8(process::output(&mut cli::powershell(CHECK)?, 12, cancel)?)?;
        let parts: Vec<_> = info.trim_start_matches('\u{feff}').trim().lines().collect();
        ensure!(
            parts.len() == 3 && parts[0] == package.family && valid_alias(parts[2]),
            "Codex 应用别名不可用"
        );
        let app = Path::new(parts[1]).join("app");
        ensure!(
            app.join(r"resources\codex.exe") == package.binary && app.join("ChatGPT.exe").is_file(),
            "Codex 注册已变更"
        );
        let local = env_dir("LOCALAPPDATA")
            .filter(|d| d.is_absolute())
            .context("缺少本机应用目录")?;
        let entry = local
            .join("Microsoft/WindowsApps")
            .join(&package.family)
            .join(parts[2]);
        ensure!(alias(&entry), "Codex 的 Windows 应用执行别名已停用");
        Ok(entry)
    }
    type Environment = BTreeMap<String, (OsString, OsString)>;
    fn proxy(home: &Path, vars: &mut Environment) -> Result<()> {
        if ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"]
            .iter()
            .any(|key| vars.get(*key).is_some_and(|(_, v)| !v.is_empty()))
        {
            return Ok(());
        }
        let script = home.join("launch-codex-with-proxy.ps1");
        if !script.try_exists()? {
            return Ok(());
        }
        let raw = String::from_utf8(read_small(&script, 512 * 1024)?)?;
        let text = raw.trim_start_matches('\u{feff}');
        let endpoint = regex::Regex::new(
            r#"(?mi)^\$proxy[ \t]*=[ \t]*"(https?://[a-z0-9.-]+:[0-9]{1,5})"[ \t\r]*$"#,
        )?;
        let skip = regex::Regex::new(r#"(?mi)^\$noProxy[ \t]*=[ \t]*"([a-z0-9.,:*-]+)"[ \t\r]*$"#)?;
        if let Some(found) = endpoint.captures(text) {
            for key in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"] {
                vars.insert(key.into(), (key.into(), found[1].into()));
            }
            if let Some(found) = skip.captures(text) {
                vars.entry("NO_PROXY".into())
                    .or_insert_with(|| ("NO_PROXY".into(), found[1].into()));
            }
        }
        Ok(())
    }
    fn environment(target: &Target, paths: &Paths) -> Result<Vec<u16>> {
        let mut vars: Environment = std::env::vars_os()
            .map(|(k, v)| (k.to_string_lossy().to_uppercase(), (k, v)))
            .collect();
        proxy(&paths.home, &mut vars)?;
        for (key, path) in [
            ("CODEX_SPEED_CLI", &target.package.binary),
            ("CODEX_CLI_PATH", &target.helper),
            ("CODEX_SPEED_STORE", &paths.profile),
        ] {
            vars.insert(key.into(), (key.into(), path.as_os_str().to_owned()));
        }
        let mut result = Vec::new();
        for (_, (k, v)) in vars {
            result.extend(k.encode_wide());
            result.push(61);
            result.extend(wide(&v));
        }
        result.push(0);
        Ok(result)
    }
    pub fn open_alias(target: &Target, paths: &Paths) -> Result<()> {
        let dir = target
            .package
            .binary
            .parent()
            .and_then(Path::parent)
            .context("Codex 安装目录无效")?;
        let desktop = dir.join("ChatGPT.exe");
        let mut line = OsString::from("\"");
        line.push(desktop);
        line.push("\"");
        let mut line = wide(&line);
        let cwd = wide(dir.as_os_str());
        let env = environment(target, paths)?;
        let executable = wide(target.alias.as_os_str());
        ensure!(alias(&target.alias), "Codex 应用执行别名不可用");
        let start = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            ..Default::default()
        };
        let mut child = PROCESS_INFORMATION::default();
        // SAFETY: all strings and the environment block stay live for this call. The registered
        // alias is the executable. Only argv[0] names the packaged Electron application.
        unsafe {
            if CreateProcessW(
                executable.as_ptr(),
                line.as_mut_ptr(),
                ptr::null(),
                ptr::null(),
                0,
                CREATE_UNICODE_ENVIRONMENT,
                env.as_ptr().cast(),
                cwd.as_ptr(),
                &start,
                &mut child,
            ) == 0
            {
                return Err(io::Error::last_os_error().into());
            }
            CloseHandle(child.hThread);
            CloseHandle(child.hProcess);
        }
        Ok(())
    }
    #[cfg(test)]
    mod tests {
        use super::*;
        #[test]
        fn registered_alias_rejects_regular_files_and_paths() -> Result<()> {
            let file = tempfile::NamedTempFile::new()?;
            assert!(!alias(file.path()));
            assert!(valid_alias("Codex-123.exe"));
            for s in [r"..\Codex.exe", "one.exe /bad", "other.cmd", "file.exe.exe"] {
                assert!(!valid_alias(s));
            }
            Ok(())
        }
        #[test]
        fn only_a_literal_proxy_is_copied_without_executing_the_script() -> Result<()> {
            let temp = tempfile::tempdir()?;
            let mut vars = Environment::default();
            let file = temp.path().join("launch-codex-with-proxy.ps1");
            std::fs::write(
                &file,
                "$proxy = \"http://localhost:8090\"\r\n$noProxy = \"127.0.0.1,*.local\"\r\nthrow 'never run'",
            )?;
            proxy(temp.path(), &mut vars)?;
            assert_eq!(vars["HTTPS_PROXY"].1, "http://localhost:8090");
            assert_eq!(vars["NO_PROXY"].1, "127.0.0.1,*.local");
            std::fs::write(&file, "$proxy = \"http://localhost:80\" + $variable")?;
            let mut more = Environment::default();
            proxy(temp.path(), &mut more)?;
            assert!(more.is_empty());
            Ok(())
        }
    }
}
