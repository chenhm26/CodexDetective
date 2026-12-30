"""Read-only, local Codex output monitor."""

import json
import math
import os
import re
import sqlite3
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from desktop_capture import capture_directory
from model_audit import Call, Reports
from preview.usage_stream import RolloutFiles
from pricing import cost_nano


# Match the envelope, never search inside an agent response or tool output.
HEADER = re.compile(
    rb'^\{"timestamp":"([^"]+)",(?:"ordinal":\d+,)?"type":"'
    rb'(token_usage_record|event_msg|turn_context|compacted)","payload":\{(?:"type":"([^"]+)")?'
)
USAGE = b'"type":"token_usage_record"'
START = b'"type":"task_started"'
CHUNK = 512 * 1024
COMPACTION_WINDOW = 600
TOOL_START = (b"exec_command_begin", b"patch_apply_begin", b"mcp_tool_call_begin")
TOOL_END = (b"exec_command_end", b"patch_apply_end", b"mcp_tool_call_end")
APPROVAL = (b"exec_approval_request", b"apply_patch_approval_request")


def tail_start(stream, size, cutoff):
    """Find enough samples for speed and the requested lookback on first open."""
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
            if first:
                try:
                    at = datetime.fromisoformat(first[1].decode()).timestamp()
                except (ValueError, OverflowError, OSError):
                    continue  # A damaged timestamp cannot establish the edge of the window.
                if at <= cutoff:
                    break
    return position


def check_event_text(data):
    # JSON accepts unpaired surrogates. Detect them before taking a response
    # ID or changing turns, since neither SQLite nor the live view can use them.
    if not isinstance(data,dict):
        raise ValueError("invalid session payload")
    for key in ("turn_id","response_id","model","effort"):
        value = data.get(key)
        if isinstance(value,str) and not value.isascii():
            value.encode("utf-8")


class LogVersion(NamedTuple):
    identity: tuple
    size: int
    modified: int

    @classmethod
    def from_stat(cls, info):
        return cls((info.st_dev, info.st_ino), info.st_size, info.st_mtime_ns)


class Session:
    def __init__(self, thread, observe_limits=None):
        self.thread = thread
        self.observe_limits = observe_limits
        self.name = self.model = ""
        self.path = None
        self.provider = ""
        self.project = ""
        self.workspace = None
        self.reset()

    def reset(self):
        self.version = None
        self.offset = 0
        self.invalid_records = 0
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
        self.compactions = deque(maxlen=64)
        self.last_usage = None

    def record_compaction(self, at, kind, data):
        # Rollouts may contain both a compacted item and a matching context_compacted event.
        # Never inspect summaries or the history embedded in a compaction.
        if self.finished or (self.started_at is not None and at < self.started_at):
            return
        latest = data.get("latest_token_usage_record") or {}
        if not isinstance(latest, dict):
            return
        # The live tail can start after task_started, with a compaction before the first
        # counter. Require consistent identifiers before seeding a previously unknown turn.
        turn = self.turn or data.get("turn_id") or latest.get("turn_id")
        if not isinstance(turn, str) or not turn:
            return
        for source in (data, latest):
            if (source.get("turn_id") not in (None, turn)
                    or source.get("thread_id") not in (None, self.thread)):
                return
        if not self.turn:
            self.begin_turn(turn, None)
        key = data.get("compaction_response_id") or data.get("response_id")
        if not isinstance(key, str) or not key:
            key = None
        trigger = data.get("trigger")
        if trigger not in ("manual", "auto"):
            trigger = None
        for index, (when, source, prior, reason) in enumerate(self.compactions):
            duplicate = (key and key == prior) or (not (key and prior) and
                        (when == at or (source != kind and abs(at - when) <= 2)))
            if duplicate:
                # A known manual operation stays manual even if its paired event omits the reason.
                reason = "manual" if trigger == "manual" else reason or trigger
                self.compactions[index] = (when, source, prior or key, reason)
                return
        self.compactions.append((at, kind, key, trigger))

    def compaction_status(self, now):
        if self.finished or len(self.compactions) < 3 or self.last_usage is None:
            return None
        items = [(when, reason) for when, _, _, reason in self.compactions
                 if now - COMPACTION_WINDOW <= when <= now and reason != "manual"]
        if len(items) < 3 or not min(t for t, _ in items) < self.last_usage <= now:
            return None
        return {"count": len(items), "auto": all(reason == "auto" for _, reason in items),
                "at": max(t for t, _ in items)}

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
            b"task_started", b"token_count", b"task_complete", b"turn_aborted", b"model_reroute", b"context_compacted"
        ):
            return
        try:
            at = datetime.fromisoformat(timestamp.decode()).timestamp()
        except OSError as exc:
            raise ValueError("timestamp outside system range") from exc
        data = json.loads(line)["payload"]
        check_event_text(data)
        self.feed_payload(at,kind.decode("ascii"),data)

    def feed_payload(self, at, kind, data):
        """Apply a decoded counter, turn context or task event from either reader."""
        event = data.get("type") if kind=="event_msg" else None
        if data.get("turn_id") is not None and not isinstance(data["turn_id"], str):
            raise ValueError("invalid turn identifier")
        if kind == "compacted" or event == "context_compacted":
            self.record_compaction(at, kind, data)
            return
        if event in ("task_complete", "turn_aborted"):
            turn = data.get("turn_id") or self.turn
            self.completions[turn] = at
            if not self.turn or turn==self.turn:
                self.finished = True
                self.outcome = "complete" if event=="task_complete" else "aborted"
                self.activities.clear()
            return
        if kind == "turn_context":
            if not all(isinstance(data.get(k) or "", str) for k in ("model", "effort")):
                raise ValueError("invalid turn context")
            if data.get("turn_id") != self.turn:
                self.begin_turn(data.get("turn_id"), None)
            self.selected = data.get("model") or ""
            self.effort = data.get("effort") or ""
            return
        if event == "model_reroute":
            turn = data.get("turn_id") or self.turn
            if turn and isinstance(data.get("to_model"), str) and data["to_model"]:
                self.reroutes.setdefault(turn, set()).add(data["to_model"])
            return
        if event == "task_started":
            self.begin_turn(data.get("turn_id"), at)
            return
        if event == "token_count":
            if self.observe_limits and data.get("rate_limits"):
                self.observe_limits(at, data["rate_limits"])
            if data.get("info"):
                self.mark_token_count(at)
            return
        if kind!="token_usage_record" or data.get("thread_id") != self.thread:
            return
        # Validate first. A rejected line must not start a turn, consume an ID,
        # or prevent a later complete copy of the response from being counted.
        usage = data["usage"]
        count = usage["output_tokens"]
        total = data["turn_token_usage"]["output_tokens"]
        if (type(count) is not int or not 0 <= count < 2**53 or
                (total is not None and (type(total) is not int or not 0 <= total < 2**53)) or
                not all(isinstance(data.get(k) or "", str) for k in ("response_id", "model"))):
            raise ValueError("invalid output record")
        response = data.get("response_id") or (at, data.get("turn_id"))
        if response in self.seen:
            return
        self.seen.append(response)
        if data.get("turn_id") != self.turn:
            self.begin_turn(data.get("turn_id"), None)
        if count or (type(usage.get("input_tokens")) is int and usage["input_tokens"] > 0):
            self.last_usage = max(self.last_usage or 0, at)
        if count:
            self.last_output = max(self.last_output or 0,at)
        self.activities.clear()
        self.total = total
        self.batch_rate = None
        if self.ready_at is not None and at > self.ready_at:
            self.batch_rate = count / (at - self.ready_at)
        self.last = self.ready_at = at
        self.latest = Call(at, self.turn, data.get("response_id") or "", self.selected,
                           data.get("model") or "", self.effort, count, self.batch_rate,
                           usage.get("input_tokens"), usage.get("cached_input_tokens"),
                           usage.get("cache_write_input_tokens", 0))
        # The chart keeps just 30 calls. Keep every batch in the measured minute.
        self.samples.append(self.latest)
        self.calls.append(self.latest)
        self.turn_output += count
        fee = cost_nano(self.latest)
        if fee is None:
            self.unpriced = True
        else:
            self.turn_nano = (self.turn_nano or 0) + fee

    def minute_calls(self, now):
        cutoff = now - 60
        while self.samples and self.samples[0].at <= cutoff:
            self.samples.popleft()
        # Logs can arrive out of order or during refresh. Keep newer samples for the next snapshot.
        return (call for call in self.samples if cutoff < call.at <= now)

    def minute_tokens(self, now):
        return sum(call.output for call in self.minute_calls(now))

    def minute_rate(self, now):
        return self.minute_tokens(now) / 60

    def replaced(self, path, version):
        if self.path is not None and self.path != path:
            return True
        old = self.version
        return old is not None and (old.identity != version.identity or version.size < old.size
            or (version.size == old.size and version.modified != old.modified))

    def read(self, path, now=None, *, full=False, version=None):
        if version is None:
            version = LogVersion.from_stat(path.stat())
        if self.path == path and self.version == version:
            return
        if self.replaced(path, version):
            self.reset()
        self.path = path
        size = version.size
        if size == self.offset:
            self.version = version
            return
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != version.identity or opened.st_size < size:
                raise OSError("session log changed before opening")
            if not self.offset and not full:
                position = tail_start(stream, size, (now if now is not None else time.time()) - COMPACTION_WINDOW)
                if position:
                    stream.seek(position)
                    stream.readline()  # Align to the next full line.
                    self.offset = stream.tell()
            stream.seek(self.offset)
            while self.offset < size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break  # The writer has not finished this record.
                try:
                    self.feed(line)
                except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                    # Only a newline-terminated record can be skipped permanently.
                    self.invalid_records += 1
                self.offset += len(line)
        # The observed size includes any unfinished line. Keep the read offset
        # at its start but do not keep opening it until the file changes.
        self.version = version


def read_changed(pending, now):
    """Only the live monitor schedules independent, changed files together."""
    def read_one(entry):
        session,log,version = entry
        try:
            session.read(log,now,version=version)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return session.thread, type(exc).__name__

    if len(pending) < 2:
        return [read_one(entry) for entry in pending]
    with ThreadPoolExecutor(max_workers=8,thread_name_prefix="live-log") as pool:
        return list(pool.map(read_one,pending))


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
                f"SELECT id, name, model, rollout_path, {provider}, {project}, updated_at FROM threads "
                "WHERE archived=0 AND updated_at>=? ORDER BY updated_at DESC, id DESC",
                (int(now - 3600 * hours),)
            ).fetchall()
        sessions = {}
        errors = []
        if evidence:
            try:
                self.reports.update(self.home / "logs_2.sqlite")
            except (sqlite3.Error, OSError) as exc:
                errors.append(f"模型日志 {type(exc).__name__}")
        try:
            if evidence:
                self.reports.read_capture(self.capture_dir, now)
            else:
                self.reports.check_active(self.capture_dir, now)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            errors.append(f"采集文件 {type(exc).__name__}")
        root = self.home / "sessions"
        files = RolloutFiles(root)
        projects = {}
        pending = []
        for thread, name, model, path, provider, cwd, updated in rows:
            # One writer per Session, even if the index contains duplicate IDs.
            if not isinstance(thread,str) or not thread or thread in sessions:
                errors.append("会话索引缺少编号或编号重复")
                continue
            if not isinstance(updated,(int,float)) or not math.isfinite(updated):
                errors.append("会话更新时间无效")
                continue
            if not isinstance(path, str) or not path:
                errors.append("会话索引缺少日志路径")
                continue
            session = self.sessions.get(thread)
            raw = path.removeprefix("\\\\?\\")
            if session and str(session.path)==raw:
                log = session.path
            else:
                log = Path(raw)
                if log.suffix != ".jsonl":
                    continue
                try:
                    relative = log.relative_to(root)
                except ValueError:
                    continue  # Logs from another machine are not local counters.
                if ".." in relative.parts:
                    errors.append("会话日志路径超出目录")
                    continue
            try:
                log, info = files.inspect(log,archives=False)
                version = LogVersion.from_stat(info)
            except (OSError, ValueError) as exc:
                errors.append(f"{thread[:8]}  {type(exc).__name__}")
                continue
            session = session or Session(thread)
            if session.path != log or session.version != version:
                pending.append((session,log,version))
            session.name = name if isinstance(name,str) and name else thread[:8]
            session.indexed_at = updated
            session.model = model if isinstance(model,str) and model else "—"
            session.provider = provider if isinstance(provider,str) and provider else "—"
            if isinstance(cwd,str) and cwd not in projects:
                projects[cwd] = Path(cwd).name
            session.project = projects.get(cwd,"")
            session.workspace = Path(cwd) if isinstance(cwd, str) and cwd else None
            sessions[thread] = session
        for failure in read_changed(pending,now):
            if failure:
                thread, reason = failure
                errors.append(f"{thread[:8]}  {reason}")
                del sessions[thread]
        for thread,session in sessions.items():
            if session.invalid_records:
                errors.append(f"{thread[:8]}  跳过 {session.invalid_records} 条损坏记录")
        self.sessions = sessions
        return errors


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
