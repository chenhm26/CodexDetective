//! Compare file identity, timestamps and content with the exact preview before replacing anything.
use super::Issue;
use crate::{
    digest,
    files::{Version, normal, open_regular},
};
use anyhow::{Context, Result, ensure};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, Metadata},
    io::{self, Read, Write},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

pub const LIMIT: u64 = 512 * 1024;
pub const CONFLICT: Issue = Issue("文件已变化，请重新检查后再确认。");
const LINK: Issue = Issue("文件是链接、离线文件或非常规文件，请手动核对。");
const VERIFY: Issue = Issue("写入后复核失败，请重新检查本机文件。");

pub fn candidate(path: &Path) -> bool {
    #[cfg(windows)]
    if !matches!(path.components().next(),Some(std::path::Component::Prefix(p)) if matches!(p.kind(),std::path::Prefix::Disk(_)))
    {
        return false;
    }
    path.is_absolute()
        && !path
            .components()
            .any(|c| c == std::path::Component::ParentDir)
}

pub fn local(dir: &Path) -> Result<u64> {
    let path = normal(dir);
    ensure!(candidate(&path), LINK);
    #[cfg(windows)]
    let drive = {
        use std::path::{Component, Prefix};
        let Some(Component::Prefix(p)) = path.components().next() else {
            anyhow::bail!(LINK)
        };
        let Prefix::Disk(letter) = p.kind() else {
            anyhow::bail!(LINK)
        };
        let root = [letter as u16, 58, 92, 0];
        // SAFETY: this is a terminated absolute drive root.
        ensure!(
            unsafe { windows_sys::Win32::Storage::FileSystem::GetDriveTypeW(root.as_ptr()) } == 3,
            LINK
        );
        u64::from(letter)
    };
    for parent in path.ancestors().collect::<Vec<_>>().into_iter().rev() {
        let meta = parent.symlink_metadata()?;
        ensure!(meta.is_dir() && ordinary(&meta), LINK);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        Ok(path.symlink_metadata()?.dev())
    }
    #[cfg(windows)]
    Ok(drive)
}
pub fn ordinary(meta: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x441400 != 0 {
            return false;
        }
    }
    meta.is_dir() || meta.is_file()
}
fn personal(meta: &Metadata) -> Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        // SAFETY: getuid does not take arguments or touch memory.
        ensure!(
            meta.uid() == unsafe { libc::getuid() } && meta.mode() & 0o077 == 0,
            Issue("本机备份的访问权限异常，已停止读取。")
        );
    }
    #[cfg(windows)]
    ensure!(ordinary(meta), LINK);
    Ok(())
}
pub fn private_folder(path: &Path, create: bool) -> Result<bool> {
    if !path.try_exists()? {
        if !create {
            return Ok(false);
        }
        local(path.parent().context("备份目录缺少父目录")?)?;
        let builder = fs::DirBuilder::new();
        #[cfg(unix)]
        let builder = {
            use std::os::unix::fs::DirBuilderExt;
            let mut builder = builder;
            builder.mode(0o700);
            builder
        };
        builder.create(path)?;
    }
    local(path)?;
    personal(&path.symlink_metadata()?)?;
    Ok(true)
}
fn nanos(time: SystemTime) -> i128 {
    time.duration_since(UNIX_EPOCH).map_or_else(
        |e| -(e.duration().as_nanos() as i128),
        |d| d.as_nanos() as i128,
    )
}
fn changed(file: &fs::File) -> Result<i128> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = file.metadata()?;
        Ok(meta.ctime() as i128 * 1_000_000_000 + meta.ctime_nsec() as i128)
    }
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_BASIC_INFO, FileBasicInfo, GetFileInformationByHandleEx,
        };
        let mut info = FILE_BASIC_INFO::default();
        // SAFETY: this is the same opened handle being read. Python's fstat uses
        // ChangeTime, which moves even when LastWriteTime is explicitly restored.
        if unsafe {
            GetFileInformationByHandleEx(
                file.as_raw_handle(),
                FileBasicInfo,
                (&mut info as *mut FILE_BASIC_INFO).cast(),
                size_of_val(&info) as u32,
            )
        } == 0
        {
            return Err(io::Error::last_os_error().into());
        }
        Ok((i128::from(info.ChangeTime) - 116_444_736_000_000_000) * 100)
    }
}
// CPython 3.12 records the full Windows volume serial and file ID in undo tokens.
fn identity(file: &fs::File, stamp: Version) -> (u64, u128) {
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_ID_INFO, FileIdInfo, GetFileInformationByHandleEx,
        };
        let mut info = FILE_ID_INFO::default();
        // SAFETY: the handle stays open and the result structure has the declared size.
        if unsafe {
            GetFileInformationByHandleEx(
                file.as_raw_handle(),
                FileIdInfo,
                (&mut info as *mut FILE_ID_INFO).cast(),
                size_of_val(&info) as u32,
            )
        } != 0
        {
            return (
                info.VolumeSerialNumber,
                u128::from_le_bytes(info.FileId.Identifier),
            );
        }
    }
    #[cfg(unix)]
    let _ = file;
    (stamp.identity.0, u128::from(stamp.identity.1))
}
#[derive(PartialEq, Default)]
pub struct Image {
    pub bytes: Option<Vec<u8>>,
    id: (u64, u128),
    stamp: Option<Version>,
    changed: i128,
}
pub fn fingerprint(raw: Option<&[u8]>) -> String {
    let mut sha = Sha256::new();
    if let Some(bytes) = raw {
        sha.update(b"file\0");
        sha.update(bytes);
    } else {
        sha.update(b"missing");
    }
    format!("{:x}", sha.finalize())
}
impl Image {
    pub fn modified(&self) -> f64 {
        self.stamp.map_or(0., |s| nanos(s.modified) as f64 / 1e9)
    }
    pub fn hash(&self) -> String {
        fingerprint(self.bytes.as_deref())
    }
    pub fn token(&self) -> String {
        let signature = if let Some(v) = self.stamp {
            format!(
                "FileVersion(device={}, inode={}, modified={}, changed={})",
                self.id.0,
                self.id.1,
                nanos(v.modified),
                self.changed
            )
        } else {
            "None".into()
        };
        digest(&format!("{}:{signature}", self.hash()))
    }
}
pub fn read(path: &Path, limit: u64, private: bool) -> Result<Image> {
    let meta = match path.symlink_metadata() {
        Ok(m) => m,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Image::default()),
        Err(e) => return Err(e.into()),
    };
    ensure!(meta.is_file() && ordinary(&meta), LINK);
    let large = || {
        Issue(if limit == LIMIT {
            "文件超出检查范围。用户配置最大支持 512 KiB。"
        } else {
            "文件过大，已停止读取。"
        })
    };
    ensure!(meta.len() <= limit, large());
    let (mut file, stamp) = open_regular(path).context(LINK)?;
    if private {
        personal(&file.metadata()?)?;
    }
    let before = changed(&file)?;
    let mut bytes = Vec::new();
    Read::by_ref(&mut file)
        .take(limit + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, large());
    let (check, after) = open_regular(path).context(CONFLICT)?;
    let id = identity(&file, stamp);
    ensure!(
        stamp == after
            && id == identity(&check, after)
            && bytes.len() as u64 == stamp.len
            && before == changed(&check)?
            && before == changed(&file)?,
        CONFLICT
    );
    Ok(Image {
        bytes: Some(bytes),
        id,
        stamp: Some(stamp),
        changed: before,
    })
}

#[cfg(windows)]
fn replace(path: &Path, temp: tempfile::NamedTempFile) -> Result<()> {
    use std::{os::windows::ffi::OsStrExt, ptr};
    use windows_sys::Win32::Storage::FileSystem::ReplaceFileW;
    let temp = temp.into_temp_path();
    let wide = |p: &Path| {
        p.as_os_str()
            .encode_wide()
            .chain(Some(0))
            .collect::<Vec<_>>()
    };
    // SAFETY: both paths remain live for this call. ReplaceFileW preserves the target's ACLs.
    if unsafe {
        ReplaceFileW(
            wide(path).as_ptr(),
            wide(&temp).as_ptr(),
            ptr::null(),
            0,
            ptr::null(),
            ptr::null(),
        )
    } == 0
    {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}
pub fn write(path: &Path, data: Option<&[u8]>, expected: &Image, limit: u64) -> Result<Image> {
    let dir = path.parent().context("缺少操作目录")?;
    local(dir)?;
    let Some(bytes) = data else {
        ensure!(
            expected.bytes.is_some() && read(path, limit, false)? == *expected,
            CONFLICT
        );
        fs::remove_file(path)?;
        let after = read(path, limit, false)?;
        ensure!(after.bytes.is_none(), VERIFY);
        return Ok(after);
    };
    ensure!(bytes.len() as u64 <= limit, Issue("新文件超过大小限制。"));
    let mut temp = tempfile::NamedTempFile::new_in(dir)?;
    temp.write_all(bytes)?;
    temp.as_file().sync_all()?;
    let id = open_regular(temp.path())?.1.identity;
    ensure!(read(path, limit, false)? == *expected, CONFLICT);
    if expected.bytes.is_none() {
        temp.persist_noclobber(path).map_err(|e| e.error)?;
    } else {
        #[cfg(windows)]
        replace(path, temp)?;
        #[cfg(unix)]
        temp.persist(path).map_err(|e| e.error)?;
    }
    let actual = read(path, limit, false)?;
    ensure!(
        actual.bytes.as_deref() == Some(bytes) && actual.stamp.is_some_and(|v| v.identity == id),
        VERIFY
    );
    Ok(actual)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_concurrent_creation_or_identical_replacement_invalidates_the_preview() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let path = temp.path().canonicalize()?.join("config.toml");
        let missing = read(&path, LIMIT, false)?;
        fs::write(&path, b"before")?;
        assert!(write(&path, Some(b"new"), &missing, LIMIT).is_err());
        let before = read(&path, LIMIT, false)?;
        let second = write(&path, Some(b"before"), &before, LIMIT)?;
        assert_ne!(before.token(), second.token());
        assert!(write(&path, None, &before, LIMIT).is_err());
        fs::hard_link(&path, path.with_extension("link"))?;
        assert!(read(&path, LIMIT, false).is_err());
        assert_eq!(fs::read(&path)?, b"before");
        Ok(())
    }
}
