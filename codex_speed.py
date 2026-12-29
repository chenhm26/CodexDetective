"""Read-only, local Codex output monitor."""

import json
import os
import re
import sqlite3
import time
from collections import deque
from contextlib import closing
from datetime import datetime
from pathlib import Path

from desktop_capture import capture_directory
from model_audit import Call, Reports
from pricing import cost_nano


# Match the envelope, never search inside an agent response or tool output.
HEADER = re.compile(
    rb'^\{"timestamp":"([^"]+)",(?:"ordinal":\d+,)?"type":"'
    rb'(token_usage_record|event_msg|turn_context)","payload":\{(?:"type":"([^"]+)")?'
)
USAGE = b'"type":"token_usage_record"'
START = b'"type":"task_started"'
CHUNK = 512 * 1024
TOOL_START = (b"exec_command_begin", b"patch_apply_begin", b"mcp_tool_call_begin")
TOOL_END = (b"exec_command_end", b"patch_apply_end", b"mcp_tool_call_end")
APPROVAL = (b"exec_approval_request", b"apply_patch_approval_request")


def tail_start(stream, size, cutoff):
    """On first open, find the last two samples and a full minute of history."""
    position = size
    samples = 0
    while position:
        length = min(position, CHUNK)
        position -= length
        stream.seek(position)
        data = stream.read(length)
        samples += data.count(USAGE)
        if samples >= 2 or START in data:
            first = re.search(rb'\n\{"timestamp":"([^"]+)"', data)
            if first and datetime.fromisoformat(first[1].decode()).timestamp() <= cutoff:
                break
    return position


class Session:
    def __init__(self, thread, observe_limits=None):
        self.thread = thread
        self.observe_limits = observe_limits
        self.name = self.model = ""
        self.path = None
        self.provider = ""
        self.project = ""
        self.reset()

    def reset(self):
        self.offset = 0
        self.samples = deque()
        self.seen = deque(maxlen=128)
        self.calls = []
        self.reroutes = {}
        self.completions = {}
        self.begin_turn(None, None)

    def begin_turn(self, turn, stamp):
        self.turn = turn
        self.selected = self.effort = ""
        self.latest = None
        self.ready_at = stamp
        self.batch_rate = self.last = self.total = None
        self.turn_nano = None
        self.turn_output = 0
        self.unpriced = False
        self.finished = False
        self.outcome = None
        self.started_at = stamp
        self.last_output = None
        self.activities = {}

    def mark_token_count(self, at):
        # A tool may finish between usage and the first token_count. The
        # latter changes the next start time, never the number of tokens.
        if self.last is not None and self.ready_at==self.last and at>self.last:
            self.ready_at = at

    def feed(self, line):
        match = HEADER.match(line[:220])
        if not match:
            return
        timestamp, kind, event = match.groups()
        if kind == b"event_msg" and event in TOOL_START + TOOL_END + APPROVAL:
            # Keep only correlation IDs in memory. No command, arguments or result in the UI.
            data = json.loads(line)["payload"]
            key = data.get("call_id")
            if (self.finished or not isinstance(key,str) or not key or
                    (data.get("turn_id") and data["turn_id"] != self.turn)):
                return
            if event in TOOL_END:
                self.activities.pop(key,None)
            else:
                self.activities[key] = "approval" if event in APPROVAL else "tool"
            return
        if kind == b"event_msg" and event not in (
            b"task_started", b"token_count", b"task_complete", b"turn_aborted", b"model_reroute"
        ):
            return
        at = datetime.fromisoformat(timestamp.decode()).timestamp()
        if event in (b"task_complete", b"turn_aborted"):
            turn = json.loads(line)["payload"].get("turn_id") or self.turn
            self.completions[turn] = at
            if not self.turn or turn==self.turn:
                self.finished = True
                self.outcome = "complete" if event==b"task_complete" else "aborted"
                self.activities.clear()
            return
        data = json.loads(line)["payload"]
        if kind == b"turn_context":
            if data.get("turn_id") != self.turn:
                self.begin_turn(data.get("turn_id"), None)
            self.selected = data.get("model") or ""
            self.effort = data.get("effort") or ""
            return
        if event == b"model_reroute":
            turn = data.get("turn_id") or self.turn
            if turn and data.get("to_model"):
                self.reroutes.setdefault(turn, set()).add(data["to_model"])
            return
        if event == b"task_started":
            self.begin_turn(data.get("turn_id"), at)
            return
        if event == b"token_count":
            if self.observe_limits and data.get("rate_limits"):
                self.observe_limits(at, data["rate_limits"])
            if data.get("info"):
                self.mark_token_count(at)
            return
        if data.get("thread_id") != self.thread:
            return
        response = data.get("response_id") or (at, data.get("turn_id"))
        if response in self.seen:
            return
        self.seen.append(response)
        if data.get("turn_id") != self.turn:
            self.begin_turn(data.get("turn_id"), None)
        usage = data["usage"]
        count = usage["output_tokens"]
        if count:
            self.last_output = max(self.last_output or 0,at)
        self.activities.clear()
        self.total = data["turn_token_usage"]["output_tokens"]
        self.batch_rate = None
        if self.ready_at is not None and at > self.ready_at:
            self.batch_rate = count / (at - self.ready_at)
        self.last = self.ready_at = at
        self.samples.append((at, count))
        self.latest = Call(at, self.turn, data.get("response_id") or "", self.selected,
                           data.get("model") or "", self.effort, count, self.batch_rate,
                           usage.get("input_tokens"), usage.get("cached_input_tokens"),
                           usage.get("cache_write_input_tokens", 0))
        self.calls.append(self.latest)
        self.turn_output += count
        fee = cost_nano(self.latest)
        if fee is None:
            self.unpriced = True
        else:
            self.turn_nano = (self.turn_nano or 0) + fee

    def minute_tokens(self, now):
        cutoff = now - 60
        while self.samples and self.samples[0][0] <= cutoff:
            self.samples.popleft()
        # Logs can arrive out of order or during refresh. Keep newer samples for the next snapshot.
        return sum(count for at, count in self.samples if cutoff < at <= now)

    def minute_rate(self, now):
        return self.minute_tokens(now) / 60

    def read(self, path, now=None, *, full=False):
        self.path = path
        size = path.stat().st_size
        if size == self.offset:
            return
        if size < self.offset:
            self.reset()
        with path.open("rb") as stream:
            if not self.offset and not full:
                position = tail_start(stream, size, (now if now is not None else time.time()) - 60)
                if position:
                    stream.seek(position)
                    stream.readline()  # Align to the next full line.
                    self.offset = stream.tell()
            stream.seek(self.offset)
            while self.offset < size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break  # The writer has not finished this record.
                self.feed(line)
                self.offset += len(line)


class Monitor:
    def __init__(self, home):
        self.home = home
        self.sessions = {}
        self.reports = Reports()
        self.capture_dir = capture_directory(home)

    def refresh(self, now, hours=1, *, evidence=True):
        db = self.home / "state_5.sqlite"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
            columns = {col[1] for col in conn.execute("PRAGMA table_info(threads)")}
            provider = "model_provider" if "model_provider" in columns else "NULL"
            project = "cwd" if "cwd" in columns else "NULL"
            rows = conn.execute(
                f"SELECT id, name, model, rollout_path, {provider}, {project} FROM threads "
                "WHERE archived=0 AND updated_at>=? ORDER BY updated_at DESC, id DESC",
                (int(now - 3600 * hours),)
            ).fetchall()
        sessions = {}
        errors = []
        if evidence:
            try:
                self.reports.update(self.home / "logs_2.sqlite")
            except sqlite3.Error as exc:
                errors.append(f"模型日志 {type(exc).__name__}")
        try:
            if evidence:
                self.reports.read_capture(self.capture_dir, now)
            else:
                self.reports.check_active(self.capture_dir, now)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            errors.append(f"采集文件 {type(exc).__name__}")
        for thread, name, model, path, provider, cwd in rows:
            log = Path(path.removeprefix("\\\\?\\"))
            if not log.is_relative_to(self.home / "sessions") or log.suffix != ".jsonl":
                continue
            session = self.sessions.get(thread) or Session(thread)
            try:
                session.read(log, now)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"{thread[:8]}  {type(exc).__name__}")
                continue
            session.name = name or thread[:8]
            session.model = model or "—"
            session.provider = provider or "—"
            session.project = Path(cwd).name if isinstance(cwd,str) else ""
            sessions[thread] = session
        self.sessions = sessions
        return errors


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
