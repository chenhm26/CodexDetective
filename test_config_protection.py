import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config_protection import ConfigProtection, LIMIT, analyse


class ConfigTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "codex"
        self.home.mkdir()
        self.profile = base / "profile"
        self.path = self.home / "config.toml"
        self.now = 1800000000
        self.running = False
        self.service = self.create()
        self.good = b'[env]\nTOKEN="never-display-this"\n'
        self.write(self.good)

    def create(self):
        return ConfigProtection(self.home, self.profile, clock=lambda: self.now, running=lambda: self.running)

    def write(self, data, age=60):
        self.path.write_bytes(data)
        os.utime(self.path, (self.now - age,) * 2)

    def change(self, operation, status, **fields):
        return self.service.run(operation, status["revision"], **fields)

    def protect(self):
        status = self.change("enable", self.service.run("inspect"))
        self.assertTrue(status["enabled"])
        return status

    def test_default_diagnosis_never_writes_or_discloses_keys_values_or_paths(self):
        self.assertIsNone(self.service.poll())
        for data, state in ((None, "missing"), (b"", "empty"), (b"# blank", "empty"),
                            (b"\0" * 40, "invalid"), (b'\xff', "invalid"),
                            (b'x="a"\nnever-display-this = "\\P"', "invalid"), (self.good, "valid")):
            with self.subTest(state=state):
                if data is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.write(data)
                status = self.service.run("inspect")
                self.assertEqual(status["state"], state)
                text = json.dumps(status)
                self.assertNotIn("never-display", text)
                self.assertNotIn("TOKEN", text)
                self.assertNotIn(str(self.home), text)
        self.assertFalse(self.profile.exists())
        self.assertIn("第 2 行", analyse(b'x="a"\nkey="\\P"')["message"])

    def test_backup_is_opt_in_encrypted_deduplicated_and_scoped_to_this_home(self):
        outside = self.home / "auth.json"
        outside.write_bytes(b"secret-login")
        with patch.object(Path, "read_text", side_effect=AssertionError("No credentials")):
            status = self.protect()
            self.assertEqual(len(status["versions"]), 1)
            status = self.create().poll()
            self.assertEqual(len(status["versions"]), 1)
        for path in self.profile.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"never-display-this", path.read_bytes())
                self.assertNotIn(b"secret-login", path.read_bytes())
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o077, 0)
        other = self.home.parent / "other"
        other.mkdir()
        self.assertIn("error", ConfigProtection(other, self.profile).run("inspect"))
        self.assertEqual(outside.read_bytes(), b"secret-login")

    def test_automatic_backups_require_a_settled_parse_and_keep_three_different_versions(self):
        self.write(self.good, age=1)
        self.assertEqual(self.protect()["versions"], [])
        self.now += 40
        self.assertEqual(len(self.service.poll()["versions"]), 1)
        for data in (b"\x00", b"", b"malformed"):
            self.write(data)
            self.assertEqual(len(self.service.poll()["versions"]), 1)
        for i in range(1, 5):
            self.now += 60
            self.write(f'x={i}'.encode())
            result = self.service.poll()
        self.assertEqual(len(result["versions"]), 3)
        self.assertTrue(result["versions"][0]["same"])
        self.assertEqual(result["versions"][1]["changes"]["changed"], 1)
        disabled = self.change("disable", result)
        self.assertFalse(disabled["enabled"])
        self.assertIsNone(self.create().poll())
        self.assertEqual(len(self.create().run("inspect")["versions"]), 3)

    def test_corrupted_file_is_preserved_for_exact_undo_and_user_edits_block_undo(self):
        saved = self.protect()["versions"][0]["id"]
        corrupt = b"broken = \0never-display-this"
        self.write(corrupt)
        preview = self.service.run("inspect")
        self.assertEqual(preview["state"], "invalid")
        done = self.change("restore", preview, selection=saved)
        self.assertEqual(self.path.read_bytes(), self.good)
        self.assertTrue(done["undo"])
        self.assertNotIn("never-display", str(done))
        self.service = self.create()
        undone = self.change("undo", self.service.run("inspect"))
        self.assertEqual(self.path.read_bytes(), corrupt)
        self.assertFalse(undone["undo"])
        done = self.change("restore", undone, selection=saved)
        self.write(b"edited=true")
        self.assertIn("error", self.change("undo", done))
        self.assertFalse(self.service.run("inspect")["undo"])
        self.assertEqual(self.path.read_bytes(), b"edited=true")

    def test_stale_preview_running_process_and_invalid_selection_never_write(self):
        saved = self.protect()["versions"][0]["id"]
        self.write(b"[bad")
        preview = self.service.run("inspect")
        self.running = True
        self.assertIn("退出", self.change("restore", preview, selection=saved)["error"])
        self.running = False
        self.assertIn("error", self.change("restore", preview, selection="../auth.json"))
        self.assertEqual(self.path.read_bytes(), b"[bad")
        self.write(b"changed = true")
        self.assertIn("error", self.change("restore", preview, selection=saved))
        self.assertEqual(self.path.read_bytes(), b"changed = true")

    def test_missing_file_restore_can_be_explicitly_undone(self):
        saved = self.protect()["versions"][0]["id"]
        self.path.unlink()
        done = self.change("restore", self.service.run("inspect"), selection=saved)
        self.assertEqual(self.path.read_bytes(), self.good)
        self.change("undo", done)
        self.assertFalse(self.path.exists())

    def test_failed_first_restore_never_authorizes_undo_of_a_later_manual_repair(self):
        saved = self.protect()["versions"][0]["id"]
        self.path.unlink()
        with patch("config_protection.replace_config", side_effect=OSError):
            result = self.change("restore", self.service.run("inspect"), selection=saved)
        self.assertIn("error", result)
        self.write(self.good)
        self.service = self.create()
        status = self.service.run("inspect")
        self.assertFalse(status["undo"])
        self.assertIn("error", self.change("undo", status))
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_identical_replacement_even_with_same_mtime_invalidates_undo(self):
        saved = self.protect()["versions"][0]["id"]
        self.path.unlink()
        restored = self.change("restore", self.service.run("inspect"), selection=saved)
        stamp = self.path.stat().st_mtime_ns
        newer = self.home / "editor.tmp"
        newer.write_bytes(self.good)
        os.utime(newer, ns=(stamp, stamp))
        newer.replace(self.path)
        self.service = self.create()
        self.assertIn("error", self.change("undo", restored))
        self.assertFalse(self.service.run("inspect")["undo"])
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_identical_resave_forbids_reverting_to_an_invalid_config(self):
        saved = self.protect()["versions"][0]["id"]
        self.write(b"broken [")
        restored = self.change("restore", self.service.run("inspect"), selection=saved)
        self.assertTrue(restored["undo"])
        self.write(self.good, age=100)
        self.assertFalse(self.create().run("inspect")["undo"])

    def test_interrupted_restore_has_a_safety_copy_but_no_committed_undo(self):
        saved = self.protect()["versions"][0]["id"]
        self.write(b"[broken")
        before = self.service.run("inspect")
        save = self.service.save
        def interruption(data, expected):
            if self.path.read_bytes() == self.good:
                raise OSError("simulated interruption")
            return save(data, expected)
        with patch.object(self.service, "save", side_effect=interruption):
            result = self.change("restore", before, selection=saved)
        self.assertIn("error", result)
        self.assertEqual(self.path.read_bytes(), self.good)
        self.assertFalse(self.create().run("inspect")["undo"])
        self.assertIsNotNone(self.create().vault()[1]["undo"]["raw"])

    def test_legacy_content_only_undo_is_not_applied_to_a_new_file(self):
        from config_protection import fingerprint
        self.protect()
        stored, data = self.service.vault()
        data["undo"] = dict(expected=fingerprint(self.good), raw=None, at=self.now)
        self.service.save(data, stored)
        state = self.create().run("inspect")
        self.assertFalse(state["undo"])
        self.assertTrue(state["versions"][0]["same"])

    def test_partial_or_unsafe_backup_cannot_replace_a_config(self):
        self.protect()
        data = self.service.file.read_bytes()
        self.service.file.write_bytes(data[:-5])
        self.assertIn("error", self.service.run("inspect"))
        self.assertEqual(self.path.read_bytes(), self.good)
        self.assertEqual(self.service.file.read_bytes(), data[:-5])

    def test_unreadable_target_can_stop_without_reading_it_again_or_losing_versions(self):
        for cause in ("oversize", "hardlink", "denied"):
            with self.subTest(cause=cause):
                self.write(self.good)
                enabled = self.protect()
                before = enabled["versions"]
                if cause == "oversize":
                    self.write(b"#" * (LIMIT + 1))
                if cause == "hardlink":
                    os.link(self.path, self.home / "alias")
                original = Path.open
                def guarded_open(path, *args, **kwargs):
                    if path == self.path:
                        if cause == "denied":
                            raise PermissionError
                        raise AssertionError("unsafe read")
                    return original(path, *args, **kwargs)
                with patch.object(Path, "open", guarded_open):
                    status = self.service.poll()
                    self.assertEqual(status["state"], "unavailable")
                    self.assertEqual(status, self.service.run("inspect"))
                    self.assertTrue(status["enabled"])
                    self.assertNotIn("versions", status)
                    self.assertIn("error", self.change("restore", status, selection=before[0]["id"]))
                    with patch.object(Path, "lstat", self.reject_target_stat()):
                        stopped = self.change("disable", status)
                    self.assertFalse(stopped["enabled"])
                (self.home / "alias").unlink(missing_ok=True)
                self.write(b"modified=true")
                self.service = self.create()
                self.assertIsNone(self.service.poll())
                state = self.service.run("inspect")
                self.assertEqual([v["id"] for v in state["versions"]], [v["id"] for v in before])

    def reject_target_stat(self):
        original = Path.lstat
        def checked(path):
            if path == self.path:
                raise AssertionError("stopping must not inspect config.toml")
            return original(path)
        return checked

    def test_stop_only_confirmation_cannot_write_config_or_disable_a_later_backup(self):
        enabled = self.protect()
        self.write(b"#" * (LIMIT + 1))
        stop = self.service.run("inspect")
        self.write(b"current=true")
        for op in ("enable", "undo", "restore"):
            self.assertIn("error", self.change(op, stop, selection=enabled["versions"][0]["id"]))
        self.service.poll()
        self.assertIn("error", self.change("disable", stop))
        self.assertTrue(self.service.run("inspect")["enabled"])
        self.assertEqual(self.path.read_bytes(), b"current=true")

    def test_hard_link_oversize_and_symlink_do_not_enter_a_backup(self):
        os.link(self.path, self.home / "other-file")
        self.assertIn("error", self.service.run("inspect"))
        self.path.unlink()
        self.write(b"x" * (LIMIT + 1))
        self.assertIn("error", self.service.run("inspect"))
        if os.name != "nt":
            self.path.unlink()
            self.path.symlink_to(self.home / "other-file")
            self.assertIn("error", self.service.run("inspect"))

    def test_failed_second_restore_preserves_the_first_undo(self):
        first = self.protect()["versions"][0]["id"]
        self.write(b"other = true")
        other = self.service.poll()["versions"][0]["id"]
        self.write(b"[damaged")
        restored = self.change("restore", self.service.run("inspect"), selection=first)
        with patch("config_protection.replace_config", side_effect=OSError):
            self.assertIn("error", self.change("restore", restored, selection=other))
        status = self.service.run("inspect")
        self.assertTrue(status["undo"])
        self.change("undo", status)
        self.assertEqual(self.path.read_bytes(), b"[damaged")

    def test_failed_write_is_reported_and_preserves_original(self):
        saved = self.protect()["versions"][0]["id"]
        self.write(b"[bad")
        with patch("config_protection.replace_config", side_effect=OSError):
            self.assertIn("error", self.change("restore", self.service.run("inspect"), selection=saved))
        self.assertEqual(self.path.read_bytes(), b"[bad")
        self.assertEqual(len(self.service.run("inspect")["versions"]), 1)
