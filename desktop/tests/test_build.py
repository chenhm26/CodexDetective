"""Offline checks for desktop packaging. No build tools or real user profile required."""
from email import message_from_bytes
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
import contextlib
import io
import json
import zipfile

from desktop import build, verify
from desktop.pack import common as c
from desktop.pack import debian, mac, notices, windows


class PackageTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_debian_runtime_keeps_resolved_gtk_and_the_native_updater(self):
        libs = "libc6 (>= 2.34), libgtk-3-0 (>= 3.21.4), libwebkit2gtk-4.1-0 (>= 2.42)"
        result = debian.dependencies("shlibs:Depends=" + libs)
        self.assertTrue(result.startswith(libs + ", ") and "pkexec" in result and "python" not in result)

    def test_debian_recommends_optional_fonts_for_multilingual_session_titles(self):
        package = self.root / "package"
        for name in ("codex-detective", "codex-relaunch"):
            c.write(self.root / name, "test")
        libs = b"shlibs:Depends=libgtk-3-0, libwebkit2gtk-4.1-0"
        with mock.patch.object(Path, "symlink_to"), mock.patch.object(notices, "collect", return_value="test"), \
                mock.patch.object(debian.subprocess, "check_output", return_value=libs):
            debian.stage(self.root, package, self.root, "1.2.3", [])
        fields = message_from_bytes((package / "DEBIAN/control").read_bytes())
        fonts = {"fonts-noto-cjk", "fonts-noto-color-emoji"}
        self.assertLessEqual(fonts, set(fields["Recommends"].split(", ")))
        self.assertFalse(fonts.intersection(fields["Depends"].split(", ")))

    def test_preparation_builds_the_site_before_testing_its_output(self):
        with mock.patch.object(c, "run") as run, mock.patch.object(notices, "prepare", side_effect=OSError):
            with self.assertRaises(OSError):
                build.prepare()
            self.assertEqual([call.args[-1] for call in run.call_args_list], ["offline", "test"])

    def test_debian_rejects_a_build_missing_the_system_renderer(self):
        with self.assertRaises(ValueError):
            debian.dependencies("shlibs:Depends=libgtk-3-0")

    def test_mac_bundle_matches_the_previous_updater(self):
        info = mac.bundle_info("1.2.3")
        self.assertEqual([info[k] for k in ("CFBundleShortVersionString", "CFBundleVersion",
                                          "CFBundleIdentifier", "CFBundleExecutable")],
                         ["1.2.3", "1.2.3", "io.codexdetective.desktop", "CodexDetective"])

    def archive(self, folder, dynamic=True, extra=None):
        for name in windows.REQUIRED | (windows.LOADER if dynamic else set()):
            c.write(folder / name, name)
        if extra:
            c.write(folder / extra, "test")
        windows.zip_client(folder, self.root / c.PORTABLE, dynamic)

    def test_zip_has_only_upgradeable_entries_and_the_private_loader(self):
        self.archive(self.root / "client")
        with zipfile.ZipFile(self.root / c.PORTABLE) as archive:
            self.assertEqual(set(archive.namelist()), {"CodexDetective/" + n
                             for n in windows.REQUIRED | windows.LOADER})

    def test_zip_rejects_local_files_before_writing(self):
        with self.assertRaises(ValueError):
            self.archive(self.root / "client", extra="_internal/user-file.txt")
        self.assertFalse((self.root / c.PORTABLE).exists())

    def test_collect_licenses_fails_on_an_unlicensed_dependency(self):
        dep = dict(name="test", version="1", source="registry", manifest_path=self.root / "Cargo.toml",
                   repository="test", license=None)
        with self.assertRaisesRegex(ValueError, "test 1"):
            notices.collect([dep])

    def test_fingerprint_is_portable_but_not_blind_to_edits_or_renames(self):
        path, second = self.root / "app.rs", self.root / "control.rs"
        with mock.patch.object(c, "ROOT", self.root):
            c.write(path, "a")
            c.write(second, "b")
            first = c.fingerprint([path, second])
            self.assertEqual(first, c.fingerprint([second, path]))
            c.write(path, "c")
            self.assertNotEqual(first, c.fingerprint([path, second]))
            c.write(path, "a")
            path = path.rename(self.root / "main.rs")
            self.assertNotEqual(first, c.fingerprint([path, second]))

    def test_reusing_a_page_after_a_source_change_is_rejected(self):
        with mock.patch.multiple(c, ROOT=self.root, PREVIEW=self.root, PAGE=self.root / "page",
                                 RECEIPT=self.root / "receipt", WEB_NOTICES=self.root / "notices"):
            for name in ("package.json", "package-lock.json", "vite.config.mjs", "index.html",
                         "src/main.jsx", "public/image", "scripts/build.mjs", "notices"):
                c.write(self.root / name, name)
            c.write(c.PAGE, '<script type="module">detectiveHost "codex-data"</script>')
            c.write(c.RECEIPT, json.dumps(c.inputs()))
            c.verify_ui()
            c.write(self.root / "src/main.jsx", "changed")
            with self.assertRaises(ValueError):
                c.verify_ui()

    def release(self):
        self.archive(self.root / "app", dynamic=False)
        c.write(self.root / c.INSTALLER, "installer")
        with contextlib.redirect_stdout(io.StringIO()):
            c.checksums(self.root, [c.INSTALLER, c.PORTABLE])
            for platform, suffix in [("macOS", "macOS-arm64.dmg"), ("linux", "Linux-amd64.deb")]:
                name = "CodexDetective-1.2.3-" + suffix
                c.write(self.root / platform / name, "image")
                c.checksums(self.root / platform, [name])

    def test_all_seven_artifacts_are_required_and_checked(self):
        self.release()
        self.assertEqual(7, len(verify.verify(self.root, "1.2.3")))
        c.write(self.root / c.PORTABLE, "tampered")
        with self.assertRaisesRegex(ValueError, "zip"):
            verify.verify(self.root, "1.2.3")

    def test_release_rejects_a_missing_platform(self):
        self.release()
        with self.assertRaises(ValueError):
            verify.verify(self.root, "1.2.4")

    def test_release_does_not_overwrite_an_existing_result(self):
        c.write(self.root / "a", "previous")
        c.write(self.root / "out/a", "new")
        with self.assertRaises(FileExistsError):
            c.deliver(self.root / "out", self.root, ["a"])
        self.assertEqual("previous", (self.root / "a").read_text())
