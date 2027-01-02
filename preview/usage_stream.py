"""Standalone, read-only SSH reader. Keep compatible with macOS Python 3.9."""
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

THREAD = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
TAG = re.compile(r"[\w.:/-]{1,180}",re.ASCII)
RESPONSE_ID = re.compile(r"(?!.*://)[\w.:/+-]{1,256}",re.ASCII)
MODEL = re.compile(r"(?!.*://)(?=.{1,200}\Z)(?:[^\W_]|@cf/)[\w.:/@+()-]*")
PREFIX = re.compile(rb'^\{"timestamp":"[^"]+",(?:"ordinal":\d+,)?"type":"(token_usage_record|turn_context|event_msg)"')
MAX_READ = 8*1024*1024


def inside_folder(path, base):
    # Windows may supply the profile in 8.3 form. Expand the parent only,
    # so a link replacing the expected sessions or cache folder still fails.
    parents = path.resolve().parents
    return base in parents or (base.parent.resolve()/base.name) in parents


class RolloutFiles:
    """Resolve each directory once per refresh. Always check the leaf itself."""
    def __init__(self, base):
        self.base = base
        self.folders = {}

    def local_path(self, path):
        parent = path.parent
        folder = self.folders.get(parent)
        if folder is None:
            try:
                folder = parent.resolve(strict=True)
                # Expand an 8.3 profile name without following a replacement
                # symlink at the sessions root.
                if (not folder.is_relative_to(self.base)
                        and not folder.is_relative_to(self.base.parent.resolve()/self.base.name)):
                    raise ValueError("outside local sessions")
            except RuntimeError as exc:
                # Older Python versions report symlink loops as RuntimeError.
                raise OSError("cannot resolve session directory") from exc
            self.folders[parent] = folder
        return path if folder==parent else folder/path.name

    def inspect(self, path, *, archives=True):
        if not path.name.endswith(".jsonl") and not (archives and path.name.endswith(".jsonl.zst")):
            raise ValueError("invalid session filename")
        log = self.local_path(path)
        try:
            info = log.lstat()
        except FileNotFoundError:
            # Codex can compress a closed log without updating the thread index.
            if not archives or log.suffix!=".jsonl":
                raise
            log = log.with_suffix(".jsonl.zst")
            info = log.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or (log.suffix==".zst" and not info.st_size)
                or getattr(info,"st_file_attributes",0) & 0x441400):
            raise ValueError("unavailable session file")
        return log,info


def archive_command():
    if sys.platform == "linux" and Path("/usr/bin/zstd").is_file():
        return ["/usr/bin/zstd", "-qdc"]

    # Older macOS SSH hosts can use Codex's own Node runtime without installing
    # anything. Both ends of the decompression pipe stay on the source machine.
    binary = "node.exe" if os.name=="nt" else "node"
    node = Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin"/binary
    if not node.is_file():
        raise OSError("no local Zstandard decoder")
    script = ("require('node:stream').pipeline(process.stdin,"
              "require('node:zlib').createZstdDecompress(),process.stdout,"
              "err=>{if(err)process.exitCode=1})")
    return [str(node), "-e", script]


@contextmanager
def pipe_archive(path):
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("NODE_")}
    with path.open("rb") as source, subprocess.Popen(
            archive_command(),stdin=source,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            env=env,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as child:
        try:
            yield child.stdout
            if not child.stdout.peek(1) and child.wait():
                raise OSError("invalid Zstandard log")
        finally:
            if child.poll() is None:
                child.kill()


@contextmanager
def open_rollout(path):
    if path.suffix!=".zst":
        with path.open("rb") as stream:
            yield stream
        return
    try:
        if sys.version_info >= (3,14):
            from compression import zstd
        else:
            from backports import zstd
    except ImportError:
        if getattr(sys,"frozen",False):
            raise OSError("packaged Zstandard decoder missing")
        with pipe_archive(path) as stream:
            yield stream
        return
    try:
        with zstd.open(path,"rb") as stream:
            yield stream
    except (EOFError,zstd.ZstdError) as exc:
        raise OSError("invalid Zstandard log") from exc


def tag(value):
    return value if isinstance(value,str) and TAG.fullmatch(value) else ""


def model_name(value):
    return value if isinstance(value,str) and MODEL.fullmatch(value) else ""


def usage_fields(raw):
    """Normalize only numeric counters. Absent cache usage is not a cache miss."""
    if not isinstance(raw,dict):
        return {}
    details = raw.get("input_tokens_details",raw.get("prompt_tokens_details"))
    cached = details.get("cached_tokens") if isinstance(details,dict) else None
    fields = dict(output_tokens=raw.get("output_tokens",raw.get("completion_tokens")),
                  input_tokens=raw.get("input_tokens",raw.get("prompt_tokens")),
                  cached_input_tokens=raw.get("cached_input_tokens",cached),
                  cache_write_input_tokens=raw.get("cache_write_input_tokens",0))
    return {key:n if type(n) is int and 0<=n<2**53 else None for key,n in fields.items()}


def notice_counts(info, thread):
    if not isinstance(info,dict) or info.get("thread_id",thread)!=thread:
        return None
    last = usage_fields(info.get("last_token_usage"))
    total = usage_fields(info.get("total_token_usage")).get("output_tokens")
    n = last.get("output_tokens")
    if n is not None and total is not None and n<=total:
        return last,total


def creator_scope(account,user):
    return hashlib.sha256((str(account)+"\0"+str(user or "")).encode()).hexdigest()


def owner_tag(thread,scope):
    # Only comparable within a single paired thread. Never persist this tag.
    return hashlib.sha256((thread+"\0"+scope).encode()).hexdigest()


def accounting(usage):
    inputs = usage.get("input_tokens")
    cached = usage.get("cached_input_tokens")
    writes = usage.get("cache_write_input_tokens",0)
    if (all(type(n) is int and 0<=n<2**53 for n in (inputs,cached,writes))
            and cached+writes<=inputs):
        return dict(input_tokens=inputs,cached_input_tokens=cached,cache_write_input_tokens=writes)
    return {}


def project(event, thread):
    """Rebuild a minimal event. Never forward raw payloads, messages, tools or quota data."""
    if not isinstance(event,dict) or not isinstance(event.get("payload"),dict):
        return
    stamp,kind,data = event.get("timestamp"),event.get("type"),event["payload"]
    if not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d.:+-]{8,30}Z?",stamp):
        return
    try:
        at = datetime.fromisoformat(stamp.replace("Z","+00:00")).timestamp()
    except (ValueError,OverflowError,OSError):
        return
    if not time.time()-15*86400 <= at <= time.time()+60:
        return
    if data.get("thread_id",thread)!=thread or event.get("thread_id",thread)!=thread:
        return
    turn = tag(data.get("turn_id"))
    if kind=="token_usage_record" and data.get("thread_id")==thread:
        usage,total = usage_fields(data.get("usage")),data.get("turn_token_usage")
        n = usage.get("output_tokens")
        if type(n) is not int or not 0<=n<2**53:
            return
        response = data.get("response_id")
        rid = response if isinstance(response,str) and RESPONSE_ID.fullmatch(response) else ""
        fields = dict(thread_id=thread,turn_id=turn,response_id=rid,
                      model=model_name(data.get("model")),usage=dict(output_tokens=n,**accounting(usage)))
        m = usage_fields(total).get("output_tokens")
        if type(m) is int and n<=m<2**53:
            fields["turn_token_usage"] = dict(output_tokens=m)
    elif kind=="turn_context":
        fields = dict(turn_id=turn,model=model_name(data.get("model")))
        if tag(data.get("effort")):
            fields["effort"] = tag(data["effort"])
    elif kind=="event_msg" and data.get("type") in ("task_started","task_complete","turn_aborted"):
        fields = dict(type=data["type"],turn_id=turn)
    elif kind=="event_msg" and data.get("type")=="token_count":
        counts = notice_counts(data.get("info"),thread)
        if counts is None:
            return
        last,m = counts
        fields = dict(type="token_count",turn_id=turn,info=dict(
            last_token_usage=dict(output_tokens=last["output_tokens"],**accounting(last)),total_token_usage=dict(output_tokens=m)))
    else:
        return
    return dict(timestamp=datetime.fromtimestamp(at,timezone.utc).isoformat(),type=kind,payload=fields)


def poll(home, threads, cursors, progress=None):
    """Read forward only. One page ends at a whole line, never at a tail seek."""
    allowed = set(threads)
    base = (home/"sessions").resolve()
    files = RolloutFiles(base)
    uri = (home/"state_5.sqlite").as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=.5)) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
        fields = ("creator_account_id,creator_user_id" if {"creator_account_id","creator_user_id"} <= columns
                  else "NULL,NULL")
        rows = db.execute(f"SELECT id,rollout_path,{fields} FROM threads WHERE archived=0 AND updated_at>=? "
                          "ORDER BY updated_at DESC,id",(int(time.time())-15*86400,)).fetchall()
    if progress is not None:
        # Include already indexed threads, even when no usage lines have changed.
        progress["owners"] = {t:owner_tag(t,creator_scope(a,u)) for t,_,a,u in rows
                              if t in allowed and THREAD.fullmatch(t) and a and u}
    packet = {}
    remaining = 2048
    budget = MAX_READ
    readable = 0
    issues = {}
    more = False
    for thread,raw,_,_ in rows:
        if thread not in allowed or not THREAD.fullmatch(thread):
            continue
        try:
            if not isinstance(raw,str) or not raw:
                issues[thread] = "missing"
                continue
            path = Path(raw.removeprefix("\\\\?\\") if os.name=="nt" else raw)
            if base not in path.resolve().parents or not re.fullmatch(
                    r"rollout-[\dT:-]+-"+thread+r"(?:_.*)?\.jsonl(?:\.zst)?",path.name):
                issues[thread] = "outside"
                continue
            path,stat = files.inspect(path)
            archived = path.suffix==".zst"
            fingerprint = os.fsencode(path)+str(stat.st_ino).encode()
            if archived:
                fingerprint += f":{stat.st_size}:{stat.st_mtime_ns}".encode()
            identity = hashlib.sha256(fingerprint).hexdigest()
            previous,offset = cursors.get(thread,(None,0))
            # Archive cursors count decompressed bytes. Zero on the same immutable
            # archive records EOF, so an idle poll never starts another decoder.
            if previous==identity and offset==(0 if archived else stat.st_size):
                readable += 1
                continue
            if previous!=identity or offset<0 or (not archived and offset>stat.st_size):
                offset = 0
            page = []
            with open_rollout(path) as stream:
                if stream.seekable():
                    stream.seek(offset)
                else:
                    skip = offset
                    while skip:
                        chunk = stream.read(min(skip,131072))
                        if not chunk:
                            raise OSError("short archive")
                        skip -= len(chunk)
                while archived or offset<stat.st_size:
                    if budget<=0 or not remaining:
                        more = True
                        break
                    line = stream.readline(131072)
                    if not line:
                        if archived:
                            offset = 0
                        break
                    length = len(line)
                    candidate = PREFIX.match(line[:180])
                    # Discard large message bodies in chunks without buffering them.
                    tail = line
                    while tail and not tail.endswith(b"\n"):
                        tail = stream.readline(131072)
                        length += len(tail)
                        if candidate:
                            line += tail
                    if not tail:
                        if archived:
                            raise OSError("incomplete archive record")
                        break  # The writer has not committed the newline.
                    budget -= length
                    offset += length
                    if not candidate:
                        continue
                    try:
                        record = project(json.loads(line),thread)
                    except (ValueError,RecursionError):
                        issues[thread] = "invalid"
                        continue
                    if record:
                        page.append(record)
                        remaining -= 1
            if page:
                packet[thread] = page
            readable += 1
            cursors[thread] = [identity,offset]
        except FileNotFoundError:
            issues[thread] = "missing"
            continue
        except (OSError,RuntimeError,ValueError):
            issues[thread] = "unreadable"
            continue
        if more:
            break
    if progress is not None:
        progress.update(more=more,failed=len(issues),issues=issues,readable=readable)
    return packet


if __name__ == "__main__":
    home = Path(os.getenv("CODEX_HOME") or Path.home()/".codex")
    for request in sys.stdin:
        data = json.loads(request)
        threads = data if isinstance(data,list) else data["threads"]
        cursors = {} if isinstance(data,list) else data["offsets"]
        progress = dict(offsets=cursors)
        result = poll(home,threads,cursors,progress)
        result["_progress"] = progress
        print(json.dumps(result,separators=(",",":")),flush=True)
