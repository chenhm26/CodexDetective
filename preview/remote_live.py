"""Combine local evidence of paired sessions with optional desktop SSH counters."""
import json
import math
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from codex_speed import Session, tail_start
from preview.history import ROLLOUT_NAME, digest, name_for
from preview.usage_stream import THREAD, accounting


def catalog(db, local, now):
    entries = {}
    rows = db.execute("""
        SELECT host_id,host_kind,thread_id,display_title,source_updated_at
        FROM local_thread_catalog JOIN local_thread_catalog_hosts USING(host_id)
        WHERE host_kind IN ('local','remote-control') AND coalesce(missing_candidate,0)=0
        ORDER BY host_kind='local' DESC,source_updated_at DESC,host_id
    """)
    for host,kind,thread,title,updated in rows:
        if not isinstance(thread,str) or not thread:
            continue
        if kind == "local":
            local.add(thread)
        elif (thread not in local and thread not in entries and isinstance(host,str) and host
              and isinstance(updated,(float,int)) and 0<=updated<=now+60):
            entries[thread] = (host,name_for(thread,title if isinstance(title,str) else ""),updated)
    return entries


def timeline(db, entries):
    """Use timestamped counters only. The timeline is optional and often empty."""
    fields = {r[1] for r in db.execute("PRAGMA table_info(thread_timeline_ledger)")}
    if not {"host_id","thread_id","payload_json"} <= fields:
        return {}
    found = {}
    records = db.execute("""SELECT host_id,thread_id,payload_json FROM thread_timeline_ledger
        JOIN local_thread_catalog_hosts USING(host_id)
        WHERE host_kind='remote-control' AND length(payload_json)<65536
          AND (instr(payload_json,'token_usage_record') OR instr(payload_json,'thread/tokenUsage/updated')
               OR instr(payload_json,'token_count')
               OR instr(payload_json,'task_started') OR instr(payload_json,'task_complete')
               OR instr(payload_json,'turn_aborted') OR instr(payload_json,'turn_context'))""")
    for host,thread,raw in records:
        if thread in entries and entries[thread][0]==host:
            found.setdefault(thread,[]).append(raw)
    return found


def active_turns(db, now):
    fields = {r[1] for r in db.execute("PRAGMA table_info(active_chat_turns)")}
    if not {"thread_id","observed_at_ms"} <= fields:
        return {}
    return dict(db.execute("""SELECT thread_id,max(observed_at_ms)/1000.0 FROM active_chat_turns
        WHERE typeof(observed_at_ms) IN ('integer','real') AND observed_at_ms BETWEEN ? AND ?
        GROUP BY thread_id""", ((now-86400)*1000,now*1000)))


def desktop_turn(line):
    # Read only event metadata. Viewing/resuming a conversation is not a new turn.
    if line.startswith(b" info [AppServerConnection] response_routed ",24):
        if b" errorCode=null " not in line or b" method=turn/start " not in line:
            return
        match = re.search(rb" conversationId=([a-f0-9-]{36}) ",line)
    elif line.startswith(b" info [host-app-server-manager] Reasoning summary item completed ",24):
        match = re.search(rb" summaryPartCount=\d+ threadId=([a-f0-9-]{36}) turnId=\S+\s*$",line)
    else:
        return
    if match and THREAD.fullmatch(thread:=match[1].decode()):
        try:
            return thread,datetime.fromisoformat(line[:24].decode("ascii")).timestamp()
        except (ValueError,OverflowError,OSError):
            return


class DesktopActivity:
    """Keep only latest timestamps for paired threads, never log text or token estimates."""
    def __init__(self):
        base = os.environ.get("LOCALAPPDATA")
        self.root = Path(base)/"Codex/Logs" if base else None
        if sys.platform == "darwin":
            self.root = Path.home() / "Library/Logs/com.openai.codex"
        self.offsets = {}
        self.latest = {}
        self.known = set()

    def read(self, entries, now):
        if not self.root or not any(THREAD.fullmatch(t) for t in entries):
            return {}
        if not self.known.issuperset(entries):
            self.offsets.clear()  # A catalog insertion can arrive after its first task event.
        self.known = set(entries)
        offsets = {}
        self.latest = {t:at for t,at in self.latest.items() if t in entries and now-86400<=at<=now}
        days = {datetime.fromtimestamp(t,tz).strftime("%Y/%m/%d")
                for tz in (None,timezone.utc) for t in (max(0,now-86400),now)}
        try:
            if not self.root.is_dir() or not local_file(self.root):
                return {}
            for day in days:
                folder = self.root/day
                if not folder.is_dir() or not folder.resolve().is_relative_to(self.root):
                    continue
                for path in folder.glob("codex-desktop-*.log"):
                    try:
                        stat = path.lstat()
                        if stat.st_mtime<now-86400 or not local_file(path) or stat.st_nlink!=1:
                            continue
                        inode,offset = self.offsets.get(path,(None,0))
                        if inode!=stat.st_ino or offset>stat.st_size:
                            offset = 0
                        if offset!=stat.st_size:
                            offset = self.read_file(path,offset,entries,now)
                        offsets[path] = stat.st_ino,offset
                    except OSError:
                        continue  # Desktop logs rotate while the monitor is running.
        except OSError:
            return self.latest
        self.offsets = offsets
        return self.latest

    def read_file(self,path,offset,entries,now):
        with path.open("rb") as stream:
            stream.seek(offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                offset += len(line)
                if len(line)>65536:
                    continue
                event = desktop_turn(line)
                if event:
                    thread,at = event
                    if thread in entries and now-86400<=at<=now:
                        self.latest[thread] = max(self.latest.get(thread,0),at)
        return offset


def counter_record(raw, thread, now):
    """Keep the same timestamp and output definition as a local rollout."""
    try:
        record = json.loads(raw)
        at = datetime.fromisoformat(record["timestamp"]).timestamp()
        if not math.isfinite(at) or at>now or record.get("thread_id",thread)!=thread:
            return None
        kind = record.get("type")
        data = record.get("payload")
        source = "direct"
        cumulative = None
        if record.get("method")=="thread/tokenUsage/updated":
            params = record["params"]
            last = params["tokenUsage"]["last"]
            if params["threadId"]!=thread:
                return None
            source = "notice"
            total = params["tokenUsage"].get("total",{}).get("outputTokens")
            kind = "token_usage_record"
            usage = dict(output_tokens=last["outputTokens"],input_tokens=last.get("inputTokens"),
                         cached_input_tokens=last.get("cachedInputTokens"))
            data = dict(thread_id=thread, turn_id=params.get("turnId"),usage=usage)
            if type(total) is int and total>=0:
                data["response_id"] = f"usage:{params.get('turnId')}:{total}"
            else:
                data["response_id"] = f"usage:{params.get('turnId')}:at:{at}"
        if not isinstance(data,dict) or data.get("thread_id",thread)!=thread:
            return None
        if kind=="event_msg" and data.get("type")=="token_count":
            # Only a rollout filename or ledger row already bound to this thread is read.
            info = data["info"]
            count = info["last_token_usage"]["output_tokens"]
            cumulative = info["total_token_usage"]["output_tokens"]
            if (type(count) is not int or type(cumulative) is not int
                    or not 0<=count<=cumulative<2**53 or info.get("thread_id",thread)!=thread):
                return None
            source = "counter"
            kind = "token_usage_record"
            data = dict(thread_id=thread, turn_id=data.get("turn_id"),
                        response_id=f"counter:{cumulative}", usage=dict(output_tokens=count,
                            **accounting(info["last_token_usage"])))
        if kind=="token_usage_record":
            count = data["usage"]["output_tokens"]
            if data.get("thread_id")!=thread or type(count) is not int or not 0<=count<2**53:
                return None
            if not isinstance(data.get("response_id",""),str):
                return None
            # An App Server notification may have no per-turn total.
            total = data.get("turn_token_usage",{}).get("output_tokens")
            if type(total) is not int or not count<=total<2**53:
                data["turn_token_usage"] = {"output_tokens":None}
        elif kind=="event_msg" and data.get("type") in ("task_started","task_complete","turn_aborted"):
            data = {"type":data["type"],"turn_id":data.get("turn_id")}
        elif kind!="turn_context":
            return None
        if data.get("turn_id") is not None and not isinstance(data["turn_id"],str):
            return None
        if not isinstance(data.get("model",""),str):
            return None
        return at,source,cumulative,dict(timestamp=record["timestamp"],type=kind,payload=data)
    except (AttributeError,KeyError,ValueError,TypeError,OverflowError,RecursionError,OSError):
        # One corrupt item must not invalidate the other devices or the local gauge.
        return None


def recent_session(thread, records, now, *, since=None):
    session = Session(thread)
    events = []
    session.pending_usage = False
    for raw in records:
        event = counter_record(raw,thread,now+60)
        if event and event[0]<=now:
            events.append(event)
        elif event:
            session.pending_usage = True
    session.activity_at = max((at for at,_,_,e in events if e["type"]=="event_msg"
                               and e["payload"]["type"]=="task_started"),default=0)
    direct = {(at,e["payload"].get("turn_id")) for at,source,_,e in events
              if source=="direct" and e["type"]=="token_usage_record"}
    # token_count can repeat a batch after a long tool wait. Prefer original
    # timestamps even when the primary record has already left the window.
    primary = bool(direct) or any(source=="notice" for _,source,_,_ in events)
    last_total = None
    seen = set()
    # An upgrade can replay the same response with newly available accounting fields.
    def order(event):
        at,_,cumulative,item = event
        usage = item["payload"].get("usage")
        return at,cumulative or 0,not (isinstance(usage,dict) and accounting(usage))
    for at,source,cumulative,item in sorted(events,key=order):
        payload = item["payload"]
        if source=="counter":
            if primary:
                if direct and (not payload.get("turn_id") or payload["turn_id"]==session.turn):
                    session.mark_token_count(at)
                continue
            if last_total is not None:
                advance = cumulative-last_total
                if advance<=0 or advance<payload["usage"]["output_tokens"]:
                    continue
            last_total = cumulative
        if item["type"]=="token_usage_record":
            stamp = (at,payload.get("turn_id"))
            identity = payload.get("response_id") or stamp
            if identity in seen:
                continue
            seen.add(identity)
            if source=="notice" and stamp in direct:
                continue
        # Process older identities above so a replay cannot refresh their timestamps.
        in_window = at>now-60 if since is None else at>=since
        if in_window or item["type"]=="event_msg":
            session.feed(json.dumps(item,separators=(",",":")).encode())
    return session, bool(session.samples) and not primary


def local_tail(path, now, *, since=None):
    with path.open("rb") as stream:
        start = tail_start(stream,path.stat().st_size,now-60 if since is None else since)
        stream.seek(start)
        if start:
            stream.readline()
        for line in stream:
            if line.endswith(b"\n") and len(line)<65536 and line.startswith(b'{"timestamp":'):
                if any(t in line[:180] for t in (b'"token_usage_record"',b'"token_count"',b'"task_started"',
                    b'"task_complete"',b'"turn_aborted"',b'"turn_context"',b'"thread/tokenUsage/updated"')):
                    yield line


def local_file(path):
    # Skip Windows reparse points and cloud placeholders to avoid downloading data.
    flags = getattr(path.lstat(),"st_file_attributes",0)
    return not path.is_symlink() and not flags & (0x400 | 0x1000 | 0x40000 | 0x400000)


def matching_logs(root, entries):
    if not root.is_dir() or not local_file(root):
        return {}
    paths = {}
    def visit(folder, depth):
        for path in folder.iterdir():
            if depth:
                if path.name.isdecimal() and local_file(path) and path.is_dir():
                    visit(path,depth-1)
                continue
            name = ROLLOUT_NAME.fullmatch(path.name)
            if name and name[1] in entries and local_file(path) and path.is_file():
                paths.setdefault(name[1],[]).append(path)
    visit(root,3)
    return paths


class RemoteLive:
    def __init__(self, home):
        self.home = home
        self.paths = {}
        self.next_scan = 0
        self.cached = {}
        self.sync = None
        self.activity = DesktopActivity()

    def read_tail(self,root,path,now):
        try:
            if not local_file(path) or not path.resolve().is_relative_to(root):
                return ()
            stat = path.stat()
            if stat.st_nlink!=1 or not path.is_file():
                return ()
            stamp = stat.st_size,stat.st_mtime_ns
            if self.cached.get(path,(None,))[0]!=stamp:
                self.cached[path] = stamp,list(local_tail(path,now))
            return self.cached[path][1]
        except (OSError,ValueError,OverflowError):
            # A migrated or rotating rollout may disappear during a refresh.
            return ()

    def read(self, local, now, hours):
        dbpath = self.home/"sqlite"/"codex.db"
        if not dbpath.is_file() or not local_file(dbpath):
            return []
        with closing(sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=.05)) as db:
            # The catalog timestamp can lag the newest usage while a turn runs.
            entries = catalog(db,set(local),now)
            if not entries:
                return []
            records = timeline(db,entries)
            active = active_turns(db,now)
        desktop = self.activity.read(entries,now)
        if now>=self.next_scan or now<self.next_scan-10:
            self.paths = matching_logs(self.home/"sessions",entries)
            self.cached.clear()
            self.next_scan = now+10
        synced = self.sync.files(entries,now) if self.sync else {}
        result = []
        for thread,(host,name,updated) in entries.items():
            events = records.get(thread,[])
            activity = max(active.get(thread,0),desktop.get(thread,0))
            if max(updated,activity)<now-3600*hours and not events and thread not in self.paths and thread not in synced:
                continue
            for path in self.paths.get(thread,()):
                events.extend(self.read_tail(self.home/"sessions",path,now))
            for path in synced.get(thread,()):
                events.extend(self.read_tail(self.sync.sync_root/"Tokki-SSH",path,now))
            session, counter_only = recent_session(thread,events,now)
            session.activity_at = max(session.activity_at,activity)
            if not session.samples and max(updated,session.activity_at)<now-3600*hours:
                continue
            session.name = name
            session.model = session.selected or "—"
            result.append((session,"远程 "+digest(host)[:4].upper(),updated,counter_only))
        return result
