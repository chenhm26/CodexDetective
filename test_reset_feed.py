import json
import unittest
from unittest.mock import MagicMock, patch

from desktop_window import allowed_external
from reset_feed import ResetFeed


NOW = 1798421478


def bulletin():
    return dict(schema=2, checked=NOW, events=[
        dict(at=NOW-300, kind="announcement",
             target=NOW+900, deadline=True, plan="plus")],
        forecast=dict(type="announced", time=NOW+900, deadline=True, plan="plus"))


def day_bulletin():
    day = dict(dayStart=1798531200, dayEnd=1798617600)
    return dict(schema=2, checked=1798506434, events=[
        dict(at=1798505885, kind="notice", **day)], forecast=None, dayForecast=day)


class ResetFeedTests(unittest.TestCase):
    def test_date_only_bulletin_never_creates_an_exact_time(self):
        data = day_bulletin()
        data["events"][0].update(plan="pro", text="untrusted")
        data["dayForecast"]["link"] = "untrusted"
        data["events"].insert(0, dict(at=data["checked"], kind="credit"))
        feed = ResetFeed()
        with patch("reset_feed.fetch", return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        view = feed.view(data["checked"])
        self.assertEqual(view["forecast"], dict(type="day", dayStart=1798531200,
                                                 dayEnd=1798617600, plan="pro"))
        self.assertNotIn("untrusted", json.dumps(view))
        self.assertIsNone(feed.view(data["checked"]+1800)["forecast"])

    def test_day_expires_at_the_exclusive_end_even_if_last_download_is_fresh(self):
        data = day_bulletin()
        end = data["dayForecast"]["dayEnd"]
        data["checked"] = end-60
        feed = ResetFeed()
        with patch("reset_feed.fetch", return_value=json.dumps(data).encode()):
            feed.refresh(end-60)
        self.assertIsNotNone(feed.view(end-1)["forecast"])
        self.assertIsNone(feed.view(end)["forecast"])

    def test_missing_or_superseded_day_prediction_cannot_be_inferred_from_history(self):
        data = day_bulletin()
        del data["dayForecast"]
        feed = ResetFeed()
        with patch("reset_feed.fetch", return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        self.assertEqual(feed.view(data["checked"])["state"], "ok")
        self.assertIsNone(feed.view(data["checked"])["forecast"])

    def test_invalid_or_conflicting_day_forecast_is_rejected(self):
        data = day_bulletin()
        event = data["events"][0]
        for bad in [dict(data, dayForecast="bad"), dict(data, dayForecast={"dayStart":0}),
                    dict(data, events=[dict(event, dayEnd=event["dayEnd"]+86400)]),
                    dict(data, events=[dict(event, dayStart=True)]),
                    dict(data, events=[dict(event, kind="signal")]),
                    dict(data, dayForecast=dict(data["dayForecast"], dayEnd=event["dayEnd"]+1)),
                    dict(data, events=[dict(at=data["checked"], kind="withdrawn"),event]),
                    dict(data, checked=event["dayEnd"]),
                    dict(bulletin(), dayForecast=data["dayForecast"])]:
            with self.subTest(bad=bad), patch("reset_feed.fetch", return_value=json.dumps(bad).encode()):
                feed = ResetFeed()
                feed.refresh(bad["checked"])
                self.assertEqual(feed.view(bad["checked"])["state"], "offline")

    def test_only_polls_our_static_url_and_never_sends_account_or_session(self):
        feed = ResetFeed()
        self.assertEqual(feed.view(NOW)["state"], "checking")
        with patch("reset_feed.fetch", return_value=json.dumps(bulletin()).encode()) as get:
            feed.refresh(NOW)
            for _ in range(10):
                self.assertEqual(feed.view(NOW)["forecast"]["plan"], "plus")
            get.assert_called_once()
            request,limit = get.call_args.args
            self.assertEqual(request.full_url,"https://codex.1-08.com/v2/resets.json")
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("Accept"), "application/json")
            self.assertTrue(request.get_header("User-agent").startswith("CodexDetective/"))
            self.assertIsNone(request.data)
            self.assertEqual(limit, 16384)

    def test_client_drops_past_forecast_and_expires_stale_origin_even_after_new_download(self):
        feed = ResetFeed()
        with patch("reset_feed.fetch", return_value=json.dumps(bulletin()).encode()):
            feed.refresh(NOW)
            self.assertIsNone(feed.view(NOW+900)["forecast"])
            feed.refresh(NOW+1801)
        self.assertEqual(feed.view(NOW+1801)["state"], "stale")
        self.assertIsNone(feed.view(NOW+1801)["forecast"])

    def test_disconnect_keeps_dated_evidence_but_withdraws_prediction_and_recovers(self):
        feed = ResetFeed()
        ok = json.dumps(bulletin()).encode()
        with patch("reset_feed.fetch", side_effect=[ok, TimeoutError, ok]):
            feed.refresh(NOW)
            feed.refresh(NOW+300)
            view = feed.view(NOW+300)
            self.assertEqual(view["state"], "offline")
            self.assertEqual(view["checked"], NOW)
            self.assertIsNone(view["forecast"])
            self.assertEqual(view["events"], bulletin()["events"])
            feed.refresh(NOW+600)
            self.assertEqual(feed.view(NOW+600)["state"], "ok")

    def test_invalid_payload_does_not_reach_page(self):
        bad = [None, {}, [], {"schema":1}, dict(bulletin(), schema=1),
               dict(bulletin(), checked=NOW+600), dict(bulletin(), events=["bad"]),
               dict(bulletin(), forecast={"type":"announced", "time":NOW+600000}),
               dict(bulletin(), forecast={"type":"pattern", "time":NOW+400}),
               dict(bulletin(), events=[dict(bulletin()["events"][0], kind="untrusted")])]
        for data in bad:
            with self.subTest(data=data), patch("reset_feed.fetch", return_value=json.dumps(data).encode()):
                feed = ResetFeed()
                feed.refresh(NOW)
                self.assertEqual(feed.view(NOW)["state"], "offline")
                self.assertIsNone(feed.view(NOW)["forecast"])

    def test_no_untrusted_fields_or_external_link_targets(self):
        data = bulletin()
        data["account"] = "untrusted"
        data["events"][0]["id"] = "untrusted"
        data["events"][0]["text"] = "untrusted"
        data["forecast"]["link"] = "untrusted"
        with patch("reset_feed.fetch", return_value=json.dumps(data).encode()):
            feed = ResetFeed()
            feed.refresh(NOW)
        self.assertNotIn("untrusted", json.dumps(feed.view(NOW)))
        post = "https://social.example.invalid/author/status/123"
        self.assertFalse(allowed_external(post))
        self.assertTrue(allowed_external("https://developers.openai.com/api/docs/pricing/"))
        for url in [post+"/", post+"?go=elsewhere", post.replace(".invalid",".invalid.evil.test"),
                    post.replace("author","another"), "javascript:alert(1)"]:
            self.assertFalse(allowed_external(url))

    def test_failed_first_request_retries_promptly_then_returns_to_normal_interval(self):
        feed = ResetFeed()
        feed.stop = MagicMock()
        feed.stop.is_set.return_value=False
        feed.stop.wait.side_effect=[False,False,False,False,True]
        with patch("reset_feed.time.time", return_value=NOW), \
             patch("reset_feed.fetch", side_effect=[TimeoutError,TimeoutError,json.dumps(bulletin()).encode(),TimeoutError]):
            feed.run()
        self.assertEqual([call.args[0] for call in feed.stop.wait.call_args_list],[1,5,15,300,5])

    def test_local_tls_failure_and_bad_service_data_are_distinguished(self):
        for error,reason in [(FileNotFoundError("local path"),"runtime"),
                             (TimeoutError("private detail"),"network"),
                             (ValueError("invalid"),"data")]:
            with self.subTest(reason=reason), patch("reset_feed.fetch",side_effect=error):
                feed=ResetFeed()
                feed.refresh(NOW)
                view=feed.view(NOW)
                self.assertEqual(view["reason"],reason)
                self.assertNotIn(str(error),json.dumps(view))
