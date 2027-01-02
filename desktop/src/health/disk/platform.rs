//! Platform filesystem statistics. Never request read access to the contents of a sampled file.
use super::*;
use std::fs::Metadata;

#[cfg(windows)]
pub(super) fn unique(path: &Path, _meta: &Metadata) -> Result<bool> {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES,
        GetFileInformationByHandle,
    };
    let file = fs::File::options()
        .access_mode(FILE_READ_ATTRIBUTES)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: the borrowed handle is valid for the duration of this query.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(info.nNumberOfLinks == 1 && info.dwFileAttributes & 0x441400 == 0)
}
#[cfg(unix)]
pub(super) fn unique(_path: &Path, meta: &Metadata) -> Result<bool> {
    use std::os::unix::fs::MetadataExt;
    Ok(meta.nlink() == 1)
}
#[cfg(windows)]
pub(super) fn space(folder: &Path) -> Result<(u64, u64)> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    let path: Vec<_> = folder.as_os_str().encode_wide().chain(Some(0)).collect();
    let (mut free, mut total) = (0, 0);
    // SAFETY: path is nul-terminated and both output counters are writable.
    if unsafe { GetDiskFreeSpaceExW(path.as_ptr(), &mut free, &mut total, std::ptr::null_mut()) }
        == 0
    {
        return Err(io::Error::last_os_error().into());
    }
    Ok((free, total))
}
#[cfg(unix)]
pub(super) fn space(folder: &Path) -> Result<(u64, u64)> {
    use std::{ffi::CString, mem::MaybeUninit, os::unix::ffi::OsStrExt};
    let path = CString::new(folder.as_os_str().as_bytes())?;
    let mut stats = MaybeUninit::<libc::statvfs>::uninit();
    // SAFETY: statvfs initializes the entire result structure on success.
    let stats = unsafe {
        if libc::statvfs(path.as_ptr(), stats.as_mut_ptr()) != 0 {
            return Err(io::Error::last_os_error().into());
        }
        stats.assume_init()
    };
    fn bytes(blocks: impl Into<u64>, unit: impl Into<u64>) -> u64 {
        blocks.into().saturating_mul(unit.into())
    }
    Ok((
        bytes(stats.f_bavail, stats.f_frsize),
        bytes(stats.f_blocks, stats.f_frsize),
    ))
}
