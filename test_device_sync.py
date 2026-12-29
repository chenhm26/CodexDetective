import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from desktop_actions import parse_request
from device_sync import DeviceSync
from quota_wire import HEADER, REPLY
from reset_feed import ResetFeed


NOW = 1_800_000_000


def fixture(at=NOW, scope="a"*64, used=24):
    return SimpleNamespace(error=False, profiles={"local":scope}, observations={at:{"scope":scope}},
        report=dict(at=at,identified=True,balance=350,unlimited=False,windows=[
            dict(used=used,minutes=300,reset=NOW+7200),
            dict(used=60,minutes=10080,reset=NOW+600000)]))


class SyncConsentTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.profile = Path(root.name)
        self.history = fixture()
        self.sync = DeviceSync(self.profile,self.history)

    def test_default_and_activity_consent_never_enable_sync(self):
        (self.profile/"monitor-settings.json").write_text('{"shareActivity":true}')
        with patch("device_sync.fetch") as send:
            sync = DeviceSync(self.profile,self.history)
            self.assertFalse(sync.status(NOW)["enabled"])
            self.assertIsNone(sync.exchange(NOW,{}))
            send.assert_not_called()
        self.assertFalse(sync.path.exists())
        self.assertFalse((self.profile/"device-sync-id.key").exists())

    def test_same_group_recognizes_a_rejoin_without_linking_different_groups(self):
        code = self.sync.control("create")["code"]
        device = self.sync.pair[1]
        self.sync.control("off")
        restored = DeviceSync(self.profile,self.history)
        restored.control("join",code)
        self.assertEqual(restored.pair[1],device)
        restored.control("off")
        restored.control("create")
        self.assertNotEqual(restored.pair[1],device)

    def test_explicit_pairing_only_survives_for_same_user_and_disable_removes_key(self):
        code = self.sync.control("create")["code"]
        self.assertNotIn(code,json.dumps(self.sync.status(NOW)))
        restored = DeviceSync(self.profile,self.history)
        self.assertTrue(restored.status(NOW)["enabled"])
        restored.history = fixture(scope="b"*64)
        with patch("device_sync.fetch") as send:
            self.assertIsNone(restored.exchange(NOW,{}))
            self.assertEqual(restored.status(NOW)["state"],"account")
            send.assert_not_called()
        self.assertFalse(restored.control("off")["enabled"])
        self.assertFalse(DeviceSync(self.profile,self.history).status(NOW)["enabled"])

    def test_invalid_code_or_missing_account_cannot_join(self):
        self.assertIn("error",self.sync.control("join","a"*40))
        self.history.report = None
        self.assertIn("error",self.sync.control("create"))
        self.assertFalse(self.sync.path.exists())

    def test_losing_account_proof_hides_the_code_and_pauses_sync(self):
        code = self.sync.control("create")["code"]
        self.assertEqual(self.sync.control("show")["code"],code)
        self.history.error = True
        self.assertNotIn("code",self.sync.control("show"))
        with patch("device_sync.fetch") as send:
            self.assertIsNone(self.sync.exchange(NOW,{}))
            send.assert_not_called()
        self.history.error = False
        self.assertEqual(self.sync.control("show")["code"],code)

    def test_failed_removal_is_recoverable_without_restarting(self):
        self.sync.control("create")
        with patch.object(Path,"unlink",side_effect=PermissionError):
            self.assertIn("error",self.sync.control("off"))
        self.assertEqual(self.sync.status(NOW),{"enabled":False,"state":"invalid"})
        self.assertFalse(self.sync.control("off")["enabled"])
        self.assertFalse(self.sync.path.exists())

    def test_no_duplicate_upload_and_no_secret_in_request(self):
        code = self.sync.control("create")["code"]
        with patch("device_sync.fetch",return_value=REPLY.pack(b"1"*8,1,2)+b"{}") as send:
            self.assertEqual(self.sync.exchange(NOW,{}),b"{}")
            raw = send.call_args.args[0].data
            self.assertNotIn(code.encode(),raw)
            self.assertNotIn(b"a"*64,raw)
            self.assertGreater(len(raw),HEADER.size)
            self.sync.exchange(NOW+600,{})
            self.assertEqual(len(send.call_args.args[0].data),HEADER.size)
            self.sync.control("off")
            self.sync.exchange(NOW+700,{})
            self.assertEqual(send.call_count,2)

    def test_one_request_with_consent_and_public_only_when_disabled_or_offline(self):
        data = json.dumps(dict(schema=2, checked=NOW, events=[], forecast=None)).encode()
        response = REPLY.pack(b"1"*8,1,len(data))+data
        feed = ResetFeed(sync=self.sync)
        with patch("reset_feed.fetch",return_value=data) as get, \
             patch("device_sync.fetch",side_effect=[response,TimeoutError()]) as post:
            feed.refresh(NOW)
            post.assert_not_called()
            self.sync.control("create")
            feed.refresh(NOW)
            self.assertEqual(get.call_count,1)
            self.assertIsNone(post.call_args.args[0].get_header("X-detective-activity"))
            self.assertEqual(feed.view(NOW)["state"],"ok")
            with self.assertLogs(level="WARNING"):
                feed.refresh(NOW+600)
            self.assertEqual(self.sync.status(NOW+600)["state"],"offline")
            self.assertEqual(feed.view(NOW+600)["state"],"ok")
            self.sync.control("off")
            feed.refresh(NOW+1200)
            self.assertEqual((get.call_count,post.call_count),(3,2))
            for call in get.call_args_list:
                self.assertIsNone(call.args[0].data)

    def test_disable_while_waiting_ignores_late_reply(self):
        self.sync.control("create")
        def response(request,limit):
            self.sync.control("off")
            return REPLY.pack(b"1"*8,1,2)+b"{}"
        with patch("device_sync.fetch",side_effect=response):
            self.sync.exchange(NOW,{})
        self.assertEqual(self.sync.status(NOW),{"enabled":False})

    def test_native_control_requires_exact_source_and_command(self):
        msg = dict(id=1,action="sync.control",op="create",code="")
        self.assertEqual(parse_request("app","app",json.dumps(msg)),msg)
        for bad in (dict(msg,op="start"),dict(msg,code="extra"),dict(msg,op="join",code="x")):
            self.assertIsNone(parse_request("app","app",json.dumps(bad)))
        self.assertIsNone(parse_request("app","other",json.dumps(msg)))
