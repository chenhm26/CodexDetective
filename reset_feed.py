"""Public forecast polling. Paired desktops can request it during a private exchange."""

import json
import logging
import ssl
import sys
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request

from updates import VERSION, fetch

URL = "https://codex.1-08.com/v2/resets.json"
REFRESH_SECONDS = 10 * 60
RETRY_SECONDS = (5, 15, 45, 120, 300)
PLANS = ("plus", "pro", "free", "business", "enterprise", "team", "edu", "go")
KINDS = ("announcement", "notice", "signal", "credit", "withdrawn")
PACIFIC_MIDNIGHTS = (7*3600, 8*3600)  # UTC, daylight and standard time


def valid_time(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def clean_event(value, checked):
    if (not isinstance(value, dict) or value.get("kind") not in KINDS
            or not valid_time(value.get("at"), checked-14*86400, checked+60)):
        raise ValueError("invalid reset event")
    result = {key:value[key] for key in ("at", "kind")}
    if "plan" in value:
        if value["plan"] not in PLANS:
            raise ValueError("unexpected plan")
        result["plan"] = value["plan"]
    if value["kind"]=="announcement":
        if (not valid_time(value.get("target"), value["at"]+1, value["at"]+2*86400)
                or not isinstance(value.get("deadline"), bool)):
            raise ValueError("invalid announcement time")
        result.update(target=value["target"], deadline=value["deadline"])
    if "dayStart" in value or "dayEnd" in value:
        start, end = value.get("dayStart"), value.get("dayEnd")
        if (value["kind"]!="notice"
                or not valid_time(start, value["at"]-25*3600, value["at"]+25*3600)
                or not valid_time(end, start+23*3600, start+25*3600) or end<=value["at"]
                or start%86400 not in PACIFIC_MIDNIGHTS or end%86400 not in PACIFIC_MIDNIGHTS):
            raise ValueError("invalid reset day")
        result.update(dayStart=start, dayEnd=end)
    return result


def clean_estimate(value, forecast, checked):
    """An optional window can narrow a hint, never create or replace a schedule."""
    if not isinstance(value,dict) or value.get("model")!="gpt-6.3-astra":
        return None
    start,end = value.get("start"),value.get("end")
    if forecast["type"]=="signal":
        stamp = forecast["at"]
        if not valid_time(value.get("signalAt"),stamp,stamp):
            return None
        lower,upper = stamp+20*3600,stamp+28*3600
        if (not valid_time(start,lower,upper) or not valid_time(end,start+3600,start+7200)
                or start%1800 or end%1800):
            return None
    elif forecast["type"]=="day":
        lower,upper = forecast["dayStart"],forecast["dayEnd"]
    else:
        lower,upper = forecast["time"]-3*3600,forecast["time"]+3*3600
    if (valid_time(start,lower,upper) and valid_time(end,start+3600,min(upper,start+3*3600))
            and end>checked):
        return dict(start=start,end=end,model=value["model"])
    return None


def clean_reference(value, day, checked):
    if not isinstance(value,dict) or not valid_time(value.get("days"),2,5):
        return None
    start,end = value.get("start"),value.get("end")
    if (valid_time(start,day["dayStart"],day["dayEnd"]) and start%1800==0
            and valid_time(end,start+3600,min(start+7200,day["dayEnd"])) and end%1800==0
            and end>checked):
        return dict(start=start,end=end,days=value["days"])
    return None


def decode(raw, now):
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get("schema")!=2
            or not valid_time(data.get("checked"), 1, now+120)
            or not isinstance(data.get("events"), list) or len(data["events"])>8):
        raise ValueError("unexpected public bulletin")
    checked = data["checked"]
    events = [clean_event(e, checked) for e in data["events"]]
    recent = [e for e in events if e["kind"]!="credit"]
    prediction = data.get("forecast")
    day = data.get("dayForecast")
    forecast = None
    if day is not None:
        if (prediction is not None or not isinstance(day, dict) or not recent
                or recent[0].get("dayEnd", 0)<=checked
                or day.get("dayStart")!=recent[0]["dayStart"] or day.get("dayEnd")!=recent[0]["dayEnd"]):
            raise ValueError("reset day has no supporting notice")
        forecast = dict(type="day", dayStart=recent[0]["dayStart"], dayEnd=recent[0]["dayEnd"])
        if "plan" in recent[0]:
            forecast["plan"] = recent[0]["plan"]
    elif prediction is not None:
        if not isinstance(prediction,dict) or not valid_time(prediction.get("time"),checked+1,checked+2*86400):
            raise ValueError("invalid prediction time")
        target = prediction["time"]
        if prediction.get("type")=="announced" and recent and recent[0].get("target")==target:
            forecast = dict(type="announced", time=target, deadline=recent[0]["deadline"])
            if "plan" in recent[0]:
                forecast["plan"] = recent[0]["plan"]
        elif (prediction.get("type")=="pattern" and target<=checked+86400
              and recent and recent[0]["kind"]=="signal"
              and sum(e["kind"]=="announcement" for e in recent)>=2):
            forecast = dict(type="pattern", time=target)
        else:
            raise ValueError("prediction has no supporting events")
    estimate = data.get("estimate")
    if isinstance(estimate,dict) and "signalAt" in estimate:
        if recent and recent[0]["kind"]=="signal" and (not forecast or forecast["type"]=="pattern"):
            signal = recent[0]
            window = clean_estimate(estimate,dict(type="signal",at=signal["at"]),checked)
            if window:
                forecast = dict(type="signal",estimate=window)
                if "plan" in signal:
                    forecast["plan"] = signal["plan"]
    elif forecast and forecast["type"] in ("day","pattern"):
        window = clean_estimate(estimate,forecast,checked)
        if window:
            forecast["estimate"] = window
    if forecast and forecast["type"]=="day" and "estimate" not in forecast:
        reference = clean_reference(data.get("referenceWindow"),forecast,checked)
        if reference:
            forecast["referenceWindow"] = reference
    return dict(checked=checked, events=events, forecast=forecast)


def failure_reason(error):
    if isinstance(error, HTTPError):
        return "service"
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, FileNotFoundError):
        return "runtime"
    if isinstance(cause, ssl.SSLError):
        return "tls"
    if isinstance(cause, (ValueError, RecursionError)):
        return "data"
    return "network"


class ResetFeed:
    def __init__(self, preferences=None, sync=None):
        self.preferences = preferences
        self.sync = sync
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="codex-reset-feed", daemon=True)
        self.snapshot = dict(state="checking", checked=None, events=[], forecast=None)

    def refresh(self, now):
        request = Request(URL, headers={"User-Agent":"CodexDetective/"+VERSION,
                                        "Accept":"application/json", "Accept-Encoding":"gzip"})
        platform = {"win32": "windows", "darwin": "macos", "linux": "linux"}.get(sys.platform)
        if self.preferences is not None and platform:
            try:
                token = self.preferences.activity_id()
            except (OSError, ValueError) as exc:
                logging.getLogger(__name__).warning("Skipping device count (%s)", type(exc).__name__)
            else:
                if token:
                    request.add_unredirected_header("X-Detective-Activity", f"{token}/{platform}")
        try:
            raw = self.sync.exchange(now,dict(request.header_items())) if self.sync else None
            data = decode(raw if raw is not None else fetch(request, 16384), now)
        except (OSError, ValueError, HTTPException, RecursionError) as error:
            self.snapshot = dict(self.snapshot, state="offline", forecast=None, reason=failure_reason(error))
        else:
            self.snapshot = dict(data, state="ok")

    def run(self):
        delay = 1
        failures = 0
        while True:
            if self.sync:
                self.sync.wake.wait(delay)
                self.sync.wake.clear()
                if self.stop.is_set():
                    break
            elif self.stop.wait(delay):
                break
            started = time.monotonic()
            self.refresh(time.time())
            if self.view(time.time())["state"]=="ok":
                # Start to start, so a slow download doesn't extend every polling period.
                delay = max(1, REFRESH_SECONDS - (time.monotonic() - started))
                failures = 0
            else:
                delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS)-1)]
                failures += 1

    def for_account(self, now, report):
        """A confirmed early week retires only the applicable public notice."""
        data = self.view(now)
        forecast = data["forecast"] or {}
        at = report.get("earlyAt") if report else None
        if (not at or at>now or forecast.get("type") not in ("announced","day")
                or forecast.get("plan",report["plan"])!=report["plan"]):
            return data
        event = next((e for e in data["events"] if e["kind"]!="credit"),None)
        if not event or at<event["at"]:
            return data
        if forecast["type"]=="day" and not forecast["dayStart"]<=at<forecast["dayEnd"]:
            return data
        return dict(data,forecast=None,restoredAt=at)

    def view(self, now):
        data = self.snapshot
        if data["state"]=="ok" and not -120 <= now-data["checked"] < 1800:
            return dict(data, state="stale", forecast=None)
        forecast = data["forecast"]
        if forecast:
            if forecast["type"]=="signal":
                return data if forecast["estimate"]["end"]>now else dict(data,forecast=None)
            expires = forecast["dayEnd"] if forecast["type"]=="day" else forecast["time"]
            if expires<=now:
                return dict(data, forecast=None)
            for key in ("estimate","referenceWindow"):
                if key in forecast and forecast[key]["end"]<=now:
                    remaining = dict(forecast)
                    del remaining[key]
                    return dict(data,forecast=remaining)
        return data
