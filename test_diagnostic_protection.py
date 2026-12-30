import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock

from browser_rules import browser_rules
from diagnostic_hook import hook_result
from diagnostic_protection import protection


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = self.home / "config.toml"
        self.hooks = self.home / "hooks.json"

    def test_browser_and_encoding_sections_can_be_removed_independently(self):
        path = self.home/"AGENTS.override.md"
        path.write_bytes(b"keep\r\n")
        browser_rules(self.home, "apply", browser_rules(self.home, "inspect")["revision"])
        info = protection(self.home, "encoding", "inspect")
        self.assertNotIn("keep", str(info))
        protection(self.home, "encoding", "apply", info["revision"])
        browser_rules(self.home, "undo", browser_rules(self.home, "inspect")["revision"])
        self.assertIn("UTF-8", path.read_text("utf8"))
        undo = protection(self.home, "encoding", "inspect")
        protection(self.home, "encoding", "undo", undo["revision"])
        self.assertEqual(path.read_bytes(), b"keep\r\n")

    def test_mcp_only_toggles_one_optional_service_and_preserves_comments(self):
        raw = (b'[mcp_servers."demo"]\r\nenabled = true  # optional\r\nenv={KEY="PRIVATE"}\r\n'
               b'[mcp_servers.required]\r\nrequired = true\r\n[mcp_servers.other]\r\ncommand = "local"\r\n'
               b'[mcp_servers.user]\r\nenabled=false\r\n')
        self.cfg.write_bytes(raw)
        initial = protection(self.home, "mcp", "inspect")
        self.assertNotIn("PRIVATE", str(initial))
        self.assertEqual([item["name"] for item in initial["items"]], ["demo", "other"])
        for item in initial["items"]:
            current = protection(self.home, "mcp", "inspect")
            after = protection(self.home, "mcp", "apply", current["revision"], item["selection"])
            self.assertNotIn("error", after)
            actual = tomllib.loads(self.cfg.read_text("utf8"))["mcp_servers"]
            self.assertFalse(actual[item["name"]]["enabled"])
            self.assertIn("# optional", self.cfg.read_text("utf8"))
            self.assertIn("error", protection(self.home, "mcp", "undo", current["revision"], item["selection"]))
            protection(self.home, "mcp", "undo", after["revision"], item["selection"])
            self.assertEqual(self.cfg.read_bytes(), raw)

    def test_mcp_does_not_rewrite_unsupported_layouts_or_accept_new_targets(self):
        raw = b'mcp_servers = { demo = {command="x"} }'
        self.cfg.write_bytes(raw)
        info = protection(self.home, "mcp", "inspect")
        self.assertFalse(info["items"])
        self.assertIn("error", protection(self.home, "mcp", "apply", info["revision"], "fake"))
        self.assertEqual(self.cfg.read_bytes(), raw)

    def test_hooks_keep_existing_entries_and_edited_definitions(self):
        base = {"hooks":{"PostCompact":[{"hooks":[{"type":"command","command":"private"}]}]}}
        self.hooks.write_text(json.dumps(base))
        before = protection(self.home, "compact", "inspect")
        self.assertNotIn("private", str(before))
        after = protection(self.home, "compact", "apply", before["revision"])
        self.assertEqual(after["state"], "installed")
        self.assertIn("error", protection(self.home, "compact", "apply", before["revision"]))
        data = json.loads(self.hooks.read_bytes())
        self.assertEqual(data["hooks"]["PostCompact"][1]["matcher"], "^auto$")
        protection(self.home, "compact", "undo", after["revision"])
        self.assertEqual(json.loads(self.hooks.read_bytes()), base)
        data["hooks"]["PostCompact"][1]["hooks"][0]["command"] = "keep"
        self.hooks.write_text(json.dumps(data))
        self.assertIn("error", protection(self.home, "compact", "inspect"))

    def test_new_hook_and_undo_creates_no_unrelated_files(self):
        info = protection(self.home, "compact", "inspect")
        self.assertFalse(self.hooks.exists())
        after = protection(self.home, "compact", "apply", info["revision"])
        protection(self.home, "compact", "undo", after["revision"])
        self.assertFalse(self.hooks.exists())

    def test_duplicate_keys_and_changed_configuration_are_rejected(self):
        self.hooks.write_text('{"hooks": {}, "hooks":{}}')
        self.assertIn("error", protection(self.home, "compact", "inspect"))
        self.cfg.write_text('[mcp_servers.demo]\ncommand="first"')
        original = protection(self.home, "mcp", "inspect")
        self.cfg.write_text('[mcp_servers.demo]\ncommand="second"')
        changed = protection(self.home, "mcp", "apply", original["revision"], original["items"][0]["selection"])
        self.assertIn("error", changed)
        self.assertIn("second", self.cfg.read_text())

    def test_browser_guard_checks_before_explicit_browser_launch_only(self):
        event = {"hook_event_name":"PreToolUse", "tool_name":"Bash", "tool_input":{"command":"git status"}}
        check = Mock(return_value={"state":"local","failures":1,"locked":False})
        self.assertEqual(hook_result("browser", event, self.home, check), {})
        check.assert_not_called()
        for cmd in ("npx playwright test", "chrome.exe --headless --user-data-dir=x",
                    "python -c \"playwright.chromium.launch()\""):
            event["tool_input"]["command"] = cmd
            self.assertEqual(hook_result("browser", event, self.home, check)["hookSpecificOutput"]["permissionDecision"], "deny")
        check.return_value = {"state":"unknown"}
        self.assertIn("hookSpecificOutput", hook_result("browser", event, self.home, check))
        check.return_value = {"state":"local","failures":0,"locked":False}
        self.assertEqual(hook_result("browser", event, self.home, check), {})
        self.assertFalse(list(self.home.iterdir()))

    def test_automatic_compaction_limited_by_turn_and_time(self):
        event = dict(hook_event_name="PostCompact", trigger="auto", session_id="private", turn_id="turn")
        run = lambda now, **changes: hook_result("compact", dict(event, **changes), self.home, now=now)
        self.assertEqual(run(0), {})
        self.assertEqual(run(620), {})
        self.assertEqual(run(625, trigger="manual"), {})
        self.assertEqual(run(630, turn_id="other"), {})
        self.assertEqual(run(640), {})
        self.assertFalse(run(650)["continue"])
        self.assertEqual(run(655), {})
        for path in self.home.iterdir():
            self.assertNotIn(b"private", path.read_bytes())

    def test_entry_point_receives_piped_json_without_opening_the_desktop(self):
        env = dict(os.environ, CODEX_HOME=str(self.home), LOCALAPPDATA=str(self.home),
                   HOME=str(self.home), XDG_DATA_HOME=str(self.home))
        data = dict(hook_event_name="PostCompact", trigger="auto", session_id="abc", turn_id="def")
        for _ in range(3):
            result = subprocess.run([sys.executable, "-B", "tokki.py", "--detective-compact"],
                                    input=json.dumps(data).encode(), capture_output=True, timeout=8, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)["continue"])
