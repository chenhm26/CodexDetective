import json
import csv
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from codex_speed import Monitor, Session
from details import export_csv, history_row, is_difference
from model_audit import Reports, response_fields
from test_codex_speed import event, record, usage


def response(response_id, model, **extra):
    return {"type": "response.completed", "response": {"id": response_id, "model": model, **extra}}


def write_events(path, *events):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, thread_id, target, feedback_log_body)")
        db.executemany("INSERT INTO logs(thread_id,target,feedback_log_body) "
                       "VALUES('abc','codex_api::sse::responses',?)", [
            ("SSE event: " + json.dumps(event) if isinstance(event, dict) else event,) for event in events
        ])


def sample(second, name, turn="t1"):
    line = json.loads(usage(second, 100, 100, turn))
    line["payload"]["model"] = name
    return (json.dumps(line, separators=(",", ":")) + "\n").encode()


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.s = Session("abc")
        self.s.feed(event(1, "task_started", turn_id="t1"))
        self.s.feed(record(2, "turn_context", {"turn_id": "t1", "model": "chosen", "effort": "high"}))
        self.s.feed(sample(5, "sent"))
        self.reports = Reports()

    def test_sampling_model_never_claimed_as_returned(self):
        call = self.s.calls[-1]
        self.assertEqual((call.selected, call.requested, call.effort), ("chosen", "sent", "high"))
        self.assertEqual(self.reports.compare(call).status, "未知")

    def test_turn_switch_clears_local_selection_and_previous_call(self):
        self.s.feed(event(10, "task_started", turn_id="t2"))
        self.assertIsNone(self.s.latest)
        self.s.feed(sample(11, "other", turn="t2"))
        self.assertEqual(self.s.latest.selected, "")
        self.assertEqual(self.s.calls[0].selected, "chosen")

    def test_matching_response_id_even_when_another_response_is_newer(self):
        self.reports.add_response(response("5", "served"))
        self.reports.add_response(response("6", "other"))
        result = self.reports.compare(self.s.latest)
        self.assertEqual((result.reported, result.status), ("served", "名称不同"))

    def test_shared_verdict_depends_on_sources_and_request_but_never_on_another_import(self):
        for rid in ("5", "6"):
            self.reports.add_response(response(rid, "sent"), "日志 ")
        live = self.reports.copy_for_live()
        first = live.compare(self.s.latest)
        self.assertIs(first, live.compare_response("6", "sent"))
        self.assertEqual(live.compare_response("6", "other").status, "名称不同")
        self.assertEqual(live.compare_response("5", "").status, "缺请求名")
        live.import_text(json.dumps(response("5", "sent")))
        self.assertEqual(live.compare(self.s.latest).source, "导入 response.model、日志 response.model")
        self.assertEqual(self.reports.compare(self.s.latest).source, "日志 response.model")
        self.reports.add_response(response("6", "changed"), "日志 ")
        self.assertEqual(self.reports.compare_response("6", "sent").status, "回报有差异")
        self.assertEqual(live.compare_response("6", "sent"), first)

    def test_turn_notices_already_handed_off_are_stable_after_more_log_entries(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs_2.sqlite"
        write_events(path)
        def notify(model):
            with closing(sqlite3.connect(path)) as db, db:
                body = f"session{{turn.id=t1}}: server reported model {model} (matches requested model)"
                db.execute("INSERT INTO logs(thread_id,target,feedback_log_body) "
                           "VALUES('abc','codex_core::session',?)", (body,))
            self.reports.update(path)
        notify("first")
        previous = self.reports.turn_models("abc", "t1")
        live = self.reports.copy_for_live()
        notify("next")
        self.assertEqual(previous, {"first"})
        self.assertEqual(live.turn_models("abc", "t1"), previous)
        self.assertEqual(self.reports.turn_models("abc", "t1"), {"first", "next"})
        self.assertEqual(self.reports.compare(self.s.latest).status, "未知")

    def test_response_header_and_body_disagreement_is_preserved(self):
        self.reports.add_response(response("5", "returned", headers={"OpenAI-Model": "other"}))
        self.assertEqual(self.reports.compare(self.s.latest).status, "回报有差异")

    def test_single_value_response_header_array(self):
        self.reports.add_response(response("5", None, headers={"X-OpenAI-Model": ["server"]}))
        self.assertEqual(self.reports.compare(self.s.latest).reported, "server")

    def test_csv_preserves_response_id_and_protects_against_spreadsheet_formulas(self):
        row = history_row(self.s.latest, self.s, self.reports)
        self.assertTrue(is_difference(row))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.csv"
            export_csv(path, [row[:-1] + ("=BAD()",)])
            with path.open("r", encoding="utf-8-sig", newline="") as file:
                header, data = list(csv.reader(file))
            self.assertEqual(len(header), len(data))
            self.assertEqual(data[-2:], ["5", "'=BAD()"])

    def test_no_model_from_untrusted_text_or_local_model_fields(self):
        for fake in [{"type": "message", "model": "fake", "id": "5"},
                     {"response": {"model": "fake", "id": "5"}},
                     {"type": "response.output_text.delta", "delta": "server reported model fake"},
                     {"type": "response.completed", "response": {"id": "5", "output": [{"model": "fake"}]}}]:
            self.assertFalse(response_fields(fake))
        self.s.feed(record(6, "response_item", response("5", "fake")))
        self.assertEqual(self.reports.compare(self.s.latest).status, "未知")

    def test_raw_response_object_with_same_id(self):
        self.reports.add_response({"object": "response", "id": "5", "model": "sent"})
        self.assertEqual(self.reports.compare(self.s.latest).status, "同名")

    def test_import_sse_ignores_deltas_and_marks_origin(self):
        data = 'event: response.completed\ndata: ' + json.dumps(response("5", "served")) + '\n\ndata: [DONE]'
        self.reports.import_text(data)
        self.assertEqual(self.reports.compare(self.s.latest).source, "导入 response.model")

    def test_import_pretty_json_looks_only_at_the_response_object(self):
        self.reports.import_text(json.dumps({"object": "response", "id": "5", "model": "sent",
                                             "output": [response("5", "fake")]}, indent=4))
        self.assertEqual(self.reports.compare(self.s.latest).reported, "sent")

    def test_turn_level_notice_is_scoped_and_never_guessed_per_response(self):
        self.s.feed(event(6, "model_reroute", from_model="sent", to_model="other"))
        self.assertIn("other", self.s.reroutes["t1"])
        self.assertEqual(self.reports.compare(self.s.latest).status, "未知")

    def test_incremental_runtime_logs_require_trusted_source_and_matching_context(self):
        with tempfile.TemporaryDirectory() as folder, closing(
            sqlite3.connect(Path(folder) / "logs_2.sqlite")
        ) as db:
            path = Path(folder) / "logs_2.sqlite"
            db.execute("CREATE TABLE logs(id INTEGER PRIMARY KEY, thread_id, target, feedback_log_body)")
            body = "session{turn.id=t1}: server reported model alpha while requested model was sent"
            add = "INSERT INTO logs(thread_id,target,feedback_log_body) VALUES(?,?,?)"
            db.execute(add, ("abc", "codex_core::session", body))
            db.execute(add, ("abc", "codex_core::tools", body.replace("alpha", "wrong")))
            db.commit()
            self.reports.update(path)
            self.assertEqual(self.reports.turn_models("abc", "t1"), {"alpha"})
            self.assertFalse(self.reports.turn_models("abc", "t2"))
            self.assertEqual(self.reports.compare(self.s.latest).status, "未知")
            raw = "SSE event: " + json.dumps(response("5", "beta"))
            db.execute(add, ("abc", "codex_api::sse::responses", raw))
            db.commit()
            self.reports.update(path)
            self.assertEqual(self.reports.compare(self.s.latest).reported, "beta")

    def test_new_runtime_database_does_not_inherit_the_previous_row_number(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "logs_2.sqlite"
        write_events(path, response("original", "first"))
        self.reports.update(path)
        live = self.reports.copy_for_live()
        with patch("model_audit.json.loads", side_effect=AssertionError("replayed first scan")):
            live.update(path)
        for count in (1, 3):
            new = folder / "replacement.sqlite"
            rid = str(count)
            write_events(new, response(rid, "second"), *[response("tail", "third")] * (count - 1))
            new.replace(path)
            for reports in (live, self.reports):
                reports.update(path)
                self.assertEqual(reports.compare_response(rid, "second").status, "同名")
                self.assertEqual(reports.position, count)
        self.assertEqual(live.compare_response("original", "first").status, "同名")

    def test_unrelated_stream_chunks_are_not_decoded_and_escaped_fields_still_match(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs_2.sqlite"
        delta = {"type":"response.output_text.delta", "delta":"partial", "response_id":"5"}
        escaped = r'SSE event: {"resp\u006fnse":{"id":"5","model":"sent"},"type":"resp\u006fnse.created"}'
        bare = {"object":"response", "id":"bare", "model":"bare-model"}
        write_events(path, *([delta] * 80), escaped, bare,
                     {"type":"response.incomplete", "response":{"id":"short", "model":"partial"}})
        with patch("model_audit.json.loads", wraps=json.loads) as parse:
            self.reports.update(path)
            self.reports.update(path)
        self.assertEqual(parse.call_count, 3)
        self.assertEqual(self.reports.compare(self.s.latest).status, "同名")
        self.assertEqual(self.reports.compare_response("bare", "bare-model").status, "同名")
        self.assertEqual(self.reports.compare_response("short", "partial").status, "同名")
        self.assertEqual(self.reports.position, 83)

    def test_malformed_runtime_rows_do_not_block_the_next_matching_response(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs_2.sqlite"
        malformed = 'SSE event: {"type":"response.completed","response":' + "[" * 1500
        binary = ("SSE event: " + json.dumps(response("5", "wrong"))).encode()
        write_events(path, binary, malformed, response("\ud800", "wrong"))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO logs(target,feedback_log_body) VALUES('codex_api::sse::responses',CAST(? AS TEXT))",
                       (binary + b"\xff",))
        write_events(path, response("5", "sent"))
        self.reports.update(path)
        self.assertEqual(self.reports.compare(self.s.latest).status, "同名")
        self.assertEqual(set(self.reports.by_id), {"5"})
        self.assertEqual(self.reports.position, 5)

    def test_manual_import_skips_an_invalid_id_without_recording_it(self):
        data = json.dumps([response("\ud800", "invalid"), response("5", "sent")])
        self.assertEqual(self.reports.import_text(data), 1)
        self.assertEqual(set(self.reports.by_id), {"5"})

    def test_busy_model_log_does_not_hide_the_live_speed(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "sessions").mkdir()
        path = home / "sessions" / "local.jsonl"
        path.write_bytes(sample(5, "sent"))
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES ('abc','label','sent',?,5,0)", (str(path),))
        monitor = Monitor(home)
        monitor.capture_dir = home / "capture"
        with patch.object(monitor.reports, "update", side_effect=PermissionError("busy")):
            self.assertEqual(monitor.refresh(6), ["模型日志 PermissionError"])
        self.assertEqual(monitor.sessions["abc"].minute_tokens(6), 100)

    def test_full_history_keeps_models_separate_with_same_session(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout-abc.jsonl"
            path.write_bytes(record(1, "turn_context", {"turn_id": "t1", "model": "first"})
                             + sample(2, "first") + event(3, "task_started", turn_id="t2")
                             + record(4, "turn_context", {"turn_id": "t2", "model": "second"})
                             + sample(5, "second", turn="t2"))
            s = Session("abc")
            s.read(path, full=True)
            self.assertEqual([c.selected for c in s.calls], ["first", "second"])
