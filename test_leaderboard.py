import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from leaderboard import Leaderboard, URL, exchange
from updates import VERSION


def sample(speed=1234, sessions=3, single=0):
    def entry(score):
        return dict(number=5, score=score, rank=1) if score else None

    return {name: dict(top=[entry(score)] if score else [], mine=entry(score))
            for name, score in (("speed", speed), ("sessions", sessions), ("single", single))}


class LeaderboardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name)
        self.transport = Mock(return_value=sample())
        self.board = Leaderboard(self.profile, (1234, 3), self.transport)

    def test_default_and_status_never_contact_server_browsing_uses_no_identifier(self):
        self.board.set_scores((1234, 5))
        self.assertFalse(self.board.control("status")["joined"])
        self.assertIsNone(self.board.step())
        self.transport.assert_not_called()
        self.assertFalse(self.board.path.exists())
        self.transport.return_value = sample(0, 0)
        self.board.control("refresh")
        self.board.step()
        self.transport.assert_called_once_with(None)
        self.assertEqual(self.board.control("status")["state"], "ready")

    def test_opt_in_persists_separately_and_does_not_expose_token_or_private_fields(self):
        self.board.control("join")
        self.board.step()
        packet = self.transport.call_args.args[0]
        self.assertEqual(set(packet), {"speed", "sessions", "token"})
        self.assertEqual((packet["speed"], packet["sessions"]), (1234, 3))
        self.assertRegex(packet["token"], r"^[0-9a-f]{64}$")
        self.assertNotIn(packet["token"], json.dumps(self.board.control("status")))
        self.assertIsNone(self.board.step())
        reopened = Leaderboard(self.profile, (1234, 3), self.transport)
        reopened.step()
        self.assertEqual(self.transport.call_args.args[0], packet)

    def test_existing_consent_never_sends_single_until_explicit_upgrade(self):
        self.board.control("join")
        newer = Leaderboard(self.profile, (2077, 6, 1077), self.transport)
        newer.step()
        packet = self.transport.call_args.args[0]
        self.assertEqual(set(packet), {"token", "speed", "sessions"})
        self.assertFalse(newer.control("status")["sharingSingle"])
        newer.set_scores((2077, 6, 1200))
        self.assertFalse(newer.pending())
        newer.control("joinAll")
        newer.step()
        self.assertEqual(self.transport.call_args.args[0], dict(packet, single=1200))
        again = Leaderboard(self.profile, (2077, 6, 1250), self.transport)
        self.assertTrue(again.control("status")["sharingSingle"])
        again.step()
        self.assertEqual(self.transport.call_args.args[0], dict(packet, single=1250))
        again.control("leave")
        again.step()
        self.assertEqual(self.transport.call_args.args[0], dict(token=packet["token"], remove=True))
        self.assertFalse(again.path.exists())

    def test_missing_or_lower_single_score_is_not_acknowledged(self):
        packet = dict(token="a"*64, speed=1234, sessions=3, single=1100)
        for reply in (sample(single=1099), {k: v for k, v in sample().items() if k != "single"}):
            with patch("leaderboard.fetch", return_value=json.dumps(reply).encode()), self.assertRaises(ValueError):
                exchange(packet)

    def test_retries_use_latest_values_and_rapid_improvements_are_batched(self):
        self.transport.side_effect = [OSError(), sample(1400, 4), sample(2000, 4)]
        with patch("leaderboard.time.monotonic", return_value=100) as now:
            self.board.control("join")
            self.board.step()
            self.assertEqual(self.board.control("status")["state"], "offline")
            self.board.set_scores((1400, 4))
            self.assertGreater(self.board.step(), 0)
            now.return_value += 120
            self.board.step()
            self.assertEqual(self.transport.call_args.args[0]["speed"], 1400)
            self.board.set_scores((1800, 4))
            self.board.set_scores((2000, 4))
            self.assertGreater(self.board.step(), 0)
            self.assertEqual(self.transport.call_count, 2)
            now.return_value += 120
            self.board.step()
            self.assertEqual(self.transport.call_args.args[0]["speed"], 2000)
            self.assertEqual(self.board.control("status")["state"], "ready")

    def test_offline_withdrawal_only_retries_removal_even_after_restart(self):
        self.board.control("join")
        self.board.step()
        token = self.transport.call_args.args[0]["token"]
        self.transport.side_effect = [OSError(), sample(0, 0)]
        self.board.control("leave")
        self.board.step()
        self.assertTrue(self.board.control("status")["removing"])
        again = Leaderboard(self.profile, (1567, 5), self.transport)
        self.assertFalse(again.control("status")["joined"])
        again.step()
        self.assertEqual(self.transport.call_args.args[0], dict(token=token, remove=True))
        self.assertFalse(again.path.exists())
        again.set_scores((1800, 6))
        self.assertIsNone(again.step())
        self.assertEqual(self.transport.call_count, 3)

    def test_slow_upload_does_not_block_local_scores_or_cancel_a_later_withdrawal(self):
        started, release = threading.Event(), threading.Event()
        def slow(body):
            started.set()
            release.wait(3)
            return sample()

        self.transport.side_effect = slow
        self.board.control("join")
        worker = threading.Thread(target=self.board.step)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            self.board.set_scores((1600, 5))
            self.board.control("leave")
        finally:
            release.set()
            worker.join(2)
        self.assertTrue(self.board.control("status")["removing"])
        self.transport.side_effect = None
        self.transport.return_value = sample(0, 0)
        self.board.step()
        self.assertTrue(self.transport.call_args.args[0]["remove"])

    def test_corrupt_consent_or_failed_write_does_not_start_upload(self):
        with patch("leaderboard.save_json", side_effect=OSError):
            self.assertTrue(self.board.control("join")["error"])
        self.board.step()
        self.board.path.write_text('{"token":"invalid"}', "utf-8")
        again = Leaderboard(self.profile, (2000, 3), self.transport)
        self.assertTrue(again.control("status")["error"])
        self.assertIsNone(again.step())
        self.transport.assert_not_called()

    def test_fixed_url_capped_reply_and_no_score_or_token_in_query(self):
        packet = dict(token="a"*64, speed=1234, sessions=3)
        with patch("leaderboard.fetch", return_value=json.dumps(sample()).encode()) as fetch:
            self.assertEqual(exchange(packet), sample())
            request, limit = fetch.call_args.args
            self.assertEqual((request.full_url, request.get_method()), (URL, "POST"))
            self.assertEqual(request.get_header("User-agent"), "CodexDetective/"+VERSION)
            self.assertFalse(request.has_header("X-detective-activity"))
            self.assertLessEqual(limit, 16384)
            self.assertEqual(json.loads(request.data), packet)
            for invalid in ({}, [], sample(-1), sample(True), sample(0, 0),
                            dict(sample(), token="private"), dict(sample(), speed={"top": ["bad"]})):
                fetch.return_value = json.dumps(invalid).encode()
                with self.assertRaises(ValueError):
                    exchange(packet)
