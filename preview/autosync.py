"""Read usage over existing Codex SSH connections, never via a login prompt."""
import errno
import ipaddress
import json
import os
import re
import shlex
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread, Timer

from preview.history import ROLLOUT_NAME, digest
from preview.remote_live import catalog, local_file
from preview.usage_stream import THREAD, owner_tag, project


CONNECTIONS = "codex-managed-remote-connections"
MEMBERSHIP = "thread-project-membership-host-ids"
ENABLED = "electron-account-remote-preference:remote-connection-auto-connect-by-host-id:"
ADDRESS = re.compile(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*",re.ASCII)
PRIVATE_LANS = tuple(map(ipaddress.ip_network,("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")))


@dataclass(frozen=True)
class Entry:
    device: str


def read_entries(home):
    path = home/"sqlite/codex.db"
    if not path.is_file() or not local_file(path):
        return {}
    local = set()
    state = home/"state_5.sqlite"
    if state.is_file() and local_file(state):
        with closing(sqlite3.connect(state.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            local.update(row[0] for row in db.execute("SELECT id FROM threads"))
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        rows = catalog(db,local,time.time())
    return {t:Entry(host) for t,(host,_,_) in rows.items() if THREAD.fullmatch(t)}


def is_link(path):
    try:
        return not local_file(path)
    except FileNotFoundError:
        return False


@dataclass(frozen=True)
class Target:
    device: str
    addresses: tuple[str,...]
    port: int
    alias: bool
    identity: str = ""
    windows: bool = False


def alternatives(address, known_hosts):
    """Only fall back to an already pinned LAN address for the same SSH server."""
    user,sep,host = address.rpartition("@")
    try:
        if not any(ipaddress.IPv4Address(host) in net for net in PRIVATE_LANS):
            return ()
        lines = known_hosts.read_text("utf-8").splitlines()
    except (OSError,ValueError):
        return ()
    keys = defaultdict(set)
    for line in lines:
        parts = line.split()
        if len(parts)<3 or parts[0].startswith(("#","|","@")):
            continue
        for name in parts[0].split(","):
            keys[name].add(tuple(parts[1:3]))
    if host not in keys:
        return ()
    for other in reversed(keys):
        if other==host or not keys[other] <= keys[host]:
            continue
        try:
            ip = ipaddress.IPv4Address(other)
        except ValueError:
            continue
        if any(ip in net for net in PRIVATE_LANS):
            return (user+sep+other,)
    return ()


def targets(home, entries, known_hosts=None, *, include_windows=False):
    settings = home/".codex-global-state.sqlite"
    if not entries or not settings.is_file() or is_link(settings):
        return []
    with closing(sqlite3.connect(settings.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        values = [json.loads(v) for k,v in db.execute(
            "SELECT key,value FROM settings WHERE scope='global' AND key LIKE ?",(ENABLED+"%",)) if k.startswith(ENABLED)]
        row = db.execute("SELECT value FROM settings WHERE scope='global' AND key=?",(CONNECTIONS,)).fetchone()
        membership = db.execute("SELECT value FROM settings WHERE scope='global' AND key=?",(MEMBERSHIP,)).fetchone()
    if not row or not values:
        return []
    connections = json.loads(row[0])
    membership = json.loads(membership[0]) if membership else {}
    if not isinstance(connections,list) or not all(isinstance(v,dict) for v in values):
        raise ValueError("unexpected Codex connection settings")
    # Joining by thread ID also covers paired devices later used through remote control.
    devices = defaultdict(set)
    platforms = defaultdict(set)
    with closing(sqlite3.connect((home/"sqlite/codex.db").as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        ssh_hosts = {h for h, in db.execute("SELECT host_id FROM local_thread_catalog_hosts WHERE host_kind='ssh'")}
        for host,kind,thread,cwd in db.execute("""
            SELECT host_id,host_kind,thread_id,cwd FROM local_thread_catalog JOIN local_thread_catalog_hosts USING(host_id)
            WHERE host_kind IN ('ssh','remote-control') AND coalesce(missing_candidate,0)=0
        """):
            if kind=="remote-control":
                # A paired thread can retain its SSH membership after the SSH catalog rotates.
                if thread not in entries or host!=entries[thread].device or not isinstance(membership,dict):
                    continue
                host = membership.get(thread)
                if not isinstance(host,str) or host not in ssh_hosts:
                    continue
            if thread in entries and isinstance(cwd,str):
                if cwd.startswith("/"):
                    platforms[host].add("posix")
                elif re.match(r"^(?:\\\\\?\\)?[A-Za-z]:[\\/]",cwd):
                    platforms[host].add("windows")
                else:
                    continue
                devices[host].add(entries[thread].device)
    selected = {}
    for item in connections:
        if not isinstance(item,dict):
            continue
        host = item.get("hostId")
        if not isinstance(host,str) or len(devices.get(host,()))!=1:
            continue
        windows = platforms[host]=={"windows"}
        if len(platforms[host])!=1 or (windows and not include_windows):
            continue
        flags = [v.get(host) for v in values]
        if not flags or not all(flag is True for flag in flags):
            continue
        alias = item.get("source")=="discovered"
        address = item.get("alias" if alias else "hostname")
        port = 22 if item.get("sshPort") is None else item["sshPort"]
        if (not isinstance(address,str) or not ADDRESS.fullmatch(address)
                or type(port) is not int or not 1<=port<=65535
                or item.get("source") not in ("discovered","codex-managed")):
            continue
        identity = item.get("identity") or ""
        if identity:
            if not isinstance(identity,str) or not identity.startswith(("~/",".ssh/",str(Path.home()))):
                continue
            path = Path.home()/identity.removeprefix("~/")
            if not path.resolve().is_relative_to(Path.home()/".ssh") or not path.is_file():
                continue
            identity = str(path)
        backup = () if alias or port!=22 else alternatives(address,known_hosts or Path.home()/".ssh/known_hosts")
        for device in devices[host]:
            selected.setdefault(device,Target(device,(address,)+backup,port,alias,identity,windows))
    return list(selected.values())


def ssh_args(target, address):
    if address not in target.addresses:
        raise ValueError("unmatched SSH address")
    binary = Path(os.environ["SystemRoot"])/"System32/OpenSSH/ssh.exe" if os.name=="nt" else "ssh"
    args = [str(binary),"-T"]
    if not target.alias:
        args += ["-F","none","-p",str(target.port)]
    if target.identity:
        args += ["-o","IdentitiesOnly=yes","-i",target.identity]
    if address!=target.addresses[0]:
        args += ["-o","HostKeyAlias="+target.addresses[0].split("@")[-1]]
    for option in ("BatchMode=yes","PreferredAuthentications=publickey","StrictHostKeyChecking=yes",
                   "UpdateHostKeys=no","ForwardAgent=no","ForwardX11=no","ClearAllForwardings=yes",
                   "PermitLocalCommand=no","ControlMaster=no","ControlPath=none","AddKeysToAgent=no",
                   "ConnectTimeout=5","ConnectionAttempts=1","ServerAliveInterval=10","ServerAliveCountMax=2"):
        args += ["-o",option]
    return args+["--",address]


def event_time(line):
    return datetime.fromisoformat(json.loads(line)["timestamp"].replace("Z","+00:00")).timestamp()


def merge_lines(path,lines):
    # Normally the page is newer than the local tail. An upgrade or a replay can
    # fill holes before it. Reorder only that case, replacing the file atomically.
    with path.open("a+b") as stream:
        stream.seek(0)
        existing = dict.fromkeys(stream)
        added = [line for line in dict.fromkeys(lines) if line not in existing]
        if not added:
            return 0
        try:
            tail = event_time(next(reversed(existing))) if existing else 0
            stamps = [tail]+[event_time(line) for line in added]
            if stamps==sorted(stamps):
                stream.writelines(added)
                return sum(b'"type":"token_usage_record"' in line for line in added)
            merged = sorted([*existing,*added],key=event_time)
        except (ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError) as exc:
            raise OSError("invalid local sync file") from exc
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as temp:
        temp.writelines(merged)
    try:
        Path(temp.name).replace(path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return sum(b'"type":"token_usage_record"' in line for line in added)


def receive(root, threads, packet):
    if not isinstance(packet,dict):
        raise ValueError("invalid usage response")
    directory = root/"Tokki-SSH"
    if is_link(root) or is_link(directory):
        raise OSError("unsafe sync directory")
    directory.mkdir(exist_ok=True)
    chunks = defaultdict(list)
    for thread,events in packet.items():
        if thread not in threads or not THREAD.fullmatch(thread) or not isinstance(events,list):
            continue
        for event in events:
            clean = project(event,thread)
            if clean:
                day = clean["timestamp"][:10]
                path = directory/f"rollout-{day}T00-00-00-{thread}_tokki.jsonl"
                chunks[path].append(json.dumps(clean,separators=(",",":")).encode()+b"\n")
    batches = 0
    for path,lines in chunks.items():
        if is_link(path) or (path.exists() and (not path.is_file() or path.stat().st_nlink!=1)):
            raise OSError("unsafe usage destination")
        batches += merge_lines(path,lines)
    return batches


def checkpoint(root,device):
    directory = root/"Tokki-SSH"
    if is_link(root) or is_link(directory):
        raise OSError("unsafe checkpoint directory")
    # Replay old output-only caches once to recover missing input and cache counts.
    return directory/(".progress-v2-"+digest(device)[:16]+".json")


def valid_offsets(values):
    if not isinstance(values,dict):
        raise ValueError("unexpected sync checkpoint")
    for thread,mark in values.items():
        if (not THREAD.fullmatch(thread) or not isinstance(mark,list) or len(mark)!=2
                or not isinstance(mark[0],str) or not re.fullmatch("[0-9a-f]{64}",mark[0])
                or type(mark[1]) is not int or not 0<=mark[1]<2**63):
            raise ValueError("invalid sync checkpoint")
    return values


def load_offsets(root,device):
    path = checkpoint(root,device)
    if not path.is_file() or is_link(path):
        return {}
    try:
        values = valid_offsets(json.loads(path.read_text("utf-8")))
    except (ValueError,RecursionError):
        return {}  # Replay is safe. The receiver deduplicates complete lines.
    return values


def save_offsets(root,device,offsets):
    path = checkpoint(root,device)
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as temp:
        temp.write(json.dumps(valid_offsets(offsets)).encode())
    try:
        Path(temp.name).replace(path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class Channel:
    """One non-interactive SSH process. The remote reader exits when stdin closes."""
    def __init__(self,target,address):
        script = Path(__file__).with_name("usage_stream.py").read_text("utf-8")
        self.offsets = {}
        # The Windows command line has a lower length limit. Pass the fixed reader
        # on stdin, never interpolate a path or a session ID into either shell.
        command = ('python -IBu -c "import sys,json;exec(json.loads(sys.stdin.buffer.readline()))"'
                   if target.windows else "python3 -IBu -c "+shlex.quote(script))
        self.bootstrap = json.dumps(script).encode()+b"\n" if target.windows else b""
        self.process = subprocess.Popen(ssh_args(target,address)+[command],stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

    def read(self,threads):
        child = self.process
        timeout = Timer(15,child.kill)
        timeout.daemon = True
        timeout.start()
        try:
            saved = {t:self.offsets[t] for t in threads if t in self.offsets}
            request = dict(threads=threads,offsets=saved) if saved else threads
            try:
                child.stdin.write(self.bootstrap+json.dumps(request).encode()+b"\n")
                self.bootstrap = b""
                child.stdin.flush()
            except OSError as exc:
                # Windows may report EINVAL if SSH exited during a large resume request.
                # Still classify stderr so a failed host check cannot trigger fallback.
                if exc.errno not in (errno.EPIPE,errno.EINVAL):
                    raise
                line = b""
            else:
                line = child.stdout.readline(6*1024*1024)
            if not line:
                error = child.stderr.read(8192).lower()
                if any(s in error for s in (b"permission denied",b"verification failed",b"identification has changed")):
                    raise PermissionError("unavailable SSH trust")
                if b"python" in error or b"traceback" in error:
                    raise ValueError("remote reader unavailable")
                raise ConnectionError("SSH unavailable")
            if not line.endswith(b"\n"):
                raise ValueError("oversized usage packet")
            return json.loads(line)
        finally:
            timeout.cancel()

    def close(self):
        process = self.process
        try:
            try:
                process.stdin.close()
            except OSError as exc:
                # close() flushes the same buffer again after a failed write.
                if exc.errno not in (errno.EPIPE,errno.EINVAL):
                    raise
        finally:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            finally:
                process.stdout.close()
                process.stderr.close()


def follow(index,target,stop,interval=3):
    def active():
        return (not stop.is_set() and not index.stop.is_set() and not index.failed
                and index.sync_state=="ready")

    def sessions():
        return [t for t,e in index.entries.items() if e.device==target.device and THREAD.fullmatch(t)]

    def report(state,issues=None,owners=None):
        # Keep already verified history during a disconnect. A successful page
        # replaces the whole set, and removing the device discards its transfer.
        if owners is None:
            owners = index.transfers.get(target.device,{}).get("owners",{})
        index.transfers[target.device] = dict(state=state,issues=issues or {},owners=owners)

    addresses = list(target.addresses)
    delay = 10
    while active():
        for address in addresses:
            if not active():
                return
            channel = None
            try:
                report("connecting")
                channel = Channel(target,address)
                try:
                    offsets = load_offsets(index.sync_root,target.device)
                except OSError:
                    report("storage")
                    break
                while active():
                    allowed = sessions()
                    if not allowed:
                        return
                    channel.offsets = offsets
                    packet = channel.read(allowed)
                    if not active():
                        return
                    if not isinstance(packet,dict):
                        raise ValueError("invalid usage page")
                    progress = packet.pop("_progress",{})
                    if not isinstance(progress,dict) or type(progress.get("failed",0)) is not int:
                        raise ValueError("invalid usage progress")
                    permitted = set(allowed).intersection(sessions())
                    issues = progress.get("issues",{})
                    if not isinstance(issues,dict):
                        raise ValueError("invalid usage diagnostics")
                    issues = {t:reason for t,reason in issues.items() if t in permitted
                              and reason in ("missing","outside","unreadable","invalid")}
                    owners = progress.get("owners",{})
                    if not isinstance(owners,dict):
                        raise ValueError("invalid session ownership")
                    owners = {t:v for t,v in owners.items() if t in permitted and isinstance(v,str)
                              and re.fullmatch("[0-9a-f]{64}",v)}
                    saved = valid_offsets(progress.get("offsets",{}))
                    saved = {k:v for k,v in saved.items() if k in permitted}
                    try:
                        if packet:
                            receive(index.sync_root,permitted,packet)
                        if saved!=offsets and active():
                            save_offsets(index.sync_root,target.device,saved)
                            offsets = saved
                    except OSError:
                        report("storage")
                        break
                    more = progress.get("more") is True
                    failed = progress.get("failed",0)
                    report("catchingUp" if more else "partial" if failed else
                           "empty" if progress.get("readable")==0 else "online",issues,owners)
                    delay = 10
                    if stop.wait(min(interval,.15) if more else interval):
                        return
                break
            except PermissionError:
                report("untrusted")
                delay = 300
                break
            except (ValueError,RecursionError,FileNotFoundError):
                report("unsupported")
                delay = 300
                break
            except (OSError,subprocess.SubprocessError):
                report("offline")
            finally:
                if channel:
                    channel.close()
        if not active() or stop.wait(delay):
            return
        delay = min(180,delay*2)


class AutoSync:
    """Desktop-only job. Never include connection details in the HTTP view."""
    def __init__(self,home,root,*,fallback=None):
        self.home = home
        self.sync_root = root
        self.fallback = fallback
        self.checked_root = None
        self.stop = Event()
        self.worker = Thread(target=supervise,args=(self,),name="tokki-sync",daemon=True)
        self.entries = {}
        self.enabled = set()
        self.transfers = {}
        self.sync_state = "starting"
        self.failed = False

    def prepare_cache(self):
        # Never follow an old migration junction. Stick to the fallback once selected
        # so a running reader and its checkpoints cannot diverge.
        for root in dict.fromkeys((self.sync_root,self.fallback)):
            if root is None:
                continue
            folder = root/"Tokki-SSH"
            try:
                if is_link(root.parent) or is_link(root) or is_link(folder):
                    continue
                if self.checked_root!=root or not folder.is_dir():
                    folder.mkdir(parents=True,exist_ok=True)
                    with tempfile.TemporaryFile(dir=folder):
                        pass
                    self.checked_root = root
                self.sync_root = root
                return True
            except OSError:
                continue
        return False

    def refresh(self):
        try:
            entries = read_entries(self.home)
            wanted = set(targets(self.home,entries,include_windows=True))
        except (ValueError,TypeError,sqlite3.Error,OSError,RuntimeError):
            self.failed = True
            self.sync_state = "unavailable"
            self.entries,self.enabled = {},set()
            return set()
        self.failed = False
        self.entries = entries
        self.enabled = {target.device for target in wanted}
        if wanted and not self.prepare_cache():
            self.sync_state = "storage"
            return set()
        self.sync_state = "ready"
        return wanted

    def state_for(self,thread):
        entry = self.entries.get(thread)
        if not entry or entry.device not in self.enabled:
            return "local"
        if self.sync_state!="ready":
            return self.sync_state
        transfer = self.transfers.get(entry.device,{})
        state = transfer.get("state","connecting")
        if state=="partial" and transfer.get("issues"):
            return transfer["issues"].get(thread,"online")
        return state

    def quota_sessions(self,scope):
        """Return verified matches and mismatches. Unknown ownership stays absent."""
        if not scope or self.sync_state!="ready":
            return {}
        entries = self.entries
        return {digest(t)[:16]:v==owner_tag(t,scope)
                for device in self.enabled
                for t,v in self.transfers.get(device,{}).get("owners",{}).items()
                if entries.get(t)==Entry(device)}

    def files(self,entries,now,*,since=None):
        """Read only the UTC dates in the requested window, with current permissions."""
        paths = defaultdict(list)
        if self.sync_state!="ready" or not self.enabled:
            return paths
        directory = self.sync_root/"Tokki-SSH"
        try:
            if is_link(self.sync_root) or is_link(directory) or not directory.is_dir():
                return paths
            first = datetime.fromtimestamp(now-60 if since is None else since,timezone.utc).date()
            last = datetime.fromtimestamp(now,timezone.utc).date()
            if first>last:
                return paths
            prefixes = tuple(f"rollout-{first+timedelta(days=i)}T00-00-00-"
                             for i in range((last-first).days+1))
            with os.scandir(directory) as files:
                for file in files:
                    if not file.name.startswith(prefixes) or not file.name.endswith("_tokki.jsonl"):
                        continue
                    name = ROLLOUT_NAME.fullmatch(file.name)
                    if not name or name[1] not in entries:
                        continue
                    thread = name[1]
                    device = entries[thread][0]
                    if device in self.enabled and self.entries.get(thread)==Entry(device):
                        paths[thread].append(directory/file.name)
            # Preserve chronological replay across UTC midnight.
            for group in paths.values():
                group.sort()
        except OSError:
            # A removed cache must not interrupt the native monitor.
            self.sync_state = "storage"
        return paths

    def summary(self):
        enabled = self.enabled
        transfers = [self.transfers.get(d,{}) for d in enabled]
        states = [t.get("state","connecting") for t in transfers]
        issues = Counter(reason for t in transfers for reason in t.get("issues",{}).values())
        online = sum(state in ("online","catchingUp","partial","empty") for state in states)
        return dict(known=len({e.device for e in self.entries.values()}),enabled=len(enabled),
                    fallback=self.sync_root==self.fallback,
                    online=online,state=self.sync_state,states=sorted(states),issues=dict(issues))


def supervise(index):
    """Recheck opt-in, associations and the stop signal independently of local history I/O."""
    workers = {}
    try:
        while not index.stop.is_set():
            wanted = index.refresh()
            for target,(stop,worker) in list(workers.items()):
                if target not in wanted or not worker.is_alive():
                    stop.set()
                    index.transfers.pop(target.device,None)
                    del workers[target]
            for target in wanted-workers.keys():
                stop = Event()
                worker = Thread(target=follow,args=(index,target,stop),name="tokki-ssh",daemon=True)
                workers[target] = stop,worker
                worker.start()
            index.stop.wait(12)
    finally:
        for stop,worker in workers.values():
            stop.set()
        for stop,worker in workers.values():
            worker.join(timeout=3)
