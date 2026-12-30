import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from account_quota import QuotaCheck, check_interval, decode_limits, exchange, read_quota
from preview.history import History, digest
from reset_feed import ResetFeed


def response(used=94, reset=604800, account="private-account", short=None):
    meter = dict(limitId="codex", planType="pro", credits={"balance":"23.40"},
                 primary=dict(windowDurationMins=10080, usedPercent=used, resetsAt=reset),
                 secondary=short)
    return dict(accountId=account, rateLimitsByLimitId={"codex":meter},
                rateLimits={"limitId":"other"}, rateLimitResetCredits={"credits":[{"id":"secret"}]})


def lines(*items):
    return io.BytesIO(b"".join(json.dumps(item).encode()+b"\n" for item in items))


class ReadQuotaTests(unittest.TestCase):
    def test_fixed_requests_only_allow_one_read_and_skip_interleaved_notifications(self):
        stream = lines({"id":1,"result":{}},{"method":"account/rateLimits/updated","params":{}},
                       {"id":2,"result":response()})
        sent = io.BytesIO()
        self.assertEqual(exchange(sent,stream),response())
        requests = [json.loads(line) for line in sent.getvalue().splitlines()]
        self.assertEqual([r["method"] for r in requests],["initialize","initialized","account/rateLimits/read"])
        self.assertEqual(requests[-1],{"id":2,"method":"account/rateLimits/read"})

    def test_no_request_after_init_error_and_no_raw_error_echo(self):
        sent = io.BytesIO()
        with self.assertRaises(ValueError) as failure:
            exchange(sent,lines({"id":1,"error":{"message":"private"}}))
        self.assertNotIn("private",str(failure.exception))
        self.assertEqual(len(sent.getvalue().splitlines()),1)

    def test_incomplete_and_oversized_server_replies_fail_closed(self):
        for raw in (b"",b"null\n",b"x"*131073+b"\n",b'{"id":1,"result":{}}\n{"id":2,"result":[]}\n'):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                exchange(io.BytesIO(),io.BytesIO(raw))

    def test_select_codex_and_strip_identifiers_and_reset_credits(self):
        owner,item = decode_limits(response(0,short=dict(windowDurationMins=300,usedPercent=18,resetsAt=1000)),200)
        self.assertEqual(owner,digest("private-account"))
        self.assertEqual([(w["minutes"],w["used"]) for w in item["windows"]],[(10080,0),(300,18)])
        self.assertEqual((item["at"],item["balance"]),(200,23.4))
        self.assertNotIn("private",str(item))
        self.assertNotIn("secret",str(item))

    def test_legacy_response_and_individual_limit(self):
        data = response()
        data["rateLimits"] = data.pop("rateLimitsByLimitId")["codex"]
        data["rateLimits"]["individualLimit"] = dict(resetsAt=5000,unit="usd",used=2,limit=10,remainingPercent=80)
        _,item = decode_limits(data,200)
        self.assertEqual(item["monthly"]["remaining"],80)

    def test_unrelated_malformed_or_expired_reports_never_supply_a_percentage(self):
        for data in (None,{},response(account=None),response(101),response(True),response(reset=198),
                     response(reset=999999999999),dict(response(),rateLimitsByLimitId={"other":{}}),
                     dict(response(),rateLimitsByLimitId={"codex":{"limitId":"other"}}),
                     dict(response(),rateLimitsByLimitId="invalid")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                decode_limits(data,200)

    def test_timeout_shuts_down_only_our_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp)/"idle.py"
            fake.write_text("import time\ntime.sleep(30)\n",encoding="utf-8")
            real = subprocess.Popen
            children = []
            def launch(args,**kwargs):
                self.assertEqual(args[1:4],["app-server","--listen","stdio://"])
                self.assertEqual(kwargs["env"]["CODEX_HOME"],tmp)
                self.assertNotIn("CODEX_CLI_PATH",kwargs["env"])
                children.append(real([sys.executable,str(fake)],**kwargs))
                return children[0]
            with patch.dict(os.environ,CODEX_CLI_PATH="unrelated"), \
                 patch("account_quota.desktop_cli",return_value=Path(sys.executable)), \
                 patch("account_quota.subprocess.Popen",side_effect=launch):
                with self.assertRaises(TimeoutError):
                    read_quota(Path(tmp),threading.Event(),timeout=.15)
            self.assertIsNotNone(children[0].poll())


class QuotaCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.history = History(self.root,self.root/"history.sqlite")
        self.feed = ResetFeed()
        self.feed.snapshot = dict(state="ok",checked=200,forecast={"type":"day","dayStart":170,"dayEnd":600},
                                  events=[{"kind":"notice","at":120,"dayStart":170,"dayEnd":600}])
        self.lookup = self.enterContext(patch("account_quota.read_quota"))
        self.lookup.return_value = decode_limits(response(0,605000),201)
        self.check = self.history.quota_check = QuotaCheck(self.root,self.feed,self.history.stop)
        self.addCleanup(self.check.close)

    def observe(self, at=100, used=94, reset=604800, account="private-account"):
        self.history.observe_limits(at,dict(plan_type="pro",limit_id="codex",account_id=account,
            primary=dict(used_percent=used,window_minutes=10080,resets_at=reset)),"sample")

    def finish(self,now=202):
        from concurrent.futures import wait
        self.assertTrue(self.check.request())
        self.assertFalse(wait([self.check.pending],timeout=3).not_done)
        self.history.sync(now)

    def test_idle_refresh_updates_live_and_all_subscription_views_and_hides_only_the_matching_forecast(self):
        self.observe()
        self.finish()
        for view in ("weeks","months","quota"):
            data = self.history.query({"view":view},202)
            report = data.get("quota",data)["report"]
            self.assertEqual(report["windows"][0]["used"],0)
            self.assertNotIn("private",json.dumps(report))
            self.assertNotIn(digest("private-account"),json.dumps(report))
        self.assertEqual(self.check.view(),{"state":"ok","checked":201})
        feed = self.feed.for_account(202,self.history.report)
        self.assertIsNone(feed["forecast"])
        self.assertEqual(feed["restoredAt"],200)
        self.assertEqual(self.feed.view(202)["forecast"]["type"],"day")
        self.assertIsNotNone(self.feed.for_account(202,dict(self.history.report,earlyAt=99))["forecast"])
        self.observe(205,94)
        self.history.sync(206)
        self.assertEqual(self.history.report["windows"][0]["used"],0)
        self.assertEqual(self.history.report["windows"][0]["delta"],0)
        self.assertEqual(self.history.query({"view":"weeks"},206)["filtered"],2)

    def test_no_history_shows_current_account_without_creating_usage_or_device_identity(self):
        self.finish()
        self.assertEqual(self.history.report["windows"][0]["used"],0)
        self.assertFalse(self.history.report["identified"])
        self.assertEqual(self.history.query({"view":"weeks"},202)["filtered"],0)
        self.assertFalse(self.history.observations)

    def test_delayed_first_log_does_not_erase_a_verified_new_week(self):
        self.finish()
        self.observe(205)
        self.history.sync(206)
        self.assertEqual(self.history.report["windows"][0]["used"],0)

    def test_without_logs_an_old_reply_cannot_replace_the_verified_week_for_that_account(self):
        self.finish()
        self.lookup.return_value = decode_limits(response(),203)
        self.finish(204)
        self.assertEqual(self.history.report["windows"][0]["used"],0)
        self.assertEqual(self.check.view(),dict(state="delayed",checked=201))
        self.lookup.return_value = decode_limits(response(account="different"),205)
        self.finish(206)
        self.assertEqual(self.history.report["windows"][0]["used"],94)
        self.assertEqual(self.check.view(),dict(state="ok",checked=205))

    def test_a_new_week_can_be_verified_even_when_the_short_window_is_no_longer_reported(self):
        self.history.observe_limits(100,dict(plan_type="pro",account_id="private-account",
            primary=dict(used_percent=25,window_minutes=300,resets_at=1000),
            secondary=dict(used_percent=94,window_minutes=10080,resets_at=604800)),"sample")
        self.finish()
        self.assertEqual(self.history.report["windows"][0]["reset"],605000)
        self.assertEqual(self.check.view()["state"],"ok")

    def test_switching_the_local_account_clears_the_old_verification_stamp(self):
        self.observe()
        self.finish()
        self.observe(205,account="second")
        self.history.sync(206)
        self.assertEqual(self.check.view(),dict(state="account",checked=None))

    def test_account_mismatch_does_not_mix_snapshots_or_hide_announcements(self):
        self.observe(account="different")
        self.finish()
        self.assertEqual(self.history.report["windows"][0]["used"],94)
        self.assertEqual(self.check.view()["state"],"account")
        self.assertIsNotNone(self.feed.for_account(202,self.history.report)["forecast"])

    def test_logged_owner_and_cli_can_confirm_one_period_despite_rounding_after_restart(self):
        self.observe()
        self.finish()
        reopened = History(self.root,self.history.path)
        self.history = reopened
        self.observe()
        self.observe(210,1,605006)
        reopened.sync(211)
        weeks = reopened.query({"view":"weeks"},211)["items"]
        self.assertEqual([(w["start"],w["end"]) for w in weeks],[(200,605000),(0,200)])

    def test_restart_preserves_the_newer_pre_reset_reading_from_an_account_check(self):
        self.observe()
        self.lookup.return_value = decode_limits(response(98,604800),180)
        self.finish(181)
        self.observe(205,1,605000)
        self.history.sync(206)
        self.history = History(self.root,self.history.path)
        self.observe()
        self.observe(210,1,605006)
        self.history.sync(211)
        previous = self.history.query({"view":"weeks"},211)["items"][1]
        self.assertEqual((previous["remainingAtReset"],previous["remainingReportedAt"]),(2,180))

    def test_one_cli_account_cannot_claim_two_local_users(self):
        from account_quota import account_matches
        self.history.accounts = {"a":"team"}
        self.history.profiles = {"a":"alice"}
        self.assertTrue(account_matches(self.history,"team","alice"))
        self.history.accounts["b"] = "team"
        self.history.profiles["b"] = "bob"
        self.assertFalse(account_matches(self.history,"team","alice"))

    def test_a_failed_check_keeps_the_local_reading_and_timestamp(self):
        self.observe()
        self.lookup.side_effect = TimeoutError("private")
        self.finish()
        self.assertEqual(self.history.report["at"],100)
        self.assertEqual(self.check.view(),dict(state="failed",checked=None))

    def test_old_query_cannot_roll_back_a_new_week(self):
        self.observe()
        self.observe(201,0,605000)
        self.lookup.return_value = decode_limits(response(),203)
        self.finish(204)
        self.assertEqual(self.history.report["windows"][0]["used"],0)
        self.assertEqual(self.check.view()["state"],"delayed")

    def test_automatic_and_manual_checks_cannot_run_concurrently_or_after_close(self):
        self.check.schedule(None,200)
        self.assertEqual(self.check.view()["state"],"checking")
        self.assertFalse(self.check.request())
        self.check.pending.result(timeout=2)
        self.check.close()
        self.assertFalse(self.check.request())
        self.lookup.assert_called_once()

    def test_polling_accelerates_only_for_a_matching_announcement_and_low_active_meter(self):
        report = decode_limits(response(90),100)[1]
        feed = self.feed.view(200)
        self.assertEqual(check_interval(report,feed,200),30)
        for forecast in (None,{"type":"signal"},{"type":"pattern"},{"type":"day","plan":"plus"}):
            self.assertEqual(check_interval(report,dict(feed,forecast=forecast),200),300)
        self.assertEqual(check_interval(report,feed,604800),300)
        self.assertEqual(check_interval(decode_limits(response(89),100)[1],feed,200),300)

    def test_timer_uses_the_last_start_and_manual_checks_skip_the_interval(self):
        self.observe()
        self.lookup.return_value = decode_limits(response(),201)
        with patch("account_quota.time.monotonic",return_value=1000) as tick:
            self.finish()
            tick.return_value += 29
            self.history.sync(230)
            self.assertIsNone(self.check.pending)
            tick.return_value += 1
            self.history.sync(231)
            self.assertIsNotNone(self.check.pending)
            self.check.pending.result(timeout=2)
            self.history.sync(232)
            self.assertTrue(self.check.request())
