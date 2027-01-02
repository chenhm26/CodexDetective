//! Reuse the established per-profile activation signal so launching either build brings the first window back.
use anyhow::Result;
use std::path::Path;

#[cfg(windows)]
mod platform {
    use super::*;
    use std::{io, ptr};
    use windows_sys::Win32::{
        Foundation::{
            CloseHandle, ERROR_ALREADY_EXISTS, GetLastError, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT,
        },
        System::Threading::{CreateEventW, SetEvent, WaitForSingleObject},
    };

    pub struct Instance(HANDLE);
    impl Instance {
        pub fn claim(profile: &Path) -> Result<Option<Self>> {
            let id = profile.file_name().unwrap_or_default().to_string_lossy();
            let name: Vec<u16> = format!(r"Local\Tokki.{id}.main")
                .encode_utf16()
                .chain(Some(0))
                .collect();
            // SAFETY: the UTF-16 string is terminated and the event handle is owned until Drop.
            unsafe {
                let handle = CreateEventW(ptr::null(), 0, 0, name.as_ptr());
                if handle.is_null() {
                    return Err(io::Error::last_os_error().into());
                }
                let previous = GetLastError() == ERROR_ALREADY_EXISTS;
                let instance = Self(handle);
                if previous {
                    if SetEvent(handle) == 0 {
                        return Err(io::Error::last_os_error().into());
                    }
                    return Ok(None);
                }
                Ok(Some(instance))
            }
        }
        pub fn activated(&mut self) -> Result<bool> {
            // SAFETY: this instance owns the live event handle.
            match unsafe { WaitForSingleObject(self.0, 0) } {
                WAIT_OBJECT_0 => Ok(true),
                WAIT_TIMEOUT => Ok(false),
                _ => Err(io::Error::last_os_error().into()),
            }
        }
    }
    impl Drop for Instance {
        fn drop(&mut self) {
            // SAFETY: the event is closed exactly once here.
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

#[cfg(unix)]
mod platform {
    use super::*;
    use std::{
        fs::{File, TryLockError},
        os::unix::fs::OpenOptionsExt,
        time::SystemTime,
    };
    pub struct Instance(File, SystemTime);
    impl Instance {
        pub fn claim(profile: &Path) -> Result<Option<Self>> {
            let file = File::options()
                .read(true)
                .append(true)
                .create(true)
                .mode(0o600)
                .custom_flags(libc::O_NOFOLLOW)
                .open(profile.join("window.lock"))?;
            match file.try_lock() {
                Ok(()) => {
                    let modified = file.metadata()?.modified()?;
                    Ok(Some(Self(file, modified)))
                }
                Err(TryLockError::WouldBlock) => {
                    file.set_modified(SystemTime::now())?;
                    Ok(None)
                }
                Err(TryLockError::Error(err)) => Err(err.into()),
            }
        }
        pub fn activated(&mut self) -> Result<bool> {
            let next = self.0.metadata()?.modified()?;
            let changed = self.1 != next;
            self.1 = next;
            Ok(changed)
        }
    }
}
pub use platform::Instance;
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn second_start_activates_the_original_then_releases() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut first = Instance::claim(dir.path())?.unwrap();
        #[cfg(unix)]
        std::thread::sleep(std::time::Duration::from_millis(12));
        assert!(Instance::claim(dir.path())?.is_none());
        assert!(first.activated()? && !first.activated()?);
        drop(first);
        assert!(Instance::claim(dir.path())?.is_some());
        Ok(())
    }
}
