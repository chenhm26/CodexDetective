//! The privileged helper receives an open package on standard input, never an arbitrary path.
use super::*;
use crate::{bridge::hex, process};
use std::process::Stdio;
const ROOT: &str = "/usr/lib/codex-detective";
const BIN: &str = "/usr/lib/codex-detective/codex-detective";
const INSTALL: &str = "/usr/lib/codex-detective/codex-relaunch";
pub fn detect(exe: &Path) -> Result<Option<Installation>> {
    Ok(
        (exe == Path::new(BIN) && cfg!(target_arch = "x86_64")).then(|| Installation {
            kind: Kind::Deb,
            root: ROOT.into(),
        }),
    )
}
fn verify_deb(file: &Path, version: &str, stop: &AtomicBool) -> Result<()> {
    for (name, expected) in [
        ("Package", "codex-detective"),
        ("Architecture", "amd64"),
        ("Version", version),
    ] {
        let data = process::output(
            process::command("/usr/bin/dpkg-deb")
                .arg("--field")
                .arg(file)
                .arg(name),
            15,
            stop,
        )?;
        ensure!(
            std::str::from_utf8(&data)?.trim() == expected,
            "DEB 的 {name} 不符"
        );
    }
    Ok(())
}
pub fn inspect(_: &Installation, file: &Path, asset: &Asset, stop: &AtomicBool) -> Result<()> {
    verify_deb(file, &asset.version, stop)
}
pub fn apply(s: &mut Staged) -> Result<Applied> {
    let file = File::open(s.folder.path().join(&s.asset.name))?;
    let status = process::command("/usr/bin/pkexec")
        .args([
            "--disable-internal-agent",
            INSTALL,
            &s.asset.version,
            &s.asset.sha,
        ])
        .arg(s.asset.size.to_string())
        .stdin(Stdio::from(file))
        .current_dir("/")
        .status()?;
    if matches!(status.code(), Some(126 | 127)) {
        return Ok(Applied::AuthorizationDenied);
    }
    ensure!(status.success(), "系统安装失败");
    Ok(Applied::Restart(BIN.into()))
}
fn arguments(args: &[String]) -> Result<Asset> {
    let [version, sha, n] = args else {
        anyhow::bail!("缺少更新确认信息");
    };
    let size = n.parse::<u64>()?;
    ensure!(
        feed::version(version)? > feed::version(VERSION)?
            && hex(sha, 64)
            && (1..=feed::MAX).contains(&size),
        "升级目标不符合要求"
    );
    Ok(Asset {
        version: version.clone(),
        name: Kind::Deb.name(version),
        sha: sha.clone(),
        size,
    })
}
pub fn helper() -> Result<()> {
    let asset = arguments(&std::env::args().skip(1).collect::<Vec<_>>())?;
    // SAFETY: geteuid has no preconditions or side effects.
    ensure!(
        unsafe { libc::geteuid() } == 0 && std::env::current_exe()? == Path::new(INSTALL),
        "需要系统授权的更新助手"
    );
    let dir = tempfile::Builder::new()
        .prefix("codex-detective-")
        .tempdir_in("/var/tmp")?;
    let file = dir.path().join(&asset.name);
    let stop = AtomicBool::new(false);
    feed::copy_verified(
        io::stdin().lock(),
        File::create_new(&file)?,
        &asset,
        &stop,
        |_| {},
    )?;
    verify_deb(&file, &asset.version, &stop)?;
    let status = process::command("/usr/bin/apt-get")
        .current_dir("/")
        .args(["-y", "--no-remove", "--only-upgrade", "install"])
        .arg(&file)
        .status()?;
    ensure!(status.success(), "系统未能升级软件包");
    let actual = process::output(
        process::command("/usr/bin/dpkg-query").args([
            "-W",
            "-f=${Status} ${Version}",
            "codex-detective",
        ]),
        15,
        &stop,
    )?;
    ensure!(
        std::str::from_utf8(&actual)? == format!("install ok installed {}", asset.version),
        "安装状态与预期不符"
    );
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn linux_only_updates_the_installed_package() -> Result<()> {
        assert!(detect(Path::new("/tmp/codex-detective"))?.is_none());
        assert_eq!(detect(Path::new(BIN))?.unwrap().kind, Kind::Deb);
        let valid = ["9.0.0".into(), "a".repeat(64), "2048".into()];
        assert!(arguments(&valid).is_ok());
        for (i, s) in [
            (0, "0.0.1"),
            (0, "../x"),
            (1, "123"),
            (2, "0"),
            (2, "134217729"),
        ] {
            let mut invalid = valid.clone();
            invalid[i] = s.into();
            assert!(arguments(&invalid).is_err());
        }
        Ok(())
    }
    #[test]
    fn dpkg_metadata_is_independent_of_filename() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let file = dir.path().join(Kind::Deb.name("9.0.0"));
        for (package, version, arch, ok) in [
            ("codex-detective", "9.0.0", "amd64", true),
            ("wrong", "9.0.0", "amd64", false),
            ("codex-detective", "9.0.1", "amd64", false),
            ("codex-detective", "9.0.0", "arm64", false),
        ] {
            fs::create_dir_all(dir.path().join("data/DEBIAN"))?;
            fs::write(
                dir.path().join("data/DEBIAN/control"),
                format!(
                    "Package: {package}\nVersion: {version}\nArchitecture: {arch}\nMaintainer: Test <test@example.invalid>\nDescription: synthetic package\n"
                ),
            )?;
            assert!(
                process::command("/usr/bin/dpkg-deb")
                    .arg("--build")
                    .arg(dir.path().join("data"))
                    .arg(&file)
                    .status()?
                    .success()
            );
            assert_eq!(
                verify_deb(&file, "9.0.0", &AtomicBool::new(false)).is_ok(),
                ok
            );
        }
        Ok(())
    }
}
