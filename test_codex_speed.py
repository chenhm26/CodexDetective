import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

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
