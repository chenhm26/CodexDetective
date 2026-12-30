import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from disk_watch import DiskWatch, MIB, Target, measure, targets


class DiskWatchTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = Target("logs", "日志", self.home, ("logs_*.sqlite*",))
        self.watch = DiskWatch(self.home, self.home / "profile")

    def sample(self, at, size, free, volume=1):
        with patch("disk_watch.targets", return_value=[self.target]), \
             patch("disk_watch.measure", return_value=(volume, size * MIB, free * MIB, 51200 * MIB, at - 3)):
            return self.watch.sample(at)["rows"][0]

    def test_large_single_jump_and_growth_with_stable_free_space_do_not_alert(self):
        self.sample(0, 0, 10000)
        self.assertFalse(self.sample(60, 300, 9700)["risk"])
        self.assertFalse(self.sample(120, 450, 9700)["risk"])
        self.assertFalse(self.sample(180, 650, 9500)["risk"])
        self.assertTrue(self.sample(240, 706, 9440)["risk"])

    def test_small_but_sustained_growth_matters_when_less_than_two_gib_free(self):
        self.sample(0, 0, 1000)
        self.sample(60, 32, 960)
        row = self.sample(120, 64, 920)
        self.assertEqual((row["risk"], row["growth"], row["seconds"]), (True, 64 * MIB, 120))
        self.assertFalse(self.sample(180, 64, 850)["risk"])

    def test_failed_sample_pause_volume_change_and_clock_reversal_reset_the_baseline(self):
        self.sample(0, 0, 1000)
        self.sample(60, 70, 920)
        with patch("disk_watch.targets", return_value=[self.target]), patch("disk_watch.measure", side_effect=OSError):
            result = self.watch.sample(120)
        self.assertTrue(result["rows"][0]["unavailable"])
        for t, volume in ((180, 1), (240, 2), (150, 2), (3000, 2)):
            self.assertIsNone(self.sample(t, 900, 250, volume)["growth"])

    def test_user_refresh_cannot_turn_one_minute_into_two_intervals(self):
        self.sample(0, 0, 1200)
        self.sample(3, 90, 1000)
        self.assertFalse(self.sample(60, 110, 900)["risk"])

    def test_manual_check_clears_trend_without_forgetting_the_displayed_folder(self):
        self.sample(0, 0, 1000)
        self.sample(60, 40, 960)
        with patch("disk_watch.targets", return_value=[self.target]), \
             patch("disk_watch.measure", return_value=(1, 80 * MIB, 920 * MIB, 51200 * MIB, 120)):
            row = self.watch.sample(120, track=False)["rows"][0]
        self.assertFalse(row["risk"])
        self.assertIsNone(row["growth"])
        self.assertFalse(self.watch.samples)
        self.assertEqual(self.watch.locations["logs"], self.home)
        self.assertIsNone(self.sample(180, 120, 880)["growth"])

    def test_counts_only_matching_files_without_reading_contents_or_following_links(self):
        for name, size in (("logs_2.sqlite", 3), ("logs_2.sqlite-wal", 5), ("auth.json", 11)):
            (self.home / name).write_bytes(b"x" * size)
        os.link(self.home / "auth.json", self.home / "logs_3.sqlite")
        with patch.object(Path, "open", side_effect=AssertionError("No content needed")):
            self.assertEqual(measure(self.target)[1], 8)
        self.assertTrue((self.home / "logs_2.sqlite-wal").is_file())

    def test_nested_staging_limit_does_not_report_a_partial_total(self):
        folder = self.home / "one" / "two"
        folder.mkdir(parents=True)
        (folder / "data").write_bytes(b"test")
        with self.assertRaises(OSError):
            measure(Target("staging", "temporary", self.home, ("*",), 1))

    def test_limit_does_not_turn_a_partial_directory_into_a_known_total(self):
        for i in range(3):
            (self.home / f"logs_{i}.sqlite").touch()
        with patch("disk_watch.MAX_ENTRIES", 2), self.assertRaises(OSError):
            measure(self.target)

    @unittest.skipUnless(os.name == "nt", "Windows path forms")
    def test_extended_drive_prefix_is_local_but_unc_is_never_sampled(self):
        local = Path("\\\\?\\" + str(self.home))
        remote = Path(r"\\?\UNC\host\share\path")
        folders = [r.folder for r in targets(self.home, self.home, 1770000000, [local, remote])]
        self.assertIn(self.home / ".git/objects/pack", folders)
        self.assertFalse(any(p.drive.startswith("\\\\") for p in folders))

    def test_default_sources_include_daily_sessions_and_do_not_walk_a_whole_project(self):
        rows = list(targets(self.home, self.home / "profile", 1770000000))
        self.assertTrue({"database", "sessions", "staging", "history"} <= {r.key for r in rows})
        self.assertFalse(any(r.folder == Path.home() for r in rows))
        self.assertTrue(all(r.depth <= 6 for r in rows))
