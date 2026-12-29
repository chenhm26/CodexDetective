"""Browser protection must change only the confirmed Codex guidance file."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from browser_rules import browser_rules
from desktop_actions import DesktopActions, parse_request


class BrowserRulesTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.home / "AGENTS.md"
        self.override = self.home / "AGENTS.override.md"

    def check(self):
        return browser_rules(self.home, "inspect")

    def test_preview_does_not_write_and_undo_restores_an_absent_file(self):
        before = self.check()
        self.assertEqual(before["state"], "available")
        self.assertTrue(before["create"])
        self.assertFalse(self.base.exists())
        added = browser_rules(self.home, "apply", before["revision"])
        self.assertIn(before["rule"], self.base.read_text("utf-8"))
        self.assertEqual(added["state"], "installed")
        self.assertEqual(added, self.check())
        browser_rules(self.home, "undo", added["revision"])
        self.assertFalse(self.base.exists())

    def test_only_the_active_global_file_changes_and_existing_bytes_survive_undo(self):
        self.base.write_bytes(b"base")
        for original in (b"\xef\xbb\xbf# private\r\nwork", b"private\n", b"private"):
            self.override.write_bytes(original)
            before = self.check()
            self.assertEqual(before["file"], "AGENTS.override.md")
            self.assertNotIn("private", json.dumps(before))
            added = browser_rules(self.home, "apply", before["revision"])
            self.assertTrue(self.override.read_bytes().startswith(original))
            self.assertEqual(self.base.read_bytes(), b"base")
            self.assertIn("error", browser_rules(self.home, "apply", added["revision"]))
            self.override.write_bytes(self.override.read_bytes() + b"\n# more rules\n")
            browser_rules(self.home, "undo", self.check()["revision"])
            self.assertEqual(self.override.read_bytes(), original + b"\n# more rules\n")

    def test_blank_override_does_not_mask_an_existing_or_empty_base(self):
        self.override.write_bytes(b"\r\n ")
        self.base.touch()
        before = self.check()
        self.assertEqual(before["file"], "AGENTS.md")
        added = browser_rules(self.home, "apply", before["revision"])
        browser_rules(self.home, "undo", added["revision"])
        self.assertEqual(self.base.read_bytes(), b"")
        self.assertEqual(self.override.read_bytes(), b"\r\n ")

    def test_existing_manual_protection_is_neither_duplicated_nor_removable(self):
        manual = ("## Windows 浏览器自动化与账户保护\n使用 Chromium Headless Shell。\n"
                  "在启动前核对锁定状态及密码验证失败计数，异常时禁止自动重试。")
        self.base.write_text(manual, encoding="utf-8")
        self.assertEqual(self.check()["state"], "existing")
        for op in ("apply", "undo"):
            self.assertIn("error", browser_rules(self.home, op, self.check()["revision"]))
        self.assertEqual(self.base.read_text("utf-8"), manual)

    def test_changes_since_preview_including_an_override_require_another_confirmation(self):
        self.base.write_text("old")
        before = self.check()
        self.base.write_text("new")
        self.assertIn("error", browser_rules(self.home, "apply", before["revision"]))
        before = self.check()
        self.override.write_text("new")
        self.assertIn("error", browser_rules(self.home, "apply", before["revision"]))
        self.assertEqual(self.base.read_text(), "new")
        self.assertEqual(self.override.read_text(), "new")

    def test_manually_edited_protection_is_never_overwritten_or_removed(self):
        installed = browser_rules(self.home, "apply", self.check()["revision"])
        edited = self.base.read_bytes().replace(b"Headless", b"Edited")
        self.base.write_bytes(edited)
        self.assertIn("error", browser_rules(self.home, "undo", installed["revision"]))
        self.assertEqual(self.check()["state"], "blocked")
        self.assertEqual(self.base.read_bytes(), edited)

    def test_when_a_new_file_later_has_user_rules_undo_removes_only_our_block(self):
        browser_rules(self.home, "apply", self.check()["revision"])
        other = "# 我的规则\n".encode()
        self.base.write_bytes(self.base.read_bytes() + other)
        preview = self.check()
        self.assertFalse(preview["delete"])
        self.assertEqual(browser_rules(self.home, "undo", preview["revision"])["state"], "available")
        self.assertEqual(self.base.read_bytes(), other)

    def test_unsafe_file_types_encodings_and_size_are_left_alone(self):
        for payload in (b"\xff", b"\0z", b"A" * 32768):
            self.base.write_bytes(payload)
            self.assertEqual(self.check()["state"], "blocked")
            self.assertEqual(self.base.read_bytes(), payload)
        self.base.write_bytes(b"original")
        os.link(self.base, self.home / "shared")
        self.assertEqual(self.check()["state"], "blocked")
        self.override.mkdir()
        self.assertEqual(self.check()["state"], "blocked")

    def test_failed_replacement_keeps_original_and_cleans_temporary_file(self):
        self.base.write_bytes(b"private")
        with patch("browser_rules._replace", side_effect=PermissionError("private")):
            result = browser_rules(self.home, "apply", self.check()["revision"])
        self.assertIn("error", result)
        self.assertNotIn("private", str(result))
        self.assertEqual(self.base.read_bytes(), b"private")
        self.assertEqual(list(self.home.iterdir()), [self.base])

    def test_only_explicit_confirmed_windows_bridge_actions_write_a_fixed_rule(self):
        from macos.host import message as mac
        from linux.host import message as linux
        url = "http://127.0.0.1:12345/"
        request = dict(id=9, action="window.rules.apply", confirm=True, revision=self.check()["revision"])
        raw = json.dumps(request)
        self.assertIsNone(parse_request(url, url+"other", raw))
        self.assertIsNone(mac(url, url, True, raw, False))
        self.assertIsNone(linux(url, url, raw, False))
        for change in [dict(path="x"), dict(rule="x"), dict(confirm=1), dict(confirm=False),
                       dict(revision=None), dict(revision="x"), dict(action="window.rules.other")]:
            self.assertIsNone(parse_request(url, url, json.dumps(dict(request, **change))))
        self.assertEqual(request, parse_request(url, url, raw))
        server, send = Mock(), Mock()
        server.monitor.home = self.home
        actions = DesktopActions(server, send, Mock(), Mock())
        self.addCleanup(actions.close)
        for cmd in [dict(id=8, action="window.rules.inspect"), request,
                    dict(request, action="window.rules.undo")]:
            if cmd["action"].endswith("undo"):
                cmd["revision"] = self.check()["revision"]
            actions.request(parse_request(url, url, json.dumps(cmd)))
            actions.job[1].result(timeout=3)
            actions.tick(0)
            send.assert_called_with({"id": cmd["id"], "result": self.check()})
            self.assertEqual(self.base.exists(), cmd is request)
