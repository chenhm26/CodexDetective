"""Keep client choices, response metadata and turn-only notices separate."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass


@dataclass(frozen=True)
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


@dataclass(frozen=True)
class Comparison:
    reported: str = ""
    source: str = ""
    status: str = "未知"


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


class Reports:
    def __init__(self):
        self.by_id = defaultdict(set)
        self.by_turn = defaultdict(set)
        self.position = 0
        self.active = False
        self.captured = defaultdict(set)
        self.offsets = {}

    def copy_for_live(self):
        """Hand off the first scan and its cursors, keeping manual imports private."""
        live = Reports()
        live.position = self.position
        live.active = self.active
        live.offsets = self.offsets.copy()
        for name in ("by_id","by_turn","captured"):
            target = getattr(live,name)
            target.update((key,fields.copy()) for key,fields in getattr(self,name).items())
        return live

    def check_active(self, folder, now):
        self.active = False
        if not folder.is_dir():
            return
        for marker in folder.glob("*.active"):
            try:
                if 0 <= now - marker.stat().st_mtime < 18:
                    self.active = True
            except FileNotFoundError:
                continue  # The corresponding process just exited.

    def read_capture(self, folder, now):
        self.check_active(folder,now)
        if not folder.is_dir():
            return
        for path in folder.glob("*.jsonl"):
            position = self.offsets.get(path, 0)
            size = path.stat().st_size
            if position == size:
                continue
            with path.open("rb") as stream:
                if position > size:
                    position = 0
                stream.seek(position)
                while position < size:
                    line = stream.readline()
                    if not line.endswith(b"\n"):
                        break
                    position += len(line)
                    self.offsets[path] = position
                    data = json.loads(line)
                    key, protocol = data.get("sha256"), data.get("protocol")
                    if protocol not in ("WS", "SSE") or not re.fullmatch("[0-9a-f]{64}", key or ""):
                        continue
                    models = self.captured[key]
                    for field, label in (("model", "response.model"), ("header", "响应头")):
                        value = data.get(field)
                        if isinstance(value, str) and MODEL.fullmatch(value):
                            models.add((value, f"{protocol} {label}"))

    def add_response(self, data, origin=""):
        for rid, key, model in response_fields(data):
            self.by_id[rid].add((model, origin + key))

    def import_text(self, text):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            events = []
            for line in text.splitlines():
                line = line.removeprefix("data:").strip()
                if not line.startswith("{"):
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # Incomplete SSE lines cannot be used as evidence.
        else:
            events = data if isinstance(data, list) else [data]
        accepted = set()
        for event in events:
            for rid, key, model in response_fields(event):
                self.by_id[rid].add((model, "导入 " + key))
                accepted.add(rid)
        return len(accepted)

    def compare(self, call):
        if not call or not call.response:
            return Comparison()
        key = hashlib.sha256(call.response.encode()).hexdigest()
        evidence = self.by_id.get(call.response, set()) | self.captured.get(key, set())
        if not evidence:
            if key in self.captured:
                return Comparison(source="已收到响应", status="未返回模型")
            return Comparison()
        models = sorted({m for m, _ in evidence})
        sources = sorted({source for _, source in evidence})
        if len({m.casefold() for m in models}) > 1:
            status = "回报有差异"
        elif not call.requested:
            status = "缺请求名"
        elif models[0].casefold() == call.requested.casefold():
            status = "同名"
        else:
            status = "名称不同"
        return Comparison(" / ".join(models), "、".join(sources), status)

    def turn_models(self, thread, turn):
        return self.by_turn.get((thread, turn), set())

    def update(self, path):
        """Read only new model notices and structured response events, never tool logs."""
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            high = db.execute("SELECT coalesce(max(id), 0) FROM logs").fetchone()[0]
            if high < self.position:
                self.position = 0
            rows = db.execute(
                "SELECT thread_id, target, feedback_log_body FROM logs "
                "WHERE id > ? AND id <= ? AND ("
                "(target='codex_core::session' AND instr(feedback_log_body,'server reported model ')) "
                "OR (target='codex_api::sse::responses' AND instr(feedback_log_body,'SSE event: ') "
                "AND instr(feedback_log_body,'response.')))",
                (self.position, high)
            )
            for thread, target, body in rows:
                if target == "codex_core::session":
                    model = server_notice(body)
                    turns = set(TURN_TAG.findall(body))
                    if model and thread and len(turns) == 1:
                        self.by_turn[thread, turns.pop()].add(model)
                else:
                    try:
                        data = json.loads(body.partition(SSE_PREFIX)[2])
                    except json.JSONDecodeError:
                        # Partial/truncated trace records cannot establish a response ID.
                        continue
                    self.add_response(data, "日志 ")
            self.position = high
