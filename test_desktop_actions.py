import csv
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
from details import COLUMNS, export_csv, history_row, is_difference
from desktop_actions import CaptureFlow, DesktopActions, SessionTools, allowed_external, parse_request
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
    def test_platform_specific_protection_is_checked_by_each_desktop_host(self):
        from linux.host import message as linux_message
        from macos.host import message as mac_message
        url = "http://127.0.0.1:4311/"
        for topic in ("encoding", "browser", "compact", "mcp"):
            cmd = dict(action="protection.inspect", id=1, topic=topic)
            raw = json.dumps(cmd)
            expected = cmd if topic in ("compact", "mcp") else None
            self.assertEqual(linux_message(url, url, raw, False), expected)
            self.assertEqual(mac_message(url, url, True, raw, False), expected)
            self.assertIsNone(linux_message(url, url, raw, True))
            self.assertIsNone(mac_message(url, url, True, raw, True))

    def test_quota_refresh_has_no_inputs_and_is_disabled_in_package_checks(self):
        from linux.host import message as linux_message
        from macos.host import message as mac_message
        url = "http://127.0.0.1:4311/"
        cmd = dict(action="quota.refresh",id=2)
        raw = json.dumps(cmd)
        self.assertEqual(parse_request(url,url,raw),cmd)
        self.assertIsNone(parse_request(url,url,json.dumps(dict(cmd,method="turn/start"))))
        self.assertEqual(linux_message(url,url,raw,False),cmd)
        self.assertIsNone(linux_message(url,url,raw,True))
        self.assertEqual(mac_message(url,url,True,raw,False),cmd)
        self.assertIsNone(mac_message(url,url,True,raw,True))
        self.assertIsNone(mac_message(url,url,False,raw,False))

    def test_diagnostics_require_exact_commands_and_fresh_confirmations_across_hosts(self):
        from linux.host import message as linux_message
        from macos.host import message as mac_message
        url = "http://127.0.0.1:4311/"
        for op in ("config.inspect", "config.open", "config.enable", "config.disable", "config.restore", "config.undo",
                   "disk.inspect", "disk.open"):
            args = dict(id=1, action=op)
            if op == "disk.open":
                args["location"] = "database"
            if op.startswith("config.") and op not in ("config.inspect", "config.open"):
                args.update(confirm=True, revision="f"*64)
            if op == "config.restore":
                args["selection"] = "a"*32
            raw = json.dumps(args)
            self.assertEqual(parse_request(url, url, raw), args)
            self.assertEqual(linux_message(url, url, raw, False), args)
            self.assertEqual(mac_message(url, url, True, raw, False), args)
            self.assertIsNone(linux_message(url, url, raw, True))
            self.assertIsNone(mac_message(url, url, True, raw, True))
            self.assertIsNone(mac_message(url, url, False, raw, False))
            for bad in (dict(path="config.toml"), dict(text="new"), dict(confirm=1),
                        dict(revision=""), dict(location="../"), dict(selection=1)):
                self.assertIsNone(parse_request(url, url, json.dumps(dict(args, **bad))))

    def test_desktop_health_is_local_and_polled_off_the_ui_thread(self):
        from desktop_health import DesktopHealth
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            prefs = SimpleNamespace(path=home / "profile/settings", value={})
            server = SimpleNamespace(monitor=Monitor(home), preferences=prefs)
            messages = []
            watch = DesktopHealth(server, immediate, messages.append)
            with patch.object(watch.disk, "sample", return_value={"rows": []}) as sample:
                watch.tick(10)
                watch.tick(11)
                self.assertEqual(len(messages), 1)
                self.assertEqual(messages[0]["healthStatus"]["disk"], {"rows": []})
                self.assertIsNone(messages[0]["healthStatus"]["config"])
                self.assertIn("network", messages[0]["healthStatus"]["checks"]["items"])
                watch.tick(12)
                sample.assert_called_once()
                prefs.value["disabled"] = ["disk"]
                watch.tick(13)
                watch.tick(80)
                watch.tick(81)
                self.assertIsNone(messages[-1]["healthStatus"]["disk"])
                sample.assert_called_once()
                self.assertFalse(prefs.path.parent.exists())
                prefs.value["disabled"] = []
                watch.tick(82)
                watch.tick(83)
                self.assertEqual(sample.call_count, 2)

    def test_new_diagnostic_actions_cannot_supply_text_paths_or_urls(self):
        url = "http://127.0.0.1:4321/"
        def parsed(**fields):
            return parse_request(url, url, json.dumps(dict(id=1, **fields)))
        self.assertTrue(parsed(action="checks.inspect"))
        self.assertTrue(parsed(action="checks.refresh"))
        self.assertFalse(parsed(action="checks.refresh", path="/tmp"))
        self.assertTrue(parsed(action="checks.probe", confirm=True))
        self.assertFalse(parsed(action="checks.probe"))
        self.assertFalse(parsed(action="checks.probe", confirm=True, url="http://example.com"))
        args = dict(action="protection.apply", topic="mcp", revision="e"*64, selection="a"*32, confirm=True)
        self.assertTrue(parsed(**args))
        for invalid in [dict(topic="custom"),dict(topic="compact"),dict(selection="../"),
                        dict(confirm=False),dict(text="shell"),dict(path="AGENTS.md")]:
            self.assertIsNone(parsed(**dict(args, **invalid)))
        self.assertTrue(parsed(**dict(args,topic="compact",selection="default")))
        self.assertIsNone(parsed(action="protection.inspect",topic=[]))

    def test_syntax_warning_without_opt_in_backup_does_not_create_a_vault(self):
        from desktop_health import DesktopHealth
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            prefs = SimpleNamespace(path=home / "profile/settings", value={})
            service = DesktopHealth(SimpleNamespace(monitor=Monitor(home), preferences=prefs), immediate, lambda _: None)
            path = home / "config.toml"
            path.write_text("private_value = [")
            with patch("local_checks.snapshot", return_value=[]):
                result = service.poll((False, True))
            self.assertEqual(result["config"]["state"], "invalid")
            self.assertNotIn("private_value", str(result))
            self.assertFalse(result["config"]["enabled"])
            path.write_text('model = "private_value"')
            with patch("local_checks.snapshot", return_value=[]):
                recovered = service.poll((False, True))["config"]
            self.assertEqual(recovered["state"], "valid")
            self.assertNotIn("private_value", str(recovered))
            self.assertIsNone(service.poll((False, False))["config"])
            self.assertFalse(prefs.path.parent.exists())

    def test_config_folder_uses_only_native_home_and_hides_open_errors(self):
        from desktop_health import DesktopHealth
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            prefs = SimpleNamespace(path=home/"profile/settings", value={})
            server = SimpleNamespace(monitor=Monitor(home), preferences=prefs)
            service = DesktopHealth(server, immediate, lambda _: None)
            with patch("desktop_health.open_local") as open_dir:
                self.assertEqual(service.request({"action": "config.open"}), {"opened": True})
                open_dir.assert_called_once_with(home)
                open_dir.side_effect = OSError("private path")
                reply = service.request({"action": "config.open"})
                self.assertIn("error", reply)
                self.assertNotIn("private path", str(reply))
            self.assertFalse(prefs.path.parent.exists())

    def test_manual_check_is_available_when_diagnostic_monitoring_is_disabled(self):
        from desktop_health import DesktopHealth
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            prefs = SimpleNamespace(path=home/"profile/settings", value={"disabled":["disk","diagnostic"]})
            service = DesktopHealth(SimpleNamespace(monitor=Monitor(home),preferences=prefs), immediate, lambda _:None)
            with patch("desktop_health.network_check") as probe, patch("local_checks.snapshot", return_value=[]) as process:
                service.tick(1)
                service.tick(2)
                process.assert_not_called()
                result = service.request({"action":"checks.inspect"})
                self.assertIn("git", result["items"])
                process.assert_called_once()
                refreshed = service.request({"action":"checks.refresh"})
                self.assertTrue(refreshed["checks"]["manual"])
                self.assertFalse(refreshed["config"]["enabled"])
                self.assertIn("rows", refreshed["disk"])
                probe.assert_not_called()
                self.assertIn("error", service.request({"action":"checks.open","selection":"c"*32}))

    def test_background_diagnostics_cannot_overwrite_a_newer_manual_result(self):
        from desktop_health import DesktopHealth
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            prefs = SimpleNamespace(path=home / "profile/settings", value={})
            server = SimpleNamespace(monitor=Monitor(home), preferences=prefs)
            messages = []
            watch = DesktopHealth(server, immediate, messages.append)
            with patch.object(watch.disk, "sample", return_value={"rows": []}):
                watch.tick(10)
                status = watch.request(dict(action="config.inspect"))
                self.assertEqual(status["state"], "missing")
                watch.tick(11)
                self.assertEqual(messages, [])
                watch.tick(12)
                self.assertEqual(len(messages), 1)

    def test_manual_disk_open_survives_disabled_poll_and_revalidates_location(self):
        from desktop_health import DesktopHealth
        from disk_watch import Target
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            logs = home / "log"
            logs.mkdir()
            prefs = SimpleNamespace(path=home / "profile/settings", value={"disabled": ["disk"]})
            server = SimpleNamespace(monitor=Monitor(home), preferences=prefs)
            watch = DesktopHealth(server, immediate, lambda data: None)
            target = Target("logs", "logs", logs, ("*.log",))
            with patch("disk_watch.targets", return_value=[target]) as targets:
                result = watch.request({"action": "disk.inspect"})
                self.assertEqual(result["rows"][0]["key"], "logs")
                watch.tick(10)
                watch.tick(11)
                watch.tick(80)
                watch.tick(81)
                targets.assert_called_once()
            self.assertFalse(watch.disk.samples)
            request = {"action": "disk.open", "location": "logs"}
            with patch("disk_watch.os.startfile", create=True) as start, patch("disk_watch.subprocess.run") as run:
                self.assertTrue(watch.request(request)["opened"])
                logs.rmdir()
                self.assertIn("重新检查", watch.request(request)["error"])
                self.assertIn("重新检查", watch.request(dict(request, location="unknown"))["error"])
                self.assertEqual(start.call_count + run.call_count, 1)

    def test_health_actions_are_unavailable_in_package_checks(self):
        server = SimpleNamespace(monitor=SimpleNamespace(home=Path.cwd()))
        send = Mock()
        host = DesktopActions(server, send, None, None)
        self.addCleanup(host.close)
        host.request(dict(id=1, action="config.inspect"))
        self.assertIn("error", send.call_args.args[0])

    def test_record_requests_validate_snapshot_page_and_filter_in_all_desktop_hosts(self):
        from linux.host import message as linux_message
        from macos.host import message as mac_message
        url = "http://127.0.0.1:4123/"
        first = dict(id=3, action="records", key="a"*16, snapshot=None, page=1, differences=False)
        page = dict(first, snapshot="d"*32, page=2)
        close = dict(id=5, action="records.close", key=page["key"], snapshot=page["snapshot"])
        export = dict(close, action="export", differences=True)
        for data in (first, page, close, export):
            raw = json.dumps(data)
            self.assertEqual(parse_request(url, url, raw), data)
            self.assertEqual(linux_message(url, url, raw, False), data)
            self.assertEqual(mac_message(url, url, True, raw, False), data)
            self.assertIsNone(mac_message(url, url, False, raw, False))
            self.assertIsNone(parse_request(url, url+"other", raw))
            for invalid in (dict(path="a.csv"), dict(snapshot=True), dict(snapshot="invalid"), dict(key="abc")):
                self.assertIsNone(parse_request(url, url, json.dumps(dict(data, **invalid))))
        for bad in (dict(first, page=2), dict(close, snapshot=None), dict(export, snapshot=None),
                    dict(page, differences=1), dict(page, page=0), dict(page, page=True),
                    dict(page, page=1.5), dict(page, page=2**53), dict(page, size=10000),
                    {k:v for k,v in page.items() if k!="snapshot"}):
            self.assertIsNone(parse_request(url, url, json.dumps(bad)))

    def test_ssh_help_opens_only_the_settings_page_without_host_or_action(self):
        from macos.host import navigation
        page = "http://127.0.0.1:4422/"
        settings = "codex://settings/connections/ssh"
        self.assertTrue(allowed_external(settings))
        self.assertEqual(navigation(page, settings, True, False, True), "external")
        self.assertEqual(navigation(page, settings, True, False, False), "cancel")
        self.assertEqual(navigation(page, settings, False, False, True), "cancel")
        for other in (settings+"?name=example", settings+"#device", settings+"/add",
                      "codex://settings/connections", "codex://codex-app/apply-config"):
            self.assertFalse(allowed_external(other))

    def test_missing_codex_protocol_returns_manual_settings_hint(self):
        from desktop_actions import open_external
        send = Mock()
        opener = Mock(side_effect=[OSError("no application"), False, None])
        for count in [1, 2, 2]:
            open_external("codex://settings/connections/ssh", opener, send)
            self.assertEqual(send.call_count, count)
        send.assert_called_with({"sshSettingsUnavailable": True})
        open_external("codex://codex-app/apply-config", opener, send)
        self.assertEqual(opener.call_count, 3)

    def test_leaderboard_control_is_native_only_and_cannot_set_a_score(self):
        from linux.host import message as linux_message
        from macos.host import message as mac_message
        url = "http://127.0.0.1:4123/"
        data = dict(id=6, action="peaks.control", op="join")
        raw = json.dumps(data)
        self.assertIsNone(parse_request(url, url+"other", raw))
        self.assertIsNone(linux_message(url, url, raw, True))
        self.assertIsNone(mac_message(url, url, True, raw, True))
        self.assertIsNone(mac_message(url, url, False, raw, False))
        for invalid in (dict(op="submit"), dict(op=[]), dict(speed=12345), dict(token="secret")):
            self.assertIsNone(parse_request(url, url, json.dumps(dict(data, **invalid))))
        self.assertEqual(linux_message(url, url, raw, False), data)
        self.assertEqual(mac_message(url, url, True, raw, False), data)
        server, send = Mock(), Mock()
        actions = DesktopActions(server, send, Mock(), Mock())
        self.addCleanup(actions.close)
        for op in ("status", "refresh", "join", "joinAll", "leave"):
            server.leaderboard.control.return_value = {"joined": op == "join"}
            actions.request(parse_request(url, url, json.dumps(dict(data, op=op))))
            server.leaderboard.control.assert_called_with(op)
            send.assert_called_with({"id": 6, "leaderboard": {"joined": op == "join"}})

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
        for data in (dict(id=2, action="update.check"), dict(id=2, action="update.restart", confirm=True)):
            self.assertEqual(parse_request("u", "u", json.dumps(data)), data)
            for field in ("url", "path", "version", "command"):
                self.assertIsNone(parse_request("u", "u", json.dumps({**data, field:"untrusted"})))
        for action in ("update.save", "update.zip", "update.dmg", "update.deb", "update.restart"):
            self.assertIsNone(parse_request("u", "u", json.dumps(dict(id=2, action=action))))
        for confirm in (False, 1, "true"):
            self.assertIsNone(parse_request("u", "u", json.dumps(dict(id=2, action="update.restart", confirm=confirm))))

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

    def scheduled_host(self, *results, enabled=True):
        channel = self.enterContext(patch("desktop_actions.packaged_channel")).return_value
        self.prepare = self.enterContext(patch("desktop_actions.prepare"))
        self.prepare.return_value.version = "2.3.4"
        self.apply = self.enterContext(patch("desktop_actions.apply"))
        self.quit = Mock()
        channel.progress = 0
        channel.check.side_effect = results
        self.events = []
        host = DesktopActions(self.server, self.events.append, Mock(return_value=self.home / "new.zip"),
                              Mock(), auto_check=enabled, exit_for_update=self.quit)
        self.addCleanup(host.close)
        return host

    def test_hourly_checks_run_once_after_sleep_and_retry_after_a_network_error(self):
        host = self.scheduled_host(None, TimeoutError(), "2.3.4")
        host.check.result(timeout=4)
        host.tick(12)
        host.tick(3611)
        self.assertIsNone(host.check)
        host.tick(3612)
        host.check.exception(timeout=4)
        host.tick(3613)
        self.assertEqual(self.events[-1], {"update":{"state":"failed"}})
        host.tick(7212)
        self.assertIsNone(host.check)
        host.tick(24 * 3600)
        host.check.result(timeout=4)
        host.tick(24 * 3600 + 1)
        self.assertEqual(self.events[-1]["update"]["version"], "2.3.4")
        self.assertEqual(host.channel.check.call_count, 3)
        host.choose_file.assert_not_called()
        host.channel.save.assert_not_called()

    def test_live_preference_changes_and_manual_checks_share_one_timer(self):
        host = self.scheduled_host(None, None, None, enabled=False)
        host.tick(86400)
        host.channel.check.assert_not_called()
        host.set_auto_check(True)
        host.tick(86401)
        first = host.check
        host.request(dict(id=7, action="update.check"))
        self.assertIs(host.check, first)
        first.result(timeout=4)
        host.tick(86402)
        host.set_auto_check(True)
        host.tick(86403)
        self.assertIsNone(host.check)
        host.set_auto_check(False)
        host.tick(2 * 86400)
        self.assertIsNone(host.check)
        host.request(dict(id=8, action="update.check"))
        host.check.result(timeout=4)
        host.tick(2 * 86400 + 1)
        self.assertEqual(self.events[-1], {"update":{"state":"current"}})
        host.tick(3 * 86400)
        self.assertEqual(host.channel.check.call_count, 2)

    def finish_preparation(self, host):
        host.check.result(timeout=4)
        host.tick(0)
        self.assertIsNone(host.pending_update)
        self.assertIn({"update":{"state":"preparing", "version":"2.3.4", "progress":0}}, self.events)
        host.preparing.exception(timeout=4)
        host.tick(1)

    def test_automatic_preparation_notifies_only_when_verified_and_never_restarts_itself(self):
        host = self.scheduled_host("2.3.4")
        self.finish_preparation(host)
        self.assertEqual(host.pending_update, "2.3.4")
        self.assertEqual(host.update_version, "2.3.4")
        self.assertEqual(self.events[-1]["update"], {"state":"ready", "version":"2.3.4"})
        host.tick(86400)
        host.request(dict(id=1, action="update.check"))
        self.prepare.assert_called_once_with(host.channel)
        host.channel.check.assert_called_once()
        host.choose_file.assert_not_called()
        self.apply.assert_not_called()
        self.quit.assert_not_called()

    def test_auto_disabled_during_check_or_preparation_never_prompts_or_applies(self):
        host = self.scheduled_host("2.3.4")
        host.check.result(timeout=4)
        host.set_auto_check(False)
        host.tick(0)
        self.prepare.assert_not_called()
        self.assertNotIn("2.3.4", str(self.events))
        host = self.scheduled_host("2.3.4")
        host.check.result(timeout=4)
        host.tick(0)
        host.set_auto_check(False)
        host.preparing.result(timeout=4)
        host.tick(1)
        self.assertIsNone(host.pending_update)
        self.assertIsNone(host.update_version)
        self.prepare.return_value.discard.assert_called_once()
        self.apply.assert_not_called()

    def test_incomplete_release_and_failed_checks_have_no_tray_badge_or_tip(self):
        from updates import NoPackage
        host = self.scheduled_host(NoPackage(), TimeoutError())
        for now in (0, 3601):
            if now:
                host.tick(now - 1)
            host.check.exception(timeout=4)
            host.tick(now)
            self.assertIsNone(host.update_version)
            self.assertIsNone(host.pending_update)

    def test_disabled_channel_never_schedules_a_poll(self):
        host = self.scheduled_host(enabled=False)
        host.channel.feed = ""
        host.set_auto_check(True)
        host.tick(86400)
        self.assertIsNone(host.check)

    def test_manual_update_works_with_auto_off_and_only_one_confirmed_restart(self):
        host = self.scheduled_host("2.3.4", enabled=False)
        host.request(dict(id=1, action="update.restart", confirm=True))
        self.assertIn("error", self.events[-1])
        host.request(dict(id=2, action="update.check"))
        self.finish_preparation(host)
        self.assertIsNone(host.pending_update)
        host.request(dict(id=3, action="update.restart", confirm=False))
        self.apply.assert_not_called()
        host.request(dict(id=4, action="update.restart", confirm=True))
        host.request(dict(id=5, action="update.restart", confirm=True))
        self.assertIn("error", self.events[-1])
        self.quit.assert_not_called()
        host.applying.result(timeout=4)
        host.tick(2)
        self.apply.assert_called_once_with(self.prepare.return_value)
        self.quit.assert_called_once()
        host.choose_file.assert_not_called()

    def test_preparation_failure_can_be_retried_and_never_shows_private_paths(self):
        host = self.scheduled_host("2.3.4", "2.3.4")
        self.prepare.side_effect = [ValueError("private"), self.prepare.return_value]
        self.finish_preparation(host)
        self.assertEqual(self.events[-1]["update"]["state"], "failed")
        self.assertNotIn("private", str(self.events))
        host.request(dict(id=2, action="update.check"))
        self.finish_preparation(host)
        self.assertEqual(self.events[-1]["update"]["state"], "ready")
        self.apply.assert_not_called()

    def test_download_does_not_block_tools_and_keeps_progress_when_dialog_is_closed(self):
        from threading import Event
        gate = Event()
        host = self.scheduled_host("2.3.4")
        self.addCleanup(gate.set)
        self.prepare.side_effect = lambda channel: (gate.wait(4), self.prepare.return_value)[1]
        host.check.result(timeout=4)
        host.tick(0)
        host.channel.progress = 57
        host.tick(86400)
        self.assertEqual(self.events[-1]["update"]["progress"], 57)
        host.request(dict(id=4, action="records", key=self.key))
        host.job[1].result(timeout=4)
        host.tick(86401)
        self.assertEqual(self.events[-1]["id"], 4)
        self.assertIn("result", self.events[-1])
        host.channel.check.assert_called_once()
        gate.set()
        host.preparing.result(timeout=4)
        host.tick(86402)
        host.close()
        self.prepare.return_value.discard.assert_called_once()
        self.quit.assert_not_called()

    def test_restart_errors_and_cancelled_authentication_keep_current_window_open(self):
        from desktop_update import AuthorizationError
        host = self.scheduled_host("2.3.4")
        self.finish_preparation(host)
        self.apply.side_effect = [AuthorizationError("private"), OSError("private")]
        for n, state in enumerate(("ready", "failed")):
            host.request(dict(id=n+1, action="update.restart", confirm=True))
            host.applying.exception(timeout=4)
            host.tick(n+2)
            self.assertEqual(self.events[-1]["update"]["state"], state)
            self.assertIn("error", self.events[-1]["update"])
            self.assertNotIn("private", str(self.events))
            self.quit.assert_not_called()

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

    def test_record_pages_and_filtered_exports_use_the_same_complete_snapshot(self):
        monitor = self.server.monitor
        path = monitor.sessions["abc"].path
        reports = monitor.reports
        for i in range(1, 31):
            reports.add_response(dict(object="response", id=str(i), model="other"))
        reports.add_response(dict(object="response", id="38", model="DEMO"))
        reports.captured[hashlib.sha256(b"41").hexdigest()] = frozenset()
        reports.by_turn["abc", "t1"] = frozenset({"turn-model"})
        full = Session("abc")
        full.read(path, full=True)
        rows = [history_row(call, full, reports) for call in reversed(full.calls)]
        first = self.tools.records(self.key, page=1)
        self.assertEqual((first["total"], first["missing"], first["noModel"], first["different"]),
                         (41, 9, 1, 30))
        self.assertEqual(len(first["rows"]), 25)
        self.assertEqual(first["rows"][0]["response"], "41")
        snapshot = first["snapshot"]
        path.write_bytes(b"")
        reports.by_turn.clear()
        reports.add_response(dict(object="response", id="32", model="changed"))
        for differences in (False, True):
            expected = [r for r in rows if not differences or is_difference(r)]
            received = []
            for page in (1, 2):
                view = self.tools.records(self.key, page=page, differences=differences, snapshot=snapshot)
                self.assertEqual((view["page"], view["pages"], view["filtered"], view["differences"]),
                                 (page, 2, len(expected), differences))
                received.extend(view["rows"])
            self.assertEqual(received, [dict(zip((key for key, _ in COLUMNS), r), difference=is_difference(r))
                                        for r in expected])
            out = self.home/"saved.csv"
            self.assertEqual(self.tools.export_file(self.key, differences, out, snapshot=snapshot), len(expected))
            export_csv(self.home/"reference.csv", expected)
            self.assertEqual(out.read_bytes(), (self.home/"reference.csv").read_bytes())

    def test_only_requested_rows_are_formatted_and_monitor_can_refresh_during_matching(self):
        from model_audit import Reports
        compare = Reports.compare

        def while_idle(reports, call, **kwargs):
            self.assertFalse(self.server.lock.locked())
            return compare(reports, call, **kwargs)

        with patch.object(Reports, "compare", while_idle), patch("details.batch_usd", return_value=1) as price:
            first = self.tools.records(self.key, page=1)
            self.assertEqual(price.call_count, 25)
            with patch.object(Session, "read", side_effect=AssertionError("reopened log")):
                view = self.tools.records(self.key, page=1, differences=True, snapshot=first["snapshot"])
                self.assertEqual((view["filtered"], view["pages"], view["rows"]), (0, 1, []))
                self.assertEqual(price.call_count, 25)
                self.tools.records(self.key, page=2, snapshot=first["snapshot"])
                self.assertEqual(price.call_count, 41)
        with self.assertRaises(ValueError):
            self.tools.records(self.key, page=3, snapshot=first["snapshot"])

    def test_raw_differences_include_selected_model_mismatch_without_collected_reply(self):
        path = self.server.monitor.sessions["abc"].path
        context = dict(timestamp="1970-01-01T00:00:00.000Z", type="turn_context",
                       payload=dict(turn_id="t1", model="other"))
        path.write_bytes((json.dumps(context, separators=(",", ":"))+"\n").encode()+path.read_bytes())
        page = self.tools.records(self.key, page=1, differences=True)
        self.assertEqual((page["different"], page["missing"], len(page["rows"])), (41, 41, 25))

    def test_csv_failure_does_not_leave_a_partial_file_or_replace_existing_data(self):
        def incomplete():
            yield ("=example", "内容")
            raise OSError("read interrupted")

        path = self.home/"report.csv"
        path.write_bytes(b"previous")
        before = set(self.home.iterdir())
        with self.assertRaises(OSError):
            export_csv(path, incomplete())
        self.assertEqual(path.read_bytes(), b"previous")
        self.assertEqual(set(self.home.iterdir()), before)

    def test_raw_csv_preserves_literal_values_empty_fields_and_unicode_whitespace(self):
        path = self.home/"literal.csv"
        values = ["", "普通,文字", '换行\r\n"内容"', " =x", "\u3000-X", "\t@y", "+3", None, 0, 0.03]
        export_csv(path, [values])
        with path.open(encoding="utf-8-sig", newline="") as stream:
            header, result = csv.reader(stream)
        self.assertEqual(header, [label for _, label in COLUMNS])
        self.assertEqual(result, ["", "普通,文字", '换行\r\n"内容"', "' =x", "'\u3000-X", "'\t@y", "'+3",
                                  "", "0", "0.03"])

    def test_short_log_does_not_clone_other_sessions_or_hash_the_same_receipt_twice(self):
        class LargeIndex(dict):
            def copy(self):
                raise AssertionError("copied the entire unrelated index")

            def __iter__(self):
                raise AssertionError("scanned the entire unrelated index")

        reports = self.server.monitor.reports
        reports.by_id = LargeIndex.fromkeys([f"id-{n}" for n in range(100)])
        reports.captured = LargeIndex.fromkeys([f"other-{n}" for n in range(100)])
        reports.by_turn = LargeIndex.fromkeys([(str(n), "t1") for n in range(100)])
        reports.offsets = LargeIndex()
        reports.by_turn["abc","t1"] = frozenset({"notice"})
        reports.add_response(dict(object="response", id="41", model="demo"))
        reports.captured[hashlib.sha256(b"41").hexdigest()] = frozenset({("other", "WS response.model")})
        reports.captured[hashlib.sha256(b"40").hexdigest()] = frozenset()
        with patch("model_audit.hashlib.sha256", wraps=hashlib.sha256) as hashed:
            first = self.tools.records(self.key, page=1)
        self.assertEqual((first["rows"][0]["status"], first["rows"][0]["notice"]), ("回报有差异", "notice"))
        self.assertEqual((first["different"], first["noModel"], first["missing"]), (1, 1, 39))
        self.assertEqual(sum(c.args == (b"41",) for c in hashed.call_args_list), 1)

    def test_refresh_reads_only_new_complete_lines_and_rechecks_previous_evidence(self):
        monitor = self.server.monitor
        path = monitor.sessions["abc"].path
        first = self.tools.records(self.key, page=1)
        monitor.reports.add_response(dict(object="response", id="41", model="new"))
        line = usage(42, 100, 141)
        with patch.object(Session, "feed", autospec=True, side_effect=Session.feed) as feed:
            second = self.tools.records(self.key, page=1)
            self.assertEqual(second["rows"][0]["reported"], "new")
            self.assertNotEqual(second["snapshot"], first["snapshot"])
            with path.open("ab") as stream:
                stream.write(line[:-1])
            self.assertEqual(self.tools.records(self.key, page=1)["total"], 41)
            feed.assert_not_called()
            with path.open("ab") as stream:
                stream.write(b"\n")
            latest = self.tools.records(self.key, page=1)
            self.assertEqual((latest["total"], latest["rows"][0]["response"]), (42, "42"))
            self.assertEqual(feed.call_count, 1)
        replacement = path.with_suffix(".new")
        replacement.write_bytes(path.read_bytes().replace(b'"response_id":"42"', b'"response_id":"99"'))
        replacement.replace(path)
        self.assertEqual(self.tools.records(self.key, page=1)["rows"][0]["response"], "99")
        path.write_bytes(b"")
        empty = self.tools.records(self.key, page=1)
        self.assertEqual((empty["total"], empty["pages"], empty["rows"]), (0, 1, []))

    def test_interrupted_append_keeps_the_displayed_snapshot_until_a_successful_retry(self):
        path = self.server.monitor.sessions["abc"].path
        view = self.tools.records(self.key, page=1)
        with path.open("ab") as stream:
            stream.write(usage(42, 15, 56) + usage(43, 15, 71))
        feed = Session.feed

        def interrupted(source, line):
            feed(source, line)
            if b'"response_id":"42"' in line:
                raise OSError("interrupted")

        with patch.object(Session, "feed", interrupted), self.assertRaises(OSError):
            self.tools.records(self.key, page=1)
        self.assertEqual(self.tools.records(self.key, page=1, snapshot=view["snapshot"]), view)
        latest = self.tools.records(self.key, page=1)
        self.assertEqual((latest["total"], latest["rows"][0]["response"]), (43, "43"))

    def test_native_record_pages_reject_stale_versions_and_close_releases_the_log(self):
        import gc
        import weakref

        out = self.home/"report.csv"
        choose = Mock(return_value=out)
        host = self.actions(choose)

        def request(action="records", **fields):
            data = dict(id=7, action=action, key=self.key, **fields)
            host.request(parse_request("u", "u", json.dumps(data)))
            if host.job:
                host.job[1].exception(timeout=5)
                host.tick(1)
            message = self.events.pop()
            self.assertEqual(message["id"], 7)
            return message

        first = request(page=1, differences=False, snapshot=None)["result"]
        token = first["snapshot"]
        self.assertEqual(len(first["rows"]), 25)
        self.assertEqual(request(page=2, differences=False, snapshot=token)["result"]["rows"][0]["response"], "16")
        self.assertIn("error", request(page=3, differences=False, snapshot=token))
        refreshed = request(page=1, differences=False, snapshot=None)["result"]
        latest = refreshed["snapshot"]
        self.assertNotEqual(latest, token)
        self.assertIn("error", request(page=1, differences=True, snapshot=token))
        self.assertIn("error", request("export", differences=False, snapshot=token))
        self.assertIn("error", request("export", differences=False))
        choose.assert_not_called()
        self.assertFalse(request("records.close", snapshot=token)["result"])
        self.assertEqual(request("export", differences=False, snapshot=latest)["result"], 41)
        self.assertEqual(len(out.read_text("utf-8-sig").splitlines()), 42)
        source = weakref.ref(host.tools.source)
        records = weakref.ref(host.tools.snapshot)
        self.assertTrue(request("records.close", snapshot=latest)["result"])
        gc.collect()
        self.assertIsNone(source())
        self.assertIsNone(records())
        self.assertIn("error", request(page=1, differences=False, snapshot=latest))

    def test_page_and_export_are_limited_to_the_original_session(self):
        page = self.tools.records(self.key, page=1)
        token = page["snapshot"]
        with self.assertRaises(ValueError):
            self.tools.records("b"*16, page=1, snapshot=token)
        with self.assertRaises(ValueError):
            self.tools.export_file("b"*16, False, self.home/"out.csv", snapshot=token)
        self.assertFalse((self.home/"out.csv").exists())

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
