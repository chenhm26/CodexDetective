import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_capture import capture_environment, launch_desktop
from model_audit import Call, Reports


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder / "123-1.jsonl"
        self.reports = Reports()
        self.call = Call(1, "turn", "resp_123", "requested", "requested", "high", 10, 2.0)

    def record(self, response="resp_123", model="returned", protocol="WS"):
        info = {"sha256": hashlib.sha256(response.encode()).hexdigest(), "protocol": protocol}
        if model:
            info["model"] = model
        return (json.dumps(info) + "\n").encode()

    def read(self):
        self.reports.read_capture(self.folder, time.time())
        return self.reports.compare(self.call)

    def test_different_response_id_never_fills_a_missing_model(self):
        self.file.write_bytes(self.record("resp_unrelated"))
        self.assertEqual(self.read().status, "未知")

    def test_partial_write_followed_by_automatic_match(self):
        line = self.record()
        self.file.write_bytes(line[:-3])
        self.assertEqual(self.read().status, "未知")
        with self.file.open("ab") as stream:
            stream.write(line[-3:])
        result = self.read()
        self.assertEqual((result.reported, result.status, result.source),
                         ("returned", "名称不同", "WS response.model"))
        self.assertEqual(self.read(), result)

    def test_matching_response_missing_its_model_is_distinct_from_no_capture(self):
        self.file.write_bytes(self.record(model=None))
        self.assertEqual(self.read().status, "未返回模型")
        with self.file.open("ab") as file:
            file.write(self.record(model="requested", protocol="SSE"))
        self.assertEqual(self.read().status, "同名")

    def test_differing_fields_across_files_are_visible(self):
        self.file.write_bytes(self.record(model="requested"))
        (self.folder / "123-2.jsonl").write_bytes(self.record(model="other"))
        self.assertEqual(self.read().status, "回报有差异")

    def test_stale_process_marker_is_not_live(self):
        active = self.file.with_suffix(".active")
        active.touch()
        stamp = active.stat().st_mtime
        for age, live in ((-1, False), (0, True), (17.99, True), (18, False)):
            with self.subTest(age=age):
                self.reports.read_capture(self.folder, stamp + age)
                self.assertEqual(self.reports.active, live)

    def test_launch_only_sets_child_variables_and_preserves_inherited_proxy(self):
        env = {"HTTPS_PROXY": "http://localhost:5555", "RUST_LOG": "warn"}
        result = capture_environment(self.folder / "codex.exe", self.folder, env)
        self.assertEqual(result["HTTPS_PROXY"], env["HTTPS_PROXY"])
        self.assertEqual(result["RUST_LOG"], "warn")
        self.assertNotIn("CODEX_CLI_PATH", env)
        self.assertIn("CodexSpeedCapture.exe", result["CODEX_CLI_PATH"])

    def test_existing_proxy_script_only_supplies_literal_values(self):
        script = self.folder / "launch-codex-with-proxy.ps1"
        script.write_text('$proxy = "http://127.0.0.1:1234"\n$noProxy = "localhost"\nthrow "unused"')
        result = capture_environment(self.folder / "codex.exe", self.folder, {})
        self.assertEqual(result["HTTPS_PROXY"], "http://127.0.0.1:1234")
        self.assertEqual(result["NO_PROXY"], "localhost")


class DesktopLaunchTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = self.folder / "official app" / "app"
        self.cli = self.app / "resources" / "codex.exe"
        self.cli.parent.mkdir(parents=True)
        self.cli.touch()
        (self.app / "ChatGPT.exe").touch()
        self.helper = self.folder / "CodexSpeedCapture.exe"
        self.helper.touch()
        self.family = "OpenAI.Codex_testpublish01"
        self.alias = self.folder / "Microsoft" / "WindowsApps" / self.family / "chatgpt-desktop.exe"
        self.alias.parent.mkdir(parents=True)
        self.manifest = self.app.parent / "AppxManifest.xml"
        self.manifest.write_text("""<Package xmlns="urn:ms" xmlns:d="urn:desktop"><Applications>
          <Application Id="Other"><Extensions><d:Extension Category="windows.appExecutionAlias">
            <d:AppExecutionAlias><d:ExecutionAlias Alias="other.exe"/></d:AppExecutionAlias>
          </d:Extension></Extensions></Application>
          <Application Id="App" Executable="app/ChatGPT.exe"><Extensions>
            <d:Extension Category="windows.appExecutionAlias"><d:AppExecutionAlias>
              <d:ExecutionAlias Alias="chatgpt-desktop.exe"/>
            </d:AppExecutionAlias></d:Extension>
          </Extensions></Application>
        </Applications></Package>""", encoding="utf8")
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.folder)))
        self.enterContext(patch("desktop_capture.HELPER", self.helper))
        self.start = self.enterContext(patch("desktop_capture.subprocess.Popen"))
        self.query = self.enterContext(patch("probe.subprocess.run"))
        self.query.return_value.returncode = 0
        self.query.return_value.stdout = (str(self.app.parent) + "\r\n" + self.family + "\r\n").encode()

    def test_launch_uses_packaged_desktop_without_terminating_existing_processes(self):
        with patch("desktop_capture.is_app_alias", return_value=True) as check:
            launch_desktop(self.folder)
        check.assert_called_once_with(self.alias)
        self.start.assert_called_once()
        self.assertEqual(self.start.call_args.kwargs.get("executable"), str(self.alias))
        self.assertEqual(self.start.call_args.kwargs["env"]["CODEX_SPEED_CLI"], str(self.cli))
        self.assertEqual(self.start.call_args.kwargs["env"]["CODEX_CLI_PATH"], str(self.helper))
        self.assertFalse(self.start.call_args.kwargs.get("shell", False))

    def test_capture_and_windows_notification_share_the_same_desktop_program_name(self):
        with patch("desktop_capture.is_app_alias", return_value=True):
            launch_desktop(self.folder)
        # Windows starts notification clicks with the installed program as argv[0].
        # The alias as argv[0] gives Electron a separate single-instance directory.
        self.assertEqual(self.start.call_args.args[0], [str(self.app / "ChatGPT.exe")])
        self.assertEqual(self.start.call_args.kwargs["cwd"], self.app)

    def test_missing_alias_never_falls_back_to_raw_program_or_global_name(self):
        (self.alias.parent.parent / self.alias.name).touch()
        with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
            launch_desktop(self.folder)
        self.start.assert_not_called()

    def test_ordinary_executable_is_not_a_windows_app_alias(self):
        self.alias.touch()
        with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
            launch_desktop(self.folder)
        self.start.assert_not_called()

    def test_incomplete_desktop_is_detected_before_requesting_exit(self):
        (self.app / "ChatGPT.exe").unlink()
        with patch("desktop_capture.is_app_alias", return_value=True):
            with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
                launch_desktop(self.folder)
        self.start.assert_not_called()

    def test_another_application_cannot_replace_the_main_desktop_target(self):
        original = self.manifest.read_text("utf8")
        self.enterContext(patch("desktop_capture.is_app_alias", return_value=True))
        for content in (original.replace("app/ChatGPT.exe", "app/resources/other.exe"),
                        original.replace("<d:Extension ", '<d:Extension Executable="app/other.exe" ')):
            with self.subTest(override="Extension Executable" in content):
                self.manifest.write_text(content, encoding="utf8")
                with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
                    launch_desktop(self.folder)
        self.assertEqual(self.start.call_count, 0)

    def test_invalid_manifest_cannot_select_another_entry_or_a_path(self):
        original = self.manifest.read_text("utf8")
        for content in ("<bad", original.replace('Id="App"', 'Id="OtherApp"'),
                        original.replace("chatgpt-desktop.exe", "../other.exe")):
            with self.subTest(manifest=content[:15]):
                self.manifest.write_text(content, encoding="utf8")
                with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
                    launch_desktop(self.folder)
        self.start.assert_not_called()

    def test_launch_error_does_not_retry_without_package_identity(self):
        self.start.side_effect = PermissionError("disabled")
        with patch("desktop_capture.is_app_alias", return_value=True):
            with self.assertRaisesRegex(FileNotFoundError, "应用执行别名"):
                launch_desktop(self.folder)
        self.start.assert_called_once()

    def test_missing_package_registration_does_not_use_old_launch_path(self):
        self.query.return_value.stdout = (str(self.app.parent) + "\r\n").encode()
        with self.assertRaises(FileNotFoundError):
            launch_desktop(self.folder)
        self.start.assert_not_called()
