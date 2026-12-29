import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from peak_records import ModelWindow, PeakRecords, reading


class PeakTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name)
        self.records = PeakRecords(self.profile)

    def test_reading_matches_active_dial_and_omits_unknown_or_finished(self):
        rows = [dict(minute_tokens=6000, name="private", rate=100.0),
                dict(origin="remote-control", minute_tokens=6462, rate=107.7),
                dict(origin="remote-control", minute_tokens=None, rate=None),
                dict(minute_tokens=120000, finished=True), dict(minute_tokens=0)]
        self.assertEqual(reading(rows), (2077, 3))
        self.assertEqual(reading(rows[2:4]), (0, 0))

    def test_session_peaks_use_each_reading_and_keep_first_time_across_restarts(self):
        singles = self.records.singles
        a = dict(key="a"*16, name="secret title", minute_tokens=15, rate=0.2)
        b = dict(key="b"*16, origin="remote-control", minute_tokens=6462, rate=107.7)
        result = singles.observe([a, b], 10.8)
        self.assertEqual(a["peak"], dict(speed=2, at=10))
        self.assertEqual(b["peak"], dict(speed=1077, at=10))
        self.assertEqual(result, dict(single=1077, singleAt=10, singleKey=b["key"], singleError=False))
        self.assertNotIn(b"secret title", singles.path.read_bytes())
        updated = dict(a, rate=99, minute_tokens=5940)
        self.assertEqual(singles.observe([updated], 20), result)
        self.assertEqual(updated["peak"], dict(speed=990, at=20))
        self.assertEqual(a["peak"]["speed"], 2)  # Deltas compare against the previous snapshot.
        again = PeakRecords(self.profile).singles
        self.assertEqual(again.observe([], 30), result)
        idle = dict(key=b["key"], minute_tokens=None, rate=None)
        ended = dict(key=a["key"], minute_tokens=8000, rate=133.3, finished=True)
        self.assertEqual(again.observe([idle, ended], 40), result)
        self.assertEqual(idle["peak"], b["peak"])
        self.assertEqual(ended["peak"], updated["peak"])
        with patch("peak_records.sqlite3.connect", side_effect=AssertionError("unnecessary I/O")):
            self.assertEqual(again.observe([updated, b], 50), result)
            self.assertEqual(updated["peak"]["at"], 20)

    def test_no_single_record_without_a_positive_measured_rate(self):
        singles = self.records.singles
        rows = [dict(key="c"*16, minute_tokens=None, rate=300),
                dict(key="b"*16, minute_tokens=0, rate=0),
                dict(key="a"*16, minute_tokens=1200, rate=20, finished=True)]
        self.assertEqual(singles.observe(rows, 1)["single"], 0)
        self.assertFalse(any("peak" in r for r in rows))
        self.assertFalse(singles.path.exists())

    def test_fastest_model_is_frozen_and_each_model_keeps_its_own_single_session_best(self):
        singles = self.records.singles
        luna = dict(name="gpt-6-luna", source="reported")
        astra = dict(name="gpt-6.3-astra", source="requested")
        def observe(now, tokens, model):
            row = dict(key="a", minute_tokens=tokens, rate=round(tokens/60, 1))
            counts = {"a": ModelWindow({model["name"]: (tokens, model["source"])}, (now,))}
            return singles.observe([row], now, model_counts=counts), row["peak"]

        observe(5, 6000, luna)
        observe(6, 4800, astra)
        result, peak = observe(7, 6000, astra)
        self.assertEqual(peak, dict(speed=1000, at=5, model=luna))
        self.assertEqual(result["singleModel"], luna)
        self.assertEqual(result["byModel"], [peak, dict(speed=1000, at=7, model=astra)])
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 9), result)
        self.assertEqual(observe(11, 7200, astra)[0]["singleModel"], astra)

    def test_different_tied_batches_in_one_second_cannot_relabel_the_first_winner(self):
        singles = self.records.singles
        def measure(t, batch, model, source):
            row = dict(key="a", minute_tokens=600, rate=10)
            window = ModelWindow({model: (600, source)}, (batch,))
            return singles.observe([row], t, model_counts={"a":window}), row["peak"]

        first, winner = measure(5.05, 1, "luna", "requested")
        measure(5.85, 2, "luna", "requested")
        corrected, displayed = measure(6.9, 2, "astra", "reported")
        self.assertEqual(displayed, winner)
        self.assertEqual(corrected["singleModel"], first["singleModel"])
        self.assertCountEqual([p["model"]["name"] for p in corrected["byModel"]], ["astra", "luna"])
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 8), corrected)

    def test_reopened_tie_cannot_overwrite_a_saved_peak_even_after_a_read_error(self):
        row = dict(key="a", minute_tokens=600, rate=10)
        old = {"a":ModelWindow({"luna": (600,"requested")}, (1,))}
        stored = self.records.singles.observe([row.copy()], 5, model_counts=old)
        for failed in (False, True):
            with self.subTest(failed=failed):
                singles = PeakRecords(self.profile).singles
                tied = {"a":ModelWindow({"luna": (600,"requested")}, (2,))}
                updated = {"a":ModelWindow({"astra": (600,"reported")}, (2,))}
                if failed:
                    with patch("peak_records.sqlite3.connect", side_effect=OSError):
                        self.assertTrue(singles.observe([row.copy()], 5, model_counts=tied)["singleError"])
                else:
                    singles.observe([row.copy()], 5, model_counts=tied)
                shown = singles.observe([row.copy()], 6, model_counts=updated)
                self.assertEqual(shown["singleModel"], stored["singleModel"])
                reopened = PeakRecords(self.profile).singles.observe([], 9)
                self.assertEqual(reopened["singleModel"], stored["singleModel"])

    def test_unchanged_measurements_retry_saving_without_rebuilding_the_scores(self):
        singles = self.records.singles
        values = dict(key="a", minute_tokens=4800, rate=80)
        window = ModelWindow({"luna": (3600,"reported"), "astra": (1200,"requested")}, (1, 2))
        with patch("peak_records.sqlite3.connect", side_effect=OSError):
            first = singles.observe([values.copy()], 5, model_counts={"a":window})
        self.assertTrue(first["singleError"])
        with patch("peak_records.peak_model", side_effect=AssertionError("unchanged window")):
            saved = singles.observe([values.copy()], 6, model_counts={"a":window})
            self.assertEqual(saved, dict(first, singleError=False))
            self.assertEqual(singles.observe([dict(values, finished=True)], 7, model_counts={"a":window}), saved)
        self.assertFalse(singles.active)
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 8), saved)

    def test_mixed_window_splits_by_model_without_summing_across_sessions(self):
        rows = [dict(key="a", minute_tokens=4800, rate=80), dict(key="b", minute_tokens=3000, rate=50),
                dict(key="c", minute_tokens=6000, rate=100, finished=True), dict(key="d", minute_tokens=None)]
        counts = {"a": {"luna": (3600, "reported"), "astra": (1200, "requested")},
                  "b": {"luna": (3000, "selected")}, "c": {"ended": (6000, "reported")},
                  "d": {"missing": (9000, "requested")}}
        result = self.records.singles.observe(rows, 1, model_counts={k: ModelWindow(v) for k, v in counts.items()})
        self.assertEqual(result["single"], 800)
        self.assertEqual(result["singleModel"], dict(name="astra / luna", source="mixed"))
        self.assertEqual(rows[0]["peak"]["model"], result["singleModel"])
        self.assertEqual([(r["model"]["name"], r["speed"]) for r in result["byModel"]],
                         [("luna", 600), ("astra", 200)])
        self.assertFalse(any("peak" in r for r in rows[2:]))

    def test_model_record_updates_below_overall_high_and_rescan_avoids_idle_io(self):
        row = dict(key="a", minute_tokens=12000, rate=200)
        singles = self.records.singles
        singles.observe([row], 10, model_counts={"a": ModelWindow({"luna": (12000, "reported")})})
        row.update(minute_tokens=6000, rate=100)
        counts = {"a": ModelWindow({"astra": (6000, "selected")}, (12,))}
        result = singles.observe([row], 12, model_counts=counts)
        self.assertEqual(result["byModel"][1]["model"], dict(name="astra", source="selected"))
        with patch("peak_records.sqlite3.connect", side_effect=AssertionError("unnecessary I/O")):
            self.assertEqual(singles.observe([row], 13, model_counts=counts), result)
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 15), result)

    def test_unknown_model_does_not_inflate_known_part_of_a_minute_and_pending_records_retry(self):
        row = dict(key="a", minute_tokens=6000, rate=100)
        counts = {"a": ModelWindow({"luna": (15, "selected"), "": (5985, "unknown")})}
        singles = self.records.singles
        with patch("peak_records.sqlite3.connect", side_effect=OSError):
            result = singles.observe([row], 9, model_counts=counts)
        self.assertTrue(result["singleError"])
        self.assertEqual(result["singleModel"]["source"], "partial")
        self.assertEqual(result["byModel"], [dict(speed=2, at=9, model=dict(name="luna", source="selected"))])
        self.assertFalse(singles.observe([], 10)["singleError"])
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 11), dict(result, singleError=False))

    def test_old_database_never_labels_a_previous_peak_with_current_model_or_breaks_old_writer(self):
        singles = self.records.singles
        with closing(sqlite3.connect(singles.path)) as db, db:
            db.execute("CREATE TABLE peaks(key TEXT PRIMARY KEY, speed INTEGER NOT NULL, at INTEGER NOT NULL)")
            db.execute("INSERT INTO peaks VALUES('a', 900, 1)")
        row = dict(key="a", minute_tokens=4800, rate=80, model="wrong")
        counts = {"a": ModelWindow({"luna": (4800, "reported")})}
        result = singles.observe([row], 2, model_counts=counts)
        self.assertEqual(row["peak"], dict(speed=900, at=1))
        self.assertNotIn("singleModel", result)
        self.assertEqual(result["byModel"][0]["speed"], 800)
        row.update(rate=100, minute_tokens=6000)
        singles.observe([row], 3, model_counts={"a": ModelWindow({"luna": (6000, "reported")})})
        with closing(sqlite3.connect(singles.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO peaks VALUES('a', 1200, 4)")
        self.assertNotIn("singleModel", PeakRecords(self.profile).singles.observe([], 5))

    def test_unwritable_single_storage_retries_even_if_the_task_left(self):
        singles = self.records.singles
        row = dict(key="a"*16, minute_tokens=120, rate=2)
        with patch("peak_records.sqlite3.connect", side_effect=OSError):
            self.assertTrue(singles.observe([row], 12)["singleError"])
            self.assertEqual(row["peak"], dict(speed=20, at=12))
            self.records.observe((20, 1), 12)
            self.assertFalse(self.records.view()["storageError"])
        self.assertFalse(singles.observe([], 30)["singleError"])
        self.assertEqual(PeakRecords(self.profile).singles.observe([], 40)["singleAt"], 12)

    def test_one_row_reuses_its_rate_but_multiple_rows_sum_before_rounding(self):
        self.assertEqual(reading([dict(minute_tokens=15, rate=0.2)]), (2, 1))
        self.assertEqual(reading([dict(minute_tokens=10, rate=0.2), dict(minute_tokens=5, rate=0.1)]), (3, 2))
        self.assertEqual(reading([dict(minute_tokens=8, rate=0.1)] * 2), (3, 2))

    def test_two_records_survive_restart_lower_scores_and_ties_do_not_move_dates(self):
        self.records.observe((2077, 6), 1234.8)
        self.records.observe((1300, 9), 4567)
        again = PeakRecords(self.profile)
        again.observe((2077, 9), 7000)
        again.observe((1000, 3), 8000)
        self.assertEqual(again.view(), dict(speed=2077, speedAt=1234, sessions=9, sessionsAt=4567,
                                            atSpeed=6, storageError=False))
        self.assertEqual(set(json.loads(again.path.read_text("utf-8"))),
                         {"speed", "speedAt", "sessions", "sessionsAt", "atSpeed"})

    def test_zero_speed_is_not_a_speed_record_and_idle_polls_do_not_write(self):
        self.records.observe((0, 0), 3)
        self.assertFalse(self.records.path.exists())
        self.records.observe((0, 2), 4)
        with patch("peak_records.save_json", side_effect=AssertionError):
            self.records.observe((0, 2), 5)
        self.assertIsNone(self.records.view()["speedAt"])
        self.assertEqual(self.records.view()["sessionsAt"], 4)

    def test_failed_save_keeps_highest_value_and_retries_on_lower_reading(self):
        with patch("peak_records.save_json", side_effect=OSError):
            self.records.observe((500, 2), 10)
        self.assertTrue(self.records.view()["storageError"])
        self.records.observe((10, 1), 11)
        self.assertEqual(PeakRecords(self.profile).view()["speed"], 500)
        self.assertFalse(self.records.view()["storageError"])

    def test_damaged_file_is_not_overwritten_or_trusted(self):
        for damaged in ('{', '{"speed": "abc"}', 'null'):
            self.records.path.write_text(damaged, "utf-8")
            again = PeakRecords(self.profile)
            again.observe((1, 1), 10)
            self.assertTrue(again.view()["storageError"])
            self.assertEqual(again.path.read_text("utf-8"), damaged)
