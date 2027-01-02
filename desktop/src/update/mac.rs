//! Verify the arm64 executable, identity and sealed bundle before an atomic exchange.
use super::*;
use crate::process;
use std::{ffi::CString, io::Read, os::unix::ffi::OsStrExt};
const APP: &str = "Codex 侦探姬.app";
const BIN: &str = "Contents/MacOS/CodexDetective";

pub fn detect(exe: &Path) -> Result<Option<Installation>> {
    if !exe.ends_with(BIN) {
        return Ok(None);
    }
    let Some(root) = exe.ancestors().nth(3) else {
        return Ok(None);
    };
    Ok(
        (root.extension().is_some_and(|e| e == "app") && cfg!(target_arch = "aarch64")).then(
            || Installation {
                kind: Kind::Dmg,
                root: root.into(),
            },
        ),
    )
}
fn verify(app: &Path, version: &str, stop: &AtomicBool) -> Result<()> {
    let binary = app.join(BIN);
    ensure!(
        app.symlink_metadata()?.is_dir() && binary.canonicalize()?.starts_with(app.canonicalize()?),
        "应用目录无效"
    );
    for (field, expected) in [
        ("CFBundleIdentifier", "io.codexdetective.desktop"),
        ("CFBundleShortVersionString", version),
        ("CFBundleExecutable", "CodexDetective"),
    ] {
        let value = process::output(
            process::command("/usr/bin/plutil")
                .args(["-extract", field, "raw", "-o", "-"])
                .arg(app.join("Contents/Info.plist")),
            15,
            stop,
        )?;
        ensure!(
            std::str::from_utf8(&value)?.trim() == expected,
            "Mac 应用的 {field} 不符"
        );
    }
    let mut bytes = [0u8; 8];
    File::open(binary)?.read_exact(&mut bytes)?;
    ensure!(
        bytes == [0xcf, 0xfa, 0xed, 0xfe, 0x0c, 0, 0, 1],
        "仅支持 Apple 芯片"
    );
    process::output(
        process::command("/usr/bin/codesign")
            .args(["--verify", "--deep", "--strict"])
            .arg(app),
        60,
        stop,
    )?;
    Ok(())
}
pub fn inspect(_: &Installation, file: &Path, asset: &Asset, stop: &AtomicBool) -> Result<()> {
    let dest = file.parent().context("缺少更新目录")?.join(APP);
    // Mount outside the staged tree. Never remove a mount point if detach fails.
    let mut mount = tempfile::Builder::new()
        .prefix("detective-dmg-")
        .tempdir()?;
    mount.disable_cleanup(true);
    process::output(
        process::command("/usr/bin/hdiutil")
            .args([
                "attach",
                "-quiet",
                "-readonly",
                "-nobrowse",
                "-noautoopen",
                "-mountpoint",
            ])
            .arg(mount.path())
            .arg(file),
        90,
        stop,
    )?;
    let source = mount.path().join(APP);
    let copied = (|| -> Result<()> {
        ensure!(source.symlink_metadata()?.is_dir(), "没有找到应用包");
        process::output(
            process::command("/usr/bin/ditto").arg(source).arg(&dest),
            90,
            stop,
        )?;
        Ok(())
    })();
    process::output(
        process::command("/usr/bin/hdiutil")
            .args(["detach", "-quiet"])
            .arg(mount.path()),
        60,
        &AtomicBool::new(false),
    )?;
    mount.disable_cleanup(false);
    copied?;
    verify(&dest, &asset.version, stop)
}
fn swap(left: &Path, right: &Path) -> Result<()> {
    let a = CString::new(left.as_os_str().as_bytes())?;
    let b = CString::new(right.as_os_str().as_bytes())?;
    // SAFETY: both terminated paths refer to sibling-volume bundles on macOS.
    if unsafe { libc::renamex_np(a.as_ptr(), b.as_ptr(), libc::RENAME_SWAP) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}
pub fn apply(s: &mut Staged) -> Result<Applied> {
    let dest = &s.target.root;
    let new = s.folder.path().join(APP);
    let stop = AtomicBool::new(false);
    verify(dest, VERSION, &stop)?;
    verify(&new, &s.asset.version, &stop)?;
    swap(dest, &new)?;
    s.folder.disable_cleanup(true);
    let result = process::output(
        process::command(dest.join(BIN))
            .current_dir("/")
            .arg("--check-package"),
        60,
        &stop,
    );
    if result.is_err() {
        swap(dest, &new).context("无法恢复旧应用，已保留更新目录")?;
    }
    s.folder.disable_cleanup(false);
    result?;
    Ok(Applied::Restart(dest.join(BIN)))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mac_exchange_is_reversible_and_development_build_is_skipped() -> Result<()> {
        assert!(detect(Path::new("/tmp/codex-detective"))?.is_none());
        let dir = tempfile::tempdir()?;
        let one = dir.path().join("1.app");
        let two = dir.path().join("2.app");
        assert_eq!(detect(&one.join(BIN))?.unwrap().root, one);
        for (p, v) in [(&one, "old"), (&two, "new")] {
            fs::create_dir(p)?;
            fs::write(p.join("version"), v)?;
        }
        swap(&one, &two)?;
        assert_eq!(fs::read_to_string(one.join("version"))?, "new");
        swap(&one, &two)?;
        assert_eq!(fs::read_to_string(one.join("version"))?, "old");
        Ok(())
    }
}
