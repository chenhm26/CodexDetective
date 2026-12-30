import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from http.client import HTTPConnection

from codex_speed import Session
from model_audit import Reports
from peak_records import PeakRecords
from test_codex_speed import event, record, usage
from preview.live import Handler, LiveServer, snapshot, allowed, row, preview_running


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.reports = Reports()
        self.s = Session("abc")
        self.s.name = "会话 A"
        self.s.model = "model-setting"
        self.s.feed(event(1,"task_started",turn_id="private-turn"))
        self.s.feed(usage(5,120,120,turn="private-turn").replace(
            b'"thread_id"', b'"model":"model-request","thread_id"'))

    def test_activity_is_scoped_to_current_turn_and_never_includes_tool_contents(self):
        self.s.feed(event(6,"exec_command_begin",turn_id="other",call_id="hidden"))
        self.assertIsNone(row(self.s,self.reports,6)["activity"])
        self.s.feed(event(7,"exec_command_begin",call_id="hidden",command=["secret"]))
        view = row(self.s,self.reports,8)
        self.assertEqual((view["activity"],view["startedAt"]),("tool",1))
        self.assertNotIn("hidden", json.dumps(view))
        self.assertNotIn("secret", json.dumps(view))
        self.s.feed(event(10,"exec_command_end",call_id="hidden"))
        self.assertIsNone(row(self.s,self.reports,11)["activity"])
        self.s.feed(event(12,"turn_aborted"))
        self.assertEqual(row(self.s,self.reports,13)["outcome"],"aborted")
        self.s.feed(event(14,"task_started",turn_id="after"))
        self.assertIsNone(row(self.s,self.reports,15)["outcome"])
        self.s.feed(event(16,"task_complete",turn_id="after"))
        self.assertEqual(row(self.s,self.reports,17)["outcome"],"complete")

    def test_anonymous_tail_compaction_uses_only_exact_matching_replay(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rollout-abc.jsonl"
        path.write_bytes(event(1, "task_started", turn_id="t1") + usage(2, 10, 10)
                         + record(20, "response_item", {"text": "x" * 550000})
                         + record(270, "response_item", {"text": "waiting"})
                         + event(350, "context_compacted") + usage(354, 10, 20)
                         + event(520, "context_compacted") + usage(524, 10, 30)
                         + event(870, "context_compacted") + usage(874, 10, 40))
        live, full = Session("abc"), Session("abc")
        live.read(path, 900)
        full.read(path, 900, full=True)
        self.assertEqual(row(live, self.reports, 900, full=full)["compaction"]["count"], 3)
        # A missing turn total blocks cost reconstruction, not confirmed compactions.
        live.total = None
        self.assertEqual(row(live, self.reports, 900, full=full)["compaction"]["count"], 3)
        with path.open("ab") as stream:
            stream.write(event(890, "task_complete", turn_id="t1"))
        live.read(path, 900)
        self.assertIsNone(row(live, self.reports, 900, full=full)["compaction"])

    def test_older_replay_does_not_mask_a_new_live_compaction(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rollout-abc.jsonl"
        path.write_bytes(event(1, "task_started", turn_id="t1") + event(50, "context_compacted")
                         + usage(55, 10, 10) + event(100, "context_compacted"))
        live, full = Session("abc"), Session("abc")
        full.read(path, 120, full=True)
        with path.open("ab") as stream:
            stream.write(event(130, "context_compacted"))
        live.read(path, 132)
        self.assertEqual(row(live, self.reports, 132, full=full)["compaction"]["count"], 3)

    def test_only_compaction_statistics_reach_the_live_view(self):
        for t in (6, 16, 26):
            self.s.feed(record(t, "compacted", dict(message="hidden content", compaction_response_id="private-"+str(t))))
        self.s.feed(usage(30, 7, 127, turn="private-turn"))
        view = row(self.s, self.reports, 31)
        self.assertEqual(view["compaction"], {"count": 3, "auto": False, "at": 26})
        self.assertNotIn("private-", json.dumps(view))
        self.assertNotIn("hidden content", json.dumps(view))

    def test_missing_model_is_not_filled_from_client(self):
        view = row(self.s,self.reports,8)
        self.assertEqual((view["requested"],view["reported"],view["rate"],view["batch"]),
                         ("model-request","未采集",2.0,30.0))

    def models(self, now, reports=None):
        counts = {}
        view = row(self.s, reports or self.reports, now, model_counts=counts)
        self.assertNotIn("private-turn", json.dumps(view))
        models = counts[view["key"]].groups
        self.assertEqual(sum(tokens for tokens, _ in models.values()), view["minute_tokens"])
        return models

    def test_peak_prefers_reply_over_request_and_never_borrows_local_replies_for_remote(self):
        self.assertEqual(self.models(8), {"model-request": (120, "requested")})
        self.reports.add_response({"object":"response","id":"5","model":"gpt-6-luna"})
        self.assertEqual(self.models(9), {"gpt-6-luna": (120, "reported")})
        self.assertEqual(self.models(9, Reports()), {"model-request": (120, "requested")})
        self.reports.add_response({"object":"response","id":"5","model":"other"})
        self.assertEqual(self.models(10), {"": (120, "conflict")})

    def test_peak_uses_the_choice_at_output_time_and_only_positive_batches_in_the_minute(self):
        self.s.feed(record(7, "turn_context", dict(turn_id="second",model="gpt-6-luna")))
        self.s.feed(usage(8, 60, 60, turn="second"))
        self.s.feed(record(9, "turn_context", dict(turn_id="third",model="gpt-6.3-astra")))
        self.s.feed(usage(10, 0, 0, turn="third"))
        self.s.feed(usage(11, 90, 90, turn="fourth"))
        self.assertEqual(self.models(10), {"model-request": (120, "requested"), "gpt-6-luna": (60, "selected")})
        self.assertEqual(self.models(65), {"gpt-6-luna": (60, "selected"), "": (90, "unknown")})
        self.assertEqual(self.models(71), {})

    def test_peak_includes_batches_beyond_the_trimmed_chart_and_discards_invalid_model_names(self):
        self.reports.add_response({"object":"response","id":"5","model":"gpt-6-luna"})
        self.s.feed(record(6, "turn_context", dict(turn_id="next",model="private words")))
        for t in range(7, 41):
            self.s.feed(usage(t, 1, t, turn="next"))
        del self.s.calls[:-30]
        self.assertEqual(self.models(41), {"gpt-6-luna": (120, "reported"), "": (34, "unknown")})

    def test_cached_minute_tracks_future_expiry_and_replacement_outside_the_chart(self):
        cache = {}
        def measure(session, now, reports):
            counts = {}
            view = row(session, reports, now, model_counts=counts, cache=cache)
            return counts[view["key"]].groups

        def session(name):
            current = Session("abc")
            current.feed(usage(5, 120, 120).replace(b'"thread_id"', b'"model":"' + name + b'","thread_id"'))
            current.feed(usage(55, 80, 200))
            for t in range(10, 41):
                current.feed(usage(t, 1, t))
            del current.calls[:-30]
            return current

        local = session(b"first")
        self.assertEqual(measure(local, 41, self.reports), {"first":(120,"requested"), "":(31,"unknown")})
        with patch("preview.live.batch_model", side_effect=AssertionError("duplicate model lookup")):
            self.assertEqual(measure(local, 54, self.reports), {"first":(120,"requested"), "":(31,"unknown")})
        self.assertEqual(measure(local, 55, self.reports)[""], (111,"unknown"))
        replacement = session(b"second")
        self.assertIn("second", measure(replacement, 56, self.reports))
        self.reports.add_response({"object":"response","id":"5","model":"observed"})
        self.assertIn("observed", measure(replacement, 57, self.reports))
        self.reports.changed.clear()
        self.assertIn("second", measure(replacement, 58, Reports()))
        self.assertEqual(measure(replacement, 65, self.reports), {"":(111,"unknown")})
        self.assertEqual(measure(replacement, 110, self.reports), {"":(80,"unknown")})
        self.assertEqual(measure(replacement, 115, self.reports), {})

    def test_identical_model_names_merge_without_claiming_all_batches_were_verified(self):
        self.reports.add_response({"object":"response","id":"5","model":"GPT-6-Luna"})
        self.s.feed(record(6, "turn_context", dict(turn_id="second",model="gpt-6-luna")))
        self.s.feed(usage(7, 30, 30, turn="second"))
        self.assertEqual(self.models(7), {"gpt-6-luna": (150, "selected")})

    def test_late_evidence_replaces_only_the_same_window_and_restores_earlier_best(self):
        with tempfile.TemporaryDirectory() as folder:
            singles = PeakRecords(Path(folder)).singles
            def measure(t, session):
                counts = {}
                view = row(session, self.reports, t, model_counts=counts)
                return singles.observe([view], t, model_counts=counts)

            earlier = Session("other")
            earlier.feed(usage(2, 60, 60, thread="other").replace(
                b'"thread_id"', b'"model":"model-request","thread_id"'))
            measure(3, earlier)
            self.assertEqual(measure(6, self.s)["singleModel"]["name"], "model-request")
            self.reports.add_response({"object":"response","id":"5","model":"gpt-6-luna"})
            result = measure(7, self.s)
            self.assertEqual(result["singleAt"], 6)
            self.assertEqual(result["singleModel"], dict(name="gpt-6-luna", source="reported"))
            self.assertEqual([(p["model"]["name"], p["speed"], p["at"]) for p in result["byModel"]],
                             [("gpt-6-luna", 20, 6), ("model-request", 10, 3)])
            self.assertEqual(PeakRecords(Path(folder)).singles.observe([], 8), result)
            self.reports.add_response({"object":"response","id":"5","model":"another"})
            conflict = measure(9, self.s)
            self.assertEqual(conflict["singleModel"]["source"], "conflict")
            self.assertEqual(conflict["byModel"], result["byModel"][1:])
            self.assertEqual(PeakRecords(Path(folder)).singles.observe([], 10), conflict)

    def test_corrected_model_survives_failed_save_and_does_not_reassign_a_different_tied_batch(self):
        with tempfile.TemporaryDirectory() as folder:
            singles = PeakRecords(Path(folder)).singles
            def measure(t):
                counts = {}
                view = row(self.s, self.reports, t, model_counts=counts)
                return singles.observe([view], t, model_counts=counts)

            measure(6)
            self.reports.add_response({"object":"response","id":"5","model":"luna"})
            with patch("peak_records.sqlite3.connect", side_effect=OSError):
                failed = measure(7)
            self.assertTrue(failed["singleError"])
            self.assertEqual(failed["singleModel"]["name"], "luna")
            saved = measure(8)
            self.s.feed(usage(66, 120, 120, turn="another"))
            self.reports.add_response({"object":"response","id":"66","model":"astra"})
            tied = measure(67)
            self.assertEqual(tied["singleModel"], saved["singleModel"])
            self.assertEqual(tied["singleAt"], 6)
            self.assertEqual([p["model"]["name"] for p in tied["byModel"]], ["luna", "astra"])
            self.assertEqual(PeakRecords(Path(folder)).singles.observe([], 68), tied)

    def test_cancelled_page_read_only_ignores_client_disconnects(self):
        request = Mock()
        for error in (BrokenPipeError(),ConnectionResetError(),ConnectionAbortedError()):
            request.wfile.write.side_effect = error
            Handler.send_payload(request,200,b"page")
        request.wfile.write.side_effect = OSError("storage")
        with self.assertRaisesRegex(OSError,"storage"):
            Handler.send_payload(request,200,b"page")

    def test_minute_tokens_survive_turn_changes_and_expire_at_sixty_seconds(self):
        self.s.feed(event(8, "task_started", turn_id="second"))
        self.s.feed(usage(9, 2, 2, turn="second"))
        self.assertEqual([row(self.s, self.reports, t)["minute_tokens"] for t in (64, 65, 69)],
                         [122, 2, 0])

    def test_minute_tokens_include_batches_outside_the_recent_chart(self):
        for t in range(6, 41):
            self.s.feed(usage(t, 1, t, turn="private-turn"))
        view = row(self.s, self.reports, 41)
        self.assertEqual((view["minute_tokens"], len(view["recent"])), (155, 30))

    def test_matching_response_and_no_raw_id(self):
        self.reports.add_response({"object":"response","id":"5","model":"model-request"})
        m = SimpleNamespace(sessions={"abc":self.s},reports=self.reports)
        view = snapshot(m,10,[])
        self.assertEqual(view["rows"][0]["status"],"同名")
        self.assertNotIn("private-turn",json.dumps(view))
        self.assertNotIn("abc",json.dumps(view))

    def test_finished_session_is_identifiable_after_expiration(self):
        self.s.feed(event(12,"task_complete"))
        view = row(self.s,self.reports,65)
        self.assertTrue(view["finished"])
        self.assertEqual(view["rate"],0)
        self.assertEqual(view["total"],120)

    def test_unnamed_threads_hide_their_identifier(self):
        self.s.name = self.s.thread[:8]
        self.assertEqual(row(self.s,self.reports,8)["name"],"未命名会话")

    def test_running_preview_is_detected_without_reading_sessions(self):
        with LiveServer(0, b'<div id="root"></div>', None) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                self.assertTrue(preview_running(server.server_port))
            finally:
                server.shutdown()
                worker.join()

    def test_http_client_resumes_only_from_its_own_last_snapshot(self):
        monitor = SimpleNamespace(sessions={"abc":self.s}, reports=self.reports, home=None,
                                  refresh=Mock(return_value=[]))
        with LiveServer(0, b"", monitor) as server:
            server.remote = None
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            def fetch(now, base=None, compact=False):
                headers = {"X-Codex-Monitor":"1"}
                if base:
                    headers["X-Monitor-Base"] = base
                if compact:
                    headers["X-Monitor-Recent"] = "1"
                conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                try:
                    with patch("preview.live.time.time",return_value=now):
                        conn.request("GET", "/sessions/1", headers=headers)
                        response = conn.getresponse()
                        self.assertEqual(response.status,200)
                        return json.loads(response.read())
                finally:
                    conn.close()
            try:
                first = fetch(9)
                delta = fetch(10, first["revision"])
                self.assertEqual((delta["rows"],delta["order"]), ([],[first["rows"][0]["key"]]))
                self.assertEqual(fetch(10)["rows"], first["rows"])
                self.s.feed(usage(11,30,150,turn="private-turn"))
                changed = fetch(12,delta["revision"],compact=True)
                row = changed["rows"][0]
                self.assertEqual((row["keepRecent"],len(row["recent"])),(1,1))
                self.assertEqual(fetch(12,delta["revision"],compact=True), changed)
                same = fetch(12,changed["revision"],compact=True)
                self.assertEqual((same["revision"], same["rows"]), (changed["revision"], []))
                self.s.feed(event(13,"task_complete"))
                legacy = fetch(14,changed["revision"])["rows"][0]
                self.assertTrue(legacy["finished"])
                self.assertNotIn("keepRecent",legacy)
                self.assertEqual(len(legacy["recent"]),2)
                self.assertNotIn("base",fetch(15,first["revision"],compact=True))
            finally:
                server.shutdown()
                worker.join()

    def test_waiting_is_not_a_model_mismatch(self):
        self.s.feed(event(9,"task_started",turn_id="new"))
        view = row(self.s,self.reports,12)
        self.assertEqual((view["reported"],view["status"],view["total"]),("待回报","待回报",None))

    def test_header_has_only_current_meter_without_the_wallet(self):
        report = dict(plan="pro",at=50,balance=123,windows=[
            dict(reset=90,used=22,minutes=10080),dict(reset=30,used=99,minutes=300)])
        m = SimpleNamespace(sessions={},reports=self.reports)
        view = snapshot(m,60,[],report)
        self.assertEqual(view["meter"],dict(plan="pro",at=50,minutes=10080,used=22))
        self.assertIsNone(snapshot(m,100,[],report)["meter"])
        self.assertNotIn("balance",json.dumps(view))

    def test_week_confirmation_follows_the_active_week_even_if_the_short_meter_is_primary(self):
        report = dict(plan="pro",at=50,identified=True,weekConfirmedAt=42,windows=[
            dict(reset=90,used=2,minutes=10080),dict(reset=95,used=70,minutes=300)])
        m = SimpleNamespace(sessions={},reports=self.reports)
        view = snapshot(m,60,[],report)
        self.assertEqual(view["meter"]["minutes"],300)
        self.assertEqual([w.get("weekConfirmedAt") for w in view["meters"]],[42,None])
        self.assertNotIn("weekConfirmedAt",json.dumps(snapshot(m,91,[],report)))

    def test_local_origin_required(self):
        headers = {"Host":"127.0.0.1:5279","X-Codex-Monitor":"1","Sec-Fetch-Site":"same-origin"}
        self.assertTrue(allowed(headers,5279))
        for override in [{"Host":"other.test:5279"},{"Sec-Fetch-Site":"cross-site"},
                         {"Origin":"http://other.test"},{"X-Codex-Monitor":""}]:
            self.assertFalse(allowed({**headers,**override},5279))

    def test_history_requires_local_header_and_checks_params(self):
        def fetch(params, now):
            return {"items":[], "page":int(params.get("page","1"))}
        with LiveServer(0, b"", None, SimpleNamespace(query=fetch)) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for query, headers, code in [("",{},403),("?page=2",{"X-Codex-Monitor":"1"},200),
                                              ("?page=abc",{"X-Codex-Monitor":"1"},400)]:
                    conn = HTTPConnection("127.0.0.1",server.server_port)
                    try:
                        conn.request("GET","/history"+query,headers=headers)
                        res=conn.getresponse()
                        self.assertEqual(res.status,code)
                        if code == 200:
                            self.assertEqual(json.loads(res.read())["page"],2)
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                worker.join()
