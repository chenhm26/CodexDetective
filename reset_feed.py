"""Read only our public forecast. No local usage or plan is sent to the server."""

import json
import ssl
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request

from updates import VERSION, fetch

URL = "https://codex.1-08.com/v2/resets.json"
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
    def __init__(self):
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="codex-reset-feed", daemon=True)
        self.snapshot = dict(state="checking", checked=None, events=[], forecast=None)

    def refresh(self, now):
        request = Request(URL, headers={"User-Agent":"CodexDetective/"+VERSION, "Accept":"application/json"})
        try:
            data = decode(fetch(request, 16384), now)
        except (OSError, ValueError, HTTPException, RecursionError) as error:
            self.snapshot = dict(self.snapshot, state="offline", forecast=None, reason=failure_reason(error))
        else:
            self.snapshot = dict(data, state="ok")

    def run(self):
        delay = 1
        failures = 0
        while not self.stop.wait(delay):
            self.refresh(time.time())
            if self.view(time.time())["state"]=="ok":
                delay, failures = 300, 0
            else:
                delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS)-1)]
                failures += 1

    def view(self, now):
        data = self.snapshot
        if data["state"]=="ok" and not -120 <= now-data["checked"] < 1800:
            return dict(data, state="stale", forecast=None)
        forecast = data["forecast"]
        if forecast:
            expires = forecast["dayEnd"] if forecast["type"]=="day" else forecast["time"]
            if expires<=now:
                return dict(data, forecast=None)
        return data
