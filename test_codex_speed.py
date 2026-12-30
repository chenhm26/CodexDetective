import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from codex_speed import Monitor, Session


def zstd_frame(data):
    """A single uncompressed Zstandard block for deterministic small fixtures."""
    assert len(data)<131072
    return (b"\x28\xb5\x2f\xfd\xa0"+len(data).to_bytes(4,"little")
            +(len(data)*8+1).to_bytes(3,"little")+data)


def event(second, kind, **values):
    data = {"type": kind, **values}
    return record(second, "event_msg", data)


def usage(second, count, total, turn="t1", thread="abc"):
    return record(second, "token_usage_record", {
        "thread_id": thread, "turn_id": turn, "response_id": str(second),
        "usage": {"input_tokens": 9000, "output_tokens": count, "reasoning_output_tokens": 10},
        "turn_token_usage": {"output_tokens": total},
    })


def record(second, kind, data):
    return (json.dumps({
        "timestamp": f"1970-01-01T00:{second // 60:02}:{second % 60:02}.000Z",
        "ordinal": 7, "type": kind, "payload": data,
    }, separators=(",", ":")) + "\n").encode()


class CompactionTests(unittest.TestCase):
    def setUp(self):
        self.s = Session("abc")
        self.s.feed(event(1, "task_started", turn_id="t1"))

    def compact(self, at, key, **extra):
        self.s.feed(record(at, "compacted", {"compaction_response_id": key, **extra}))

    def test_usage_must_increase_after_the_first_of_three_compressions(self):
        self.s.feed(usage(3, 20, 20))
        for t in (5, 150, 605):
            self.compact(t, str(t), trigger="auto")
        self.assertIsNone(self.s.compaction_status(605))
        self.s.feed(usage(606, 10, 30))
        self.assertIsNone(self.s.compaction_status(606))
        self.compact(610, "last", trigger="auto")
        self.assertEqual(self.s.compaction_status(610), {"count": 3, "auto": True, "at": 610})
        self.assertIsNone(self.s.compaction_status(1211))

    def test_duplicate_manual_foreign_and_replayed_context_are_ignored(self):
        self.compact(10, "first")
        self.s.feed(event(10, "context_compacted"))
        self.compact(25, "first")
        self.compact(30, "manual", trigger="manual")
        self.s.feed(event(30, "context_compacted"))
        self.compact(45, "other", latest_token_usage_record={"turn_id": "t0"})
        self.compact(46, "elsewhere", latest_token_usage_record={"thread_id": "abc2"})
        self.s.feed(record(50, "response_item", {"text": "context_compacted"}))
        self.s.feed(usage(51, 20, 20))
        self.compact(52, "second")
        self.assertIsNone(self.s.compaction_status(52))
        self.s.feed(event(55, "context_compacted", turn_id="t1"))
        self.assertEqual(self.s.compaction_status(55), {"count": 3, "auto": False, "at": 55})
        self.s.feed(event(56, "turn_aborted", turn_id="t1"))
        self.assertIsNone(self.s.compaction_status(56))

    def test_new_turn_and_deadline_never_inherit_old_compressions(self):
        for t in (2, 5, 10):
            self.s.feed(event(t, "context_compacted", trigger="auto"))
        self.s.feed(usage(11, 15, 15))
        self.assertIsNone(self.s.compaction_status(10))
        self.assertTrue(self.s.compaction_status(11)["auto"])
        self.s.feed(event(12, "task_started", turn_id="next"))
        self.s.feed(usage(13, 10, 10, turn="next"))
        self.assertIsNone(self.s.compaction_status(14))

    def test_first_live_read_covers_ten_minutes_but_meter_stays_at_one(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout-abc.jsonl"
            filler = record(390, "response_item", {"text": "x" * 550000})
            path.write_bytes(event(1, "task_started", turn_id="t1") + event(2, "context_compacted") +
                             usage(3, 7, 7) + event(300, "context_compacted") + filler +
                             usage(400, 10, 17) + usage(590, 10, 27) + event(600, "context_compacted"))
            s = Session("abc")
            s.read(path, 600)
            self.assertEqual(s.compaction_status(600)["count"], 3)
            self.assertEqual(s.minute_tokens(600), 10)

    def test_cold_tail_begins_with_identified_compaction_before_first_counter(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rollout-abc.jsonl"
        prefix = (event(1, "task_started", turn_id="t1") + usage(2, 10, 10)
                  + record(20, "response_item", {"text": "x" * 550000})
                  + record(270, "response_item", {"text": "waiting"}))
        tail = (usage(354, 10, 20) + event(520, "context_compacted", turn_id="t1")
                + usage(524, 10, 30) + event(870, "context_compacted", turn_id="t1")
                + usage(874, 10, 40))
        for first in (event(350, "context_compacted", turn_id="t1"),
                      record(350, "compacted", {"latest_token_usage_record": {"turn_id": "t1", "thread_id": "abc"}})):
            path.write_bytes(prefix + first + tail)
            live, full = Session("abc"), Session("abc")
            live.read(path, 900)
            full.read(path, 900, full=True)
            self.assertEqual(live.compaction_status(900), full.compaction_status(900))
            self.assertEqual(live.compaction_status(900)["count"], 3)
            self.assertEqual((live.minute_tokens(900), len(live.calls)), (10, 3))

    def test_cold_compaction_never_inherits_another_thread_or_turn(self):
        for first in (dict(turn_id="t1", thread_id="other"), dict(turn_id="old"),
                      dict(turn_id="t1", latest_token_usage_record={"turn_id": "old"}),
                      dict(turn_id="t1", trigger="manual"), dict(turn_id="t1", latest_token_usage_record={"thread_id":"other"})):
            session = Session("abc")
            session.feed(event(350, "context_compacted", **first))
            session.feed(usage(354, 10, 20))
            session.feed(event(520, "context_compacted", turn_id="t1"))
            session.feed(event(870, "context_compacted", turn_id="t1"))
            self.assertIsNone(session.compaction_status(900))


class SpeedTests(unittest.TestCase):
    def setUp(self):
        self.session = Session("abc")
        self.session.feed(event(1, "task_started", turn_id="t1"))
        self.session.feed(usage(5, 100, 100))
        self.session.feed(event(15, "token_count", info={"last_token_usage": {"output_tokens": 100}}))
        self.session.feed(usage(17, 80, 180))

    def test_latest_batch_uses_end_of_previous_tool_wait(self):
        self.assertEqual(self.session.batch_rate, 40)

    def test_minute_counts_only_outputs_once_even_with_reasoning(self):
        self.session.feed(usage(17, 80, 180))
        self.session.feed(usage(18, 600, 780, thread="different"))
        self.assertEqual(self.session.minute_rate(20), 3)

    def test_old_samples_drop_out_while_idle(self):
        self.assertAlmostEqual(self.session.minute_rate(65), 80 / 60)
        self.assertEqual(self.session.minute_rate(80), 0)

    def test_late_log_entry_does_not_count_after_its_window(self):
        self.session.feed(usage(6, 50, 230))
        self.assertEqual(self.session.minute_tokens(66), 80)

    def test_output_is_available_at_its_timestamp_and_expires_at_sixty_seconds(self):
        self.session.feed(usage(101, 394, 574))
        self.assertEqual([self.session.minute_tokens(t) for t in (100.978, 101, 160.999, 161)],
                         [0, 394, 394, 0])

    def test_new_turn_does_not_include_idle_gap(self):
        self.session.feed(event(18, "task_complete"))
        self.session.feed(event(41, "task_started", turn_id="t2"))
        self.assertIsNone(self.session.batch_rate)
        self.session.feed(usage(46, 120, 120, turn="t2"))
        self.assertEqual(self.session.batch_rate, 24)

    def test_no_invented_start_when_only_tail_is_available(self):
        tail = Session("abc")
        tail.feed(usage(50, 200, 300))
        self.assertIsNone(tail.batch_rate)

    def test_invalid_response_text_does_not_consume_a_batch_or_poison_the_live_view(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder)/"sample.jsonl"
            bad = json.loads(usage(20,120,300))
            bad["payload"]["model"] = "\ud800"
            bad["payload"]["turn_id"] = "wrong"
            log.write_bytes(json.dumps(bad,separators=(",",":")).encode()+b"\n"+usage(20,120,300))
            self.session.read(log)
            self.assertEqual((self.session.invalid_records,self.session.turn,self.session.latest.requested),
                             (1,"t1",""))

    def test_usage_is_independent_of_payload_key_order(self):
        line = json.loads(usage(19, 60, 240))
        line["payload"] = dict(reversed(line["payload"].items()))
        self.session.feed(json.dumps(line, separators=(",", ":")).encode())
        self.assertEqual(self.session.total, 240)

    def test_large_history_keeps_whole_minute_and_ignores_message_text(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "rollout-abc.jsonl"
            message = record(71, "response_item", {"type": "message", "text": "x" * 600000})
            log.write_bytes(usage(2, 500, 500) + message + usage(72, 60, 560) +
                            message + usage(78, 120, 680) + usage(80, 60, 740))
            tail = Session("abc")
            tail.read(log, 90)
            self.assertEqual(tail.minute_rate(90), 4)

    def test_current_batch_with_no_elapsed_time_has_no_rate(self):
        self.session.feed(event(23, "task_started", turn_id="t2"))
        self.session.feed(usage(23, 50, 50, turn="t2"))
        self.assertIsNone(self.session.batch_rate)

    def test_half_written_record_waits_for_newline(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "rollout-abc.jsonl"
            line = usage(20, 120, 300)
            log.write_bytes(line[:-8])
            self.session.read(log)
            self.assertEqual(self.session.total, 180)
            with log.open("ab") as stream:
                stream.write(line[-8:])
            self.session.read(log)
            self.session.read(log)
            self.assertEqual(self.session.total, 300)

    def test_damaged_lines_do_not_consume_a_response_or_corrupt_the_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "live.jsonl"
            bad = json.loads(usage(20, 120, 300))
            bad["payload"].update(turn_id="wrong", usage={"output_tokens": -5})
            bad_line = json.dumps(bad, separators=(",", ":")).encode() + b"\n"
            log.write_bytes(usage(19, 40, 220)[:-12] + b"\n" + bad_line + usage(20, 120, 300))
            self.session.read(log)
            self.session.read(log)
            self.assertEqual((self.session.turn, self.session.total, self.session.minute_tokens(22),
                              self.session.invalid_records), ("t1", 300, 300, 2))

    def test_unchanged_partial_record_is_not_read_again_until_its_file_changes(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder/"a.jsonl"
        record = usage(8,120,120)
        path.write_bytes(record[:-1])
        session = Session("abc")
        session.read(path)
        with patch.object(Path,"open",side_effect=AssertionError("rereading unfinished line")):
            session.read(path)
        self.assertEqual(session.offset,0)
        with path.open("ab") as f:
            f.write(b"\n")
        session.read(path)
        self.assertEqual((session.total,session.minute_tokens(10)),(120,120))

    def test_same_path_replacement_restarts_the_live_turn_even_when_size_and_time_match(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = home/"sessions/a.jsonl"
        path.parent.mkdir()
        path.write_bytes(usage(5,120,120))
        with closing(sqlite3.connect(home/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES('abc','a','m',?,10,0)",(str(path),))
        monitor = Monitor(home)
        monitor.capture_dir = home/"capture"
        self.assertEqual(monitor.refresh(10),[])
        replacement = path.with_name("new.jsonl")
        replacement.write_bytes(usage(6,230,230))
        info = path.stat()
        os.utime(replacement,ns=(info.st_atime_ns,info.st_mtime_ns))
        replacement.replace(path)
        self.assertEqual(monitor.refresh(11),[])
        current = monitor.sessions["abc"]
        self.assertEqual((current.total,current.minute_tokens(11)),(230,230))
        replacement.write_bytes(usage(7,300,300)+usage(8,40,340))
        replacement.replace(path)
        self.assertEqual(monitor.refresh(12),[])
        self.assertEqual([c.output for c in monitor.sessions["abc"].calls],[300,40])

    def test_file_changed_between_inspection_and_open_retries_from_the_start(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder/"session.jsonl"
        path.write_bytes(usage(1,20,20))
        current = Session("abc")
        current.read(path)
        with path.open("ab") as f:
            f.write(usage(2,20,40))
        other = folder/"new.jsonl"
        other.write_bytes(usage(3,30,30)+usage(4,40,70))
        original = Path.open
        def swap(log,*args,**kwargs):
            other.replace(path)
            return original(log,*args,**kwargs)
        with patch.object(Path,"open",swap):
            with self.assertRaises(OSError):
                current.read(path)
        current.read(path)
        self.assertEqual([c.output for c in current.calls],[30,40])

    def test_same_size_rewrite_does_not_keep_the_previous_full_turn_price(self):
        from preview.live import row
        from model_audit import Reports
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"a.jsonl"
        def priced(inputs):
            data = json.loads(usage(3,120,120))
            data["payload"].update(model="gpt-6.3-astra")
            data["payload"]["usage"].update(input_tokens=inputs,cached_input_tokens=0)
            return json.dumps(data,separators=(",",":")).encode()+b"\n"
        path.write_bytes(priced(100))
        live,full = Session("abc"),Session("abc")
        live.read(path)
        full.read(path,full=True)
        old = path.stat()
        path.write_bytes(priced(900))
        os.utime(path,ns=(old.st_atime_ns,old.st_mtime_ns+2_000_000_000))
        live.read(path)
        clean = Session("abc")
        clean.read(path)
        self.assertNotEqual(clean.turn_nano,full.turn_nano)
        self.assertEqual(row(live,Reports(),5,full=full)["turn_usd"],clean.turn_nano/1e9)

    def test_switching_rollouts_restarts_reading_even_at_the_same_size(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = (Path(folder) / name for name in ("a.jsonl", "b.jsonl"))
            a.write_bytes(usage(21, 120, 120))
            b.write_bytes(usage(22, 340, 340))
            session = Session("abc")
            session.read(a)
            session.read(b)
            self.assertEqual((session.total, session.minute_tokens(24)), (340, 340))

    def test_bad_index_entry_does_not_hide_other_sessions_or_later_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            log = home / "sessions" / "abc.jsonl"
            log.parent.mkdir()
            log.write_bytes(usage(1, 50, 50) + usage(2, 10, 60)[:-10] + b"\n" + usage(3, 20, 80))
            db = sqlite3.connect(home / "state_5.sqlite")
            try:
                db.execute("CREATE TABLE threads(id, name, model, rollout_path, updated_at, archived)")
                db.executemany("INSERT INTO threads VALUES (?,NULL,'model',?,10,0)",
                               [("abc", str(log)), ("missing", None),
                                ("outside", str(log.parent / ".." / "outside.jsonl"))])
                db.commit()
            finally:
                db.close()
            monitor = Monitor(home)
            for now in (11, 12):
                self.assertEqual(len(monitor.refresh(now)), 3)
                self.assertEqual(monitor.sessions["abc"].minute_tokens(now), 70)

    def test_slow_log_does_not_block_peers_or_reorder_results_after_file_errors(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = home / "sessions"
        root.mkdir()
        with closing(sqlite3.connect(home/"state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id, name, model, rollout_path, updated_at, archived)")
            for thread in ("a","b","c","d"):
                log = root / f"{thread}.jsonl"
                log.write_bytes(usage(5,60,60,thread=thread))
                db.execute("INSERT INTO threads VALUES (?,NULL,'m',?,5,0)",(thread,str(log)))
        monitor = Monitor(home)
        monitor.capture_dir = home/"capture"
        first_open = Path.open
        second_started = threading.Event()

        def open_log(path,*args,**kwargs):
            if path == root/"d.jsonl":
                self.assertTrue(second_started.wait(3),"another log should open while d is waiting")
            elif path == root/"c.jsonl":
                second_started.set()
            elif path == root/"b.jsonl":
                raise PermissionError("busy")
            return first_open(path,*args,**kwargs)

        with patch.object(Path,"open",open_log):
            errors = monitor.refresh(6)
        self.assertEqual(errors,["b  PermissionError"])
        self.assertEqual(list(monitor.sessions),["d","c","a"])
        self.assertEqual(monitor.refresh(7),[])
        self.assertEqual(list(monitor.sessions),["d","c","b","a"])
        self.assertEqual([s.total for s in monitor.sessions.values()],[60]*4)
        with patch.object(Path,"open",side_effect=AssertionError("unchanged log")):
            self.assertEqual(monitor.refresh(8),[])
        partial = usage(8,30,90,thread="a")
        with (root/"a.jsonl").open("ab") as stream:
            stream.write(partial[:-5])
        with (root/"d.jsonl").open("ab") as stream:
            stream.write(usage(8,50,110,thread="d"))
        self.assertEqual(monitor.refresh(9),[])
        self.assertEqual([s.total for s in monitor.sessions.values()],[110,60,60,60])
        with (root/"a.jsonl").open("ab") as stream:
            stream.write(partial[-5:])
        self.assertEqual(monitor.refresh(10),[])
        self.assertEqual([s.total for s in monitor.sessions.values()],[110,60,60,90])

    def test_live_and_history_reject_hardlinked_logs_and_retry_when_replaced(self):
        from preview.history import History
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = home/"sessions/a.jsonl"
        path.parent.mkdir()
        source = home/"other.jsonl"
        source.write_bytes(usage(3,120,120))
        path.hardlink_to(source)
        with closing(sqlite3.connect(home/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES('abc','n','m',?,10,0)",(str(path),))
        live = Monitor(home)
        history = History(home,home/"history.sqlite")
        live.capture_dir = history.capture = home/"capture"
        history.sync(10)
        self.assertEqual(history.query(dict(view="calls"),10)["total"]["count"],0)
        self.assertEqual(len(live.refresh(10)),1)
        self.assertFalse(live.sessions)
        path.unlink()
        path.write_bytes(usage(5,30,30))
        self.assertEqual(live.refresh(12),[])
        self.assertEqual(live.sessions["abc"].total,30)
        history.sync(12)
        self.assertEqual(history.query(dict(view="calls"),12)["total"]["tokens"],30)

    def test_only_newest_valid_entry_reads_each_thread_when_index_is_damaged(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = home / "sessions"
        root.mkdir()
        with closing(sqlite3.connect(home/"state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id, name, model, rollout_path, updated_at, archived)")
            for i,thread in enumerate(("abc","abc",None),1):
                log = root / f"{i}.jsonl"
                log.write_bytes(usage(i,i,i))
                db.execute("INSERT INTO threads VALUES (?,NULL,'m',?,?,0)",(thread,str(log),i))
            db.execute("INSERT INTO threads VALUES ('bad',NULL,'m',?,'invalid',0)",(str(log),))
            db.execute("UPDATE threads SET name=123,model=456 WHERE id='abc'")
        monitor = Monitor(home)
        monitor.capture_dir = home/"capture"
        self.assertEqual(len(monitor.refresh(6)),3)
        self.assertEqual([(k,s.total) for k,s in monitor.sessions.items()],[("abc",2)])
        self.assertEqual((monitor.sessions["abc"].name,monitor.sessions["abc"].model),("abc","—"))

    def test_discover_sessions_and_follow_append_independently(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            db = sqlite3.connect(home / "state_5.sqlite")
            db.execute("CREATE TABLE threads(id, name, model, rollout_path, updated_at, archived)")
            for thread, amount in [("abc", 60), ("def", 120)]:
                log = home / "sessions" / f"rollout-{thread}.jsonl"
                log.write_bytes(event(2, "task_started", turn_id="t1") +
                                usage(5, amount, amount, thread=thread))
                db.execute("INSERT INTO threads VALUES (?,?,?,?,?,0)",
                           (thread, None, "gpt", str(log), 5))
            db.commit()
            db.close()
            monitor = Monitor(home)
            monitor.refresh(10)
            with log.open("ab") as stream:
                stream.write(usage(9, 300, 420, thread="def"))
            monitor.refresh(12)
            self.assertEqual({k: s.total for k, s in monitor.sessions.items()},
                             {"abc": 60, "def": 420})


if __name__ == "__main__":
    unittest.main()
