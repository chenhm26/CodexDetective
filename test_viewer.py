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
from peak_records import PeakRecords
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

    def test_two_readers_share_an_update_without_mixing_full_and_compact_rows(self):
        self.session.feed(sample(5, "req"))
        first = self.refresh(6)
        self.session.feed(sample(7, "req"))
        with patch("preview.live.time.time", return_value=8):
            def poll(compact):
                return self.server.read_sessions(1, first["revision"], compact=compact)
            compressed = poll(True)
            self.assertIs(poll(True), compressed)
            delta = json.loads(compressed)
            self.assertEqual(delta["rows"][0]["keepRecent"], 1)
            legacy = json.loads(poll(False))
            self.assertEqual(legacy["base"], first["revision"])
            self.assertNotIn("keepRecent", legacy["rows"][0])
            self.assertEqual(len(legacy["rows"][0]["recent"]), 2)
            complete = json.loads(self.server.read_sessions(1))
            self.assertNotIn("base", complete)
            self.assertEqual(complete["rows"], legacy["rows"])
            with patch("preview.live.json.dumps", side_effect=AssertionError("repeated encoding")):
                self.assertEqual(poll(True), compressed)
            unchanged = json.loads(self.server.read_sessions(1, complete["revision"], compact=True))
            self.assertEqual(unchanged["base"], unchanged["revision"])
            self.assertEqual((unchanged["rows"], unchanged["order"]), ([], [self.key]))
        self.assertEqual(self.monitor.refresh.call_count, 2)

    def test_cached_update_after_background_or_full_refresh_keeps_order_and_drops_old_bases(self):
        self.session.feed(sample(5, "req"))
        other = Session("other")
        self.monitor.sessions[other.thread] = other
        first = self.refresh(6)
        self.monitor.sessions.pop(other.thread)
        self.monitor.reports.add_response(response("5", "returned"))
        with patch("preview.live.time.time", return_value=7):
            with patch("preview.live.json.dumps", side_effect=AssertionError("encoded in tray")):
                self.server.read_sessions(1, background=True)
            delta = json.loads(self.server.read_sessions(1, first["revision"], compact=True))
        self.assertEqual(delta["base"], first["revision"])
        self.assertEqual(delta["order"], [self.key])
        self.assertEqual(delta["rows"][0]["status"], "名称不同")
        self.assertNotIn("keepRecent", delta["rows"][0])
        second = self.refresh(8)
        with patch("preview.live.time.time", return_value=8.2):
            reply = json.loads(self.server.read_sessions(1, delta["revision"], compact=True))
            self.assertEqual((reply["base"], reply["rows"]), (delta["revision"], []))
            for base in (first["revision"], "unrelated"):
                self.assertEqual(json.loads(self.server.read_sessions(1, base, compact=True)), second)
            self.assertNotIn("base", json.loads(self.server.read_sessions(24, delta["revision"])))
            self.server.cache.clear()
            self.assertNotIn("base", json.loads(self.server.read_sessions(1, delta["revision"])))

    def test_incremental_refresh_sends_changed_rows_and_expires_old_samples(self):
        self.session.feed(sample(5, "requested"))
        self.monitor.sessions["other"] = Session("other")
        first = self.refresh(10)
        def change(now, previous, hours=1):
            with patch("preview.live.time.time", return_value=now):
                return json.loads(self.server.read_sessions(hours, previous["revision"]))

        with patch.object(self.monitor.reports, "compare", wraps=self.monitor.reports.compare) as compare:
            steady = change(11, first)
            self.assertEqual((steady["base"], steady["rows"], steady["time"]), (first["revision"], [], 11))
            self.assertEqual(steady["order"], [r["key"] for r in first["rows"]])
            compare.assert_not_called()
        self.monitor.sessions.pop("other")
        self.monitor.reports.add_response(response("5", "different"))
        updated = change(12, steady)
        self.assertEqual(updated["order"], [self.key])
        self.assertEqual(updated["rows"][0]["status"], "名称不同")
        expired = change(65, updated)
        self.assertEqual(expired["rows"][0]["minute_tokens"], 0)
        for full in (change(66, first), change(67, expired, 24), self.refresh(68)):
            self.assertNotIn("base", full)
            self.assertEqual(full["rows"][0]["status"], "名称不同")

    def test_only_new_and_corrected_batches_need_a_fresh_comparison(self):
        for i in range(2,32):
            self.session.feed(sample(i,"requested"))
        self.refresh(32)
        reports = self.monitor.reports
        with patch.object(reports,"compare",wraps=reports.compare) as compare:
            reports.add_response(response("15","other"))
            self.session.feed(sample(32,"requested"))
            current = self.refresh(33)["rows"][0]["recent"]
            self.assertEqual([c.args[0].response for c in compare.call_args_list], ["15","32"])
            self.assertEqual(current[12]["status"],"名称不同")
            self.monitor.sessions.clear()
            self.refresh(34)
            self.assertFalse(self.server.recent)

    def test_minute_rechecks_only_new_or_corrected_batches_beyond_the_chart(self):
        self.server.peaks = PeakRecords(self.home / "peaks")
        self.server.leaderboard = Mock()
        for i in range(1, 41):
            self.session.feed(sample(i, "req"))
        first = self.refresh(41)
        self.assertEqual(len(first["rows"][0]["recent"]), 30)
        reports = self.monitor.reports
        with patch.object(reports, "compare", wraps=reports.compare) as compare:
            reports.add_response(response("elsewhere", "unrelated"))
            self.assertEqual(self.refresh(42)["peaks"], first["peaks"])
            compare.assert_not_called()
            reports.add_response(response("3", "corrected"))
            reports.add_response(response("25", "corrected"))
            updated = self.refresh(43)
            self.assertCountEqual([c.args[0].response for c in compare.call_args_list], ["3", "25"])
            self.assertEqual(updated["peaks"]["singleModel"], {"name":"corrected / req","source":"mixed"})
            self.assertEqual(updated["peaks"]["singleAt"], 41)
            compare.reset_mock()
            self.session.feed(sample(44, "req"))
            self.assertEqual(self.refresh(44)["rows"][0]["minute_tokens"], 4100)
            self.assertEqual([c.args[0].response for c in compare.call_args_list], ["44"])
            compare.reset_mock()
            self.assertEqual(self.refresh(62)["rows"][0]["minute_tokens"], 3900)
            compare.assert_not_called()
        self.monitor.sessions.clear()
        self.refresh(63)
        self.assertFalse(self.server.recent)

    def test_chart_and_full_minute_compute_one_receipt_per_response(self):
        self.server.peaks = PeakRecords(self.home / "peaks")
        self.server.leaderboard = Mock()
        for i in range(1, 41):
            self.session.feed(sample(i, "req"))
        captured = self.monitor.reports.captured
        captured[digest("2")] = frozenset({("actual", "WS response.model")})
        captured[digest("40")] = frozenset({("actual", "SSE response.model")})
        with patch("model_audit.hashlib.sha256", wraps=hashlib.sha256) as hashed:
            result = self.refresh(41)
        self.assertEqual(result["rows"][0]["reported"], "actual")
        self.assertEqual(result["peaks"]["singleModel"]["name"], "actual / req")
        receipts = [c.args[0] for c in hashed.call_args_list if c.args and c.args[0].isdigit()]
        self.assertCountEqual(receipts, [str(i).encode() for i in range(1, 41)])

    def test_compact_trend_slides_then_restores_late_corrections_and_full_views(self):
        for i in range(2,32):
            self.session.feed(sample(i,"requested"))
        first = self.refresh(32)
        def change(now, previous):
            with patch("preview.live.time.time",return_value=now):
                return json.loads(self.server.read_sessions(1,previous["revision"],compact=True))

        self.session.feed(sample(32,"requested"))
        delta = change(33,first)
        row = delta["rows"][0]
        self.assertEqual((row["keepRecent"],[c["at"] for c in row["recent"]]),(29,[32]))
        full = self.refresh(33)["rows"][0]
        self.assertNotIn("keepRecent",full)
        self.assertEqual(first["rows"][0]["recent"][-29:]+row["recent"],full["recent"])
        self.monitor.reports.add_response(response("15","other"))
        corrected = change(34,delta)
        self.assertNotIn("keepRecent",corrected["rows"][0])
        self.assertEqual(corrected["rows"][0]["recent"][12]["status"],"名称不同")
        expired = change(95,corrected)["rows"][0]
        self.assertEqual((expired["keepRecent"],expired["recent"],expired["rate"]),(30,[],0))
        restored = change(96,first)
        self.assertNotIn("base",restored)
        self.assertEqual(len(restored["rows"][0]["recent"]),30)

    def test_reused_remote_trend_cannot_inherit_local_response_evidence(self):
        self.session.feed(sample(5,"requested"))
        self.monitor.reports.add_response(response("5","requested"))
        self.assertEqual(self.refresh(10)["rows"][0]["status"],"同名")
        self.monitor.sessions.clear()
        self.session.activity_at = 11
        remote = [(self.session,"远程 A",11,False)]
        with patch.object(self.server.remote,"read",return_value=remote):
            self.assertEqual(self.refresh(11)["rows"][0]["status"],"未采集")
            with patch("preview.live.audit",side_effect=AssertionError("unchanged batch")):
                self.assertEqual(self.refresh(12)["rows"][0]["status"],"未采集")
            remote.clear()
            self.assertEqual(self.refresh(13)["rows"],[])
            self.assertFalse(self.server.recent)
        self.monitor.sessions["abc"] = self.session
        self.assertEqual(self.refresh(14)["rows"][0]["status"],"同名")

    def test_late_capture_rechecks_a_previous_batch_without_new_output(self):
        self.session.feed(sample(5, "requested"))
        self.session.feed(sample(6, "requested"))
        self.refresh()
        folder = self.home / "capture"
        folder.mkdir()
        record = {"sha256":hashlib.sha256(b"5").hexdigest(), "protocol":"WS"}
        log = folder / "evidence.jsonl"
        for now, expected in [(21, "未返回模型"), (22, "同名")]:
            with log.open("a") as stream:
                stream.write(json.dumps(record)+"\n")
            self.monitor.reports.read_capture(folder, now)
            recent = self.refresh(now)["rows"][0]["recent"]
            self.assertEqual([r["status"] for r in recent], [expected, "未采集"])
            record["model"] = "requested"

    def test_one_reply_does_not_invalidate_other_sessions_or_repeat_identical_checks(self):
        self.session.feed(sample(5, "requested"))
        other = Session("other")
        other.feed(sample(6,"model").replace(b'"abc"',b'"other"'))
        self.monitor.sessions[other.thread] = other
        self.refresh()
        reports = self.monitor.reports
        with patch.object(reports,"compare",wraps=reports.compare) as compare:
            reports.add_response(response("5","requested"))
            self.assertEqual(self.refresh(21)["rows"][0]["status"],"同名")
            self.assertEqual([c.args[0].response for c in compare.call_args_list],["5"])
            compare.reset_mock()
            reports.add_response(response("5","requested"))
            reports.add_response(response("unrelated","requested"))
            self.refresh(22)
            compare.assert_not_called()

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
