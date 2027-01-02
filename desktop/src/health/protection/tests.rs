use super::*;
use anyhow::Result;
use std::fs;
use std::path::PathBuf;

fn folder() -> Result<(tempfile::TempDir, PathBuf)> {
    let temp = tempfile::tempdir()?;
    let root = crate::files::normal(&temp.path().canonicalize()?);
    Ok((temp, root))
}
fn inspect(home: &Path, topic: &str) -> Value {
    run(home, topic, "inspect", &Value::Null)
}
fn change(home: &Path, topic: &str, op: &str, preview: &Value, index: usize) -> Value {
    run(
        home,
        topic,
        op,
        &json!({"confirm":true,"revision":preview["revision"],
        "selection":if topic=="mcp"{preview["items"][index]["selection"].clone()}else{json!("default")}}),
    )
}
#[test]
fn preview_uses_the_active_file_and_each_undo_retains_later_edits() -> Result<()> {
    let (_tmp, home) = folder()?;
    let path = home.join("AGENTS.override.md");
    let before = inspect(&home, "rules");
    assert_eq!(before["create"], true);
    assert!(!home.join("AGENTS.md").exists());
    let original = "\u{feff}# private\r\n保留";
    fs::write(&path, original)?;
    assert!(change(&home, "rules", "apply", &before, 0)["error"].is_string());
    for topic in ["rules", "encoding"] {
        let preview = inspect(&home, topic);
        assert_eq!(preview["file"], "AGENTS.override.md");
        assert!(!preview.to_string().contains("private"));
        let status = change(&home, topic, "apply", &preview, 0);
        assert_eq!(status["state"], "installed", "{status}");
        assert!(
            !fs::read_to_string(&path)?
                .replace("\r\n", "")
                .contains('\n')
        );
    }
    let extra = "\r\n新规则";
    fs::write(&path, fs::read_to_string(&path)? + extra)?;
    for topic in ["rules", "encoding"] {
        assert_eq!(
            change(&home, topic, "undo", &inspect(&home, topic), 0)["state"],
            "available"
        );
    }
    assert_eq!(fs::read_to_string(&path)?, original.to_owned() + extra);
    assert!(!home.join("AGENTS.md").exists());
    Ok(())
}
#[test]
fn manually_edited_blocks_and_unsafe_files_are_never_overwritten() -> Result<()> {
    let (_tmp, home) = folder()?;
    let path = home.join("AGENTS.md");
    let initial = inspect(&home, "rules");
    let added = change(&home, "rules", "apply", &initial, 0);
    assert_eq!(added["delete"], true);
    let edited = fs::read_to_string(&path)?.replace("Headless", "UserEdited");
    fs::write(&path, &edited)?;
    assert_eq!(inspect(&home, "rules")["state"], "blocked");
    assert!(change(&home, "rules", "undo", &added, 0)["error"].is_string());
    assert_eq!(fs::read_to_string(&path)?, edited);
    fs::write(&path, initial["rule"].as_str().unwrap())?;
    assert_eq!(inspect(&home, "rules")["state"], "existing");
    for bytes in [vec![0xff], vec![0], vec![b'a'; 32768]] {
        fs::write(&path, &bytes)?;
        assert_eq!(inspect(&home, "rules")["state"], "blocked");
        assert_eq!(fs::read(&path)?, bytes);
    }
    Ok(())
}
#[test]
fn service_switch_retains_bom_comments_endings_and_other_secrets() -> Result<()> {
    let (_tmp, home) = folder()?;
    let path = home.join("config.toml");
    let raw = "\u{feff}[mcp_servers.\"s.a\"]\r\nenabled = true  # optional\r\nenv={KEY=\"private\"}\r\n[mcp_servers.must]\r\nrequired=true\r\n[mcp_servers.other]\r\ncommand = 'local'\r\n[mcp_servers.stopped]\r\nenabled=false\r\n";
    fs::write(&path, raw)?;
    for i in 0..2 {
        let current = inspect(&home, "mcp");
        assert!(!current.to_string().contains("private"));
        let items = current["items"].as_array().unwrap();
        assert_eq!(items.len(), 2);
        let name = items[i]["name"].as_str().unwrap();
        assert_eq!(name, ["s.a", "other"][i]);
        let after = change(&home, "mcp", "apply", &current, i);
        assert_eq!(after["items"][i]["paused"], true, "{after}");
        let changed = fs::read_to_string(&path)?;
        assert!(changed.contains("# optional"));
        let doc: toml::Table = toml::from_str(changed.trim_start_matches('\u{feff}'))?;
        assert_eq!(doc["mcp_servers"][name]["enabled"].as_bool(), Some(false));
        assert!(change(&home, "mcp", "undo", &current, i)["error"].is_string());
        assert_eq!(
            change(&home, "mcp", "undo", &after, i)["items"][i]["paused"],
            false
        );
        assert_eq!(fs::read_to_string(&path)?, raw);
    }
    Ok(())
}
#[test]
fn only_a_confirmed_reproducible_service_edit_can_write() -> Result<()> {
    let (_tmp, home) = folder()?;
    let path = home.join("config.toml");
    fs::write(&path, "mcp_servers={demo={command='private'}}")?;
    assert_eq!(inspect(&home, "mcp")["items"], json!([]));
    let raw = "[mcp_servers.demo]\ncommand='private'\n";
    fs::write(&path, raw)?;
    let before = inspect(&home, "mcp");
    let mut body =
        json!({"revision":before["revision"],"selection":before["items"][0]["selection"]});
    assert!(run(&home, "mcp", "apply", &body)["error"].is_string());
    body["confirm"] = json!(true);
    body["selection"] = json!("00000000000000000000000000000000");
    assert!(run(&home, "mcp", "apply", &body)["error"].is_string());
    fs::write(&path, raw.replace("private", "edited"))?;
    assert!(change(&home, "mcp", "apply", &before, 0)["error"].is_string());
    assert!(fs::read_to_string(&path)?.contains("edited"));
    Ok(())
}
#[test]
#[cfg(target_os = "linux")]
fn standalone_deb_hook_remains_removable_after_an_upgrade() -> Result<()> {
    let (_tmp, home) = folder()?;
    let file = home.join("hooks.json");
    let old = r#"{
  "hooks": {
    "PostCompact": [
      {
        "matcher": "^auto$",
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -E -s -B /usr/share/codex-detective/tokki.py --detective-compact",
            "statusMessage": "Codex 侦探姬 · 自动压缩检查 · 独立配置",
            "timeout": 8
          }
        ]
      }
    ]
  }
}
"#;
    fs::write(&file, old.replace("\r\n", "\n"))?;
    let before = inspect(&home, "compact");
    assert_eq!(before["state"], "legacy");
    assert_eq!(before["delete"], true);
    let updated = change(&home, "compact", "apply", &before, 0);
    assert_eq!(updated["state"], "installed");
    assert_eq!(updated["delete"], true);
    let removed = change(&home, "compact", "undo", &updated, 0);
    assert_eq!(removed["state"], "available");
    assert!(!file.exists());
    Ok(())
}
#[test]
#[cfg(target_os = "linux")]
fn previous_deb_compaction_command_needs_a_confirmed_update_in_the_same_slot() -> Result<()> {
    let (_tmp, home) = folder()?;
    let file = home.join("hooks.json");
    let previous =
        "/usr/bin/python3 -E -s -B /usr/share/codex-detective/tokki.py --detective-compact";
    let old = json!({"matcher":"^auto$","hooks":[{"type":"command","command":previous,
        "statusMessage":"Codex 侦探姬 · 自动压缩检查","timeout":8}]});
    let other = json!({"matcher":"any","hooks":[{"command":"private"}]});
    let raw = json!({"hooks":{"PostCompact":[other,old,other]},"comment":"keep"}).to_string();
    fs::write(&file, &raw)?;
    let preview = inspect(&home, "compact");
    assert_eq!(preview["state"], "legacy", "{preview}");
    assert_eq!(preview["previousCommand"], previous);
    assert!(!preview.to_string().contains("private"));
    let body = json!({"revision":preview["revision"],"selection":"default"});
    assert!(run(&home, "compact", "apply", &body)["error"].is_string());
    assert_eq!(fs::read_to_string(&file)?, raw);
    fs::write(&file, raw.replace("keep", "changed"))?;
    assert!(change(&home, "compact", "apply", &preview, 0)["error"].is_string());
    let after = change(&home, "compact", "apply", &inspect(&home, "compact"), 0);
    assert_eq!(after["state"], "installed", "{after}");
    let stored: Value = serde_json::from_slice(&fs::read(&file)?)?;
    let mut expected: Value = serde_json::from_str(&raw.replace("keep", "changed"))?;
    expected["hooks"]["PostCompact"][1]["hooks"][0]["command"] = preview["command"].clone();
    assert_eq!(stored, expected);
    for edited in [
        raw.replace("tokki.py", "other.py"),
        raw.replace("timeout\":8", "timeout\":9"),
    ] {
        fs::write(&file, &edited)?;
        assert!(inspect(&home, "compact")["error"].is_string());
        assert_eq!(fs::read_to_string(&file)?, edited);
    }
    fs::write(&file, raw)?;
    assert_eq!(
        change(&home, "compact", "undo", &inspect(&home, "compact"), 0)["state"],
        "available"
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&fs::read(file)?)?,
        json!({"hooks":{"PostCompact":[other,other]},"comment":"keep"})
    );
    Ok(())
}
#[test]
fn hook_can_remove_only_the_matching_definition_and_never_returns_other_commands() -> Result<()> {
    let (_tmp, home) = folder()?;
    let file = home.join("hooks.json");
    for topic in ["compact", "browser"] {
        let preview = inspect(&home, topic);
        assert_eq!(preview["create"], true, "{preview}");
        let state = change(&home, topic, "apply", &preview, 0);
        assert_eq!(state["state"], "installed", "{state}");
        assert_eq!(state["delete"], true);
        assert_eq!(
            change(&home, topic, "undo", &state, 0)["state"],
            "available"
        );
        assert!(!file.exists());
    }
    // A macOS executable path can legitimately start with /private/.
    let other_command = "unrelated-hook-marker-1bc76a";
    let base =
        json!({"hooks":{"PostCompact":[{"hooks":[{"type":"command","command":other_command}]}]}});
    fs::write(&file, base.to_string())?;
    let before = apply(&home, "compact", "inspect", &Value::Null)?;
    assert!(!before.to_string().contains(other_command));
    let installed = change(&home, "compact", "apply", &before, 0);
    assert!(!installed.to_string().contains(other_command));
    assert_eq!(installed["state"], "installed", "{installed}");
    let mut doc: Value = serde_json::from_slice(&fs::read(&file)?)?;
    assert_eq!(doc["hooks"]["PostCompact"][1]["matcher"], "^auto$", "{doc}");
    assert_eq!(
        change(&home, "compact", "undo", &installed, 0)["state"],
        "available"
    );
    assert_eq!(serde_json::from_slice::<Value>(&fs::read(&file)?)?, base);
    doc["hooks"]["PostCompact"][1]["hooks"][0]["command"] = json!("edited");
    fs::write(&file, doc.to_string())?;
    assert!(inspect(&home, "compact")["error"].is_string());
    for raw in [
        r#"{"hooks":{},"hooks":{}}"#,
        r#"{"hooks":{"PreToolUse":[{"hooks":[{"a":1,"a":2}]}]}}"#,
    ] {
        fs::write(&file, raw)?;
        assert!(inspect(&home, "compact")["error"].is_string());
        assert_eq!(fs::read_to_string(&file)?, raw);
    }
    Ok(())
}
