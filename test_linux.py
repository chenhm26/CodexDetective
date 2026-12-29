import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import tokki
from desktop_capture import capture_directory
from probe import desktop_cli


class LinuxDesktopTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sys, "platform", "linux"))
        self.enterContext(patch.dict(os.environ, XDG_DATA_HOME=str(self.home / "data")))

    def test_profile_respects_xdg_and_separates_case_sensitive_homes(self):
        profile = capture_directory(self.home / ".codex")
        self.assertEqual(profile.parent, self.home / "data/codex-detective")
        self.assertNotEqual(profile.name, capture_directory(self.home / ".Codex").name)
        with patch.dict(os.environ, XDG_DATA_HOME="relative"), patch("pathlib.Path.home", return_value=self.home):
            self.assertEqual(capture_directory(self.home).parent, self.home / ".local/share/codex-detective")

    def test_package_check_uses_no_windows_api_or_existing_user_data(self):
        def verify(home):
            self.assertEqual(Path(os.environ["HOME"]), home)
            self.assertTrue(capture_directory(home).is_relative_to(home))
        with patch.object(sys, "argv", ["codex-detective", "--check-package"]), \
             patch("tokki.ctypes.windll", create=True) as windows, patch("tokki.check_package", side_effect=verify) as check:
            self.assertEqual(tokki.main(), 0)
            check.assert_called_once()
            self.assertFalse(windows.mock_calls)
        self.assertEqual(os.environ["XDG_DATA_HOME"], str(self.home / "data"))

    def test_cli_requires_an_executable_from_an_absolute_path_entry(self):
        binary = self.home / "codex"
        binary.touch(mode=0o755)
        with patch("shutil.which", return_value=str(binary)) as find:
            self.assertEqual(desktop_cli(), binary)
            self.assertEqual(find.call_args.args[0], "codex")
        for result in (None, "./codex"):
            with patch("shutil.which", return_value=result), self.assertRaises(FileNotFoundError):
                desktop_cli()

    def test_only_own_document_receives_supported_linux_actions(self):
        from linux.host import message
        url = "http://127.0.0.1:44100/"
        raw = json.dumps(dict(id=1, action="update.deb"))
        self.assertEqual(message(url, url, raw, False)["action"], "update.deb")
        self.assertIsNone(message(url, url + "other", raw, False))
        self.assertIsNone(message(url, url, raw, True))
        for action in ("update.save", "update.zip", "update.dmg", "window.close", "capture.cancel"):
            self.assertIsNone(message(url, url, json.dumps(dict(id=2, action=action)), False))
        self.assertIsNone(message(url, url, json.dumps(dict(id=3, action="capture.start", confirm=True)), False))
        self.assertTrue(message(url, url, json.dumps(dict(id=4, action="compact", enabled=True)), True))

    @unittest.skipUnless(sys.platform == "linux", "GTK notification routing")
    def test_clicking_an_update_opens_download_choices_in_the_main_window(self):
        from linux.window import Window
        window = Mock()
        Window.open_notice(window, None, "default", "update")
        window.compact.assert_called_once_with(False)
        window.win.present.assert_called_once()
        window.send.assert_called_once_with({"showUpdate": True})
        Window.open_notice(window, None, "default", "done")
        window.send.assert_called_with({"showAlerts": True})

    def test_minimal_window_restores_size_opacity_and_pin(self):
        with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": Mock()}):
            from linux.window import Window
        window = Mock(normal=None, pinned=False)
        window.win.get_size.return_value = (1200, 800)
        window.win.is_maximized.return_value = False
        window.prefs.mini_settings = {"miniSize": "small", "miniPinned": False}
        window.prefs.mini_opacity = .6
        Window.compact(window, True)
        window.pin.assert_called_with(False)
        window.prefs.mini_settings["miniPinned"] = True
        Window.handle(window, {"action": "preferences", "value": window.prefs.mini_settings})
        window.pin.assert_called_with(True)
        window.win.resize.assert_called_with(184, 216)
        self.assertEqual(window.win.props.opacity, .6)
        Window.compact(window, False)
        window.win.resize.assert_called_with(1200, 800)
        self.assertEqual(window.win.props.opacity, 1)
        window.pin.assert_called_with(False)

    @unittest.skipUnless(os.name == "posix", "POSIX file locks")
    def test_double_launch_activates_the_same_window(self):
        from desktop_instance import instance
        path = self.home / "window.lock"
        with instance(self.home) as first:
            self.assertTrue(first)
            os.utime(path, (1, 1))
            with instance(self.home) as second:
                self.assertFalse(second)
            self.assertGreater(path.stat().st_mtime, 1)
        with instance(self.home) as third:
            self.assertTrue(third)
