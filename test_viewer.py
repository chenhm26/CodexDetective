"""Exercise the same monitor, capture and request operations used by the integrated view."""

import hashlib
import json
import runpy
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from codex_speed import Monitor, Session
from desktop_actions import DesktopActions, parse_request
from preview.history import digest
from preview.live import LiveServer
from test_audit import sample, response
from test_codex_speed import event, record, usage


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.monitor = Monitor(self.home)
        self.monitor.refresh = Mock(return_value=[])
        self.server = self.enterContext(LiveServer(0, b"", self.monitor))
        self.messages = []
        self.enterContext(patch("desktop_actions.capture_target"))
        self.actions = DesktopActions(self.server, self.messages.append, Mock(), Mock())
        self.addCleanup(self.actions.close)
        self.session = Session("abc")
        self.session.model = "selected"
        self.monitor.sessions["abc"] = self.session
        self.key = digest("abc")[:16]

    def refresh(self, now=20):
        with patch("preview.live.time.time", return_value=now):
            return json.loads(self.server.read_sessions(1))

    def command(self, action, **fields):
        url = f"http://127.0.0.1:{self.server.server_port}/"
        data = parse_request(url, url, json.dumps(dict(id=1, action=action, **fields)))
        if data:
            self.actions.request(data)

    def result(self):
        self.actions.job[1].result(timeout=4)
        self.actions.tick(1)
        return next(item["result"] for item in self.messages if "result" in item)

    def test_legacy_entry_opens_main_app_without_loading_tk(self):
        with patch.dict(sys.modules, {"tkinter": None}), patch("tokki.main", return_value=0) as start:
            with self.assertRaises(SystemExit) as end:
                runpy.run_path(str(Path(__file__).with_name("viewer.py")), run_name="__main__")
        self.assertEqual(end.exception.code, 0)
        start.assert_called_once_with()

    def test_refresh_updates_row_and_removes_inactive_sessions(self):
        self.session.name = "会话 A"
        self.session.feed(usage(10, 600, 600))
        row = self.refresh()["rows"][0]
        self.assertEqual((row["name"], row["rate"]), ("会话 A", 10.0))
        self.monitor.sessions.clear()
        self.assertEqual(self.refresh(21)["rows"], [])

    def test_missing_index_is_reported_without_creating_a_database(self):
        self.server.monitor = Monitor(self.home)
        with self.assertRaises(sqlite3.OperationalError):
            self.refresh()
        self.assertFalse(list(self.home.iterdir()))

    def test_refresh_is_scheduled(self):
        self.refresh()
        self.refresh(20.5)
        self.monitor.refresh.assert_called_once_with(20, 1)
        self.refresh(21)
        self.assertEqual(self.monitor.refresh.call_count, 2)

    def test_old_batch_is_labelled_as_stale_and_minute_rate_falls_to_zero(self):
        self.session.feed(event(6, "task_started", turn_id="t1"))
        self.session.feed(usage(10, 100, 100))
        data = self.refresh(100)
        row = data["rows"][0]
        self.assertEqual((row["batch"], row["rate"]), (25.0, 0.0))
        self.assertGreaterEqual(data["time"] - row["at"], 60)

    def test_ended_turn_is_not_shown_as_running_despite_recent_output(self):
        self.session.feed(usage(10, 100, 100))
        self.session.feed(event(11, "task_complete"))
        self.assertTrue(self.refresh()["rows"][0]["finished"])

    def test_model_source_and_selection_do_not_replace_each_other(self):
        self.session.feed(sample(5, "requested"))
        row = self.refresh()["rows"][0]
        self.assertEqual((row["model"], row["requested"], row["reported"]),
                         ("selected", "requested", "未采集"))
        self.monitor.reports.add_response(response("5", "different"))
        self.assertEqual(self.refresh(21)["rows"][0]["status"], "名称不同")

    def test_session_history_reads_from_start_and_marks_unknowns(self):
        path = self.home / "sessions" / "rollout-abc.jsonl"
        path.parent.mkdir()
        path.write_bytes(record(1, "turn_context", {"turn_id": "t1", "model": "first"})
                         + sample(3, "first") + sample(5, "second"))
        self.session.path = path
        self.command("records", key=self.key)
        rows = self.result()["rows"]
        self.assertEqual([r["requested"] for r in rows], ["second", "first"])
        self.assertEqual([r["reported"] for r in rows], ["未采集", "未采集"])

    @patch("desktop_actions.launch_desktop")
    def test_cancel_capture_cannot_launch_or_stop_codex(self, launch):
        self.command("capture.start", confirm=False)
        self.actions.tick(1)
        launch.assert_not_called()
        self.assertEqual(self.actions.capture.phase, "idle")

    @patch("desktop_actions.launch_desktop")
    @patch("desktop_actions.desktop_running", return_value=True)
    def test_while_app_is_running_the_user_can_cancel_waiting(self, running, launch):
        self.command("capture.start", confirm=True)
        self.actions.capture.pending.result(timeout=4)
        self.actions.tick(0)
        self.actions.tick(1)
        if self.actions.capture.pending:
            self.actions.capture.pending.result(timeout=4)
        running.assert_called_once()
        self.command("capture.cancel")
        self.actions.tick(5)
        self.assertEqual(self.actions.capture.phase, "idle")
        launch.assert_not_called()

    def test_active_marker_shows_capture_state(self):
        self.monitor.reports.active = True
        self.assertTrue(self.refresh()["capturing"])
        self.command("capture.start", confirm=True)
        self.assertEqual(self.actions.capture.phase, "idle")

    @patch("desktop_actions.launch_desktop")
    @patch("desktop_actions.desktop_running", return_value=False)
    def test_capture_launches_once_after_user_confirms_and_desktop_exits(self, running, launch):
        self.command("capture.start", confirm=True)
        for now in range(1, 7):
            self.actions.tick(now)
            if self.actions.capture.pending:
                self.actions.capture.pending.result(timeout=4)
        launch.assert_called_once_with(self.home)
        self.assertEqual(self.actions.capture.phase, "connecting")
        self.monitor.reports.active = True
        self.actions.tick(7)
        self.assertEqual(self.actions.capture.phase, "idle")

    def test_received_but_missing_model_is_not_marked_uncaptured(self):
        self.session.feed(sample(5, "sent"))
        self.monitor.reports.captured[hashlib.sha256(b"5").hexdigest()] = set()
        self.assertEqual(self.refresh()["rows"][0]["reported"], "未返回模型")

    @patch("desktop_actions.run_probe")
    def test_cancelled_probe_does_not_make_a_request(self, run):
        self.command("probe", key=self.key, model="selected", confirm=False)
        self.assertIsNone(self.actions.job)
        run.assert_not_called()

    @patch("desktop_actions.run_probe", return_value="独立检测成功")
    def test_probe_result_never_backfills_the_original_chat(self, run):
        self.session.feed(sample(5, "sent"))
        self.command("probe", key=self.key, model="selected", confirm=True)
        self.assertEqual(self.result(), "独立检测成功")
        run.assert_called_once_with("selected")
        self.assertEqual(self.refresh()["rows"][0]["reported"], "未采集")
