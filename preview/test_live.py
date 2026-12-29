import json
import threading
import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from http.client import HTTPConnection

from codex_speed import Session
from model_audit import Reports
from test_codex_speed import event, usage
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

    def test_missing_model_is_not_filled_from_client(self):
        view = row(self.s,self.reports,8)
        self.assertEqual((view["requested"],view["reported"],view["rate"],view["batch"]),
                         ("model-request","未采集",2.0,30.0))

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
