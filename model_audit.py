"""Keep client choices, response metadata and turn-only notices separate."""

import hashlib
import json
import os
import re
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple


@dataclass(frozen=True, slots=True)
class Call:
    at: float
    turn: str
    response: str
    selected: str
    requested: str
    effort: str
    output: int
    rate: float | None
    inputs: int | None = None
    cached: int | None = None
    writes: int | None = None


@dataclass(frozen=True, slots=True)
class Comparison:
    reported: str = ""
    source: str = ""
    status: str = "未知"


UNKNOWN = Comparison()
NO_MODEL = Comparison(source="已收到响应", status="未返回模型")
EMPTY = frozenset()
RECEIPT = re.compile("[0-9a-f]{64}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,199}")
SERVER_LINE = re.compile(
    r"server reported model (\S+) (?:\(matches requested model\)|while requested model was \S+)\s*$"
)
TURN_TAG = re.compile(r'\bturn[._]id="?([a-zA-Z0-9_-]+)')
SSE_PREFIX = "SSE event: "


def response_fields(data):
    """Only an explicit Responses object/event can supply response metadata."""
    if not isinstance(data, dict):
        return []
    if data.get("object") == "response":
        response = data
    elif data.get("type") in ("response.created", "response.completed", "response.incomplete"):
        response = data.get("response")
    else:
        return []
    if not isinstance(response, dict):
        return []
    rid = response.get("id")
    if not isinstance(rid, str) or not rid:
        return []
    if not rid.isascii():
        try:
            rid.encode("utf-8")
        except UnicodeEncodeError:
            return []  # An unpaired JSON surrogate cannot identify a receipt.
    fields = [("response.model", response.get("model"))]
    for envelope in ((response,) if response is data else (response, data)):
        headers = envelope.get("headers")
        if isinstance(headers, dict):
            for key, value in headers.items():
                if key.lower() in ("openai-model", "x-openai-model"):
                    if isinstance(value, list) and value:
                        value = value[0]
                    fields.append((key.lower(), value))
    return [(rid, key, value) for key, value in fields
            if isinstance(value, str) and MODEL.fullmatch(value)]


def server_notice(line):
    match = SERVER_LINE.search(line)
    if match and MODEL.fullmatch(match[1]):
        return match[1]
    return ""


def _log_text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        # Let SQLite continue to the following row without altering an ID.
        return None


def _singleton(value):
    return frozenset((value,))


def _model_name(value):
    return value if isinstance(value, str) and MODEL.fullmatch(value) else ""


def _capture_fields(protocol, model, header):
    fields = []
    if model:
        fields.append((model, f"{protocol} response.model"))
    if header:
        fields.append((header, f"{protocol} 响应头"))
    return frozenset(fields)


def _verdict(evidence, requested):
    models = sorted({m for m, _ in evidence})
    sources = sorted({source for _, source in evidence})
    if len({m.casefold() for m in models}) > 1:
        status = "回报有差异"
    elif not requested:
        status = "缺请求名"
    elif models[0].casefold() == requested.casefold():
        status = "同名"
    else:
        status = "名称不同"
    return Comparison(" / ".join(models), "、".join(sources), status)


class CaptureCursor(NamedTuple):
    identity: tuple
    size: int
    modified: int
    offset: int  # First byte after the last complete record.

    @classmethod
    def for_file(cls, info, old):
        identity = info.st_dev, info.st_ino
        size, modified = info.st_size, info.st_mtime_ns
        offset = 0
        if old and old.identity == identity:
            if size == old.size and modified == old.modified:
                return old
            if size > old.size:
                offset = old.offset
        return cls(identity, size, modified, offset)


def _open_capture(path):
    try:
        return Path(path).open("rb")
    except OSError as exc:
        return exc  # Let the reader process the other files before reporting it.


def _capture_streams(pending):
    """Overlap opens only. One reader still merges evidence in scan order."""
    if not pending:
        return
    paths = list(pending)
    workers = (ThreadPoolExecutor(max_workers=4, thread_name_prefix="capture")
               if len(paths) > 1 else nullcontext())
    with workers as pool:
        # Bound open handles even when a profile contains years of captures.
        for start in range(0, len(paths), 8):
            group = paths[start:start + 8]
            streams = pool.map(_open_capture, group) if pool else map(_open_capture, group)
            with ExitStack() as stack:
                opened = [s if isinstance(s, OSError) else stack.enter_context(s) for s in streams]
                yield from zip(group, opened)


class Reports:
    def __init__(self):
        # Only model names and sources are shared. Keep the bounded caches
        # local to this reader, without response IDs or raw events.
        self._single = lru_cache(maxsize=128)(_singleton)
        self._capture_fields = lru_cache(maxsize=128)(_capture_fields)
        self._verdict = lru_cache(maxsize=256)(_verdict)
        self.by_id = {}
        self.by_turn = {}
        self.position = 0
        self.log_identity = None
        self.active = False
        self.captured = {}
        self.offsets = {}
        # Each reader acknowledges new evidence after applying it to its own view.
        self.changed = set()

    def copy_for_live(self):
        """Hand off the first scan and its cursors, keeping manual imports private."""
        live = Reports()
        live.position = self.position
        live.log_identity = self.log_identity
        live.active = self.active
        live.offsets = self.offsets.copy()
        # Cursors and field sets are immutable. Each reader replaces only
        # the entries it updates after the handoff.
        live.by_id = self.by_id.copy()
        live.by_turn = self.by_turn.copy()
        live.captured = self.captured.copy()
        return live

    def copy_for_records(self, session, receipts):
        """Freeze the relevant immutable fields, without capture or log cursors."""
        calls = session.calls

        def select(index, keys):
            if len(index) <= len(calls):
                return index.copy()
            return {k: index[k] for k in keys if k in index}

        records = Reports()
        records.by_id = select(self.by_id, (c.response for c in calls))
        records.by_turn = select(self.by_turn, ((session.thread, c.turn) for c in calls))
        # New captures may have arrived while preparing the receipt keys.
        records.captured = self.captured.copy() if receipts is None else select(self.captured, receipts.values())
        return records

    def _include(self, values, value):
        if not values:
            return self._single(value)
        if value in values:
            return values
        return values | {value}

    def check_active(self, folder, now):
        self.read_capture(folder, now, markers_only=True)

    def read_capture(self, folder, now, *, markers_only=False):
        self.active = False
        try:
            entries = os.scandir(folder)
        except FileNotFoundError:
            if not markers_only:
                self.offsets.clear()
            return
        current = {}
        pending = {}
        invalid = 0
        failure = None
        with entries:
            for entry in entries:
                name = os.path.normcase(entry.name)
                try:
                    if name.endswith(".active") and not self.active:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and 0 <= now - info.st_mtime < 18:
                            self.active = True
                            if markers_only:
                                return
                    elif not markers_only and name.endswith(".jsonl"):
                        # DirEntry.stat can omit the file ID on Windows.
                        info = os.stat(entry, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        old = self.offsets.get(entry.path)
                        cursor = CaptureCursor.for_file(info, old)
                        if cursor == old:
                            current[entry.path] = old
                        else:
                            pending[entry.path] = cursor
                except FileNotFoundError:
                    continue  # A process exited or a log was rotated during the scan.
                except OSError as exc:
                    if entry.path in self.offsets:
                        current[entry.path] = self.offsets[entry.path]
                    failure = failure or exc
        for path, stream in _capture_streams(pending):
            try:
                if isinstance(stream, OSError):
                    raise stream
                cursor, skipped = self._read_capture_file(stream, pending[path])
                current[path] = cursor
                invalid += skipped
            except FileNotFoundError:
                continue
            except OSError as exc:
                if path in self.offsets:
                    current[path] = self.offsets[path]
                failure = failure or exc
        if not markers_only:
            self.offsets = current
        if failure:
            raise failure
        if invalid:
            raise ValueError(f"skipped {invalid} invalid capture records")

    def _read_capture_file(self, stream, cursor):
        identity, size, modified, position = cursor
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != identity or opened.st_size < size:
            raise OSError("capture file changed before opening")
        invalid = 0
        stream.seek(position)
        while position < size:
            line = stream.readline(size - position)
            if not line.endswith(b"\n"):
                break
            position += len(line)
            try:
                # The Go recorder emits compact UTF-8 objects. Keep JSON's
                # encoding detection for other inputs, including BOMs.
                if line.startswith(b'{"'):
                    line = line.decode("utf-8")
                self._capture_record(json.loads(line))
            except (ValueError, RecursionError):
                invalid += 1
        return CaptureCursor(identity, size, modified, position), invalid

    def _capture_record(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("sha256", ""), str):
            raise ValueError("invalid capture record")
        key, protocol = data.get("sha256"), data.get("protocol")
        if protocol not in ("WS", "SSE") or not RECEIPT.fullmatch(key or ""):
            return
        # Even a capture without model fields changes the verdict.
        fields = self._capture_fields(protocol, _model_name(data.get("model")), _model_name(data.get("header")))
        previous = self.captured.get(key)
        if previous is None or not fields.issubset(previous):
            self.captured[key] = previous | fields if previous else fields
            self.changed.add(key)

    def add_fields(self, rid, fields):
        previous = self.by_id.get(rid, EMPTY)
        models = previous
        for field in fields:
            models = self._include(models, field)
        if models != previous:
            self.by_id[rid] = models
            self.changed.add(hashlib.sha256(rid.encode()).hexdigest())

    def add_response(self, data, origin=""):
        for rid, key, model in response_fields(data):
            self.add_fields(rid, [(model, origin + key)])

    def merge_imports(self, other):
        for rid, fields in other.by_id.items():
            self.add_fields(rid, fields)

    def import_text(self, text):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            events = []
            for line in text.splitlines():
                line = line.removeprefix("data:").strip()
                if not line.startswith("{"):
                    continue
                try:
                    events.append(json.loads(line))
                except (ValueError, RecursionError):
                    continue  # Incomplete SSE lines cannot be used as evidence.
        else:
            events = data if isinstance(data, list) else [data]
        accepted = set()
        for event in events:
            for rid, key, model in response_fields(event):
                self.add_fields(rid, [(model, "导入 " + key)])
                accepted.add(rid)
        return len(accepted)

    def compare(self, call, *, receipt=None):
        if not call or not call.response:
            return UNKNOWN
        return self.compare_response(call.response, call.requested, receipt=receipt)

    def compare_response(self, response, requested, *, receipt=None):
        evidence = self.by_id.get(response)
        if self.captured:
            # The history and live readers already compute this lookup key.
            key = receipt or hashlib.sha256(response.encode()).hexdigest()
            captured = self.captured.get(key)
            if captured:
                evidence = evidence | captured if evidence else captured
            elif captured is not None and not evidence:
                return NO_MODEL
        if not evidence:
            return UNKNOWN
        return self._verdict(evidence, requested)

    def turn_models(self, thread, turn):
        return self.by_turn.get((thread, turn), EMPTY)

    def update(self, path):
        """Read only new model notices and structured response events, never tool logs."""
        try:
            info = path.stat()
        except FileNotFoundError:
            self.log_identity = None
            self.position = 0
            return
        if not stat.S_ISREG(info.st_mode):
            return
        identity = info.st_dev, info.st_ino
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.text_factory = _log_text
            db.execute("BEGIN")
            high = db.execute("SELECT coalesce(max(id), 0) FROM logs").fetchone()[0]
            if not isinstance(high, int):
                raise sqlite3.DatabaseError("invalid model log position")
            start = self.position if self.log_identity == identity and high >= self.position else 0
            if high > start:
                if not os.path.samestat(info, path.stat()):
                    raise OSError("model log changed before opening")
                self._read_events(db, start, high)
            self.log_identity, self.position = identity, high

    def _read_events(self, db, start, high):
        # Both the event envelope and the bare object contain the JSON string
        # "response". Keep escaped spellings for the full parser too.
        rows = db.execute(
            "SELECT thread_id, target, feedback_log_body FROM logs "
            "WHERE id > ? AND id <= ? AND ("
            "(target='codex_core::session' AND instr(feedback_log_body,'server reported model ')) "
            "OR (target='codex_api::sse::responses' AND instr(feedback_log_body,'SSE event: ') "
            "AND (instr(feedback_log_body,'\"response\"') OR instr(feedback_log_body,'\\u'))))",
            (start, high)
        )
        for thread, target, body in rows:
            if not isinstance(body, str):
                continue
            if target == "codex_core::session":
                model = server_notice(body)
                turns = set(TURN_TAG.findall(body))
                if model and isinstance(thread, str) and thread and len(turns) == 1:
                    key = thread, turns.pop()
                    self.by_turn[key] = self._include(self.by_turn.get(key, EMPTY), model)
            else:
                try:
                    data = json.loads(body.partition(SSE_PREFIX)[2])
                except (ValueError, RecursionError):
                    # Partial/truncated trace records cannot establish a response ID.
                    continue
                self.add_response(data, "日志 ")
