//! Local paths, bounded reads, atomic saves and a cursor that advances only at newlines.
use std::fs::{self, File, Metadata};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::SystemTime;
use std::{env, io};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags};
use tempfile::NamedTempFile;

use crate::{key, session::Session};

#[derive(Clone)]
pub struct Paths {
    pub home: PathBuf,
    pub profile: PathBuf,
}

pub fn normal(path: &Path) -> PathBuf {
    #[cfg(windows)]
    if let Some(raw) = path.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
        return raw
            .strip_prefix(r"UNC\")
            .map_or_else(|| PathBuf::from(raw), |s| PathBuf::from(format!(r"\\{s}")));
    }
    path.to_owned()
}

pub fn env_dir(name: &str) -> Option<PathBuf> {
    env::var_os(name)
        .map(PathBuf::from)
        .filter(|s| !s.as_os_str().is_empty())
}

#[cfg(windows)]
fn windows_profile_key(home: &str) -> String {
    // Match str.casefold() used for the profile directory and single-instance signal.
    key(&icu_casemap::CaseMapper::new().fold_string(home))
}

impl Paths {
    pub fn local() -> Result<Self> {
        let user = env::home_dir().context("无法定位用户目录")?;
        let home = env_dir("CODEX_HOME").unwrap_or_else(|| user.join(".codex"));
        let home = match home.canonicalize() {
            Ok(path) => normal(&path),
            Err(e) if e.kind() == io::ErrorKind::NotFound => std::path::absolute(home)?,
            Err(e) => return Err(e.into()),
        };
        let raw = home.to_string_lossy();
        #[cfg(windows)]
        let (root, id) = (
            env_dir("LOCALAPPDATA")
                .unwrap_or_else(|| user.join("AppData/Local"))
                .join("CodexSpeed"),
            windows_profile_key(&raw),
        );
        #[cfg(target_os = "linux")]
        let (root, id) = (
            env_dir("XDG_DATA_HOME")
                .filter(|s| s.is_absolute())
                .unwrap_or_else(|| user.join(".local/share"))
                .join("codex-detective"),
            key(&raw),
        );
        #[cfg(target_os = "macos")]
        let (root, id) = (
            user.join("Library/Application Support/CodexDetective"),
            key(&raw),
        );
        Self::new(home, root.join(id))
    }

    pub fn new(home: PathBuf, profile: PathBuf) -> Result<Self> {
        fs::create_dir_all(&profile)?;
        ensure!(profile.symlink_metadata()?.is_dir(), "侦探姬数据目录无效");
        Ok(Self { home, profile })
    }

    pub fn db(&self) -> PathBuf {
        self.profile.join("history.sqlite3")
    }

    pub fn rollout(&self, raw: &Path, archives: bool) -> Result<PathBuf> {
        let root = self.home.join("sessions");
        let path = normal(raw);
        ensure!(
            path.starts_with(&root)
                && !path
                    .components()
                    .any(|c| c == std::path::Component::ParentDir),
            "日志超出会话目录"
        );
        let name = path
            .file_name()
            .and_then(|s| s.to_str())
            .context("缺少日志文件名")?;
        ensure!(
            name.ends_with(".jsonl") || (archives && name.ends_with(".jsonl.zst")),
            "日志类型不支持"
        );
        ensure!(root.symlink_metadata()?.is_dir(), "会话目录不可用");
        ensure!(
            normal(&path.parent().context("缺少会话目录")?.canonicalize()?).starts_with(&root),
            "会话目录已变更"
        );
        if archives && name.ends_with(".jsonl") && !path.try_exists()? {
            return Ok(path.with_extension("jsonl.zst"));
        }
        Ok(path)
    }
}

pub fn read_only(path: &Path) -> Result<Connection> {
    ensure!(path.symlink_metadata()?.is_file(), "只读索引不是常规文件");
    let db = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    db.busy_timeout(std::time::Duration::from_millis(250))?;
    db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF;")?;
    Ok(db)
}

pub fn save(path: &Path, data: &[u8]) -> Result<()> {
    let mut temp = NamedTempFile::new_in(path.parent().context("缺少目标目录")?)?;
    temp.write_all(data)?;
    temp.as_file().sync_all()?;
    temp.persist(path)?;
    Ok(())
}

/// Pairing and device identifiers must not replace an existing user's identity.
pub fn create_private(path: &Path, data: &[u8]) -> Result<()> {
    let mut temp = NamedTempFile::new_in(path.parent().context("缺少目标目录")?)?;
    temp.write_all(data)?;
    temp.as_file().sync_all()?;
    temp.persist_noclobber(path)?;
    Ok(())
}

pub fn read_small(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let mut f = open_regular(path)?.0.take(limit + 1);
    let mut bytes = Vec::new();
    f.read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "文件过大");
    Ok(bytes)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Version {
    pub identity: (u64, u64),
    pub len: u64,
    pub modified: SystemTime,
}

#[cfg(windows)]
fn identity(file: &File, _meta: &Metadata) -> Result<(u64, u64)> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle,
    };
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: the borrowed handle is open for this call, and info is a writable structure.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error().into());
    }
    ensure!(
        info.nNumberOfLinks == 1 && info.dwFileAttributes & 0x441400 == 0,
        "不读取链接或离线文件"
    );
    Ok((
        info.dwVolumeSerialNumber as u64,
        (info.nFileIndexHigh as u64) << 32 | info.nFileIndexLow as u64,
    ))
}

#[cfg(unix)]
fn identity(_file: &File, meta: &Metadata) -> Result<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    ensure!(meta.nlink() == 1, "不读取多重链接文件");
    Ok((meta.dev(), meta.ino()))
}

pub fn open_regular(path: &Path) -> Result<(File, Version)> {
    let raw = path.symlink_metadata()?;
    ensure!(raw.is_file(), "请指定普通文件");
    let mut opts = File::options();
    opts.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
        ensure!(
            raw.file_attributes() & 0x441400 == 0,
            "不读取链接或离线文件"
        );
        opts.custom_flags(windows_sys::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = opts.open(path)?;
    let meta = file.metadata()?;
    ensure!(meta.is_file(), "日志文件已更换");
    let version = Version {
        identity: identity(&file, &meta)?,
        len: meta.len(),
        modified: meta.modified()?,
    };
    Ok((file, version))
}

impl Version {
    pub fn appended_to(&self, old: &Self) -> bool {
        self.identity == old.identity && (self.len > old.len || self == old)
    }
}

/// A long assistant reply can span megabytes. Limit allocation even when the newline is missing.
pub fn next_line(reader: &mut impl BufRead, buf: &mut Vec<u8>) -> io::Result<(usize, bool)> {
    const MAX: usize = 8 * 1024 * 1024;
    buf.clear();
    let mut consumed = 0;
    loop {
        let section = reader.fill_buf()?;
        if section.is_empty() {
            return Ok((consumed, false));
        }
        let end = section.iter().position(|b| *b == b'\n');
        let length = end.map_or(section.len(), |i| i + 1);
        consumed += length;
        if consumed <= MAX {
            buf.extend_from_slice(&section[..length]);
        }
        reader.consume(length);
        if end.is_some() {
            return Ok((consumed, true));
        }
    }
}

const CHUNK: u64 = 512 * 1024;
pub(crate) fn tail_start(file: &mut File, len: u64, cutoff: f64) -> Result<u64> {
    let mut pos = len;
    let mut samples = 0;
    let mut chunk = vec![0; CHUNK as usize];
    while pos > 0 {
        let n = pos.min(CHUNK);
        pos -= n;
        file.seek(SeekFrom::Start(pos))?;
        if pos == 0 {
            break;
        }
        let data = &mut chunk[..n as usize];
        file.read_exact(data)?;
        let mut first = None;
        for line in data.split(|c| *c == b'\n').skip(1) {
            let prefix = &line[..line.len().min(200)];
            if let Ok(s) = std::str::from_utf8(prefix) {
                if first.is_none() {
                    first = s
                        .strip_prefix("{\"timestamp\":\"")
                        .and_then(|s| s.split_once('"'))
                        .and_then(|(s, _)| chrono::DateTime::parse_from_rfc3339(s).ok());
                }
                if s.contains("\"token_usage_record\"") {
                    samples += 1;
                }
                if s.contains("\"task_started\"") {
                    samples = 2;
                }
            }
        }
        if samples >= 2 && first.is_some_and(|f| f.timestamp() as f64 <= cutoff) {
            break;
        }
    }
    if pos == 0 {
        return Ok(0);
    }
    file.seek(SeekFrom::Start(pos))?;
    let skipped = BufReader::new(file.take(len - pos)).skip_until(b'\n')? as u64;
    Ok(pos + skipped)
}

#[derive(Default, Clone, PartialEq, Eq)]
pub struct Cursor {
    version: Option<Version>,
    offset: u64,
    path: PathBuf,
}

impl Cursor {
    pub fn read(
        &mut self,
        path: &Path,
        session: &mut Session,
        live_at: Option<f64>,
    ) -> Result<bool> {
        self.read_while(path, session, live_at, &mut || true)
    }
    pub(crate) fn read_while(
        &mut self,
        path: &Path,
        session: &mut Session,
        live_at: Option<f64>,
        keep: &mut impl FnMut() -> bool,
    ) -> Result<bool> {
        let (mut file, version) = open_regular(path)?;
        if self.path == path && self.version == Some(version) {
            return Ok(false);
        }
        let compressed = path.extension().is_some_and(|e| e == "zst");
        let fresh = self.path != path
            || compressed
            || !self.version.is_some_and(|old| version.appended_to(&old));
        let mut offset = if fresh { 0 } else { self.offset };
        let mut target = fresh.then(|| Session::new(&session.thread));
        let parsed = target.as_mut().unwrap_or(session);
        if compressed {
            ensure!(version.len > 0, "空白压缩日志");
            let decoder = zstd::Decoder::new(file.take(version.len))?;
            offset = read_events(decoder, parsed, true, keep)?;
        } else {
            if fresh && let Some(now) = live_at {
                offset = tail_start(&mut file, version.len, now - 600.)?;
            }
            file.seek(SeekFrom::Start(offset))?;
            offset += read_events(file.take(version.len - offset), parsed, false, keep)?;
        }
        if let Some(parsed) = target {
            *session = parsed;
        }
        self.offset = offset;
        self.version = Some(version);
        self.path = path.into();
        Ok(true)
    }
}

fn read_events(
    input: impl Read,
    session: &mut Session,
    archive: bool,
    keep: &mut impl FnMut() -> bool,
) -> Result<u64> {
    let mut reader = BufReader::with_capacity(128 * 1024, input);
    let mut line = Vec::new();
    let mut offset = 0;
    let mut checkpoint = 0;
    let was_complete = session.invalid == 0;
    loop {
        if offset >= checkpoint {
            ensure!(keep(), "已停止读取会话");
            checkpoint = offset + 1024 * 1024;
        }
        let (len, complete) = match next_line(&mut reader, &mut line) {
            Ok(row) => row,
            Err(error) if archive && offset > 0 && error.kind() == io::ErrorKind::UnexpectedEof => {
                // A truncated zstd stream must not discard the complete records before it.
                session.invalid += 1;
                break;
            }
            Err(error) => return Err(error.into()),
        };
        // Only a growing log needs to wait for the final newline before parsing.
        if len == 0 || (!complete && !archive) {
            break;
        }
        offset += len as u64;
        // Fast path for the usual compact Codex envelope. Don't parse tool output or message bodies.
        let prefix = &line[..line.len().min(240)];
        if complete
            && let Some(stamp) = prefix.strip_prefix(b"{\"timestamp\":\"")
            && let Some(end) = stamp.iter().position(|&c| c == b'"')
            && stamp[end..].starts_with(b"\",\"type\":\"response_item\"")
        {
            continue;
        }
        if len != line.len()
            || std::str::from_utf8(&line).map_or(true, |s| session.feed(s).is_err())
        {
            session.invalid += 1;
        }
    }
    if was_complete && session.invalid > 0 {
        // Parser errors may contain conversation data. Only report the degradation.
        eprintln!("会话日志有损坏或无法识别的用量记录，已跳过，统计可能不完整。");
    }
    Ok(offset)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(windows)]
    #[test]
    fn preserves_the_previous_windows_profile_with_sharp_s_and_greek_sigma() {
        // 0.2.35 capture_directory(Path(...)).name, including full Unicode case folding.
        assert_eq!(
            windows_profile_key(r"Q:\Fixtures\Straße\ΕΣ\侦探\.codex"),
            "2a8dda22cae2f64d"
        );
    }

    const EVENT: &str = r#"{"type":"token_usage_record","timestamp":"2026-01-01T12:00:00Z","payload":{"thread_id":"a","response_id":"one","usage":{"output_tokens":12}}}"#;

    #[test]
    fn nested_response_item_metadata_does_not_hide_an_official_measurement() -> Result<()> {
        let input = concat!(
            r#"{"timestamp":"2026-01-01T12:00:00Z","type":"token_usage_record","payload":{"extra":{"type":"response_item"},"thread_id":"a","usage":{"completion_tokens":31}}}"#,
            "\n",
            r#"{"timestamp":"2026-01-01T12:00:01Z","type":"response_item","payload":{"usage":{"output_tokens":999}}}"#,
            "\n"
        );
        let mut s = Session::new("a");
        read_events(input.as_bytes(), &mut s, false, &mut || true)?;
        assert_eq!((s.invalid, s.latest().map(|c| c.output)), (0, Some(31)));
        Ok(())
    }

    #[test]
    fn unreadable_usage_is_reported_without_counting_other_events_or_inventing_zero() -> Result<()>
    {
        let mut s = Session::new("a");
        for (kind, payload, invalid) in [
            ("future_metadata", r#"{"extra":1}"#, 0),
            (
                "token_usage_record_v2",
                r#"{"thread_id":"other","usage":{"output_tokens":5}}"#,
                0,
            ),
            (
                "event_msg",
                r#"{"type":"token_count","info":null,"rate_limits":{}}"#,
                0,
            ),
            (
                "event_msg",
                r#"{"type":"token_count","info":{"thread_id":"other","v2":{}}}"#,
                0,
            ),
            (
                "token_usage_record_v2",
                r#"{"thread_id":"a","usage":{"output_tokens":5}}"#,
                1,
            ),
            ("provider_v2", r#"{"usage":{"output_tokens":5}}"#, 1),
            (
                "event_msg",
                r#"{"type":"token_count","rate_limits":{},"last_token_usage":{"output_tokens":5}}"#,
                1,
            ),
            (
                "event_msg",
                r#"{"type":"token_count_v2","info":{"v2":{}}}"#,
                1,
            ),
            (
                "event_msg",
                r#"{"type":"token_count","info":{"last_token_usage":{"output_tokens":4}}}"#,
                1,
            ),
            (
                "event_msg",
                r#"{"type":"token_count","info":{"new_usage":{}}}"#,
                1,
            ),
            (
                "event_msg",
                r#"{"type":"token_count","info":{"last_token_usage":{"output_tokens":"3"},"total_token_usage":{"output_tokens":7}}}"#,
                1,
            ),
        ] {
            let line = format!(
                "{{\"timestamp\":\"2026-01-01T12:00:00Z\",\"type\":\"{kind}\",\"payload\":{payload}}}\n"
            );
            let before = s.invalid;
            read_events(line.as_bytes(), &mut s, false, &mut || true)?;
            assert_eq!(s.invalid - before, invalid, "{kind} {payload}");
        }
        assert_eq!(s.minute_tokens(1767268801.), None);
        read_events(format!("{EVENT}\n").as_bytes(), &mut s, false, &mut || true)?;
        assert_eq!(s.latest().map(|c| c.output), Some(12));
        Ok(())
    }

    #[test]
    fn an_archive_can_end_with_a_complete_event_without_a_newline() -> Result<()> {
        let mut s = Session::new("a");
        read_events(EVENT.as_bytes(), &mut s, true, &mut || true)?;
        assert_eq!((s.invalid, s.latest().map(|c| c.output)), (0, Some(12)));
        Ok(())
    }

    #[test]
    fn a_cut_second_frame_keeps_the_first_compressed_frame() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("partial.jsonl.zst");
        let mut bytes = zstd::encode_all(format!("{EVENT}\n").as_bytes(), 1)?;
        let second = zstd::encode_all(EVENT.replace("one", "two").as_bytes(), 1)?;
        bytes.extend_from_slice(&second[..second.len() / 2]);
        fs::write(&path, bytes)?;
        let mut s = Session::new("a");
        Cursor::default().read(&path, &mut s, None)?;
        assert_eq!((s.invalid, s.latest().map(|c| c.output)), (1, Some(12)));
        Ok(())
    }

    #[test]
    fn truncated_archived_tail_keeps_complete_records_and_reports_the_gap() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("partial.jsonl.zst");
        fs::write(
            &path,
            zstd::encode_all(format!("{EVENT}\n{{\"type\":").as_bytes(), 1)?,
        )?;
        let mut s = Session::new("a");
        Cursor::default().read(&path, &mut s, None)?;
        assert_eq!((s.invalid, s.latest().map(|c| c.output)), (1, Some(12)));
        Ok(())
    }

    #[test]
    fn a_partial_record_is_read_once_after_the_newline_then_replaced_on_rotation() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let path = temp.path().join("a.jsonl");
        let mut cursor = Cursor::default();
        let mut session = Session::new("a");
        fs::write(&path, EVENT)?;
        cursor.read(&path, &mut session, None)?;
        assert!(session.calls.is_empty());
        assert_eq!(session.invalid, 0);
        let mut file = File::options().append(true).open(&path)?;
        file.write_all(b"\n")?;
        drop(file);
        cursor.read(&path, &mut session, None)?;
        assert!(!cursor.read(&path, &mut session, None)?);
        assert_eq!(session.calls.len(), 1);
        save(
            &path,
            format!("{}\n", EVENT.replace("one", "two")).as_bytes(),
        )?;
        cursor.read(&path, &mut session, None)?;
        assert_eq!(session.calls[0].response, "two");
        Ok(())
    }

    #[test]
    fn compressed_history_replays_without_a_subprocess() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let path = temp.path().join("a.jsonl.zst");
        fs::write(&path, zstd::encode_all(format!("{EVENT}\n").as_bytes(), 1)?)?;
        let mut session = Session::new("a");
        Cursor::default().read(&path, &mut session, None)?;
        assert_eq!(session.calls[0].output, 12);
        Ok(())
    }
}
