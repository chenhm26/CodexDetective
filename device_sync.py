"""User-initiated device pairing. Account scope and decryption key stay local."""
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import struct
import threading
import time
from contextlib import closing
from datetime import datetime
from http.client import HTTPException
from urllib.request import Request

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from quota_wire import ENTRY, HEADER, MAX_BOX, REPLY, Quota, decode, encode
from updates import VERSION, decode_gzip, fetch

URL = "https://codex.1-08.com/v1/sync"
DAY = struct.Struct(">IIQ")  # local midnight, verified local batches, output tokens


def account(history):
    report = history.report
    if history.error or not report or not report.get("identified"):
        return None
    scope = history.observations.get(report["at"],{}).get("scope")
    if not scope or scope not in history.profiles.values():
        return None
    return scope.encode("ascii")


def invite(scope):
    seed = secrets.token_bytes(24)
    check = hmac.digest(seed, b"verify-v1"+scope, "sha256")[:6]
    return base64.urlsafe_b64encode(seed+check).decode("ascii")


def keys(code, scope):
    if not re.fullmatch(r"[A-Za-z0-9_-]{40}", code):
        raise ValueError("invalid code")
    raw = base64.urlsafe_b64decode(code)
    if not hmac.compare_digest(raw[24:], hmac.digest(raw[:24], b"verify-v1"+scope, "sha256")[:6]):
        raise ValueError("unmatched account")
    material = HKDF(algorithm=hashes.SHA256(),length=64,salt=scope,
                    info=b"CodexDetective/sync/v1").derive(raw[:24])
    return material[:32], AESGCM(material[32:])


def write_private(path, value):
    flags = os.O_EXCL | os.O_CREAT | os.O_WRONLY | getattr(os,"O_BINARY",0)
    with os.fdopen(os.open(path,flags,0o600),"wb") as out:
        out.write(value)


def device_id(profile, code):
    # Rejoining the same group must overwrite the previous slot, not double-count it.
    path = profile / "device-sync-id.key"
    try:
        with path.open("rb") as saved:
            seed = saved.read(33)
        if len(seed) != 32:
            raise OSError("invalid local device ID")
    except FileNotFoundError:
        seed = secrets.token_bytes(32)
        write_private(path,seed)
    return hmac.digest(seed,code.encode("ascii"),"sha256")[:12]


def day_totals(history, scope, now):
    """Never relay imported, SSH or unverified batches back to another device."""
    if not getattr(history,"synced",None):
        return (0,0,0)
    midnight = int(datetime.fromtimestamp(now).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    allowed = {hashlib.sha256(t.encode()).hexdigest()[:16]
               for t,owner in history.profiles.items() if owner.encode("ascii")==scope}
    start = max(midnight,history.report.get("since") or 0)
    batches = tokens = 0
    with closing(sqlite3.connect(history.path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        for session,count,output in db.execute("""SELECT session,count(*),sum(tokens)
                FROM local_batches WHERE at>=? AND at<=? GROUP BY session""",(start,now)):
            if session in allowed:
                batches += count
                tokens += output
    return midnight,batches,tokens


def snapshot(history, scope, now):
    report = history.report
    at = int(report["at"])
    windows = {w["minutes"]:w for w in report["windows"] if w["reset"]>at}
    short, week = windows.get(300,{}), windows.get(10080,{})
    quota = Quota(at, short.get("used"), short.get("reset"), week.get("used"),
                  week.get("reset"), report.get("balance"))
    return quota, day_totals(history,scope,now)


def open_peers(data, cipher, own, now):
    peers = {}
    while data:
        if len(data)<ENTRY.size or len(peers)>=8:
            raise ValueError("unexpected device list")
        device, length = ENTRY.unpack_from(data)
        data = data[ENTRY.size:]
        if device in peers or device==own or not 32<=length<=min(MAX_BOX,len(data)):
            raise ValueError("unexpected device")
        raw = cipher.decrypt(data[:12],data[12:length],device)
        if len(raw)<=DAY.size:
            raise ValueError("missing snapshot")
        quota = decode(raw[DAY.size:])
        if quota.at>now+120:
            raise ValueError("future observation")
        peers[device] = quota, DAY.unpack_from(raw)
        data = data[length:]
    return peers


class DeviceSync:
    def __init__(self, profile, history):
        self.history = history
        self.path = profile/"device-sync.key"
        self.wake = threading.Event()
        self.lock = threading.RLock()
        self.pair = None
        self.clear()
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(41)
            if not re.fullmatch(rb"[A-Za-z0-9_-]{40}",raw):
                raise ValueError("invalid pairing")
            code = raw.decode("ascii")
            self.pair = code, device_id(profile,code)
        except FileNotFoundError:
            pass
        except (OSError,ValueError) as exc:
            logging.warning("Device sync disabled: %s",type(exc).__name__)
            self.state = "invalid"

    def clear(self):
        self.state = "connecting"
        self.marker = bytes(8)
        self.peers = {}
        self.sent = self.local = None
        self.checked = 0

    def control(self, op, code=""):
        with self.lock:
            try:
                if op=="off":
                    self.pair = None
                    self.clear()
                    self.state = "invalid"
                    self.path.unlink(missing_ok=True)
                    self.state = "connecting"
                elif op in ("create","join"):
                    if self.pair:
                        return {"error":"请先关闭当前设备的同步。"}
                    scope = account(self.history)
                    if not scope:
                        return {"error":"尚未确认账号。请先在本机使用 Codex，等到出现额度回报。"}
                    if op=="create":
                        code = invite(scope)
                    keys(code,scope)
                    self.path.parent.mkdir(parents=True,exist_ok=True)
                    device = device_id(self.path.parent,code)
                    write_private(self.path,code.encode("ascii"))
                    self.pair = code,device
                    self.clear()
                    self.wake.set()
                elif op=="refresh" and self.pair and time.time()-self.checked>30:
                    self.wake.set()
                result = self.status(time.time())
                if op in ("create","show") and self.pair and result["state"] not in ("account","waiting"):
                    result["code"] = self.pair[0]
                return result
            except ValueError:
                return {"error":"配对码无效，或两台设备的 Codex 账号不同。"}
            except OSError:
                if op=="off":
                    return {"error":"本次已暂停同步。配对未能删除，请检查权限并在重启前清除本机配对。"}
                return {"error":"无法保存同步设置，请检查数据目录及写入权限。"}

    def status(self, now):
        with self.lock:
            if not self.pair:
                return {"enabled":False, **({"state":"invalid"} if self.state=="invalid" else {})}
            scope = account(self.history)
            try:
                if not scope:
                    return {"enabled":True,"state":"waiting"}
                keys(self.pair[0],scope)
            except ValueError:
                return {"enabled":True,"state":"account"}
            state = "connecting" if self.state in ("account","waiting") else self.state
            result = dict(enabled=True,state=state,checked=self.checked)
            if self.local is None:
                return result
            local = self.history.report
            summary = [self.local,*self.peers.values()]
            latest = max((quota for quota,_ in summary),key=lambda q:q.at)
            if latest.at > local["at"] and 0<=now-latest.at<=900:
                result.update(at=latest.at,short=latest.short if (latest.short_reset or 0)>now else None,
                              weekly=latest.weekly if (latest.week_reset or 0)>now else None,
                              balance=latest.balance)
            day = self.local[1][0]
            if day and datetime.fromtimestamp(day).date()==datetime.fromtimestamp(now).date():
                totals = [values for _,values in summary if values[0]==day]
                result.update(devices=len(totals),batches=sum(v[1] for v in totals),
                              output=sum(v[2] for v in totals))
            return result

    def exchange(self, now, headers):
        with self.lock:
            pair = self.pair
            if pair is None:
                return None
            scope = account(self.history)
            if not scope:
                self.state = "waiting"
                return None
            code,device = pair
            try:
                room,cipher = keys(code,scope)
            except ValueError:
                self.state = "account"
                return None
            seen, sent = self.marker,self.sent
        try:
            quota,counts = snapshot(self.history,scope,now)
            # The relay can discard old revisions. Each changed snapshot stands alone.
            packet = b""
            if not sent or (quota[1:],counts)!=sent:
                nonce = secrets.token_bytes(12)
                packet = nonce + cipher.encrypt(nonce,DAY.pack(*counts)+encode(quota),device)
            with self.lock:
                if self.pair is not pair or account(self.history)!=scope:
                    return None
            body = HEADER.pack(1,room,device,seen)+packet
            request = Request(URL, data=body,headers={**headers,"Content-Type":"application/octet-stream",
                              "User-Agent":"CodexDetective/"+VERSION,"Accept":"application/octet-stream"})
            data = fetch(request,20480)
            if len(data)<REPLY.size:
                raise ValueError("truncated response")
            marker,stored,size = REPLY.unpack_from(data)
            end = REPLY.size+size
            if not 0<size<=16384 or end>len(data) or stored not in (0,1):
                raise ValueError("invalid response")
            changed = marker!=seen
            peers = open_peers(data[end:],cipher,device,now) if changed else None
            with self.lock:
                if self.pair is not pair or account(self.history)!=scope:
                    return None
                self.local = (quota,counts)
                self.sent = (quota[1:],counts) if stored else None
                if changed:
                    self.marker,self.peers = marker,peers
                self.state,self.checked = "ok",now
            bulletin = data[REPLY.size:end]
            return decode_gzip(bulletin,16384) if bulletin.startswith(b"\x1f\x8b") else bulletin
        except (OSError,HTTPException,ValueError,InvalidTag,sqlite3.Error,struct.error,OverflowError) as exc:
            logging.warning("Device sync unavailable: %s",type(exc).__name__)
            with self.lock:
                if self.pair is pair:
                    self.state="offline"
            return None
