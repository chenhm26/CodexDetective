import gzip
import plistlib
import tempfile
import unittest
from pathlib import Path


class MacBundleTests(unittest.TestCase):
    def setUp(self):
        from macos.build import bundle_info
        from macos.verify import REQUIRED
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Codex 侦探姬.app"
        self.contents = self.app / "Contents"
        for resource in REQUIRED:
            file = self.contents / resource
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch(mode=0o755)
        self.info = self.contents / "Info.plist"
        self.info.write_bytes(plistlib.dumps(bundle_info({"CFBundleExecutable": "CodexDetective"})))
        self.page = self.contents / "Resources/preview/exports/desktop.html"
        self.page.write_bytes(b'<script type="module" src="./desktop.js"></script>')
        self.page.with_name("desktop.js.gz").write_bytes(gzip.compress(
            b"codexDetective monitor.png dragon.png detective.png lens-frame.webp lens-expressions.webp "
            b"cloud-base.webp cloud-heads.webp cloud-parts.webp cloud-detail.webp cloud-collar.webp "
            b"week-sun.webp week-cloud.webp"))

    def test_missing_lens_expressions_fails_before_launch(self):
        from macos.verify import check_contents
        (self.contents / "Resources/preview/public/lens-expressions.webp").unlink(missing_ok=True)
        with self.assertRaisesRegex(FileNotFoundError, "lens-expressions.webp"):
            check_contents(self.app)

    def test_app_uses_the_product_version_and_native_mac_launcher(self):
        from macos.verify import check_contents
        from updates import VERSION
        check_contents(self.app)
        info = plistlib.loads(self.info.read_bytes())
        self.assertEqual(info["CFBundleShortVersionString"], VERSION)
        self.assertEqual(info["CFBundleExecutable"], "CodexDetective")
        self.assertEqual(info["CFBundleName"], "Codex 侦探姬")
        self.assertFalse(info["NSAppTransportSecurity"].get("NSAllowsArbitraryLoads"))

    def test_missing_pricing_data_fails_before_launch(self):
        from macos.verify import check_contents
        (self.contents / "Resources/preview/src/rates.json").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "rates.json"):
            check_contents(self.app)

    def test_stale_page_without_mac_bridge_is_not_packaged(self):
        from macos.verify import check_contents
        self.page.with_name("desktop.js.gz").write_bytes(gzip.compress(b"monitor.png dragon.png detective.png"))
        with self.assertRaises(ValueError):
            check_contents(self.app)

    def test_disallow_windows_binaries_and_user_data(self):
        from macos.verify import check_contents
        for name in ("CodexSpeedCapture.exe", "history.sqlite3", "user.jsonl", "monitor-settings.json",
                     "monitor-alerts.json",
                     "update-channel.txt", "auth.json", "activity-id.txt", "device-sync.key", "device-sync-id.key"):
            with self.subTest(name=name):
                item = self.contents / "Resources" / name
                item.touch()
                with self.assertRaisesRegex(ValueError, name):
                    check_contents(self.app)
                item.unlink()
