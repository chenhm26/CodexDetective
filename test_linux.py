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

    def test_confirmed_restart_releases_the_server_and_instance_before_relaunch(self):
        window = Mock()
        def confirm(title, profile, host, check):
            host.restart_after_update = True
        def verify_exit(*args):
            serving.return_value.__exit__.assert_called_once()
            instance.return_value.__exit__.assert_called_once()
        window.show.side_effect = confirm
        with patch.dict(sys.modules, {"linux.window": window}), patch("tokki.desktop_server") as serving, \
             patch("desktop_instance.instance") as instance, patch("tokki.os.execve", side_effect=verify_exit) as restart:
            tokki.run(self.home)
            restart.assert_called_once()
            self.assertEqual(restart.call_args.args[:2], ("/usr/bin/codex-detective", ["/usr/bin/codex-detective"]))

    def test_only_own_document_receives_supported_linux_actions(self):
        from linux.host import message
        url = "http://127.0.0.1:44100/"
        raw = json.dumps(dict(id=1, action="update.restart", confirm=True))
        self.assertEqual(message(url, url, raw, False)["action"], "update.restart")
        self.assertIsNone(message(url, url + "other", raw, False))
        self.assertIsNone(message(url, url, raw, True))
        for action in ("update.save", "update.zip", "update.dmg", "update.deb", "window.close", "capture.cancel"):
            self.assertIsNone(message(url, url, json.dumps(dict(id=2, action=action)), False))
        self.assertIsNone(message(url, url, json.dumps(dict(id=3, action="capture.start", confirm=True)), False))
        self.assertTrue(message(url, url, json.dumps(dict(id=4, action="compact", enabled=True)), True))

    @unittest.skipUnless(sys.platform == "linux", "GTK notification routing")
    def test_clicking_an_update_opens_restart_confirmation_in_the_main_window(self):
        from linux.window import Window
        window = Mock()
        Window.open_notice(window, None, "default", "update")
        window.compact.assert_called_once_with(False)
        window.win.present.assert_called_once()
        window.send.assert_called_once_with({"showUpdate": True})
        Window.open_notice(window, None, "default", "done")
        window.send.assert_called_with({"showAlerts": True})

    def mock_window(self, style):
        with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": Mock()}):
            from linux.window import Window
        window = Mock(normal=None, pinned=False, mini_position=None)
        window.win.get_position.return_value = (20, 32)
        monitor = window.win.get_display.return_value.get_monitor_at_point.return_value
        monitor.get_workarea.return_value = Mock(x=0, y=25, width=1600, height=975)
        window.win.get_size.return_value = (1200, 800)
        window.win.is_maximized.return_value = False
        window.prefs.mini_settings = {"miniSize": style, "miniPinned": False}
        window.prefs.mini_opacity = .6
        return Window, window

    def test_cloud_fits_the_whole_character_and_returns_to_the_main_size(self):
        Window, window = self.mock_window("cloud")
        Window.compact(window, True)
        window.win.set_size_request.assert_called_with(288, 192)
        window.win.resize.assert_called_with(342, 228)
        window.prefs.save.side_effect = lambda value: window.prefs.mini_settings.update(value)
        Window.handle(window, {"action": "preferences", "value": {"miniSize": "tech"}})
        window.win.set_size_request.assert_called_with(240, 104)
        window.win.resize.assert_called_with(280, 116)
        Window.handle(window, {"action": "preferences", "value": {"miniSize": "dial"}})
        window.win.set_size_request.assert_called_with(200, 190)
        window.win.resize.assert_called_with(224, 212)
        Window.handle(window, {"action": "preferences", "value": {"miniSize": "small"}})
        window.win.resize.assert_called_with(184, 216)
        Window.compact(window, False)
        window.win.resize.assert_called_with(1200, 800)

    def test_minimal_window_restores_size_opacity_and_pin(self):
        Window, window = self.mock_window("small")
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

    def test_main_and_mini_restore_their_own_positions(self):
        Window, window = self.mock_window("standard")
        window.win.get_position.return_value = (45, 60)
        Window.compact(window, True)
        window.win.move.assert_not_called()
        window.win.get_position.return_value = (800, 340)
        Window.compact(window, False)
        window.win.move.assert_called_with(45, 60)
        window.win.get_position.return_value = (15, 80)
        Window.compact(window, True)
        window.win.move.assert_called_with(800, 340)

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
