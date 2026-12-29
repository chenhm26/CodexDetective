"""Index measured paired-session usage without storing conversations or account data."""
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from preview.history import digest, identity
from preview.remote_live import (catalog, local_file, local_tail, matching_logs, paired_log,
                                 recent_session, timeline)
from preview.usage_stream import RolloutFiles, tag
from pricing import valid_counts


INSERT = """
INSERT INTO paired_batches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(uid) DO UPDATE SET
    inputs=coalesce(paired_batches.inputs,excluded.inputs),
    cached=coalesce(paired_batches.cached,excluded.cached),
    writes=coalesce(paired_batches.writes,excluded.writes),
    batch=coalesce(paired_batches.batch,excluded.batch)
WHERE paired_batches.session=excluded.session AND paired_batches.tokens=excluded.tokens
  AND paired_batches.device=excluded.device AND paired_batches.at=excluded.at
  AND ((paired_batches.inputs IS NULL AND excluded.inputs IS NOT NULL)
    OR (paired_batches.batch IS NULL AND excluded.batch IS NOT NULL))
"""


def remote_row(key, device, provider, call, provisional):
    # A cumulative notification ID is unique only within one thread.
    evidence = "counter" if provisional else "notice" if call.response.startswith("usage:") else "direct"
    scope = provider if evidence=="direct" else key
    uid = digest("\0".join(identity(key,scope,call)))
    stamp = digest(f"{key}\0{call.turn}\0{call.at}")
    counts = (call.inputs,call.cached,call.writes) if valid_counts(call) else (None,None,None)
    return (uid,key,device,call.at,tag(call.selected) or "—",tag(call.requested) or "—",
            call.output,call.rate,*counts,evidence,stamp)


class RemoteHistory:
    def __init__(self,home,sync=None):
        self.home = home
        self.collector = sync
        self.processed = {}
        self.updated = {}

    def quota_sources(self,scope):
        """Use the catalog's last activity to keep old log gaps out of a new window."""
        sync = self.collector
        if not sync or not scope:
            return {},0
        matches = sync.quota_sessions(scope)
        if sync.sync_state!="ready":
            return matches,math.inf
        gap = 0
        for device in sync.enabled:
            transfer = sync.transfers.get(device,{})
            if transfer.get("state") not in ("online","partial","empty"):
                return matches,math.inf
            if transfer["state"]=="partial" and not transfer.get("issues"):
                return matches,math.inf
            for t in transfer.get("issues",{}):
                if matches.get(digest(t)[:16]) is not False:
                    gap = max(gap,self.updated.get(t,math.inf))
        return matches,gap

    def sources(self,now):
        path = self.home/"sqlite/codex.db"
        if not path.is_file() or not local_file(path):
            return {},{},{}
        local = set()
        index = self.home/"state_5.sqlite"
        if index.is_file():
            with closing(sqlite3.connect(index.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
                local.update(r[0] for r in db.execute("SELECT id FROM threads"))
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            entries = catalog(db,local,now)
            if not entries:
                return {},{},{}
            providers = {}
            if any(r[1]=="model_provider" for r in db.execute("PRAGMA table_info(local_thread_catalog)")):
                for host,thread,provider in db.execute("SELECT host_id,thread_id,model_provider FROM local_thread_catalog"):
                    if thread in entries and host==entries[thread][0]:
                        providers[thread] = tag(provider)
            return entries,providers,timeline(db,entries)

    def sync(self,db,since,now,labels,skipped):
        entries,providers,ledger = self.sources(now)
        self.updated = {thread:item[2] for thread,item in entries.items()}
        if not entries:
            self.processed.clear()
            return math.inf
        local = RolloutFiles(self.home/"sessions")
        paths = matching_logs(local.base,entries)
        sync = self.collector
        cached = sync.files(entries,now,since=since) if sync else {}
        paired = RolloutFiles(sync.sync_root/"Tokki-SSH") if sync else None
        changed = math.inf
        processed = {}

        def read_part(source):
            path,version = source
            return list(local_tail(path,version,now,since=since))

        # On first use, a single thread can span many daily files. Keep the
        # original order and finish reading all its parts before starting a write.
        with ThreadPoolExecutor(max_workers=4,thread_name_prefix="paired-history") as pool:
            for thread,(host,name,_) in entries.items():
                key = digest(thread)[:16]
                device = "远程 "+digest(host)[:4].upper()
                labels[key] = dict(name=name,device=device,origin="remote-control",finished=None)
                events = ledger.get(thread,[])
                if not events and thread not in paths and thread not in cached:
                    continue
                try:
                    stamps = [paired_log(local,p) for p in paths.get(thread,())]
                    stamps.extend(paired_log(paired,p) for p in cached.get(thread,()))
                    stamp = host,stamps,hash(tuple(events)),since
                    previous = self.processed.get(thread)
                    if previous and previous[0]==stamp and now<previous[1]:
                        processed[thread] = previous
                        continue
                    if previous is None and len(stamps)>1:
                        for part in pool.map(read_part,stamps):
                            events.extend(part)
                    else:
                        for path,version in stamps:
                            events.extend(local_tail(path,version,now,since=since))
                    session,provisional = recent_session(thread,events,now,since=since)
                except (OSError,ValueError,OverflowError,RuntimeError):
                    skipped.append(now)
                    continue
                if session.calls:
                    with db:
                        changed = min(changed,self.save(db,key,device,providers.get(thread,""),session,provisional))
                processed[thread] = stamp,session.next_event
        self.processed = processed
        return changed

    @staticmethod
    def save(db,key,device,provider,session,provisional):
        # A late primary log supersedes the fallback notifications for this thread.
        previous = db.execute("SELECT min(at) FROM paired_batches WHERE session=? AND (evidence='counter')=?",
                              (key,not provisional)).fetchone()[0]
        if previous is not None:
            if provisional:
                return math.inf
            db.execute("DELETE FROM paired_batches WHERE session=? AND evidence='counter'",(key,))
        before = db.total_changes
        rows = [remote_row(key,device,provider,c,provisional) for c in session.calls]
        db.executemany(INSERT,rows)
        # Old readers started at the previous output and included tool waits.
        # Only replace that exact estimate when a later start is now known.
        corrections = []
        for prev,call,row in zip(session.calls,session.calls[1:],rows[1:]):
            if (row[11]!="direct" or prev.turn!=call.turn or call.at<=prev.at
                    or call.rate is None):
                continue
            old = call.output/(call.at-prev.at)
            if call.rate>old:
                corrections.append((call.rate,row[1],device,row[0],row[12],call.output,old))
        db.executemany("""UPDATE paired_batches SET batch=? WHERE session=? AND device=? AND uid=?
                          AND stamp=? AND tokens=? AND batch=? AND evidence='direct'""",corrections)
        # Either source can arrive first, even on opposite sides of a restart.
        db.execute("""DELETE FROM paired_batches WHERE session=? AND evidence='notice'
            AND EXISTS (SELECT 1 FROM paired_batches raw
                        WHERE raw.stamp=paired_batches.stamp AND raw.evidence='direct')""",(key,))
        first = session.calls[0].at if db.total_changes>before else math.inf
        return min(previous,first) if previous is not None else first
