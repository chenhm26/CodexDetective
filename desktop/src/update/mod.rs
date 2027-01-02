//! Download into a private directory. Keep the expected inventory in memory until confirmation.
pub mod feed;
#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "macos")]
mod mac;
#[cfg(windows)]
mod windows;

#[cfg(target_os = "linux")]
use linux as platform;
#[cfg(target_os = "macos")]
use mac as platform;
#[cfg(windows)]
use windows as platform;

use crate::process::cancelled;
use anyhow::{Context, Result, ensure};
use feed::{Asset, Kind, VERSION};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io,
    path::{Path, PathBuf},
    sync::atomic::AtomicBool,
};
use tempfile::TempDir;

#[cfg(not(target_os = "macos"))]
pub use platform::helper;
#[cfg(windows)]
pub use windows::previous_failure;

#[derive(Debug, Clone, PartialEq)]
pub struct Installation {
    pub kind: Kind,
    root: PathBuf,
}
pub fn installation() -> Result<Option<Installation>> {
    let exe = std::env::current_exe()?.canonicalize()?;
    platform::detect(&exe)
}

type Files = BTreeMap<String, String>;
fn hash_file(path: &Path) -> Result<String> {
    let mut hash = Sha256::new();
    io::copy(&mut File::open(path)?, &mut hash)?;
    Ok(format!("{:x}", hash.finalize()))
}
fn ordinary(entry: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if entry.file_attributes()
            & windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT
            != 0
        {
            return false;
        }
    }
    entry.is_dir() || entry.is_file()
}
fn inventory(root: &Path) -> Result<Files> {
    let mut files = Files::new();
    let mut stack = vec![root.to_owned()];
    let mut count = 0;
    while let Some(dir) = stack.pop() {
        let meta = dir.symlink_metadata()?;
        ensure!(meta.is_dir() && ordinary(&meta), "更新目录已更换");
        for entry in dir.read_dir()? {
            count += 1;
            ensure!(count <= 8192, "更新文件过多");
            let path = entry?.path();
            let meta = path.symlink_metadata()?;
            ensure!(ordinary(&meta), "不支持更新目录中的链接或特殊文件");
            if meta.is_dir() {
                stack.push(path);
                continue;
            }
            let name = path
                .strip_prefix(root)?
                .to_str()
                .context("更新文件名无效")?
                .replace('\\', "/");
            ensure!(
                files.insert(name, hash_file(&path)?).is_none(),
                "更新目录包含重复文件"
            );
        }
    }
    ensure!(!files.is_empty(), "更新目录为空");
    Ok(files)
}

#[derive(Debug, PartialEq)]
pub enum Applied {
    Restart(PathBuf),
    HandedOff,
    AuthorizationDenied,
}
pub struct Staged {
    pub asset: Asset,
    target: Installation,
    folder: TempDir,
    files: Files,
}
impl Staged {
    pub fn prepare(
        target: Installation,
        asset: Asset,
        stop: &AtomicBool,
        mut progress: impl FnMut(u64),
    ) -> Result<Self> {
        ensure!(
            feed::version(&asset.version)? > feed::version(VERSION)?
                && target.kind.name(&asset.version) == asset.name,
            "安装包与当前版本不匹配"
        );
        let mut builder = tempfile::Builder::new();
        builder.prefix(".detective-").rand_bytes(12);
        let folder = match target.kind {
            Kind::Deb => builder.tempdir()?,
            Kind::Dmg => builder.tempdir_in(target.root.parent().context("缺少应用目录")?)?,
            _ => builder.tempdir_in(&target.root)?,
        };
        let path = folder.path().join(&asset.name);
        let file = File::create_new(&path)?;
        feed::download(&asset, &file, stop, &mut progress)?;
        progress(100);
        file.sync_all()?;
        drop(file);
        ensure!(!cancelled(stop), "下载已取消");
        platform::inspect(&target, &path, &asset, stop)?;
        let files = inventory(folder.path())?;
        ensure!(
            files.get(&asset.name) == Some(&asset.sha),
            "下载后文件已更改"
        );
        Ok(Self {
            asset,
            target,
            folder,
            files,
        })
    }
    pub fn apply(&mut self) -> Result<Applied> {
        ensure!(
            installation()?.as_ref() == Some(&self.target),
            "安装位置已变更"
        );
        ensure!(
            inventory(self.folder.path())? == self.files,
            "确认期间安装包已更改"
        );
        platform::apply(self)
    }
}
#[cfg(unix)]
pub fn restart(exe: &Path) -> Result<()> {
    crate::process::command(exe).current_dir("/").spawn()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn replacing_or_adding_files_after_download_is_detected() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let file = dir.path().join("package");
        fs::write(&file, "first")?;
        let files = inventory(dir.path())?;
        fs::write(&file, "second")?;
        assert_ne!(inventory(dir.path())?, files);
        fs::write(file, "first")?;
        fs::create_dir(dir.path().join("changed"))?;
        fs::write(dir.path().join("changed/extra"), "extra")?;
        assert_ne!(inventory(dir.path())?, files);
        Ok(())
    }
    #[cfg(unix)]
    #[test]
    fn staged_links_are_never_followed() -> Result<()> {
        let dir = tempfile::tempdir()?;
        fs::write(dir.path().join("a"), "a")?;
        std::os::unix::fs::symlink(dir.path(), dir.path().join("link"))?;
        assert!(inventory(dir.path()).is_err());
        Ok(())
    }
}
