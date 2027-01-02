use super::*;
use std::{collections::HashSet, io::Read};
use zip::ZipArchive;
fn component(s: &str) -> bool {
    let base = s
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    !s.is_empty()
        && s.is_ascii()
        && !s.ends_with([' ', '.'])
        && !s
            .chars()
            .any(|c| c.is_control() || "\\:<>\"|?*".contains(c))
        && !matches!(
            base.as_str(),
            "CON" | "AUX" | "PRN" | "NUL" | "CONIN$" | "CONOUT$"
        )
        && !(base.len() == 4
            && (base.starts_with("LPT") || base.starts_with("COM"))
            && base.as_bytes()[3].is_ascii_digit())
}
fn relative(name: &str) -> Result<&str> {
    let name = name
        .strip_prefix("CodexDetective/")
        .context("免安装包根目录无效")?;
    ensure!(
        (name == EXE || name.starts_with("_internal/")) && name.split('/').all(component),
        "免安装包路径不受支持"
    );
    Ok(name)
}
pub fn unpack(file: &Path, new: &Path, stop: &AtomicBool) -> Result<()> {
    fs::create_dir(new)?;
    let mut archive = ZipArchive::new(File::open(file)?)?;
    ensure!(archive.len() <= 4096, "免安装包文件过多");
    let mut seen = HashSet::new();
    let mut remaining = 512 * 1024 * 1024;
    for i in 0..archive.len() {
        ensure!(!cancelled(stop), "已取消解压");
        let mut entry = archive.by_index(i)?;
        let size = entry.size();
        let name = relative(std::str::from_utf8(entry.name_raw())?)?;
        ensure!(
            entry.is_file()
                && !entry.encrypted()
                && size <= remaining
                && matches!(
                    entry.unix_mode().unwrap_or_default() & 0o170000,
                    0 | 0o100000
                )
                && seen.insert(name.to_ascii_lowercase()),
            "免安装包格式无效"
        );
        remaining -= size;
        let path = new.join(name);
        fs::create_dir_all(path.parent().context("路径无效")?)?;
        let n = io::copy(
            &mut entry.by_ref().take(size + 1),
            &mut File::create_new(path)?,
        )?;
        ensure!(n == size, "解压文件长度不匹配");
    }
    for item in [
        EXE,
        "_internal/preview/exports/desktop.html",
        "_internal/relaunch.exe",
        "_internal/capture-rust/CodexSpeedCapture.exe",
    ] {
        ensure!(new.join(item).is_file(), "免安装包缺少文件");
    }
    Ok(())
}

// Limit ownership to the two entries replaced by all previous portable releases.
pub fn replace(root: &Path, stage: &Path, check: impl FnOnce() -> Result<()>) -> Result<()> {
    let backup = stage.join("old");
    fs::create_dir(&backup)?;
    let mut done = vec![];
    let result = (|| {
        for name in ["_internal", EXE] {
            let live = root.join(name);
            for (from, to) in [
                (live.clone(), backup.join(name)),
                (stage.join("new").join(name), live),
            ] {
                ensure!(ordinary(&from.symlink_metadata()?), "程序文件已更换");
                fs::rename(&from, &to)?;
                done.push((from, to));
            }
        }
        check()
    })();
    if let Err(error) = result {
        let mut failed = false;
        for (from, to) in done.into_iter().rev() {
            if fs::rename(to, from).is_err() {
                failed = true;
            }
        }
        ensure!(!failed, "还原未完成，旧版保留在更新目录的 old 文件夹");
        return Err(error);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    #[test]
    fn paths_must_stay_in_the_two_product_entries() {
        assert_eq!(
            relative("CodexDetective/_internal/bin/x.dll").unwrap(),
            "_internal/bin/x.dll"
        );
        for name in [
            "CodexDetective/CodexDetective.exe:stream",
            "CodexDetective/user.txt",
            "CodexDetective/_internal/../../../x",
            "CodexDetective/_internal/COM1.txt",
            "CodexDetective/_internal/file. ",
            "CodexDetective/_internal/f\\..\\x",
            "D:/test",
            "CodexDetective/_internal//lib",
            "CodexDetective/_internal/NUL",
        ] {
            assert!(relative(name).is_err());
        }
    }
    #[test]
    fn zipped_release_requires_all_files_and_rejects_case_collisions() -> Result<()> {
        let root = tempfile::tempdir()?;
        for n in 3..=5 {
            let file = root.path().join(format!("{n}.zip"));
            let mut writer = zip::ZipWriter::new(File::create_new(&file)?);
            for item in [
                EXE,
                "_internal/preview/exports/desktop.html",
                "_internal/relaunch.exe",
                "_internal/capture-rust/CodexSpeedCapture.exe",
                "_internal/Relaunch.exe",
            ]
            .into_iter()
            .take(n)
            {
                writer.start_file(
                    format!("CodexDetective/{item}"),
                    zip::write::SimpleFileOptions::default(),
                )?;
                writer.write_all(b"data")?;
            }
            drop(writer.finish()?);
            assert_eq!(
                unpack(
                    &file,
                    &root.path().join(n.to_string()),
                    &AtomicBool::new(false)
                )
                .is_ok(),
                n == 4
            );
        }
        Ok(())
    }
    #[test]
    fn check_or_rename_failure_restores_both_entries_and_keeps_user_files() -> Result<()> {
        for mode in ["ok", "check", "rename"] {
            let dir = tempfile::tempdir()?;
            let root = dir.path();
            let stage = root.join(".detective-test");
            fs::create_dir_all(stage.join("new/_internal"))?;
            fs::create_dir(root.join("_internal"))?;
            fs::write(root.join("user.csv"), "user")?;
            fs::write(root.join(EXE), "old")?;
            fs::write(root.join("_internal/version"), "old")?;
            fs::write(stage.join("new/_internal/version"), "new")?;
            if mode != "rename" {
                fs::write(stage.join("new").join(EXE), "new")?;
            }
            let result = replace(root, &stage, || {
                ensure!(mode != "check", "模拟自检错误");
                Ok(())
            });
            assert_eq!(result.is_ok(), mode == "ok");
            let expected = if mode == "ok" { "new" } else { "old" };
            assert_eq!(fs::read_to_string(root.join(EXE))?, expected);
            assert_eq!(
                fs::read_to_string(root.join("_internal/version"))?,
                expected
            );
            assert_eq!(fs::read_to_string(root.join("user.csv"))?, "user");
        }
        Ok(())
    }
}
