//! Version-compatible encrypted backups. Windows uses DPAPI for the current account,
//! macOS and Linux use the existing private Fernet key.
use super::{Image, Issue, LIMIT, storage};
use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

const INVALID: Issue = Issue("无法解析或验证配置备份，请先检查本机文件。");
const CAPACITY: u64 = 10 * LIMIT;

#[cfg(all(test, unix))]
#[test]
fn python_fernet_history_is_read_with_the_same_user_only_key() -> Result<()> {
    use base64::engine::general_purpose::URL_SAFE;
    let dir = tempfile::tempdir()?;
    let base = dir.path().canonicalize()?;
    let vault = Vault::new(&base, &base);
    storage::private_folder(&vault.folder, true)?;
    let key = URL_SAFE.encode((0u8..32).collect::<Vec<_>>());
    storage::write(
        &vault.folder.join("history.key"),
        Some(key.as_bytes()),
        &Image::default(),
        128,
    )?;
    // Created by cryptography.fernet.Fernet using the synthetic 0..31 key above.
    let sealed=b"gAAAAABrNSDI-_XlThvASGhXvW6iSxIushr4YDoYQHJ1xxsMbUeLjvzNt7MH0AUmdOcB4Uv6_Sbh1uypPwah-27-zgUdMnzZCUWj5e7XfdopOISlWBAZ0Go=";
    assert_eq!(
        vault.crypt(sealed, false)?,
        b"legacy synthetic config vault"
    );
    Ok(())
}

#[derive(Serialize, Deserialize, PartialEq)]
pub struct Version {
    pub id: String,
    pub at: i64,
    pub raw: String,
    pub hash: String,
    pub observed: bool,
}
#[derive(Serialize, Deserialize, PartialEq)]
pub struct Undo {
    pub expected: Option<String>,
    pub at: i64,
    pub raw: Option<String>,
}
#[derive(Serialize, Deserialize, PartialEq)]
pub struct History {
    scope: String,
    pub enabled: bool,
    pub versions: Vec<Version>,
    pub undo: Option<Undo>,
}
impl Version {
    pub fn unpack(&self) -> Result<Vec<u8>> {
        let raw = STANDARD.decode(&self.raw).context(INVALID)?;
        ensure!(
            raw.len() as u64 <= LIMIT && storage::fingerprint(Some(&raw)) == self.hash,
            INVALID
        );
        Ok(raw)
    }
}
pub fn pack(bytes: &[u8]) -> String {
    STANDARD.encode(bytes)
}
impl Undo {
    pub fn unpack(&self) -> Result<Option<Vec<u8>>> {
        let data = self
            .raw
            .as_ref()
            .map(|s| STANDARD.decode(s))
            .transpose()
            .context(INVALID)?;
        ensure!(
            data.as_ref().is_none_or(|v| v.len() as u64 <= LIMIT),
            INVALID
        );
        Ok(data)
    }
}
pub struct Vault {
    folder: PathBuf,
    scope: String,
}
impl Vault {
    pub fn new(home: &Path, profile: &Path) -> Self {
        #[cfg(windows)]
        let scope = crate::digest(&crate::files::normal(home).to_string_lossy().to_lowercase());
        #[cfg(unix)]
        let scope = {
            use sha2::{Digest, Sha256};
            use std::os::unix::ffi::OsStrExt;
            format!("{:x}", Sha256::digest(home.as_os_str().as_bytes()))
        };
        Self {
            folder: profile.join("config-protection"),
            scope,
        }
    }
    fn path(&self) -> PathBuf {
        self.folder.join("history.bin")
    }
    pub fn open(&self) -> Result<(Image, History)> {
        let stored = if storage::private_folder(&self.folder, false)? {
            storage::read(&self.path(), CAPACITY, true)?
        } else {
            Image::default()
        };
        let history = if let Some(bytes) = &stored.bytes {
            let data: History =
                serde_json::from_slice(&self.crypt(bytes, false)?).context(INVALID)?;
            ensure!(
                data.scope == self.scope,
                Issue("备份属于其他 Codex 目录，已停止读取。")
            );
            ensure!(data.versions.len() <= 3, INVALID);
            for item in &data.versions {
                ensure!(crate::bridge::hex(&item.id, 32), INVALID);
                item.unpack()?;
            }
            data
        } else {
            History {
                scope: self.scope.clone(),
                enabled: false,
                versions: vec![],
                undo: None,
            }
        };
        Ok((stored, history))
    }
    pub fn save(&self, data: &History, expected: &Image) -> Result<Image> {
        storage::private_folder(&self.folder, true)?;
        let sealed = self.crypt(&serde_json::to_vec(data)?, true)?;
        let written = storage::write(&self.path(), Some(&sealed), expected, CAPACITY)?;
        let (stored, verified) = self.open()?;
        ensure!(
            verified == *data && stored == written,
            Issue("无法验证本机备份，请检查目录权限。")
        );
        Ok(stored)
    }
    #[cfg(unix)]
    fn crypt(&self, data: &[u8], encrypt: bool) -> Result<Vec<u8>> {
        use fernet::Fernet;
        let path = self.folder.join("history.key");
        let key = storage::read(&path, 128, true)?;
        let raw = if let Some(key) = key.bytes {
            String::from_utf8(key).context(INVALID)?
        } else {
            ensure!(
                encrypt && !self.path().try_exists()?,
                Issue("本机备份密钥缺失，无法读取已有备份。")
            );
            let raw = Fernet::generate_key();
            storage::write(&path, Some(raw.as_bytes()), &Image::default(), 128)?;
            raw
        };
        let cipher = Fernet::new(&raw).context(INVALID)?;
        if encrypt {
            Ok(cipher.encrypt(data).into_bytes())
        } else {
            cipher
                .decrypt(std::str::from_utf8(data).context(INVALID)?)
                .map_err(|_| INVALID.into())
        }
    }
    #[cfg(windows)]
    fn crypt(&self, data: &[u8], encrypt: bool) -> Result<Vec<u8>> {
        use std::ptr::{null, null_mut};
        use windows_sys::Win32::{
            Foundation::LocalFree,
            Security::Cryptography::{
                CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData,
            },
        };
        let input = CRYPT_INTEGER_BLOB {
            cbData: data.len().try_into()?,
            pbData: data.as_ptr().cast_mut(),
        };
        let mut output = CRYPT_INTEGER_BLOB::default();
        // SAFETY: DPAPI treats the bounded input blob as read-only. The OS allocates
        // the output and the copied buffer is released via LocalFree on success.
        unsafe {
            let ok = if encrypt {
                CryptProtectData(
                    &input,
                    null(),
                    null(),
                    null(),
                    null(),
                    CRYPTPROTECT_UI_FORBIDDEN,
                    &mut output,
                )
            } else {
                CryptUnprotectData(
                    &input,
                    null_mut(),
                    null(),
                    null(),
                    null(),
                    CRYPTPROTECT_UI_FORBIDDEN,
                    &mut output,
                )
            };
            ensure!(
                ok != 0 && !output.pbData.is_null(),
                Issue("本机账户无法保护或读取这份备份。")
            );
            let value = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
            LocalFree(output.pbData.cast());
            Ok(value)
        }
    }
}
