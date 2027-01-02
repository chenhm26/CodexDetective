use super::*;
use std::{
    fs,
    time::{SystemTime, UNIX_EPOCH},
};
struct Fixture {
    _temp: tempfile::TempDir,
    service: Config,
    now: i64,
}
impl Fixture {
    fn new() -> Result<Self> {
        let temp = tempfile::tempdir()?;
        let root = temp.path().canonicalize()?;
        let root = crate::files::normal(&root);
        let home = root.join("codex");
        fs::create_dir(&home)?;
        let profile = root.join("profile");
        fs::create_dir(&profile)?;
        let service = Config::new(&home, &profile);
        fs::write(&service.path, b"[env]\nTOKEN='not-for-view'\n")?;
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs() as i64 + 90;
        Ok(Self {
            _temp: temp,
            service,
            now,
        })
    }
    fn inspect(&self) -> Value {
        self.service
            .run("inspect", &Value::Null, self.now, 0., || Ok(false))
    }
    fn change(&self, op: &str, status: &Value) -> Value {
        self.service.run(op,&json!({"revision":status["revision"],"selection":status["versions"][0]["id"],"confirm":true}),self.now,0.,||Ok(false))
    }
    fn enable(&self) -> Value {
        let state = self.change("enable", &self.inspect());
        assert_eq!(state["enabled"], true, "{state}");
        state
    }
}
#[test]
fn first_use_before_codex_creates_its_directory_is_not_an_access_error() -> Result<()> {
    let f = Fixture::new()?;
    fs::remove_file(&f.service.path)?;
    let missing_file = f.inspect();
    fs::remove_dir(&f.service.home)?;
    assert_eq!(f.inspect(), missing_file);
    assert!(!f.service.home.exists());
    fs::write(&f.service.home, b"not a directory")?;
    assert!(f.inspect()["error"].is_string());
    Ok(())
}

#[test]
fn checking_is_private_and_does_not_create_files() -> Result<()> {
    let f = Fixture::new()?;
    let status = f.inspect();
    assert_eq!(status["state"], "valid");
    assert!(!status.to_string().contains("TOKEN"));
    assert!(f.change("poll", &status).is_null());
    assert!(!f._temp.path().join("profile/config-protection").exists());
    for (raw, name) in [
        (b"" as &[u8], "empty"),
        (b" # comment", "empty"),
        (b"\0", "invalid"),
        (b"\xff", "invalid"),
        (b"password = \"not-for-view\\P\"", "invalid"),
    ] {
        let view = analyse(Some(raw));
        assert_eq!(view["state"], name);
        assert!(!view.to_string().contains("not-for-view"));
    }
    Ok(())
}
#[test]
fn only_three_distinct_settled_versions_are_kept_and_they_are_sealed() -> Result<()> {
    let mut f = Fixture::new()?;
    f.now -= 90;
    let first = f.enable();
    assert_eq!(first["versions"], json!([]));
    f.now += 90;
    for n in [1, 2, 3, 4, 4] {
        fs::write(
            &f.service.path,
            format!("[env]\nTOKEN='not-for-view-{n}'\n"),
        )?;
        f.change("poll", &first);
    }
    let status = f.inspect();
    let versions = status["versions"].as_array().unwrap();
    assert_eq!(versions.len(), 3);
    assert_eq!(versions[0]["same"], true);
    assert_eq!(versions[1]["changes"]["changed"], 1);
    assert!(!status.to_string().contains("not-for-view"));
    let file = f._temp.path().join("profile/config-protection/history.bin");
    let bytes = fs::read(&file)?;
    assert!(!bytes.windows(12).any(|s| s == b"not-for-view"));
    fs::write(&file, b"broken")?;
    assert!(f.inspect()["error"].is_string());
    assert_eq!(fs::read(file)?, b"broken");
    Ok(())
}
#[test]
fn restoring_an_invalid_file_is_reversible_until_an_edit() -> Result<()> {
    let f = Fixture::new()?;
    let first = f.enable();
    let bad = b"\0\0bad bytes";
    fs::write(&f.service.path, bad)?;
    assert!(f.change("restore", &first)["error"].is_string());
    let preview = f.inspect();
    let data = json!({"confirm":true,"selection":preview["versions"][0]["id"],"revision":preview["revision"]});
    let blocked = f.service.run("restore", &data, f.now, 0., || Ok(true));
    assert!(blocked["error"].as_str().unwrap().contains("退出 Codex"));
    assert_eq!(fs::read(&f.service.path)?, bad);
    let restored = f.change("restore", &preview);
    assert_eq!(restored["undo"], true, "{restored}");
    assert_eq!(f.change("undo", &restored)["state"], "invalid");
    assert_eq!(fs::read(&f.service.path)?, bad);
    let restored = f.change("restore", &f.inspect());
    fs::write(&f.service.path, b"new = true")?;
    assert!(f.change("undo", &restored)["error"].is_string());
    assert_eq!(fs::read(&f.service.path)?, b"new = true");
    Ok(())
}
#[test]
fn restore_from_absence_can_only_remove_the_created_file() -> Result<()> {
    let f = Fixture::new()?;
    f.enable();
    fs::remove_file(&f.service.path)?;
    let restored = f.change("restore", &f.inspect());
    assert_eq!(restored["undoRemoves"], true);
    assert_eq!(f.change("undo", &restored)["state"], "missing");
    assert!(!f.service.path.exists());
    Ok(())
}
#[test]
fn stopping_backups_is_still_possible_when_the_target_is_unsafe() -> Result<()> {
    let f = Fixture::new()?;
    f.enable();
    fs::hard_link(&f.service.path, f.service.home.join("other"))?;
    let unavailable = f.inspect();
    assert_eq!(unavailable["state"], "unavailable");
    assert_eq!(f.change("disable", &unavailable)["state"], "stopped");
    assert!(f.change("poll", &unavailable).is_null());
    Ok(())
}
