"""Serve the local preview and a small, read-only view of Codex session counters."""

import gzip
import json
import logging
import os
import sqlite3
import sys
import time
import webbrowser
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Event, Lock
from typing import NamedTuple
from urllib.parse import parse_qsl
from uuid import uuid4

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))

from codex_speed import Monitor, codex_home
from preview.artwork import ARTWORK_FILES
from preview.history import History, audit, digest, name_for
from preview.quota import WEEK_MINUTES
from preview.remote_live import RemoteLive
from model_audit import MODEL, Call, Reports
from peak_records import ModelWindow, reading
from pricing import NANO, batch_usd

ARTWORK = {"/"+name: HERE/"public"/name for name in ARTWORK_FILES}


@dataclass(slots=True)
class Minute:
    window: ModelWindow
    keys: list[str]
    models: list[tuple[str, str]]


@dataclass(slots=True)
class Recent:
    reports: Reports
    pending: bool
    batches: list[Call]
    rows: list[dict]
    keys: list[str]
    minute: Minute | None = None


def recent_calls(session, reports, pending, cache):
    recent = session.calls[-30:]
    previous = cache.get(session.thread) if cache is not None else None
    reusable = {}
    minute = None
    if previous and previous.reports is reports and previous.pending == pending:
        if previous.batches == recent and reports.changed.isdisjoint(previous.keys):
            return previous
        minute = previous.minute
        # The previous snapshot holds the immutable Call objects alive. Never
        # reuse a verdict based on a timestamp or response ID alone.
        reusable = {id(c):(row,key) for c,row,key in zip(previous.batches,previous.rows,previous.keys)
                    if key not in reports.changed}
    rows, keys = [], []
    for batch in recent:
        cached = reusable.get(id(batch))
        if cached:
            item,key = cached
        else:
            key = digest(batch.response) if cache is not None and batch.response else ""
            item = dict(audit(batch, reports, receipt=key), usd=batch_usd(batch))
            if pending and item["status"] == "未采集":
                item.update(reported="核对中",status="核对中")
        rows.append(item)
        keys.append(key)
    result = Recent(reports, pending, recent, rows, keys, minute)
    if cache is not None:
        cache[session.thread] = result
    return result


def batch_model(call, status, reported):
    if status == "回报有差异":
        return "", "conflict"
    # Reports.compare joins equivalent spellings after a case-insensitive check.
    reported = reported.split(" / ", 1)[0]
    for name, source in ((reported, "reported"), (call.requested, "requested"), (call.selected, "selected")):
        if name and MODEL.fullmatch(name):
            return name.casefold(), source
    return "", "unknown"


EVIDENCE_PRIORITY = {"reported": 0, "requested": 1, "selected": 2, "unknown": 3, "conflict": 4}


def minute_models(session, now, recent):
    """Group one session's positive output, keeping the weakest evidence for each name."""
    batches = tuple(call for call in session.minute_calls(now) if call.output)
    if not batches:
        recent.minute = None
        return ModelWindow({})
    previous = recent.minute
    reports = recent.reports
    changed = reports.changed
    if previous and previous.window.batches == batches and changed.isdisjoint(previous.keys):
        return previous.window

    # A batch may slide off the 30-point chart while it still counts for speed.
    chart = {id(c): i for i, c in enumerate(session.calls[-30:])}
    reusable = {id(c): i for i, c in enumerate(previous.window.batches)} if previous else {}
    groups, distinct = {}, {}
    keys, models = [], []
    for call in batches:
        old = reusable.get(id(call))
        if old is not None and previous.keys[old] not in changed:
            key, pair = previous.keys[old], previous.models[old]
        else:
            index = chart.get(id(call))
            if index is None:
                key = digest(call.response) if call.response else ""
                match = reports.compare(call, receipt=key)
                pair = batch_model(call, match.status, match.reported)
            else:
                item, key = recent.rows[index], recent.keys[index]
                pair = batch_model(call, item["status"], item["reported"])
        keys.append(key)
        # Retain one copy of each (model, source) pair for this minute.
        models.append(distinct.setdefault(pair, pair))
        model, source = pair
        tokens, weakest = groups.get(model, (0, source))
        if EVIDENCE_PRIORITY[source] > EVIDENCE_PRIORITY[weakest]:
            weakest = source
        groups[model] = (tokens + call.output, weakest)
    window = ModelWindow(groups, batches)
    recent.minute = Minute(window, keys, models)
    return window


def row(session, reports, now, pending=False, full=None, cache=None, model_counts=None):
    recent = recent_calls(session, reports, pending, cache)
    calls = recent.rows
    key = digest(session.thread)[:16]
    if model_counts is not None and not session.finished:
        window = minute_models(session, now, recent)
        model_counts[key] = window
        minute_tokens = sum(tokens for tokens, _ in window.groups.values())
    else:
        recent.minute = None
        minute_tokens = session.minute_tokens(now)
    # A live tail may begin partway through a long turn. Use the full replay
    # once it reaches this exact batch, never the prior turn's running cost.
    turn = session
    if (full and session.latest and full.latest and full.turn == session.turn
            and (not session.version or not full.replaced(session.path,session.version))
            and full.latest.at == session.latest.at and full.latest.response == session.latest.response
            and full.turn_output == session.total):
        turn = full
    # An anonymous compaction before the first counter only has context in the full
    # replay. Later events can share the last counter, so require the same file snapshot.
    compression = session
    if (full and not session.finished and session.version is not None
            and full.thread == session.thread and full.turn == session.turn
            and full.path == session.path and full.version == session.version and full.offset == session.offset):
        compression = full
    latest = calls[-1] if session.latest else {
        "requested": "—", "reported": "待回报", "status": "待回报",
        "at": None, "batch": None, "source": "",
    }
    return {
        **latest,
        "key": key,
        "name": name_for(session.thread,session.name),
        "model": session.model,
        "minute_tokens": minute_tokens,
        "rate": round(minute_tokens / 60, 1),
        "total": session.total,
        "turn_usd": turn.turn_nano/NANO if turn.turn_nano is not None else None,
        "turn_partial": turn.unpriced or turn.turn_output != session.total,
        "finished": session.finished,
        "project": session.project,
        "outcome": session.outcome,
        "startedAt": session.started_at,
        "compaction": compression.compaction_status(now),
        "lastOutput": session.last_output,
        "endedAt": session.completions.get(session.turn) if session.finished else None,
        "activity": "approval" if "approval" in session.activities.values() else
                    "tool" if session.activities else None,
        "recent": calls,
    }


def snapshot(monitor, now, errors, report=None, pending=False, replay=None, cache=None, model_counts=None):
    meter = None
    meters = []
    if report:
        active = [w for w in report["windows"] if w["reset"] > now]
        meters = [dict(plan=report["plan"], at=report["at"], minutes=w["minutes"], used=w["used"],
                       identified=report.get("identified",False), since=report.get("since")) for w in active]
        if "weekConfirmedAt" in report:
            for item in meters:
                if item["minutes"] == WEEK_MINUTES:
                    item["weekConfirmedAt"] = report["weekConfirmedAt"]
        w = max(active,key=lambda item:item["used"],default=None)
        if w:
            meter = dict(plan=report["plan"],at=report["at"],minutes=w["minutes"],used=w["used"])
    return {"time": now, "meter":meter, "meters":meters, "capturing": monitor.reports.active, "skipped": len(errors),
            "rows": [row(s, monitor.reports, now, pending, (replay or {}).get(s.thread),cache,model_counts)
                     for s in monitor.sessions.values()]}


def trend_overlap(previous, current):
    """Only an exact suffix is reusable after a correction or a sliding window."""
    if previous and current:
        if previous is current:
            return len(current)
        for start, call in enumerate(previous):
            keep = len(previous) - start
            if keep <= len(current) and call == current[0] and previous[start:] == current[:keep]:
                return keep
    return 0


def encode_sessions(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


class SessionDelta:
    """Keep only current rows and overlap lengths, never a chain of snapshots."""

    def __init__(self, previous, view):
        self.base = previous["revision"] if previous else None
        self.order = [row["key"] for row in view["rows"]]
        self.changes = []
        self.encoded = {}
        if previous:
            old = {row["key"]: row for row in previous["rows"]}
            for row in view["rows"]:
                prior = old.get(row["key"])
                if row != prior:
                    keep = trend_overlap(prior["recent"], row["recent"]) if prior else 0
                    self.changes.append((row, keep))

    def reply(self, view, base, compact):
        current = base == view["revision"]
        if not current and base != self.base:
            return None
        # A request for the current revision needs only metadata and order.
        mode = (current, compact and not current)
        if mode in self.encoded:
            return self.encoded[mode]
        rows = []
        if not current:
            for row, keep in self.changes:
                if compact and keep:
                    row = dict(row, keepRecent=keep, recent=row["recent"][keep:])
                rows.append(row)
        data = encode_sessions(dict(view, base=base, order=self.order, rows=rows))
        # At most three small encodings per range. Do not retain bulk replays.
        if len(data) <= 256 * 1024:
            self.encoded[mode] = data
        return data


class CachedSessions(NamedTuple):
    at: float
    full: bytes | None
    view: dict
    delta: SessionDelta


def allowed(headers, port):
    host = f"127.0.0.1:{port}"
    return (headers.get("Host") == host and headers.get("X-Codex-Monitor") == "1"
            and headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            and headers.get("Origin", "http://" + host) == "http://" + host)


def startup_text(rows):
    """Match the initial active range and skip unknown remote measurements."""
    speed, count = reading(rows)
    if not count:
        return "正在读取实时会话…"
    return f"{speed / 10:.1f} tok/s\n近 60 秒 · {count} 个可测会话"


class LiveServer(ThreadingHTTPServer):
    def server_bind(self):
        # The server only listens on numeric loopback. Avoid a blocking reverse lookup.
        TCPServer.server_bind(self)
        self.server_name,self.server_port = self.server_address

    def __init__(self, port, page, monitor, history=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.page = page.replace(b'<div id="root"', b'<div id="root" data-live="1"', 1)
        self.module = None
        self.monitor = monitor
        self.history = history
        self.resets = None
        self.peaks = self.leaderboard = None
        self.last_poll, self.last_hours = None, 1
        self.pending_evidence = isinstance(history,History)
        self.remote = RemoteLive(monitor.home) if monitor else None
        # Never match a paired device's response against locally captured data.
        self.remote_reports = Reports()
        self.cache = {}
        self.recent = {}
        self.lock = Lock()
        self.first_ready = Event()
        self.first_reading = None

    def preload(self):
        try:
            with self.lock:
                view = json.loads(self.read_sessions(1))
            self.first_reading = (view["time"],startup_text(view["rows"]))
        except (OSError,sqlite3.Error,ValueError,TypeError):
            # A transient read error must not poison the first normal request.
            self.first_reading = None
        finally:
            self.first_ready.set()

    def startup_text(self):
        reading = self.first_reading
        if reading and 0 <= time.time()-reading[0] < 3:
            return reading[1]
        return "正在读取实时会话…"

    def record_peaks(self, rows, hours, now, model_counts):
        display = rows
        if hours == 24:
            # The default live filter reads the last hour's index. Older local
            # threads without an end event must not inflate the count in 24h view.
            local = self.monitor.sessions
            recent = [r for r, s in zip(rows, local.values()) if s.indexed_at >= int(now - 3600)]
            rows = recent + rows[len(local):]  # Remote rows require a measured minute.
        self.peaks.observe(reading(rows), now)
        best = self.peaks.view()
        best.update(self.peaks.singles.observe(rows, now, display=display, model_counts=model_counts))
        if not best["storageError"]:
            single = 0 if best["singleError"] else best["single"]
            self.leaderboard.set_scores((best["speed"], best["sessions"], single))
        return best

    def sample_if_idle(self):
        # Some hosts suspend page timers while minimized or in the tray.
        with self.lock:
            if self.last_poll is None or time.monotonic() - self.last_poll >= 1.5:
                self.read_sessions(self.last_hours, background=True)

    def sample_in_background(self):
        failed = False
        while not self.history.stop.wait(1):
            try:
                self.sample_if_idle()
                failed = False
            except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
                if not failed:
                    logging.getLogger(__name__).warning("Cannot sample live peaks (%s)", type(exc).__name__)
                failed = True

    def read_sessions(self, hours, base=None, *, compact=False, background=False):
        if not background:
            self.last_poll, self.last_hours = time.monotonic(), hours
        now = time.time()
        cached = self.cache.get(hours)
        if cached is None or not 0 <= now - cached.at < 0.75:
            if self.pending_evidence and self.history.live_seed is not None:
                # The history worker has finished the initial evidence scan. An
                # import made during startup belongs only to the live monitor.
                seed = self.history.live_seed
                seed.merge_imports(self.monitor.reports)
                self.monitor.reports = seed
                self.pending_evidence = False
            if self.history and not (self.monitor.home / "state_5.sqlite").is_file():
                # First run before Codex has created a local session index.
                self.monitor.sessions = {}
                errors = []
            elif self.pending_evidence:
                errors = self.monitor.refresh(now,hours,evidence=False)
            else:
                errors = self.monitor.refresh(now, hours)
            report = self.history.report if self.history and not self.history.error else None
            model_counts = {} if self.peaks else None
            view = snapshot(self.monitor, now, errors, report, self.pending_evidence,
                            getattr(self.history,"replay",None), self.recent, model_counts)
            self.monitor.reports.changed.clear()
            remote_threads = set()
            if self.remote:
                if self.remote.sync:
                    view["ssh"] = self.remote.sync.summary()
                try:
                    remote = self.remote.read(self.monitor.sessions,now,hours)
                except (sqlite3.Error,OSError,ValueError):
                    remote = []
                    view["remoteUnavailable"] = True
                for session,device,updated,counter_only in remote:
                    remote_threads.add(session.thread)
                    item = row(session,self.remote_reports,now,cache=self.recent,model_counts=model_counts)
                    item.update(origin="remote-control",device=device,catalogAt=updated)
                    if session.activity_at:
                        item["activityAt"] = session.activity_at
                    if self.remote.sync:
                        item["sshState"] = self.remote.sync.state_for(session.thread)
                    if getattr(self.history,"remote_usage",None):
                        item["supportsHistory"] = True
                    if counter_only:
                        item["counterSource"] = "token_count"
                    if not session.samples:
                        item.update(minute_tokens=None,rate=None,reported="—",status="无计数",
                                    finished=True if session.finished else None)
                    view["rows"].append(item)
            if self.peaks:
                view["peaks"] = self.record_peaks(view["rows"], hours, now, model_counts)
            for thread in self.recent.keys() - self.monitor.sessions.keys() - remote_threads:
                del self.recent[thread]
            if self.history:
                view["alerts"] = self.history.alerts if not self.history.error else []
            if self.resets:
                view["resets"] = self.resets.for_account(now,report)
                if self.history.quota_check:
                    view["quotaCheck"] = self.history.quota_check.view()
                if getattr(self.resets,"sync",None):
                    view["resets"] = dict(view["resets"],deviceSync=self.resets.sync.status(now))
            view["revision"] = uuid4().hex
            for s in self.monitor.sessions.values():
                del s.calls[:-30]
            previous = cached.view if cached else None
            cached = CachedSessions(now, None, view, SessionDelta(previous, view))
            self.cache[hours] = cached
        if background:
            return
        if base:
            delta = cached.delta.reply(cached.view, base, compact)
            if delta is not None:
                return delta
        # Initial load, a missed revision and older clients get the complete view.
        if cached.full is None:
            cached = cached._replace(full=encode_sessions(cached.view))
            self.cache[hours] = cached
        return cached.full


class Handler(BaseHTTPRequestHandler):
    def send_payload(self, code, payload, mime="text/plain", *, compressed=False):
        self.send_response(code)
        if compressed:
            self.send_header("Content-Encoding","gzip")
        self.send_header("Content-Type", mime if mime.startswith("image/") else mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(payload)))
        try:
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Changing a filter can cancel the previous page mid-response.
            self.close_connection = True

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_payload(403, b"Local only")
        if self.path in ("/", "/index.html"):
            return self.send_payload(200, self.server.page, "text/html")
        if self.path=="/desktop.js" and self.server.module is not None:
            compressed = "gzip" in self.headers.get("Accept-Encoding","").lower().replace(" ","").split(",")
            module = self.server.module if compressed else gzip.decompress(self.server.module)
            return self.send_payload(200,module,"text/javascript",compressed=compressed)
        if self.path in ARTWORK:
            artwork = ARTWORK[self.path]
            try:
                data = artwork.read_bytes()
            except OSError:
                return self.send_payload(404,b"Missing artwork")
            return self.send_payload(200,data,"image/webp" if artwork.suffix==".webp" else "image/png")
        if self.path == "/health":
            return self.send_payload(200, b"codex-speed-preview")
        if self.path == "/favicon.ico":
            return self.send_payload(204, b"")
        path, _, query = self.path.partition("?")
        if path not in ("/sessions/1", "/sessions/24","/history"):
            return self.send_payload(404, b"Not found")
        if not allowed(self.headers, self.server.server_port):
            return self.send_payload(403, b"Local preview only")
        try:
            if path == "/history":
                try:
                    params = dict(parse_qsl(query, max_num_fields=12, strict_parsing=True))
                    data = self.server.history.query(params, time.time())
                except (ValueError,OverflowError):
                    return self.send_payload(400, b"Invalid history filters")
                body = json.dumps(data, ensure_ascii=False).encode()
            else:
                with self.server.lock:
                    body = self.server.read_sessions(int(path.rsplit("/", 1)[1]),self.headers.get("X-Monitor-Base"),
                                                     compact=self.headers.get("X-Monitor-Recent") == "1")
        except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
            print("Cannot read session index:", type(exc).__name__, file=sys.stderr)
            return self.send_payload(503, b"Session index unavailable")
        return self.send_payload(200, body, "application/json")

    def log_message(self, fmt, *args):
        if sys.stderr is not None and len(args) > 1 and str(args[1]) not in ("200", "204"):
            super().log_message(fmt, *args)


def preview_running(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        return response.status == 200 and response.read(32) == b"codex-speed-preview"
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def main():
    html = HERE / "exports" / "desktop.html"
    if not html.is_file():
        raise SystemExit("Run npm run offline in the preview directory first.")
    port = int(os.getenv("CODEX_SPEED_PORT", "5279"))
    url = f"http://127.0.0.1:{port}/"
    if "--open" in sys.argv and preview_running(port):
        webbrowser.open(url)
        return
    home = codex_home()
    with LiveServer(port, html.read_bytes(), Monitor(home), History(home)) as server:
        server.history.worker.start()
        print(url, flush=True)
        if "--open" in sys.argv:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
        finally:
            server.history.stop.set()
            server.history.worker.join(timeout=5)


if __name__ == "__main__":
    main()
