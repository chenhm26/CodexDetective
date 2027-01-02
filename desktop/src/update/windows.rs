//! Select the registered installation or the portable directory, without executing the download.
mod handoff;
mod portable;
use super::*;
pub use handoff::{apply, helper, previous_failure};
use std::{
    ffi::OsString,
    os::windows::ffi::{OsStrExt, OsStringExt},
    ptr,
};
use windows_sys::Win32::{
    Foundation::{ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, ERROR_SUCCESS},
    Storage::FileSystem::{
        GetFileVersionInfoSizeW, GetFileVersionInfoW, VS_FIXEDFILEINFO, VerQueryValueW,
    },
    System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_SZ, RegGetValueW},
};
const EXE: &str = "CodexDetective.exe";
const HELPER: &str = "relaunch.exe";
fn wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(Some(0)).collect()
}

fn registered() -> Result<Option<PathBuf>> {
    let key = wide(
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{B0BE838E-D489-4470-B75B-057352326BD5}_is1",
    );
    let name = wide("InstallLocation");
    let mut data = vec![0u16; 32768];
    let mut bytes = (data.len() * 2) as u32;
    // SAFETY: the registry key and value are terminated, the output size is in bytes.
    let status = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            key.as_ptr(),
            name.as_ptr(),
            RRF_RT_REG_SZ,
            ptr::null_mut(),
            data.as_mut_ptr().cast(),
            &mut bytes,
        )
    };
    if matches!(status, ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND) {
        return Ok(None);
    }
    ensure!(status == ERROR_SUCCESS && bytes >= 4, "无法核对已安装目录");
    let path = PathBuf::from(OsString::from_wide(&data[..bytes as usize / 2 - 1]));
    Ok(path.canonicalize().ok())
}
pub fn detect(exe: &Path) -> Result<Option<Installation>> {
    let root = exe.parent().context("无法确定程序目录")?;
    if exe.file_name().is_none_or(|s| s != EXE) || !root.join("_internal").is_dir() {
        return Ok(None);
    }
    let kind = if registered()?.as_deref() == Some(root) {
        Kind::Installed
    } else {
        Kind::Portable
    };
    Ok(Some(Installation {
        kind,
        root: root.to_path_buf(),
    }))
}
fn file_version(path: &Path) -> Result<String> {
    let name: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    // SAFETY: the version resource is read into an owned buffer. The query points into
    // that buffer, which stays alive until the fixed header has been copied.
    let fixed = unsafe {
        let size = GetFileVersionInfoSizeW(name.as_ptr(), ptr::null_mut());
        ensure!((1..=1024 * 1024).contains(&size), "未找到版本号");
        let mut block = vec![0u8; size as usize];
        let mut fixed = ptr::null_mut();
        let mut len = 0;
        ensure!(
            GetFileVersionInfoW(name.as_ptr(), 0, size, block.as_mut_ptr().cast()) != 0
                && VerQueryValueW(
                    block.as_ptr().cast(),
                    wide("\\").as_ptr(),
                    &mut fixed,
                    &mut len
                ) != 0
                && !fixed.is_null()
                && len as usize >= size_of::<VS_FIXEDFILEINFO>(),
            "版本数据错误"
        );
        fixed.cast::<VS_FIXEDFILEINFO>().read_unaligned()
    };
    ensure!(
        fixed.dwSignature == 0xfeef04bd && fixed.dwFileVersionLS & 0xffff == 0,
        "程序版本格式不受支持"
    );
    Ok(format!(
        "{}.{}.{}",
        fixed.dwFileVersionMS >> 16,
        fixed.dwFileVersionMS & 0xffff,
        fixed.dwFileVersionLS >> 16
    ))
}

pub fn inspect(target: &Installation, file: &Path, asset: &Asset, stop: &AtomicBool) -> Result<()> {
    let binary = if target.kind == Kind::Portable {
        let new = file.parent().context("未找到更新目录")?.join("new");
        portable::unpack(file, &new, stop)?;
        new.join(EXE)
    } else {
        file.to_owned()
    };
    ensure!(file_version(&binary)? == asset.version, "安装包版本不匹配");
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn development_build_has_no_installation_and_rejects_a_non_executable() -> Result<()> {
        assert!(installation()?.is_none());
        let temp = tempfile::NamedTempFile::new()?;
        assert!(file_version(temp.path()).is_err());
        Ok(())
    }
}
