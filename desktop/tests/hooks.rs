//! Real stdin/stdout of the native GUI binary, with a fresh isolated profile.
use anyhow::Result;
use serde_json::{Value, json};
use std::{
    fs,
    io::Write,
    path::Path,
    process::{Command, Stdio},
};
fn event(home: &Path, arg: &str, data: &Value) -> Result<Value> {
    let mut child = Command::new(env!("CARGO_BIN_EXE_codex-detective"))
        .arg(arg)
        .env("CODEX_HOME", home.join("test"))
        .env("HOME", home)
        .env("LOCALAPPDATA", home)
        .env("XDG_DATA_HOME", home)
        .current_dir(home)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&serde_json::to_vec(data)?)?;
    let out = child.wait_with_output()?;
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    Ok(serde_json::from_slice(&out.stdout)?)
}
#[test]
fn piped_hooks_run_without_a_window_or_a_background_monitor() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let dir = temp.path().canonicalize()?;
    fs::create_dir(dir.join("test"))?;
    let action = json!({"hook_event_name":"PostCompact","trigger":"auto","session_id":"private-test-id","turn_id":"this-turn"});
    assert_eq!(event(&dir, "--detective-browser", &action)?, json!({}));
    assert_eq!(
        event(&dir, "--detective-compact", &json!({"trigger":"manual"}))?,
        json!({})
    );
    assert_eq!(fs::read_dir(&dir)?.count(), 1);
    for i in 1..=4 {
        let result = event(&dir, "--detective-compact", &action)?;
        if i == 3 {
            assert_eq!(result["continue"], false);
        } else {
            assert_eq!(result, json!({}));
        }
    }
    assert_eq!(fs::read_dir(dir.join("test"))?.count(), 0);
    Ok(())
}
