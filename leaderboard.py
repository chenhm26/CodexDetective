"""Opt-in peak sharing. The desktop bridge can request actions but never supply scores."""
import json
import re
import secrets
import threading
import time
from http.client import HTTPException
from urllib.request import Request

from peak_records import save_json
from updates import VERSION, fetch


URL = "https://codex.1-08.com/v2/peaks"
INTERVAL = 60


def valid_entry(row):
    return (isinstance(row, dict) and set(row) == {"number", "rank", "score"}
            and all(type(v) is int and 0 < v < 2**53 for v in row.values()))


def exchange(packet):
    body = json.dumps(packet, separators=(",", ":")).encode() if packet else None
    headers = {"User-Agent": "CodexDetective/"+VERSION, "Accept": "application/json", "Accept-Encoding": "gzip"}
    if body:
        headers["Content-Type"] = "application/json"
    data = json.loads(fetch(Request(URL, data=body, headers=headers), 8192))
    if not isinstance(data, dict) or set(data) != {"speed", "sessions", "single"}:
        raise ValueError("Invalid leaderboard")
    for key, board in data.items():
        if not isinstance(board, dict) or set(board) != {"top", "mine"}:
            raise ValueError("Invalid results")
        top, mine = board["top"], board["mine"]
        if not isinstance(top, list) or len(top) > 20 or not all(map(valid_entry, top)):
            raise ValueError("Invalid top entries")
        if mine is not None and not valid_entry(mine):
            raise ValueError("Invalid personal rank")
        submitted = packet.get(key, 0) if packet else 0
        if (mine["score"] if mine else 0) < submitted or (mine and (not packet or packet.get("remove"))):
            raise ValueError("Score not confirmed")
    return data


class Leaderboard:
    def __init__(self, profile, scores, transport=exchange):
        self.path = profile / "peak-sharing.json"
        self.transport = transport
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="peak-sharing", daemon=True)
        self.scores = scores
        self.sent = (0, 0, 0)
        self.next_try = 0
        self.refresh = False
        self.busy = self.offline = False
        self.board = self.checked = None
        self.error = ""
        self.member = None
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            if (not isinstance(saved, dict) or set(saved) not in ({"token", "remove"}, {"token", "remove", "single"})
                    or ("single" in saved and saved["single"] is not True)
                    or type(saved["remove"]) is not bool or not isinstance(saved["token"], str)
                    or not re.fullmatch("[0-9a-f]{64}", saved["token"])):
                raise ValueError("Invalid participation record")
            self.member = saved
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.error = "无法读取参榜设置，已暂停上传。请检查本机数据目录后重启。"

    def set_scores(self, scores):
        with self.lock:
            if scores != self.scores:
                self.scores = scores
                if self.member:
                    self.wake.set()

    def shared_scores(self):
        # A saved v1 opt-in covers only the aggregate and the session count.
        single = self.member and self.member.get("single") and len(self.scores) == 3
        return self.scores[0], self.scores[1], self.scores[2] if single else 0

    def pending(self):
        return self.refresh or (self.member and (self.member["remove"] or self.shared_scores() != self.sent))

    def control(self, op):
        with self.lock:
            if op == "refresh":
                self.refresh = True
                self.next_try = 0
                self.wake.set()
            if op in ("join", "joinAll") and not self.error:
                if not self.member:
                    member = dict(token=secrets.token_hex(32), remove=False)
                    if op == "joinAll":
                        member["single"] = True
                    self.change(member)
                elif op == "joinAll" and not self.member["remove"] and not self.member.get("single"):
                    self.change(dict(self.member, single=True))
            if op == "leave" and self.member and not self.member["remove"]:
                self.change(dict(token=self.member["token"], remove=True))
            removing = bool(self.member and self.member["remove"])
            state = ("busy" if self.busy else "offline" if self.offline else
                     "waiting" if self.pending() else "ready")
            return dict(joined=bool(self.member) and not removing, removing=removing,
                        sharingSingle=bool(self.member and self.member.get("single")),
                        state=state, checked=self.checked, board=self.board, error=self.error)

    def change(self, member):
        # Persist consent before posting. A failed withdrawal still stops uploads now.
        try:
            save_json(self.path, member)
        except OSError:
            if not member["remove"]:
                self.error = "无法保存参榜设置，未上传。请检查目录权限并重启。"
                return
            self.error = "退出选择未保存，本次已暂停上传。请检查目录权限。"
        self.member = member
        self.next_try = 0
        self.refresh = True
        self.offline = False
        self.wake.set()

    def step(self):
        """One serialized exchange. Never hold the live monitor or consent lock over the network."""
        with self.lock:
            if not self.pending():
                return None
            delay = self.next_try - time.monotonic()
            if delay > 0:
                return delay
            self.refresh = False
            self.busy = True
            member, scores = self.member, self.shared_scores()
            packet = None
            if member and member["remove"]:
                packet = dict(token=member["token"], remove=True)
            elif member and scores[1]:
                packet = dict(token=member["token"], speed=scores[0], sessions=scores[1])
                if member.get("single"):
                    packet["single"] = scores[2]
        try:
            reply = self.transport(packet)
        except (OSError, ValueError, HTTPException, RecursionError):
            reply = None
        with self.lock:
            self.busy = False
            if self.member != member:
                return 0
            self.next_try = time.monotonic() + INTERVAL
            self.offline = reply is None
            if reply is not None:
                self.board, self.checked = reply, int(time.time())
                if member and member["remove"]:
                    try:
                        self.path.unlink(missing_ok=True)
                    except OSError:
                        self.error = "已撤下成绩，正在重试清理本机参榜设置。"
                    else:
                        self.member = None
                        self.sent = (0, 0, 0)
                        self.error = ""
                elif member:
                    self.sent = scores
            return INTERVAL if self.pending() else None

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            delay = self.step()
            if not self.stop.is_set():
                self.wake.wait(delay)
