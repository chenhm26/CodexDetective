use super::*;
fn reading(size: u64, free: u64, volume: u64) -> Reading {
    Reading {
        volume,
        size: size * MIB,
        free: free * MIB,
        total: 51200 * MIB,
        modified: None,
    }
}
#[test]
fn two_consecutive_increases_and_free_space_drops_are_required() {
    let mut trend = Trend::default();
    for (at, size, free, expected) in [
        (0, 0, 10000, false),
        (60, 300, 9700, false),
        (120, 450, 9700, false),
        (180, 650, 9500, false),
        (240, 706, 9440, true),
    ] {
        assert_eq!(trend.observe(at, reading(size, free, 1)).0, expected);
    }
}
#[test]
fn a_quick_refresh_cannot_create_an_alert_and_a_volume_or_clock_change_resets_it() {
    let mut trend = Trend::default();
    for (at, size, free) in [(0, 0, 1000), (3, 10, 985), (60, 32, 960)] {
        assert!(!trend.observe(at, reading(size, free, 1)).0);
    }
    assert_eq!(
        trend.observe(120, reading(64, 920, 1)),
        (true, 120, Some((64 * MIB) as i64))
    );
    assert!(!trend.observe(180, reading(64, 850, 1)).0);
    for (at, volume) in [(240, 2), (150, 2), (3000, 2)] {
        assert_eq!(
            trend.observe(at, reading(900, 250, volume)),
            (false, 0, None)
        );
    }
}
#[test]
fn disabled_checks_discard_growth_but_keep_the_visible_folder_and_missing_rows_cannot_open() {
    let mut watch = Watch::default();
    let folder = Path::new("fixture");
    let targets = || vec![Target::new("logs", "日志", folder.into())];
    watch.collect(targets(), 0, true, |_| Ok(reading(0, 1000, 1)));
    let manual = watch.collect(targets(), 60, false, |_| Ok(reading(75, 920, 1)));
    assert_eq!(manual["rows"][0]["growth"], Value::Null);
    assert!(watch.samples.is_empty());
    assert_eq!(watch.location("logs"), Some(folder));
    assert_eq!(watch.location("unknown"), None);
    let failed = watch.collect(targets(), 120, true, |_| anyhow::bail!("too many entries"));
    assert_eq!(failed["rows"][0]["unavailable"], true);
    assert!(watch.location("logs").is_none());
}
#[test]
fn only_matching_single_link_files_count_and_incomplete_scans_are_not_totals() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let root = normal(&temp.path().canonicalize()?);
    fs::write(root.join("logs_2.sqlite"), "123")?;
    fs::write(root.join("logs_2.sqlite-wal"), "12345")?;
    fs::write(root.join("auth.json"), "private")?;
    fs::hard_link(root.join("auth.json"), root.join("extra.sqlite"))?;
    let target = Target::new("database", "database", root.clone());
    let stats = measure(&target, MAX)?;
    assert_eq!(stats.size, 8);
    assert!(stats.total > 0 && stats.free <= stats.total && stats.modified.is_some());
    assert!(measure(&target, 2).is_err());
    fs::create_dir_all(root.join("one/two/three/four/five/six/seven"))?;
    assert!(measure(&Target::new("staging", "staging", root.clone()), MAX).is_err());
    let paths = Paths::new(root.clone(), root.join("profile"))?;
    let rows = targets(&paths, 1798678800, &Activity::default(), false);
    assert_eq!(rows.len(), 5);
    assert!(
        rows.iter()
            .any(|t| t.key == "sessions" && t.folder.starts_with(root.join("sessions")))
    );
    Ok(())
}
#[cfg(windows)]
#[test]
fn remote_locations_are_filtered_before_filesystem_access() {
    assert!(!storage::candidate(&normal(Path::new(
        r"\\?\UNC\host\share\path"
    ))));
    assert!(storage::candidate(&normal(Path::new(r"\\?\C:\work"))));
    assert!(!storage::candidate(&normal(Path::new(r"C:\work\..\other"))));
}
