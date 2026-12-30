import hashlib
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from updates import INSTALLER, PORTABLE, NoPackage, linux_package


class StageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.channel = Mock(release="2.3.4", platform="win32")
        self.channel.assets = {key: {} for key in ("update.save", "update.zip", "update.dmg", "update.deb")}
        self.channel.save.side_effect = self.save
        self.files = {"CodexDetective.exe": b"exe", "_internal/preview/exports/desktop.html": b"page"}
        self.channel.assets["update.save"]["sha256"] = hashlib.sha256(b"setup").hexdigest()

    def save(self, path, action):
        if action == "update.zip":
            with zipfile.ZipFile(path, "w") as archive:
                for name, data in self.files.items():
                    archive.writestr("CodexDetective/" + name.replace("\\", "~"), data)
            # zipfile normalizes backslashes when writing on Windows.
            path.write_bytes(path.read_bytes().replace(b"_internal~unsafe", b"_internal\\unsafe"))
        else:
            path.write_bytes(b"setup")
        self.channel.assets[action]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        return self.channel.release

    def prepare(self, action="update.zip"):
        from desktop_update import prepare
        with patch("desktop_update.installation", return_value=(action, self.root)):
            return prepare(self.channel)

    def test_windows_selects_registered_install_only_for_its_own_directory(self):
        from desktop_update import installation
        exe = self.root / "CodexDetective.exe"
        exe.touch()
        (self.root / "_internal").mkdir()
        with patch("desktop_update.sys.executable", str(exe)), patch("sys.frozen", True, create=True), \
             patch("desktop_update.registered_directory", return_value=self.root) as registered:
            self.assertEqual(installation("win32"), ("update.save", self.root))
            registered.return_value = self.root / "other"
            self.assertEqual(installation("win32"), ("update.zip", self.root))
            registered.return_value = None
            self.assertEqual(installation("win32"), ("update.zip", self.root))

    def test_source_checkout_never_updates_itself_or_the_interpreter(self):
        from desktop_update import installation
        for platform in ("linux", "win32", "darwin", "other"):
            with self.subTest(platform=platform), self.assertRaises(NoPackage):
                installation(platform)

    def test_missing_matching_package_never_substitutes_another_installation_type(self):
        self.channel.assets.pop("update.zip")
        with self.assertRaises(NoPackage):
            self.prepare()
        self.channel.save.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    @patch("desktop_update.windows_version", return_value="2.3.4")
    def test_windows_update_prepares_the_matching_package_without_touching_the_running_program(self, read):
        current = self.root / "CodexDetective.exe"
        current.write_bytes(b"old")
        for action, name in (("update.zip", PORTABLE), ("update.save", INSTALLER)):
            staged = self.prepare(action)
            try:
                self.channel.save.assert_called_with(staged.folder / name, action)
                self.assertEqual(staged.version, "2.3.4")
                self.assertEqual(read.call_args.args[0].name, INSTALLER if action == "update.save" else current.name)
                self.assertEqual(current.read_bytes(), b"old")
                staged.verify()
                read.call_args.args[0].write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    staged.verify()
            finally:
                staged.discard()
            self.assertEqual(list(self.root.iterdir()), [current])

    @patch("desktop_update.windows_version", return_value="2.3.4")
    def test_portable_never_extracts_other_files_links_or_ambiguous_paths(self, read):
        for name in ("../outside", "/outside", "sync/user", "_internal/../other", "_internal/./other",
                     "_internal\\unsafe", "_internal/drive:file", "_internal/name.", "_internal/NUL.txt",
                     "codexdetective.EXE", "_internal/preview/exports/Desktop.html"):
            with self.subTest(name=name), patch.dict(self.files, {name: b"wrong"}):
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(list(self.root.iterdir()), [])

    @patch("desktop_update.windows_version", return_value="2.3.3")
    def test_mismatched_version_or_download_failure_cleans_temporary_files(self, read):
        for action in ("update.save", "update.zip"):
            with self.assertRaises(ValueError):
                self.prepare(action)
        self.channel.save.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.prepare()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_mac_verifies_the_exact_app_identity_version_architecture_and_signature(self):
        from desktop_update import verify_mac
        app = self.root / "Codex 侦探姬.app"
        contents = app / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        binary = contents / "MacOS/CodexDetective"
        arm64 = bytes.fromhex("cf fa ed fe 0c 00 00 01")
        binary.write_bytes(arm64)
        info = dict(CFBundleIdentifier="io.codexdetective.desktop", CFBundleExecutable="CodexDetective",
                    CFBundleShortVersionString="2.3.4")
        with patch("desktop_update.subprocess.run") as run:
            (contents / "Info.plist").write_bytes(plistlib.dumps(info))
            verify_mac(app, "2.3.4")
            self.assertIn("--strict", run.call_args.args[0])
            binary.write_bytes(b"x86_64")
            with self.assertRaises(ValueError):
                verify_mac(app, "2.3.4")
            binary.write_bytes(arm64)
            for key in info:
                (contents / "Info.plist").write_bytes(plistlib.dumps({**info, key: "other"}))
                with self.assertRaises(ValueError):
                    verify_mac(app, "2.3.4")

    def test_deb_requires_matching_name_version_architecture_inside_the_package(self):
        from linux.install import verify_deb
        deb = self.root / linux_package("2.3.4")
        fields = ["codex-detective", "2.3.4", "amd64"]
        with patch("linux.install.subprocess.check_output", side_effect=fields):
            verify_deb(deb, "2.3.4")
        for i, bad in enumerate(("other", "2.3.3", "arm64")):
            with patch("linux.install.subprocess.check_output", side_effect=fields[:i] + [bad] + fields[i+1:]):
                with self.assertRaises(ValueError):
                    verify_deb(deb, "2.3.4")

    @patch("desktop_update.windows_version", return_value="2.3.4")
    @patch("desktop_update.handoff_windows")
    def test_changed_installation_or_staging_cannot_start_the_helper(self, handoff, read):
        from desktop_update import apply
        staged = self.prepare()
        with patch("desktop_update.installation", return_value=("update.save", self.root)):
            with self.assertRaises(ValueError):
                apply(staged)
        with patch("desktop_update.installation", return_value=("update.zip", self.root)):
            (staged.folder / "new/CodexDetective.exe").write_bytes(b"modified")
            with self.assertRaises(ValueError):
                apply(staged)
        handoff.assert_not_called()

    def test_mac_restores_the_old_app_when_the_new_package_check_fails(self):
        from desktop_update import MAC_APP, apply
        staged = Mock(action="update.dmg", target=self.root / "app", version="2.3.4", folder=self.root / "stage")
        with patch("desktop_update.installation", return_value=(staged.action, staged.target)), \
             patch("desktop_update.verify_mac"), patch("desktop_update.swap_mac") as swap, \
             patch("desktop_update.subprocess.run", side_effect=OSError("check failed")):
            with self.assertRaises(OSError):
                apply(staged)
            self.assertEqual(swap.call_count, 2)
            swap.assert_called_with(staged.target, staged.folder / MAC_APP)
            self.assertFalse(staged.keep)

    def test_cancelled_linux_authentication_does_not_request_a_restart(self):
        from desktop_update import apply, AuthorizationError
        staged = Mock(action="update.deb", target=self.root, version="2.3.4", folder=self.root)
        deb = linux_package(staged.version)
        (self.root / deb).write_bytes(b"data")
        staged.files = {Path(deb): ("file", "a"*64)}
        with patch("desktop_update.installation", return_value=("update.deb", self.root)), \
             patch("desktop_update.subprocess.run", return_value=Mock(returncode=126)) as run:
            with self.assertRaises(AuthorizationError):
                apply(staged)
            self.assertEqual(run.call_args.args[0][:2], ["/usr/bin/pkexec", "--disable-internal-agent"])
            self.assertNotIn(str(self.root / deb), run.call_args.args[0])

    def test_linux_privileged_copy_rechecks_digest_before_inspecting_or_installing(self):
        import io
        from linux.install import install
        with patch("linux.install.subprocess.run") as run, patch("linux.install.verify_deb") as check:
            with self.assertRaises(ValueError):
                install(io.BytesIO(b"modified"), "2.3.4", "a"*64)
            run.assert_not_called()
            check.assert_not_called()
