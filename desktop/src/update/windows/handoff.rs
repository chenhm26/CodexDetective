//! A private copy of this helper waits on the launching client only. It never kills a process.
use super::*;
use crate::process;
use serde::{Deserialize, Serialize};
use std::{
    io::{Read, Write},
    process::Stdio,
    sync::mpsc,
    thread,
    time::Duration,
};
use windows_sys::Win32::{
    Foundation::{CloseHandle, HANDLE, INVALID_HANDLE_VALUE, WAIT_OBJECT_0},
    System::{
        Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
            TH32CS_SNAPPROCESS,
        },
        Threading::{
            OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
            QueryFullProcessImageNameW, WaitForSingleObject,
        },
    },
    UI::WindowsAndMessaging::{MB_ICONWARNING, MessageBoxW},
};
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    pid: u32,
    portable: bool,
    version: String,
    files: Files,
}

pub fn apply(s: &mut Staged) -> Result<Applied> {
    let root = &s.target.root;
    ensure!(
        file_version(&root.join(EXE))? == VERSION,
        "运行中的程序已更换"
    );
    let stage = s.folder.path();
    let helper = stage.join(HELPER);
    fs::copy(root.join("_internal").join(HELPER), &helper)?;
    let mut req = Request {
        pid: std::process::id(),
        portable: s.target.kind == Kind::Portable,
        version: s.asset.version.clone(),
        files: s.files.clone(),
    };
    req.files.insert(HELPER.into(), hash_file(&helper)?);
    let message = serde_json::to_vec(&req)?;
    ensure!(message.len() <= 4 * 1024 * 1024, "升级清单过大");
    let mut child = process::command(&helper)
        .current_dir(stage)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let mut input = child.stdin.take().context("无法连接升级助手")?;
    let mut output = child.stdout.take().context("无法读取升级状态")?;
    let (send, receive) = mpsc::channel();
    thread::Builder::new()
        .name("relaunch-handshake".into())
        .spawn(move || {
            let mut answer = [0; 6];
            let ok = input.write_all(&message).is_ok();
            drop(input);
            let _ =
                send.send(ok && output.read_exact(&mut answer).is_ok() && &answer == b"ready\n");
        })?;
    if receive.recv_timeout(Duration::from_secs(15)).ok() != Some(true) {
        let _ = child.kill();
        let _ = child.wait();
        anyhow::bail!("升级助手未就绪");
    }
    s.folder.disable_cleanup(true);
    Ok(Applied::HandedOff)
}
fn valid_stage(name: &str) -> bool {
    name.strip_prefix(".detective-").is_some_and(|id| {
        matches!(id.len(), 8 | 12) && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    })
}
pub fn previous_failure() -> bool {
    let Ok(name) = std::env::var("CODEX_DETECTIVE_RELAUNCH") else {
        return false;
    };
    if !valid_stage(&name) {
        return false;
    }
    if let Ok(Some(target)) = installation() {
        let folder = target.root.join(name);
        if folder.canonicalize().ok().as_ref() == Some(&folder)
            && folder
                .symlink_metadata()
                .is_ok_and(|meta| ordinary(&meta) && meta.is_dir())
        {
            let mut removed = false;
            for _ in 0..10 {
                match fs::remove_file(folder.join(HELPER)) {
                    Ok(()) => {
                        removed = true;
                        break;
                    }
                    Err(err) if err.kind() == io::ErrorKind::PermissionDenied => {
                        thread::sleep(Duration::from_millis(30))
                    }
                    Err(err) => {
                        eprintln!("更新助手清理未完成 {err}");
                        break;
                    }
                }
            }
            if removed && let Err(e) = fs::remove_dir(folder) {
                eprintln!("保留未清理的更新目录 {e}");
            }
        }
    }
    std::env::var("CODEX_DETECTIVE_UPDATE_FAILED").as_deref() == Ok("1")
}
struct Handle(HANDLE);
impl Drop for Handle {
    fn drop(&mut self) {
        // SAFETY: each stored handle is valid and uniquely owned.
        unsafe {
            CloseHandle(self.0);
        }
    }
}
fn parent(pid: u32, exe: &Path) -> Result<Handle> {
    // SAFETY: all handles are tested before ownership, and both Win32 output buffers
    // have their capacity set to the API's declared units.
    unsafe {
        let handle = OpenProcess(
            PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
            0,
            pid,
        );
        ensure!(!handle.is_null(), "未找到主程序");
        let parent = Handle(handle);
        let raw = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        ensure!(raw != INVALID_HANDLE_VALUE, "无法核对父进程");
        let snap = Handle(raw);
        let mut item = PROCESSENTRY32W {
            dwSize: size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        let mut ok = Process32FirstW(snap.0, &mut item);
        while ok != 0 && item.th32ProcessID != std::process::id() {
            ok = Process32NextW(snap.0, &mut item);
        }
        ensure!(ok != 0 && item.th32ParentProcessID == pid, "父进程已变更");
        let mut name = vec![0u16; 32768];
        let mut len = name.len() as u32;
        ensure!(
            QueryFullProcessImageNameW(parent.0, 0, name.as_mut_ptr(), &mut len) != 0,
            "无法读取程序路径"
        );
        ensure!(
            PathBuf::from(OsString::from_wide(&name[..len as usize])).canonicalize()? == exe,
            "主程序位置不符"
        );
        Ok(parent)
    }
}
fn install(root: &Path, stage: &Path, req: &Request) -> Result<()> {
    ensure!(inventory(stage)? == req.files, "更新内容不匹配");
    let exe = root.join(EXE);
    let target = detect(&exe)?.context("安装位置已经失效")?;
    ensure!(
        (target.kind == Kind::Portable) == req.portable
            && feed::version(&req.version)? > feed::version(VERSION)?
            && file_version(&exe)? == VERSION,
        "安装状态已变更"
    );
    let check = || {
        ensure!(file_version(&exe)? == req.version, "升级后的版本不匹配");
        process::output(
            process::command(&exe)
                .current_dir(root)
                .arg("--check-package"),
            60,
            &AtomicBool::new(false),
        )?;
        Ok(())
    };
    if req.portable {
        ensure!(
            req.files.contains_key(feed::ZIP) && req.files.contains_key(&format!("new/{EXE}")),
            "缺少免安装包"
        );
        return portable::replace(root, stage, check);
    }
    ensure!(req.files.contains_key(feed::SETUP), "缺少安装程序");
    let mut dir = OsString::from("/DIR=");
    dir.push(crate::files::normal(root));
    let status = process::command(stage.join(feed::SETUP))
        .current_dir(stage)
        .args([
            "/SP-",
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/NOCLOSEAPPLICATIONS",
            "/NORESTARTAPPLICATIONS",
        ])
        .arg(dir)
        .status()?;
    ensure!(status.success(), "安装程序未正常退出");
    check()
}
fn alert(text: &str) {
    // SAFETY: the strings live through this synchronous dialog.
    unsafe {
        MessageBoxW(
            ptr::null_mut(),
            wide(text).as_ptr(),
            wide("Codex 侦探姬").as_ptr(),
            MB_ICONWARNING,
        );
    }
}
fn cleanup(stage: &Path, success: bool) {
    for name in ["new", "old"] {
        if name == "old" && !success {
            continue;
        }
        let dir = stage.join(name);
        if dir.canonicalize().ok().as_ref() == Some(&dir)
            && dir.is_dir()
            && let Err(err) = fs::remove_dir_all(&dir)
        {
            eprintln!("保留未清理的更新目录 {err}");
        }
    }
    for name in [feed::SETUP, feed::ZIP] {
        let path = stage.join(name);
        if path.is_file()
            && let Err(err) = fs::remove_file(path)
        {
            eprintln!("安装包未清理 {err}");
        }
    }
}
pub fn helper() -> Result<()> {
    let exe = std::env::current_exe()?.canonicalize()?;
    let stage = exe.parent().context("缺少暂存目录")?;
    let root = stage.parent().context("缺少目标目录")?;
    let name = stage
        .file_name()
        .and_then(|s| s.to_str())
        .context("目录名称无效")?;
    ensure!(
        valid_stage(name) && exe.file_name().is_some_and(|n| n == HELPER),
        "请从侦探姬内启动更新"
    );
    let req: Request = serde_json::from_slice(&process::capped(io::stdin(), 4 * 1024 * 1024)?)?;
    let parent = parent(req.pid, &root.join(EXE))?;
    io::stdout().write_all(b"ready\n")?;
    io::stdout().flush()?;
    // SAFETY: wait only on the verified parent's synchronization handle.
    if unsafe { WaitForSingleObject(parent.0, 120_000) } != WAIT_OBJECT_0 {
        alert("侦探姬未能及时退出，更新已停止。");
        anyhow::bail!("等待主程序超时");
    }
    let result = install(root, stage, &req);
    cleanup(stage, result.is_ok());
    let mut cmd = process::command(root.join(EXE));
    cmd.current_dir(root)
        .env("CODEX_DETECTIVE_RELAUNCH", name)
        .env_remove("CODEX_DETECTIVE_UPDATE_FAILED");
    if result.is_err() {
        cmd.env("CODEX_DETECTIVE_UPDATE_FAILED", "1");
    }
    if let Err(e) = cmd.spawn() {
        alert("无法重新打开侦探姬，请检查程序目录和文件权限。");
        return Err(e.into());
    }
    result
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cleanup_only_recognizes_private_update_directories() {
        assert!(valid_stage(".detective-0aBcde89f123"));
        assert!(valid_stage(".detective-ab12_cd3"));
        for name in [
            "..",
            "",
            ".detective-",
            "folder",
            ".detective-../other",
            ".detective-12345678/../",
        ] {
            assert!(!valid_stage(name));
        }
    }
}
