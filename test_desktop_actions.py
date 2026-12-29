import hashlib
import json
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_speed import Monitor, Session
from desktop_actions import CaptureFlow, DesktopActions, SessionTools, parse_request
from desktop_capture import DesktopAliasUnavailable
from test_codex_speed import usage


def immediate(fn, *args):
    result = Future()
    try:
        result.set_result(fn(*args))
    except Exception as exc:
        result.set_exception(exc)
    return result


class CommandTests(unittest.TestCase):
    def test_billing_day_is_a_local_integer_preference(self):
        url="http://127.0.0.1:4123/"
        cmd=dict(id=1,action="billing.day",day=31)
        self.assertEqual(parse_request(url,url,json.dumps(cmd)),cmd)
        for bad in (32,0,False,"1"):
            self.assertIsNone(parse_request(url,url,json.dumps(dict(cmd,day=bad))))
        self.assertIsNone(parse_request(url,url+"x",json.dumps(cmd)))

    def setUp(self):
        self.check = self.enterContext(patch("desktop_actions.capture_target"))

    def test_remote_commands_rejected_even_from_trusted_page(self):
        url = "http://127.0.0.1:4321/"
        for data in (dict(id=1,action="remote.add"),dict(id=2,action="remote.remove",key="b"*16),
                     dict(id=3,action="remote.openSync")):
            self.assertIsNone(parse_request(url,url,json.dumps(data)))
            self.assertIsNone(parse_request(url,url,json.dumps(dict(data,path="untrusted"))))
            self.assertIsNone(parse_request(url,url+"x",json.dumps(data)))

    def test_only_trusted_confirmation_can_request_capture_or_probe(self):
        url = "http://127.0.0.1:4422/"
        probe = dict(id=4, action="probe", key="a"*16, model="demo-v2", confirm=True)
        start = dict(id=1, action="capture.start", confirm=True)
        for data in (probe, start):
            self.assertEqual(parse_request(url, url, json.dumps(data)), data)
            for invalid in (dict(data, confirm=False), dict(data, confirm=1),
                            dict(data, path="untrusted"), dict(data, id=False)):
                self.assertIsNone(parse_request(url, url, json.dumps(invalid)))
        for data in (dict(probe, key="private"), dict(probe, model="--extra arg"),
                     dict(id=1, action="import", path="file"), dict(id=1, action="shell"),
                     dict(id=1, action="pin", enabled="true"), dict(start, confirm=None)):
            self.assertIsNone(parse_request(url, url, json.dumps(data)))

    @patch("desktop_actions.launch_desktop")
    @patch("desktop_actions.desktop_running", side_effect=[True, False])
    def test_wait_then_launch_once_and_require_a_real_heartbeat(self, running, launch):
        flow = CaptureFlow(Path("sample"), immediate)
        flow.start(False)
        flow.start(False)
        self.assertEqual(flow.phase, "checking")
        self.check.assert_called_once_with()
        for t in range(10):
            flow.tick(t, False)
        self.assertEqual(flow.phase, "connecting")
        launch.assert_called_once_with(Path("sample"))
        flow.tick(11, True)
        self.assertEqual(flow.phase, "idle")
        flow.start(True)
        flow.tick(100, True)
        launch.assert_called_once()

    @patch("desktop_actions.launch_desktop")
    def test_cancel_during_process_query_cannot_restart_desktop(self, launch):
        check = Future()
        flow = CaptureFlow(Path("sample"), lambda fn: immediate(fn) if fn is self.check else check)
        flow.start(False)
        flow.tick(1, False)
        flow.tick(2, False)
        self.assertEqual(flow.phase, "waiting")
        flow.cancel()
        check.set_result(False)
        flow.tick(5, False)
        self.assertEqual(flow.phase, "idle")
        launch.assert_not_called()

    @patch("desktop_actions.launch_desktop")
    @patch("desktop_actions.desktop_running", return_value=False)
    def test_timeout_requires_explicit_retry(self, running, launch):
        flow = CaptureFlow(Path("sample"), immediate)
        flow.start(False)
        for t in (1, 2, 3, 52, 80):
            flow.tick(t, False)
        self.assertEqual(flow.phase, "timeout")
        launch.assert_called_once()
        flow.start(False)
        self.assertEqual(flow.phase, "checking")

    def test_failed_status_check_never_launches(self):
        self.enterContext(patch("desktop_actions.desktop_running", side_effect=OSError("private path")))
        flow = CaptureFlow(Path("sample"), immediate)
        flow.start(False)
        flow.tick(1, False)
        flow.tick(2, False)
        self.assertEqual(flow.phase, "error")

    @patch("desktop_actions.desktop_running")
    @patch("desktop_actions.launch_desktop")
    def test_no_exit_prompt_before_alias_is_verified_and_retry_is_explicit(self, launch, running):
        self.check.side_effect = [DesktopAliasUnavailable(), None]
        flow = CaptureFlow(Path("sample"), immediate)
        flow.start(False)
        flow.tick(1, False)
        flow.tick(60, False)
        self.assertEqual(flow.phase, "unavailable")
        running.assert_not_called()
        launch.assert_not_called()
        flow.start(False)
        flow.tick(61, False)
        self.assertEqual(flow.phase, "waiting")

    def test_cancel_pending_registration_check_never_reaches_waiting(self):
        preflight = Future()
        flow = CaptureFlow(Path("sample"), lambda *args: preflight)
        flow.start(False)
        self.assertEqual(flow.phase, "checking")
        flow.cancel()
        preflight.set_result(None)
        flow.tick(1, False)
        self.assertEqual(flow.phase, "idle")

    @patch("desktop_actions.desktop_running", return_value=False)
    @patch("desktop_actions.launch_desktop", side_effect=DesktopAliasUnavailable())
    def test_package_change_after_exit_does_not_report_connected_or_fall_back(self, launch, running):
        flow = CaptureFlow(Path("sample"), immediate)
        flow.start(False)
        for now in (1, 2, 3, 60):
            flow.tick(now, False)
        self.assertEqual(flow.phase, "unavailable")
        launch.assert_called_once()


class SessionToolsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.home/"sessions").mkdir()
        monitor = Monitor(self.home)
        s = Session("abc")
        s.model = "demo"
        s.provider = "sample"
        s.path = self.home/"sessions"/"test.jsonl"
        s.path.write_bytes(b"".join(usage(i, i, i).replace(b'"thread_id"', b'"model":"demo","thread_id"')
                                    for i in range(1, 42)))
        monitor.sessions[s.thread] = s
        self.key = hashlib.sha256(b"abc").hexdigest()[:16]
        self.server = SimpleNamespace(monitor=monitor, lock=Lock(), cache={1:"cached"})
        self.tools = SessionTools(self.server)

    def actions(self, choose_file=None):
        self.events = []
        self.pin = Mock()
        host = DesktopActions(self.server, self.events.append, choose_file, self.pin)
        self.addCleanup(host.close)
        host.tick(0)
        self.assertEqual(self.events.pop(), {"phase":"idle"})
        return host

    def test_only_fixed_update_actions_can_cross_the_bridge(self):
        for action in ("update.check", "update.save", "update.zip", "update.dmg"):
            data = dict(id=2, action=action)
            self.assertEqual(parse_request("u", "u", json.dumps(data)), data)
            for field in ("url", "path", "version"):
                self.assertIsNone(parse_request("u", "u", json.dumps({**data, field:"untrusted"})))

    @patch("updates.fetch")
    def test_update_check_is_async_retryable_and_does_not_send_private_errors(self, fetch):
        from http.client import IncompleteRead
        from urllib.error import HTTPError
        from updates import VERSION
        host = self.actions()
        fetch.assert_not_called()
        fetch.side_effect = [IncompleteRead(b"private"), HTTPError("private", 404, "private", {}, None),
                             json.dumps(dict(tag_name="v"+VERSION, draft=False, prerelease=False)).encode()]
        for n, state in enumerate(("failed", "unpublished", "current")):
            host.request(dict(id=n+1, action="update.check"))
            self.assertIsNone(host.job)
            host.check.exception(timeout=4)
            host.tick(n)
            self.assertEqual(self.events.pop(), {"update":{"state":state}})
            self.assertNotIn("private", str(self.events))

    @patch("desktop_actions.packaged_channel")
    def test_startup_check_does_not_download_without_an_explicit_choice(self, packaged):
        channel = packaged.return_value
        channel.assets = {"update.zip":{"url":"private"}}
        channel.check.return_value = "2.3.4"
        choose = Mock(return_value=None)
        events = []
        host = DesktopActions(self.server, events.append, choose, Mock(), auto_check=True)
        self.addCleanup(host.close)
        host.check.result(timeout=4)
        host.request(dict(id=1, action="update.zip"))
        choose.assert_not_called()
        host.tick(0)
        self.assertIn({"update":{"state":"available","version":"2.3.4","actions":["update.zip"]}}, events)
        host.request(dict(id=2, action="update.save"))
        choose.assert_not_called()
        host.request(dict(id=3, action="update.zip"))
        self.assertEqual(events.pop(), dict(id=3,result=None))
        choose.assert_called_once_with("update.zip")
        channel.save.assert_not_called()
        path = self.home / "new.zip"
        choose.return_value = path
        channel.progress = 50
        channel.save.return_value = "2.3.4"
        host.request(dict(id=4, action="update.zip"))
        host.job[1].result(timeout=4)
        host.tick(1)
        channel.save.assert_called_once_with(path, "update.zip")
        self.assertEqual(events.pop(), dict(id=4,result="2.3.4"))

    def test_compact_mode_round_trips_without_a_background_job(self):
        self.assertIsNone(parse_request("u","u",json.dumps(dict(id=1,action="compact",enabled=1))))
        host=self.actions()
        host.set_compact=Mock()
        for enabled in [True,False]:
            args=dict(id=9,action="compact",enabled=enabled)
            self.assertEqual(parse_request("u","u",json.dumps(args)),args)
            host.request(args)
            host.set_compact.assert_called_with(enabled)
            self.assertEqual(self.events.pop(),dict(id=9,result=enabled))
        self.assertIsNone(host.job)

    def test_persist_subscription_renewal_day(self):
        host=self.actions()
        self.server.history=Mock()
        self.server.history.set_billing_day.return_value=25
        host.request(dict(id=91,action="billing.day",day=25))
        host.job[1].result(timeout=5)
        host.tick(1)
        self.server.history.set_billing_day.assert_called_once_with(25)
        self.assertEqual(self.events.pop(),dict(id=91,result=25))

    def test_system_dialog_cancel_and_pin_are_handled_without_extra_jobs(self):
        choose = Mock(return_value=None)
        host = self.actions(choose)
        host.request(dict(id=10, action="import"))
        choose.assert_called_once_with("import")
        self.assertIsNone(host.job)
        self.assertEqual(self.events.pop(), dict(id=10, result=None))
        host.request(dict(id=11, action="pin", enabled=True))
        self.pin.assert_called_once_with(True)
        self.assertEqual(self.events.pop(), dict(id=11, result=True))

    def test_retired_commands_never_open_dialogs_or_start_jobs(self):
        choose = Mock()
        host = self.actions(choose)
        for action in ("remote.add","remote.openSync","remote.remove"):
            host.request(dict(id=12,action=action,key=self.key))
        choose.assert_not_called()
        self.assertIsNone(host.job)
        self.assertFalse(self.events)

    def test_actions_send_only_one_job_and_export_the_same_snapshot(self):
        out = self.home/"明细 导出.csv"
        host = self.actions(lambda action: out)
        host.request(dict(id=1, action="records", key=self.key))
        host.request(dict(id=2, action="probe", key=self.key, model="demo", confirm=True))
        self.assertIn("error", self.events.pop())
        host.job[1].result(timeout=4)
        host.tick(1)
        self.assertEqual(len(self.events.pop()["result"]["rows"]), 41)
        self.server.monitor.sessions["abc"].path.write_bytes(b"")
        host.request(dict(id=3, action="export", key=self.key, differences=False))
        host.job[1].result(timeout=4)
        host.tick(2)
        self.assertEqual(self.events.pop(), dict(id=3, result=41))
        self.assertEqual(len(out.read_text("utf-8-sig").splitlines()), 42)

    def test_native_errors_do_not_show_source_data_to_the_page(self):
        host = self.actions()
        with patch.object(host.tools, "records", side_effect=ValueError("private-value")):
            host.request(dict(id=1, action="records", key=self.key))
            host.job[1].exception(timeout=4)
            host.tick(2)
        self.assertNotIn("private-value", self.events.pop()["error"])
        host.request(dict(id=2, action="records", key="a"*16))
        host.job[1].exception(timeout=4)
        host.tick(3)
        self.assertIn("会话已移出", self.events.pop()["error"])

    def test_full_session_import_refresh_and_filtered_export(self):
        records = self.tools.records(self.key)
        self.assertEqual(len(records["rows"]), 41)
        self.assertEqual(records["rows"][0]["reported"], "未采集")
        path = self.home/"response.json"
        path.write_text(json.dumps(dict(object="response", id="41", model="different", text="private-body")))
        self.assertEqual(self.tools.import_file(path), 1)
        self.assertFalse(self.server.cache)
        data = self.tools.records(self.key)
        self.assertTrue(data["rows"][0]["difference"])
        self.assertEqual(data["rows"][0]["reported"], "different")
        self.assertIn("导入", data["rows"][0]["source"])
        self.assertNotIn("private-body", json.dumps(data))
        out = self.home/"out.csv"
        self.assertEqual(self.tools.export_file(self.key, True, out), 1)
        self.assertEqual(len(out.read_text("utf-8-sig").splitlines()), 2)
        self.assertEqual(self.tools.export_file(self.key, False, out), 41)
        with self.assertRaises(ValueError):
            self.tools.export_file("d"*16, False, out)

    def test_no_imported_match_for_unrelated_response(self):
        path = self.home/"other.jsonl"
        path.write_text(json.dumps(dict(object="response", id="else", model="different")))
        self.tools.import_file(path)
        self.assertEqual(self.tools.records(self.key)["rows"][0]["reported"], "未采集")

    @patch("desktop_actions.run_probe", return_value="result")
    def test_probe_checks_local_selection_and_never_backfills(self, run):
        for key, model in (("e"*16, "demo"), (self.key, "other")):
            with self.assertRaises(ValueError):
                self.tools.probe(key, model)
        run.assert_not_called()
        self.assertEqual(self.tools.probe(self.key, "demo"), "result")
        run.assert_called_once_with("demo")
        self.assertEqual(self.tools.records(self.key)["rows"][0]["reported"], "未采集")

    def test_refuse_unindexed_file_and_non_csv_export(self):
        with self.assertRaises(ValueError):
            self.tools.records("a"*16)
        self.tools.records(self.key)
        with self.assertRaises(ValueError):
            self.tools.export_file(self.key, False, self.home/"bad.exe")
        self.server.monitor.sessions["abc"].path = self.home/"outside.jsonl"
        with self.assertRaises(ValueError):
            self.tools.records(self.key)
