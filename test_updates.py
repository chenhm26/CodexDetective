import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class UpdateTests(unittest.TestCase):
    def setUp(self):
        from updates import UpdateChannel
        self.feed=UpdateChannel("https://releases.example.invalid/latest.json", platform="win32")
        self.binary=b'test installer'
        self.info=dict(version="2.3.4",sha256=hashlib.sha256(self.binary).hexdigest())

    def test_unconfigured_build_never_checks_the_network(self):
        from updates import UpdateChannel
        with patch("updates.fetch") as fetch:
            self.assertIsNone(UpdateChannel("").check())
            fetch.assert_not_called()

    def test_check_and_download_use_only_pinned_origin_and_verify_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"setup.exe"
            with patch("updates.fetch",side_effect=[json.dumps(self.info).encode(),self.binary]) as fetch:
                self.assertEqual(self.feed.check(),"2.3.4")
                self.feed.save(path)
                self.assertEqual(path.read_bytes(),self.binary)
                self.assertEqual(fetch.call_args.args[0],
                                 "https://releases.example.invalid/2.3.4/CodexDetective-Setup-x64.exe")

    def test_bad_hash_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"setup.exe"
            path.write_bytes(b"preserve")
            with patch("updates.fetch",side_effect=[json.dumps(self.info).encode(),b"corrupt"]):
                self.feed.check()
                with self.assertRaises(ValueError):
                    self.feed.save(path)
            self.assertEqual(path.read_bytes(),b"preserve")

    def test_downgrade_and_version_as_path_are_never_accepted(self):
        with patch("updates.fetch",return_value=json.dumps(dict(self.info,version="0.1.7")).encode()):
            self.assertIsNone(self.feed.check())
        with patch("updates.fetch",return_value=json.dumps(dict(self.info,version="../new")).encode()):
            with self.assertRaises(ValueError):
                self.feed.check()


class GitHubTests(unittest.TestCase):
    def setUp(self):
        from updates import GITHUB_LATEST, UpdateChannel
        self.channel = UpdateChannel(GITHUB_LATEST, platform="win32")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = b"synthetic package"
        self.setup = "CodexDetective-Setup-x64.exe"
        self.portable = "CodexDetective-Windows-x64.zip"
        self.mac = "CodexDetective-2.3.4-macOS-arm64.dmg"
        self.deb = "CodexDetective-2.3.4-Linux-amd64.deb"
        self.fetch = self.enterContext(patch("updates.fetch"))
        self.payload = dict(tag_name="v2.3.4", prerelease=False, draft=False,
                            assets=[self.asset(name) for name in (self.setup, self.portable, self.mac, self.deb)])
        self.fetch.side_effect = lambda *_: json.dumps(self.payload).encode()

    def asset(self, name):
        return dict(name=name, state="uploaded", size=len(self.data),
                    digest="sha256:" + hashlib.sha256(self.data).hexdigest(),
                    browser_download_url="https://github.com/chenhm26/CodexDetective/releases/download/v2.3.4/" + name)

    def test_official_build_uses_public_latest_without_user_data(self):
        from updates import packaged_channel
        with patch("updates.sys.platform", "win32"):
            channel = packaged_channel()
        self.assertEqual(channel.check(), "2.3.4")
        self.assertEqual(self.fetch.call_args.args[0],
                         "https://api.github.com/repos/chenhm26/CodexDetective/releases/latest")
        self.assertEqual(set(channel.assets), {"update.save", "update.zip"})

    def test_damaged_local_channel_cannot_prevent_startup_or_trigger_a_fallback_request(self):
        from updates import packaged_channel
        (self.root/"update-channel.txt").write_text("http://invalid/latest.json", encoding="utf-8")
        with patch("updates.__file__", str(self.root/"updates.py")), patch("updates.sys.platform", "win32"):
            with self.assertLogs("updates", level="WARNING"):
                channel = packaged_channel()
        self.assertFalse(channel.feed)
        self.assertIsNone(channel.check())
        self.fetch.assert_not_called()

    def test_each_platform_accepts_only_its_own_package_and_checks_content(self):
        import io
        from updates import GITHUB_LATEST, UpdateChannel
        for platform, action, name in (("win32", "update.save", self.setup), ("win32", "update.zip", self.portable),
                                       ("darwin", "update.dmg", self.mac), ("linux", "update.deb", self.deb)):
            with self.subTest(action=action), patch("updates.build_opener") as opener:
                channel = UpdateChannel(GITHUB_LATEST, platform=platform)
                channel.check()
                path = self.root / name
                opener.return_value.open.return_value = io.BytesIO(self.data)
                self.assertEqual(channel.save(path, action), "2.3.4")
                self.assertEqual(opener.return_value.open.call_args.args[0], self.asset(name)["browser_download_url"])
                self.assertEqual(path.read_bytes(), self.data)
                self.assertEqual(channel.progress, 100)
                with self.assertRaises(ValueError):
                    channel.save(path.with_suffix(".other"), action)
                with self.assertRaises(ValueError):
                    channel.save(path, "update.save" if platform!="win32" else "update.dmg")

    def test_linux_never_falls_back_to_other_architectures_or_windows(self):
        from updates import GITHUB_LATEST, NoPackage, UpdateChannel
        channel = UpdateChannel(GITHUB_LATEST, platform="linux")
        channel.check()
        self.assertEqual(list(channel.assets), ["update.deb"])
        self.payload["assets"][-1] = self.asset(self.deb.replace("amd64", "arm64"))
        with self.assertRaises(NoPackage):
            channel.check()
        with self.assertRaises(NoPackage):
            UpdateChannel(GITHUB_LATEST, platform="unknown").check()

    def test_failed_recheck_forgets_the_previous_download(self):
        self.channel.check()
        self.fetch.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.channel.check()
        self.assertFalse(self.channel.assets)
        self.assertIsNone(self.channel.release)

    def test_no_downgrade_or_preview(self):
        from updates import VERSION
        for patch_info in [dict(tag_name="v0.0.1"), dict(tag_name="v"+VERSION)]:
            self.payload.update(patch_info)
            self.assertIsNone(self.channel.check())
        for key, value in [("prerelease", True), ("draft", True), ("tag_name", "v2.3.4-beta.1"),
                           ("tag_name", "../new"), ("tag_name", None)]:
            with self.subTest(key=key), patch.dict(self.payload, tag_name="v2.3.4"):
                self.payload[key] = value
                with self.assertRaises(ValueError):
                    self.channel.check()

    def test_missing_platform_is_distinct_from_current_or_damaged(self):
        from updates import NoPackage
        self.payload["assets"] = [self.asset(self.mac)]
        with self.assertRaises(NoPackage):
            self.channel.check()

    def test_rejects_ambiguous_or_unverifiable_release_assets(self):
        setup = self.asset(self.setup)
        for bad in ({"digest":None}, {"size":True}, {"size":512*1024*1024}, {"state":"new"},
                    {"browser_download_url":"https://example.com/installer.exe"}):
            self.payload["assets"] = [{**setup, **bad}]
            with self.assertRaises(ValueError):
                self.channel.check()
        self.payload["assets"] = [setup, setup]
        with self.assertRaises(ValueError):
            self.channel.check()

    def test_bad_download_never_overwrites_or_leaves_a_temporary_file(self):
        import io
        self.channel.check()
        path = self.root / self.setup
        path.write_bytes(b"original")
        for data in (self.data[:-1], self.data+b"X", b"X"*len(self.data)):
            with patch("updates.build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(data)
                with self.assertRaises(ValueError):
                    self.channel.save(path)
                self.assertEqual(path.read_bytes(), b"original")
                self.assertEqual(list(self.root.iterdir()), [path])

    def test_release_cdn_is_allowed_only_for_github_packages(self):
        from updates import AssetRedirect, DirectOnly
        from urllib.request import Request
        req = Request(self.asset(self.setup)["browser_download_url"])
        good = "https://release-assets.githubusercontent.com/github-production-release-asset/file?signature=abc"
        self.assertEqual(AssetRedirect().redirect_request(req,None,302,"",{},good).full_url, good)
        with self.assertRaises(ValueError):
            DirectOnly().redirect_request(req,None,302,"",{},good)
        for url in ("http://release-assets.githubusercontent.com/f", "https://release-assets.githubusercontent.com.evil.invalid/",
                    "https://user@objects.githubusercontent.com/a", "https://objects.githubusercontent.com:8888/a",
                    "https://github.com/another/repo", "https://127.0.0.1/a"):
            with self.assertRaises(ValueError):
                AssetRedirect().redirect_request(req,None,302,"",{},url)

    def test_cancelled_background_update_does_not_publish_or_leave_a_partial_file(self):
        self.channel.check()
        self.channel.cancel.set()
        with patch("updates.build_opener") as opener:
            with self.assertRaises(InterruptedError):
                self.channel.save(self.root / self.setup)
            opener.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
