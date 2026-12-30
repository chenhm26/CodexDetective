import gzip
import tempfile
import unittest
from pathlib import Path

from updates import VERSION, linux_package


class LinuxBuildTests(unittest.TestCase):
    def test_staged_tree_contains_only_runtime_files_and_has_a_desktop_launcher(self):
        from linux.build import stage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "desktop.html"
            page.write_text(f'<div id="root"></div><script type="module">codexDetective {VERSION}</script>', "utf-8")
            notice = root / "notice"
            notice.write_text("client license", "utf-8")
            package = root / "package"
            stage(package, page, {"Codex Detective": notice})
            app = package / "usr/share/codex-detective"
            control = (package / "DEBIAN/control").read_text("utf-8")
            for line in ("Package: codex-detective", f"Version: {VERSION}", "Architecture: amd64"):
                self.assertIn(line, control.splitlines())
            for dependency in ("python3-cryptography", "python3-gi", "zstd", "gir1.2-gtk-3.0", "gir1.2-webkit2-4.1",
                               "gir1.2-notify-0.7", "ca-certificates"):
                self.assertIn(dependency, control)
            launcher = (package / "usr/bin/codex-detective").read_bytes()
            self.assertTrue(launcher.startswith(b"#!/bin/sh\n"))
            self.assertIn(b'/usr/share/codex-detective/tokki.py "$@"', launcher)
            entry = (package / "usr/share/applications/codex-detective.desktop").read_text("utf-8")
            for line in ("Exec=codex-detective", "Icon=codex-detective", "Terminal=false"):
                self.assertIn(line, entry.splitlines())
            self.assertTrue((package / "usr/share/pixmaps/codex-detective.png").is_file())
            self.assertIn("client license", (package / "usr/share/doc/codex-detective/copyright").read_text("utf-8"))
            for name in ("tokki.py", "desktop_selfcheck.py", "desktop_instance.py", "linux/window.py",
                         "preview/public/dragon.png", "preview/public/lens-frame.webp", "preview/artwork.py",
                         "preview/public/cloud-heads.webp", "preview/public/week-sun.webp",
                         "preview/public/lens-expressions.webp", "preview/usage_stream.py", "preview/usage_totals.py",
                         "preview/src/rates.json", "device_sync.py", "quota_wire.py",
                         "peak_records.py", "leaderboard.py", "desktop_health.py", "disk_watch.py",
                         "config_protection.py", "account_quota.py"):
                self.assertTrue((app / name).is_file(), name)
            js = gzip.decompress((app / "preview/exports/desktop.js.gz").read_bytes())
            self.assertIn(VERSION.encode(), js)
            for path in app.rglob("*"):
                self.assertNotIn(path.suffix, {".log", ".sqlite", ".exe", ".pyc", ".jsonl", ".key"})
                self.assertFalse(path.name.startswith("test_"))
                self.assertNotIn(path.name, {"reset_service", "auth.json", "sync", "node_modules", "macos", "windows"})

    def test_packaging_rejects_a_stale_desktop_page(self):
        from linux.build import stage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "old.html"
            page.write_text('<script type="module">codexDetective 0.0.1</script>', "utf-8")
            with self.assertRaisesRegex(ValueError, "版本"):
                stage(root / "package", page, {})

    def test_artifact_name_matches_the_online_update_channel(self):
        self.assertEqual(linux_package(VERSION), f"CodexDetective-{VERSION}-Linux-amd64.deb")
