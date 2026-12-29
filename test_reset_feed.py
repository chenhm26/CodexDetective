import gzip
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from desktop_actions import allowed_external
from monitor_settings import Preferences
from reset_feed import ResetFeed
from updates import VERSION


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
    def test_history_reference_is_limited_to_announced_day_and_never_becomes_ai_output(self):
        data=day_bulletin()
        window=dict(start=1798581600,end=1798588800,days=2)
        data.update(referenceWindow=window,checked=window["end"]-10)
        feed=ResetFeed()
        with patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        self.assertEqual(feed.view(data["checked"])["forecast"],
                         dict(type="day",referenceWindow=window,**data["dayForecast"]))
        self.assertEqual(feed.view(window["end"])["forecast"],dict(type="day",**data["dayForecast"]))
        for bad in [dict(window,days=1),dict(window,start=True),dict(window,end=window["end"]+3600)]:
            with patch("reset_feed.fetch",return_value=json.dumps(dict(data,referenceWindow=bad)).encode()):
                feed.refresh(data["checked"])
            self.assertNotIn("referenceWindow",feed.view(data["checked"])["forecast"])

    def test_ai_review_matches_the_latest_signal_and_expires_at_the_end_of_the_window(self):
        signal=1798497900
        estimate=dict(start=1798585200,end=1798592400,model="gpt-6.3-astra",signalAt=signal)
        data=dict(schema=2,checked=estimate["end"]-50,forecast=None,estimate=estimate,
                  events=[dict(kind="credit",at=signal+30),dict(kind="signal",at=signal,plan="plus")])
        feed=ResetFeed()
        with patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        window={k:v for k,v in estimate.items() if k!="signalAt"}
        self.assertEqual(feed.view(estimate["end"]-1)["forecast"],
                         dict(type="signal",plan="plus",estimate=window))
        self.assertIsNone(feed.view(estimate["end"])["forecast"])

    def test_stale_mismatched_or_unsupported_signal_estimate_is_not_a_forecast(self):
        signal=1798497900
        event=dict(kind="signal",at=signal)
        estimate=dict(start=1798585200,end=1798592400,model="gpt-6.3-astra",signalAt=signal)
        data=dict(schema=2,checked=signal+180,forecast=None,estimate=estimate,events=[event])
        for bad in [dict(data,events=[]),dict(data,events=[dict(kind="withdrawn",at=signal+100),event]),
                    dict(data,events=[dict(event,at=signal+1)]),dict(data,estimate=dict(estimate,signalAt=True)),
                    dict(data,estimate=dict(estimate,model="other")),
                    dict(data,estimate=dict(estimate,start=signal+7200,end=signal+10800)),
                    dict(data,estimate=dict(estimate,end=estimate["end"]+1800)),
                    dict(data,estimate=dict(estimate,start=estimate["start"]+1))]:
            feed=ResetFeed()
            with self.subTest(bad=bad),patch("reset_feed.fetch",return_value=json.dumps(bad).encode()):
                feed.refresh(data["checked"])
                self.assertIsNone(feed.view(data["checked"])["forecast"])

    def test_day_estimate_expires_independently_without_changing_the_announced_day(self):
        data = day_bulletin()
        estimate = dict(start=1798585200,end=1798592400,model="gpt-6.3-astra")
        data.update(estimate=dict(estimate,private="ignored"),checked=estimate["end"]-60)
        feed = ResetFeed()
        with patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        before = feed.view(estimate["end"]-1)["forecast"]
        self.assertEqual(before,dict(type="day",estimate=estimate,**data["dayForecast"]))
        self.assertEqual(feed.view(estimate["end"])["forecast"],dict(type="day",**data["dayForecast"]))
        self.assertNotIn("ignored",json.dumps(before))
        self.assertIsNone(feed.view(data["checked"]+1800)["forecast"])

    def test_invalid_estimate_never_supersedes_a_valid_bulletin(self):
        good = dict(start=1798585200,end=1798592400,model="gpt-6.3-astra")
        for bad in [True,{},dict(good,start=True),dict(good,model="untrusted"),dict(good,end=good["start"]),
                    dict(good,start=1798531200),dict(good,start=1798615800,end=1798619400)]:
            data = dict(day_bulletin(),estimate=bad)
            feed = ResetFeed()
            with self.subTest(bad=bad),patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
                feed.refresh(data["checked"])
                self.assertEqual(feed.view(data["checked"])["forecast"],dict(type="day",**data["dayForecast"]))
        data = dict(bulletin(),estimate=good)
        with patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
            feed.refresh(NOW)
            self.assertEqual(feed.view(NOW)["forecast"],data["forecast"])

    def test_pattern_estimate_ends_without_inventing_an_announcement(self):
        time = NOW+3600
        estimate = dict(start=time-1800,end=time+1800,model="gpt-6.3-astra")
        data = dict(schema=2,checked=time-60,forecast=dict(type="pattern",time=time),estimate=estimate,
                    events=[dict(kind="signal",at=time-86400),
                            dict(kind="announcement",at=time-90000,target=time-86400,deadline=True),
                            dict(kind="announcement",at=time-180000,target=time-172800,deadline=True)])
        feed = ResetFeed()
        with patch("reset_feed.fetch",return_value=json.dumps(data).encode()):
            feed.refresh(data["checked"])
        self.assertEqual(feed.view(time-1)["forecast"],dict(data["forecast"],estimate=estimate))
        self.assertIsNone(feed.view(time)["forecast"])

    def test_only_participating_desktops_add_one_header_to_the_existing_get(self):
        with TemporaryDirectory() as root, patch("reset_feed.fetch", return_value=json.dumps(bulletin()).encode()) as get:
            prefs = Preferences(Path(root) / "profile")
            value = dict(pins=["e"*16], density="auto", low=10, stall=5, muteUntil=0, system=False, disabled=[])
            feed = ResetFeed(prefs)
            feed.refresh(NOW)
            self.assertIsNone(get.call_args.args[0].get_header("X-detective-activity"))
            prefs.save(dict(value, shareActivity=True))
            for os, name in (("win32", "windows"), ("darwin", "macos"), ("linux", "linux")):
                with patch("reset_feed.sys.platform", os):
                    feed.refresh(NOW)
                request = get.call_args.args[0]
                self.assertEqual(request.full_url, "https://codex.1-08.com/v2/resets.json")
                self.assertIsNone(request.data)
                self.assertEqual(dict(request.header_items()), {
                    "User-agent": "CodexDetective/" + VERSION, "Accept": "application/json",
                    "Accept-encoding": "gzip",
                    "X-detective-activity": prefs.activity_id() + "/" + name})
                self.assertNotIn(prefs.activity_id(), json.dumps(feed.view(NOW)))
            prefs.save(dict(value, shareActivity=False))
            feed.refresh(NOW)
            self.assertIsNone(get.call_args.args[0].get_header("X-detective-activity"))
            self.assertEqual(get.call_count, 5)

    def test_invalid_or_unreadable_id_never_blocks_forecasts_or_sends_a_replacement(self):
        with TemporaryDirectory() as root, patch("reset_feed.fetch", return_value=json.dumps(bulletin()).encode()) as get:
            prefs = Preferences(Path(root) / "profile")
            prefs.save(dict(pins=[], density="dense", low=10, stall=5, muteUntil=0, system=False,
                            disabled=[], shareActivity=True))
            feed = ResetFeed(prefs)
            path = Path(root) / "activity-id.txt"
            path.write_text("private text\\r\\ninvalid")
            with self.assertLogs(level="WARNING") as log:
                feed.refresh(NOW)
                path.unlink()
                path.mkdir()
                feed.refresh(NOW)
            self.assertNotIn("private text", str(log.output))
            for call in get.call_args_list:
                self.assertIsNone(call.args[0].get_header("X-detective-activity"))
            self.assertEqual(feed.view(NOW)["state"], "ok")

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
            self.assertEqual(request.get_header("Accept-encoding"), "gzip")
            self.assertTrue(request.get_header("User-agent").startswith("CodexDetective/"))
            self.assertIsNone(request.data)
            self.assertEqual(limit, 16384)

    def test_response_can_be_plain_or_gzipped_at_the_size_limit(self):
        raw = json.dumps(bulletin()).encode().ljust(16384)
        for encoding, body in (("", raw), ("gzip", gzip.compress(raw))):
            with self.subTest(encoding=encoding), patch("updates.build_opener") as opener:
                response = io.BytesIO(body)
                response.headers = {"Content-Encoding": encoding}
                opener.return_value.open.return_value = response
                feed = ResetFeed()
                feed.refresh(NOW)
                self.assertEqual(feed.view(NOW)["forecast"]["time"], NOW+900)

    def test_invalid_or_oversize_gzip_is_rejected_without_a_second_request(self):
        raw = json.dumps(bulletin()).encode()
        compressed = gzip.compress(raw)
        for encoding, body in (("br", raw), ("gzip", raw), ("gzip", compressed[:-1]),
                               ("gzip", compressed+b"extra"), ("gzip", gzip.compress(raw.ljust(16385))),
                               ("gzip", compressed.ljust(16385,b"\0"))):
            with self.subTest(encoding=encoding, size=len(body)), patch("updates.build_opener") as opener:
                response = io.BytesIO(body)
                response.headers = {"Content-Encoding": encoding}
                opener.return_value.open.return_value = response
                feed = ResetFeed()
                feed.refresh(NOW)
                self.assertEqual(feed.view(NOW)["reason"], "data")
                opener.return_value.open.assert_called_once()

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
             patch("reset_feed.time.monotonic", return_value=0), \
             patch("reset_feed.fetch", side_effect=[TimeoutError,TimeoutError,json.dumps(bulletin()).encode(),TimeoutError]):
            feed.run()
        self.assertEqual([call.args[0] for call in feed.stop.wait.call_args_list],[1,5,15,600,5])

    def test_successful_requests_start_ten_minutes_apart_including_download_time(self):
        feed = ResetFeed()
        feed.stop = MagicMock()
        feed.stop.wait.side_effect = [False, False, True]
        with patch("reset_feed.time.time", return_value=NOW), \
             patch("reset_feed.time.monotonic", side_effect=[1, 4, 601, 609]), \
             patch("reset_feed.fetch", return_value=json.dumps(bulletin()).encode()):
            feed.run()
        self.assertEqual([c.args[0] for c in feed.stop.wait.call_args_list], [1, 597, 592])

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
