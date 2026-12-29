import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop_capture import DesktopAliasUnavailable, capture_directory, capture_target, launch_desktop
from preview.remote_live import DesktopActivity
from probe import desktop_cli


class MacCodexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(patch("pathlib.Path.home", return_value=self.root))
        self.app = self.root / "Applications/ChatGPT.app"
        self.resources = self.app / "Contents/Resources"
        self.cli = self.resources / "codex-cli/CodexCLI.app/Contents/MacOS/codex"
        self.cli.parent.mkdir(parents=True)
        self.cli.touch(mode=0o755)
        self.helper = self.root / "helper with spaces/CodexSpeedCapture"
        self.helper.parent.mkdir()
        self.helper.touch(mode=0o755)
        self.enterContext(patch("desktop_capture.HELPER", self.helper))

    def test_mac_data_is_outside_the_bundle_and_separate_for_each_home(self):
        with patch.dict(os.environ, LOCALAPPDATA="Windows"):
            profile = capture_directory(self.root / ".codex")
            self.assertEqual(profile.parent, self.root / "Library/Application Support/CodexDetective")
            self.assertNotEqual(profile, capture_directory(self.root / ".Codex"))
            self.assertEqual(DesktopActivity().root, self.root / "Library/Logs/com.openai.codex")

    def test_registered_desktop_and_signed_bundled_cli_only(self):
        with patch("macos.codex.registered_app", return_value=self.app), patch("subprocess.run") as command:
            self.assertEqual(desktop_cli(), self.cli)
            verify = command.call_args.args[0]
            self.assertEqual(verify[0], "/usr/bin/codesign")
            self.assertIn("com.openai.codex", " ".join(verify))
            self.assertEqual(verify[-1], str(self.app))
            self.cli.unlink()
            with self.assertRaises(FileNotFoundError):
                desktop_cli()
            legacy = self.resources / "codex"
            legacy.touch(mode=0o755)
            self.assertEqual(capture_target(), (legacy, self.app))

    def test_unverified_app_never_starts(self):
        with patch("macos.codex.registered_app", return_value=self.app), patch(
                "subprocess.run", side_effect=subprocess.CalledProcessError(1, "codesign")) as command:
            with self.assertRaises(DesktopAliasUnavailable):
                launch_desktop(self.root)
            self.assertEqual(command.call_count, 1)

    def test_only_the_requested_launch_gets_the_capture_variables(self):
        with patch("macos.codex.registered_app", return_value=self.app), patch(
                "macos.codex.running", return_value=False), patch("subprocess.run") as command:
            launch_desktop(self.root)
            args = command.call_args.args[0]
            self.assertEqual(args[0], "/usr/bin/open")
            self.assertEqual(args[-1], str(self.app))
            self.assertNotIn("-n", args)
            self.assertIn("CODEX_CLI_PATH=" + str(self.helper), args)
            self.assertIn("CODEX_SPEED_CLI=" + str(self.cli), args)
            self.assertIn("CODEX_SPEED_STORE=" + str(capture_directory(self.root)), args)
            self.assertNotIn("CODEX_CLI_PATH", os.environ)

    def test_user_reopened_codex_during_preflight(self):
        with patch("macos.codex.registered_app", return_value=self.app), patch(
                "macos.codex.running", return_value=True), patch("subprocess.run") as command:
            with self.assertRaises(OSError):
                launch_desktop(self.root)
            self.assertEqual(command.call_count, 1)


class MacWindowTests(unittest.TestCase):
    url = "http://127.0.0.1:42107/"

    def test_minimal_window_restores_frame_opacity_and_level(self):
        framework = Mock(NSObject=object)
        with patch.dict(sys.modules, {name: framework for name in
                                      ("AppKit", "UserNotifications", "WebKit", "Foundation", "objc")}):
            from macos.window import Window
            framework.NSMaxX.return_value = 1280
        window = Mock(normal=None)
        window.win.frame.return_value.size.width = 184
        window.win.screen.return_value.visibleFrame.return_value.origin.y = 0
        window.prefs.mini_settings = {"miniSize": "small", "miniPinned": False}
        window.prefs.mini_opacity = .6
        Window.compact(window, True)
        window.pin.assert_called_with(False)
        window.prefs.mini_settings["miniPinned"] = True
        Window.handle(window, {"action": "preferences", "value": window.prefs.mini_settings})
        window.pin.assert_called_with(True)
        window.win.setContentSize_.assert_called_with((184, 216))
        window.win.setAlphaValue_.assert_called_with(.6)
        Window.compact(window, False)
        window.win.setFrame_display_.assert_called_with(window.win.frame.return_value, True)
        window.win.setAlphaValue_.assert_called_with(1)
        window.win.setLevel_.assert_called_with(window.win.level.return_value)

    @unittest.skipUnless(sys.platform == "darwin", "AppKit runtime")
    def test_native_callbacks_have_callable_completion_handlers(self):
        from macos.window import Delegate
        for method in (
            Delegate.webView_decidePolicyForNavigationAction_decisionHandler_,
            Delegate.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_,
            Delegate.userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_,
            Delegate.userNotificationCenter_willPresentNotification_withCompletionHandler_,
        ):
            self.assertIn("callable", method.__metadata__()["arguments"][-1])

    @unittest.skipUnless(sys.platform == "darwin", "Mac file locks")
    def test_second_launch_signals_the_owner_without_starting_another_server(self):
        from desktop_instance import instance
        with tempfile.TemporaryDirectory() as root:
            profile = Path(root)
            with instance(profile) as primary:
                self.assertTrue(primary)
                path = profile / "window.lock"
                os.utime(path, (100, 100))
                with instance(profile) as duplicate:
                    self.assertFalse(duplicate)
                self.assertGreater(path.stat().st_mtime, 100)
            with instance(profile) as fresh:
                self.assertTrue(fresh)

    def test_mac_selfcheck_never_calls_windows_or_uses_real_home(self):
        import tokki
        old_home = os.environ.get("HOME")

        def check(home):
            self.assertEqual(Path(os.environ["HOME"]), home)
            self.assertTrue(capture_directory(home).is_relative_to(home))
            self.assertTrue(DesktopActivity().root.is_relative_to(home))

        with patch.object(sys, "platform", "darwin"), patch.object(sys, "argv", ["app", "--check-package"]), \
             patch("pathlib.Path.home", side_effect=lambda: Path(os.environ["HOME"])), \
             patch("tokki.ctypes.windll", create=True) as windows, patch("tokki.check_package", side_effect=check) as call:
            self.assertEqual(tokki.main(), 0)
            call.assert_called_once()
            self.assertFalse(windows.mock_calls)
        self.assertEqual(os.environ.get("HOME"), old_home)

    def test_only_the_exact_top_document_can_call_the_mac_host(self):
        from macos.host import message
        pin = json.dumps(dict(id=1, action="pin", enabled=True))
        self.assertTrue(message(self.url, self.url, True, pin, False))
        for source, main in [(self.url+"other", True), (self.url, False), (None, True)]:
            self.assertIsNone(message(self.url, source, main, pin, False))
        for action in ["update.check", "update.dmg"]:
            payload = json.dumps(dict(id=1, action=action))
            self.assertIsNotNone(message(self.url, self.url, True, payload, False))
            self.assertIsNone(message(self.url, self.url, True, payload, True))
        for action in ["window.close", "update.save", "update.zip", "update.deb", "unknown"]:
            payload = json.dumps(dict(id=1, action=action))
            self.assertIsNone(message(self.url, self.url, True, payload, False))

    def test_check_mode_cannot_launch_codex_or_open_a_file_picker(self):
        from macos.host import message
        for action, fields in [("capture.start", {"confirm": True}), ("import", {}),
                               ("probe", dict(confirm=True, key="f"*16, model="demo"))]:
            payload = json.dumps(dict(id=1, action=action, **fields))
            self.assertIsNone(message(self.url, self.url, True, payload, True))
            self.assertIsNotNone(message(self.url, self.url, True, payload, False))

    def test_only_our_report_blobs_can_be_downloaded(self):
        from macos.host import navigation
        blob = "blob:" + self.url + "a1"
        self.assertEqual(navigation(self.url, self.url, True, False, False), "allow")
        self.assertEqual(navigation(self.url, blob, True, True, False), "download")
        for target in ["https://example.com", "file:///tmp/a", "blob:"+self.url.replace("42107","9")+"x"]:
            self.assertEqual(navigation(self.url, target, True, True, False), "cancel")
        link = "https://developers.openai.com/api/docs/pricing/"
        self.assertEqual(navigation(self.url, link, True, False, True), "external")
        self.assertEqual(navigation(self.url, link, True, False, False), "cancel")
        self.assertEqual(navigation(self.url, self.url, False, False, False), "cancel")

    def test_appearance_round_trips_only_known_modes(self):
        from monitor_settings import valid_preferences
        value = dict(pins=[], density="auto", low=5, stall=1, muteUntil=0, system=False, disabled=[])
        self.assertTrue(valid_preferences(dict(value, appearance="dark")))
        self.assertFalse(valid_preferences(dict(value, appearance="other")))
