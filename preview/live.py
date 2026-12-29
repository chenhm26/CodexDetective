"""Serve the local preview and a small, read-only view of Codex session counters."""

import gzip
import json
import os
import sqlite3
import sys
import time
import webbrowser
from decimal import Decimal, ROUND_HALF_UP
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Event, Lock
from urllib.parse import parse_qsl

HERE = Path(__file__).resolve().parent
ARTWORK = {"/"+name: HERE/"public"/name for name in ("monitor.png","dragon.png","detective.png")}
if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))

from codex_speed import Monitor, codex_home
from preview.history import History, audit, digest, name_for
from preview.remote_live import RemoteLive
from model_audit import Reports
from pricing import NANO, batch_usd


def row(session, reports, now, pending=False, full=None):
    minute_tokens = session.minute_tokens(now)
    calls = [dict(audit(c,reports),usd=batch_usd(c)) for c in session.calls[-30:]]
    # A live tail may begin partway through a long turn. Use the full replay
    # once it reaches this exact batch, never the prior turn's running cost.
    turn = session
    if (full and session.latest and full.latest and full.turn == session.turn
            and full.latest.at == session.latest.at and full.latest.response == session.latest.response
            and full.turn_output == session.total):
        turn = full
    if pending:
        for call in calls:
            if call["status"] == "未采集":
                call.update(reported="核对中",status="核对中")
    latest = calls[-1] if session.latest else {
        "requested": "—", "reported": "待回报", "status": "待回报",
        "at": None, "batch": None, "source": "",
    }
    return {
        **latest,
        "key": digest(session.thread)[:16],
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
        "lastOutput": session.last_output,
        "endedAt": session.completions.get(session.turn) if session.finished else None,
        "activity": "approval" if "approval" in session.activities.values() else
                    "tool" if session.activities else None,
        "recent": calls,
    }


def snapshot(monitor, now, errors, report=None, pending=False, replay=None):
    meter = None
    meters = []
    if report:
        active = [w for w in report["windows"] if w["reset"] > now]
        meters = [dict(plan=report["plan"], at=report["at"], minutes=w["minutes"], used=w["used"],
                       identified=report.get("identified",False), since=report.get("since")) for w in active]
        w = max(active,key=lambda item:item["used"],default=None)
        if w:
            meter = dict(plan=report["plan"],at=report["at"],minutes=w["minutes"],used=w["used"])
    return {"time": now, "meter":meter, "meters":meters, "capturing": monitor.reports.active, "skipped": len(errors),
            "rows": [row(s, monitor.reports, now, pending, (replay or {}).get(s.thread))
                     for s in monitor.sessions.values()]}


def allowed(headers, port):
    host = f"127.0.0.1:{port}"
    return (headers.get("Host") == host and headers.get("X-Codex-Monitor") == "1"
            and headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            and headers.get("Origin", "http://" + host) == "http://" + host)


def startup_text(rows):
    """Match the initial active range and skip unknown remote measurements."""
    measured = [r for r in rows if not r.get("finished") and r.get("minute_tokens") is not None]
    if not measured:
        return "正在读取实时会话…"
    rate = measured[0]["rate"] if len(measured)==1 else sum(r["minute_tokens"] for r in measured)/60
    # Match JS toFixed(1) on exact half steps (e.g. 15 output tokens in 60 s).
    display = Decimal(rate).quantize(Decimal("0.1"),rounding=ROUND_HALF_UP)
    return f"{display} tok/s\n近 60 秒 · {len(measured)} 个可测会话"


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
        self.pending_evidence = isinstance(history,History)
        self.remote = RemoteLive(monitor.home) if monitor else None
        self.cache = {}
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

    def read_sessions(self, hours):
        now = time.time()
        last, data = self.cache.get(hours, (0, None))
        if now - last >= 0.75 or now < last:
            if self.pending_evidence and self.history.live_seed is not None:
                # The history worker has finished the initial evidence scan. An
                # import made during startup belongs only to the live monitor.
                seed = self.history.live_seed
                for rid, fields in self.monitor.reports.by_id.items():
                    seed.by_id[rid].update(fields)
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
            view = snapshot(self.monitor, now, errors, report, self.pending_evidence,
                            getattr(self.history,"replay",None))
            if self.remote:
                if self.remote.sync:
                    view["ssh"] = self.remote.sync.summary()
                try:
                    remote = self.remote.read(self.monitor.sessions,now,hours)
                except (sqlite3.Error,OSError,ValueError):
                    remote = []
                    view["remoteUnavailable"] = True
                for session,device,updated,counter_only in remote:
                    item = row(session,Reports(),now)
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
            if self.history:
                view["alerts"] = self.history.alerts if not self.history.error else []
            if self.resets:
                view["resets"] = self.resets.view(now)
            data = json.dumps(view, ensure_ascii=False).encode()
            self.cache[hours] = (now, data)
            for s in self.monitor.sessions.values():
                del s.calls[:-30]
        return data


class Handler(BaseHTTPRequestHandler):
    def send_payload(self, code, payload, mime="text/plain", *, compressed=False):
        self.send_response(code)
        if compressed:
            self.send_header("Content-Encoding","gzip")
        self.send_header("Content-Type", mime if mime=="image/png" else mime + "; charset=utf-8")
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
            try:
                png = ARTWORK[self.path].read_bytes()
            except OSError:
                return self.send_payload(404,b"Missing artwork")
            return self.send_payload(200,png,"image/png")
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
                    body = self.server.read_sessions(int(path.rsplit("/", 1)[1]))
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
