"""Local, incremental index of usage events. Conversation text stays in Codex."""
import hashlib
import math
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Lock, Thread

from codex_speed import Session
from desktop_capture import capture_directory
from model_audit import Reports
from preview.analysis import (DAILY_STATS, DAY_ORDER, MODEL_STATS, MODEL_ORDER,
                              day_details, detect, model_details, report)
from preview.quota import accounting_row, current_report, prepare_quota, quota_view, snapshot, weekly_cycles
from preview.usage_stream import creator_scope, open_rollout, rollout_path
from preview.weekly import SCHEMA as WEEKLY_SCHEMA, cycle_page, refresh_cycles
from preview.monthly import SCHEMA as MONTH_SCHEMA, archive_days, refresh_days, period_view, backfill
from pricing import PRICE_TOTAL, prepare_prices


ROLLOUT_NAME = re.compile(r"rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-([^_]+)(?:_.+)?\.jsonl")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def identity(key, provider, call):
    return ("id",provider,call.response) if call.response else (
        "event",key,call.turn or "",str(call.at),str(call.output))


def retention_start(now):
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=14)
    # Some Windows runtimes cannot convert local dates before the Unix epoch.
    return 0.0 if start <= datetime.fromtimestamp(0) else start.timestamp()


def category(status):
    if status == "同名":
        return "matched"
    if status in ("名称不同", "回报有差异"):
        return "diff"
    return "missing" if status == "未采集" else "unknown"


def audit(call, reports):
    match = reports.compare(call)
    return {
        "requested": call.requested or "—",
        "reported": match.reported or ("未返回模型" if match.status == "未返回模型" else "未采集"),
        "source": match.source,
        "status": match.status if match.status != "未知" else "未采集",
        "at": call.at,
        "tokens": call.output,
        "batch": call.rate,
    }


def name_for(thread, name):
    return name[:100] if name and name != thread[:8] else "未命名会话"


# If a session is marked as a legacy import, none of its old batches are local.
# Check that flag once per paired batch instead of rechecking every matching row.
MEASURED_ROWS = """
    SELECT b.*,a.inputs,a.cached,a.writes,NULL AS device
    FROM local_batches b LEFT JOIN accounting a USING(uid)
    UNION ALL
    SELECT -p.rowid,p.uid,p.session,p.at,p.selected,p.requested,'未采集','','未采集','missing',
           p.tokens,p.batch,p.inputs,p.cached,p.writes,p.device
    FROM paired_batches p
    WHERE NOT EXISTS (SELECT 1 FROM local_batches WHERE uid=p.uid)
      AND (EXISTS (SELECT 1 FROM remote_sessions WHERE session=p.session)
           OR NOT EXISTS (SELECT 1 FROM batches WHERE session=p.session))
"""
SCHEMA = f"""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS batches(
    uid TEXT PRIMARY KEY, session TEXT NOT NULL, at REAL NOT NULL,
    selected TEXT NOT NULL, requested TEXT NOT NULL, reported TEXT NOT NULL,
    source TEXT NOT NULL, status TEXT NOT NULL, category TEXT NOT NULL,
    tokens INTEGER NOT NULL, batch REAL
);
CREATE INDEX IF NOT EXISTS by_time ON batches(at DESC);
CREATE INDEX IF NOT EXISTS by_session ON batches(session, at DESC);
-- Keep the legacy index so upgrades can exclude previously synced data without deleting it.
CREATE TABLE IF NOT EXISTS remote_sessions(session TEXT PRIMARY KEY, device TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS local_batches AS
    SELECT rowid AS seq,* FROM batches
    WHERE NOT EXISTS (SELECT 1 FROM remote_sessions WHERE session=batches.session);
CREATE TABLE IF NOT EXISTS efforts(
    uid TEXT PRIMARY KEY REFERENCES batches(uid) ON DELETE CASCADE, effort TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounting(
    uid TEXT PRIMARY KEY REFERENCES batches(uid) ON DELETE CASCADE,
    inputs INTEGER NOT NULL, cached INTEGER NOT NULL, writes INTEGER NOT NULL
);
-- Separate from local audit evidence and from the retired shared-folder imports.
CREATE TABLE IF NOT EXISTS paired_batches(
    uid TEXT PRIMARY KEY, session TEXT NOT NULL, device TEXT NOT NULL, at REAL NOT NULL,
    selected TEXT NOT NULL, requested TEXT NOT NULL, tokens INTEGER NOT NULL, batch REAL,
    inputs INTEGER, cached INTEGER, writes INTEGER, evidence TEXT NOT NULL, stamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paired_time ON paired_batches(at DESC);
CREATE INDEX IF NOT EXISTS paired_session ON paired_batches(session,at DESC);
CREATE INDEX IF NOT EXISTS paired_stamp ON paired_batches(stamp,evidence);
CREATE VIEW IF NOT EXISTS measured_batches AS {MEASURED_ROWS};
"""
INSERT = """
INSERT INTO batches VALUES(?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(uid) DO UPDATE SET
    reported=excluded.reported,source=excluded.source,
    status=excluded.status,category=excluded.category
WHERE excluded.session=batches.session
  AND excluded.category!='missing'
  AND (excluded.category!='unknown' OR batches.category IN ('missing','unknown'))
  AND (excluded.reported!=batches.reported OR excluded.source!=batches.source OR excluded.status!=batches.status)
"""
METRICS = """
count(*) AS count,count(device) AS remoteCount,coalesce(sum(tokens),0) AS tokens,
round(avg(batch),1) AS avg,round(max(batch),1) AS peak,count(batch) AS timed,
count(CASE WHEN category='matched' THEN 1 END) AS matched,
count(CASE WHEN category='diff' THEN 1 END) AS diff,
count(CASE WHEN category='missing' THEN 1 END) AS missing,
count(CASE WHEN category='unknown' THEN 1 END) AS unknown,max(at) AS at
"""
FILTERS = {"all":"", "issues":" AND category IN ('diff','unknown')",
           **{name:" AND category='"+name+"'" for name in ("matched","diff","missing","unknown")}}


PERIOD_VIEWS = {"months","weeks","months_export","weeks_export"}
SESSION_STATS = "SELECT session AS key,"+PRICE_TOTAL+","+METRICS+"{scope} GROUP BY session"
PROJECT_STATS = ("SELECT coalesce(project,'unknown') AS key,count(DISTINCT session) AS sessionCount,"
                 +PRICE_TOTAL+","+METRICS+"{scope} GROUP BY key")
MODEL_PAIRS = f"""SELECT requested,reported,count(*) AS count,sum(tokens) AS tokens,{PRICE_TOTAL}
    FROM priced_batches WHERE at>=? AND at<? GROUP BY requested,reported"""
GROUPED = {
    "sessions":(SESSION_STATS,"at DESC,key"),
    "projects":(PROJECT_STATS,"at DESC,key"),
    "models":(MODEL_PAIRS,"count DESC,requested,reported"),
    "performance":(MODEL_STATS,MODEL_ORDER),
    "daily":(DAILY_STATS,DAY_ORDER),
}
VIEWS = {"calls","choices","quota","export"} | PERIOD_VIEWS | GROUPED.keys()
SUMMARY_ORDERS = {"at":"at DESC,key", "tokens":"tokens DESC,key",
                  "avg":"avg DESC,key", "usd":"usd DESC,key"}


def page_bounds(count, page, size):
    pages = max(1,(count+size-1)//size)
    return min(page,pages),pages


def group_page(db, view, scope, args, page, size, sort="at"):
    # Count the grouped rows in the same statement. A stale page after a filter
    # change is the only case that needs a separate count to find the last page.
    columns,order = GROUPED[view]
    if view in ("sessions","projects"):
        columns = columns.format(scope=scope)
        order = SUMMARY_ORDERS[sort]
    query = f"SELECT *,count(*) OVER () AS result_count FROM ({columns}) ORDER BY {order}"
    rows = db.execute(query+" LIMIT ? OFFSET ?",[*args,size,(page-1)*size]).fetchall()
    if rows:
        count = rows[0]["result_count"]
    elif page == 1:
        count = 0
    else:
        count = db.execute("SELECT count(*) FROM ("+columns+")",args).fetchone()[0]
        page,_ = page_bounds(count,page,size)
        rows = db.execute(query+" LIMIT ? OFFSET ?",[*args,size,(page-1)*size]).fetchall()
    result = [dict(row) for row in rows]
    for row in result:
        row.pop("result_count",None)
    return result,count


def bounds(params, now):
    hours = int(params.get("hours", "24"))
    start = float(params.get("start", now-hours*3600))
    end = float(params.get("end", now+0.001))
    if hours not in (1,24,168,360) or not math.isfinite(start) or not math.isfinite(end) or end<=start:
        raise ValueError("invalid time window")
    return max(retention_start(now),start), min(end,now+0.001)


class History:
    def __init__(self, home, path=None, *, defer_setup=False):
        self.home = home
        self.capture = capture_directory(home)
        self.path = path or self.capture / "history.sqlite3"
        self.storage_lock = Lock()
        self.cached = None
        if not defer_setup:
            self.prepare_storage()
        self.reports = Reports()
        self.remote_usage = None
        self.live_seed = None
        self.sessions = {}
        self.replay = {}
        self.saved_counts = {}
        self.evidence = {}
        self.owners = {}
        self.labels = {}
        self.observations = {}
        self.profiles = {}
        self.accounts = {}
        self.alerts = []
        self.compared = []
        self.next_check = 0
        self.report = None
        self.skipped = []
        self.synced = 0
        self.progress = [0,0]
        self.error = False
        self.stop = Event()
        self.worker = Thread(target=self.run, daemon=True, name="codex-history")

    def prepare_storage(self):
        # First sync, early history queries and a billing change may arrive together.
        with self.storage_lock:
            if self.cached is not None:
                return
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript(SCHEMA+WEEKLY_SCHEMA+MONTH_SCHEMA)
                self.cached = db.execute("SELECT 1 FROM measured_batches LIMIT 1").fetchone() is not None

    def run(self):
        while not self.stop.is_set():
            try:
                self.sync(time.time())
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as exc:
                self.error = True
                print("History refresh failed:",type(exc).__name__,flush=True)
            self.stop.wait(2)

    def sources(self, since):
        if not (self.home / "state_5.sqlite").is_file():
            return []
        url = (self.home / "state_5.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(url,uri=True,timeout=1)) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            provider = "model_provider" if "model_provider" in cols else "NULL"
            if "creator_account_id" in cols:
                user = "creator_user_id" if "creator_user_id" in cols else "NULL"
                creators = db.execute(f"""SELECT id,creator_account_id,{user} FROM threads
                    WHERE archived=0 AND updated_at>=? AND creator_account_id IS NOT NULL""",(since,)).fetchall()
                self.profiles = {t:creator_scope(a,u) for t,a,u in creators if a}
                self.accounts = {t:digest(str(a)) for t,a,_ in creators if a}
            return db.execute(f"""SELECT id,name,rollout_path,updated_at,{provider}
                FROM threads WHERE archived=0 AND updated_at>=?
                ORDER BY updated_at DESC,id""",(since,)).fetchall()

    def other_logs(self, rows):
        # A resumed thread may have several rollouts, but the index points to just one.
        paths = {thread:Path(raw.removeprefix("\\\\?\\")) for thread,_,raw,_,_ in rows if raw}
        other = {}
        for log in (self.home / "sessions").glob("*/*/*/rollout-*.jsonl*"):
            if log.name.endswith(".jsonl.zst"):
                log = log.with_suffix("")
            match = ROLLOUT_NAME.fullmatch(log.name)
            if not match:
                continue
            thread = match[1]
            if thread in paths and log != paths[thread] and log.with_suffix(".jsonl.zst") != paths[thread]:
                other.setdefault(thread,set()).add(log)
        return other

    def records(self, key, provider, calls, since):
        for call in calls:
            if call.at < since:
                continue
            if call.response:
                self.owners.setdefault(digest(call.response),set()).add(key)
            # No response ID means no cross-thread association and no model inference.
            data = audit(call,self.reports)
            uid = digest("\0".join(identity(key,provider,call)))
            batch = (uid,key,call.at,call.selected or "—",data["requested"],data["reported"],
                     data["source"],data["status"],category(data["status"]),call.output,call.rate)
            yield batch, accounting_row(uid,call), (uid,call.effort)

    @staticmethod
    def save_records(db, records):
        rows = list(records)
        db.executemany(INSERT,(batch for batch,_,_ in rows))
        # A replay may contain the missing start event but no new model evidence.
        db.executemany("""UPDATE batches SET batch=? WHERE uid=? AND session=? AND at=?
                          AND tokens=? AND batch IS NULL""",
                       ((b[-1],b[0],b[1],b[2],b[-2]) for b,_,_ in rows if b[-1] is not None))
        db.executemany("INSERT OR IGNORE INTO efforts VALUES(?,?)",
                       (effort for _,_,effort in rows if effort[1]))
        db.executemany("INSERT OR IGNORE INTO accounting VALUES(?,?,?,?)",
                       (row for _,row,_ in rows if row))

    def observe_limits(self, at, raw, thread):
        report = snapshot(at,raw)
        if report:
            account = raw.get("account_id")
            scope = self.profiles.get(thread)
            if isinstance(account,str) and account and digest(account)!=self.accounts.get(thread):
                scope = digest(account)
            report["scope"] = scope
            self.observations[at] = report

    def prepare_quota_query(self,db,report):
        profile = self.observations.get(report["at"],{}).get("scope") if report else None
        if profile not in self.profiles.values():
            profile = None
        owners,gap = self.remote_usage.quota_sources(profile) if self.remote_usage else ({},0)
        if profile:
            owners.update({digest(t)[:16]:False for t,owner in self.profiles.items() if owner!=profile})
        prepare_quota(db,owners)
        return gap

    def evidence_sizes(self):
        # Reports accumulates sets. A second model on an existing ID is new evidence,
        # as is the first captured response with an empty model field.
        sizes = {key:len(values)+1 for key,values in self.reports.captured.items()}
        for response,values in self.reports.by_id.items():
            key = digest(response)
            sizes[key] = sizes.get(key,0)+len(values)
        return sizes

    def read_archive(self, thread, log):
        # Don't apply a partial quota snapshot if the decoder fails near EOF.
        pending = []
        session = Session(thread,lambda at,raw:pending.append((at,raw)))
        with open_rollout(log) as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    raise OSError("incomplete archive record")
                session.feed(line)
        session.observe_limits = None
        for at,raw in pending:
            self.observe_limits(at,raw,thread)
        session.path = log
        return session

    def read_segment(self, thread, key, path, now, recheck):
        if not path.is_relative_to(self.home / "sessions"):
            raise ValueError("outside local sessions")
        log = rollout_path(path,self.home/"sessions")
        info = log.stat()
        if log.suffix==".zst":
            segment = (key,log,info.st_size,info.st_mtime_ns)
            session = self.sessions.get(segment) or self.read_archive(thread,log)
            first = 0 if recheck else self.saved_counts.get(segment,0)
        else:
            segment = (key,log)
            session = self.sessions.get(segment)
            if not session or info.st_size < session.offset:
                session = Session(thread,lambda at,raw:self.observe_limits(at,raw,thread))
            # Each log has its own offset. Advance counts only after successful writes.
            first = 0 if recheck or not session.offset else self.saved_counts.get(segment,0)
            session.read(log,now,full=True)
        session.minute_rate(now)
        return segment,session,session.calls[first:]

    def sync(self, now):
        self.prepare_storage()
        since = retention_start(now)
        # On upgrade, a readable older rollout can cover the beginning of
        # this subscription period. Never restore expired request-level rows.
        earlier = max(0,now-63*86400) if not self.synced else since
        sources = self.sources(earlier)
        rows = [r for r in sources if r[3]>=since]
        if not self.synced:
            self.progress = [0,len(rows)]
            self.labels = {digest(thread)[:16]:dict(name=name_for(thread,name),finished=None)
                           for thread,name,_,_,_ in rows}
        skipped, labels, sessions, replay = [], {}, {}, {}
        changed_at = math.inf
        try:
            self.reports.update(self.home / "logs_2.sqlite")
        except (OSError,sqlite3.Error,ValueError,TypeError,AttributeError):
            skipped.append(now)
        try:
            self.reports.read_capture(self.capture,now)
        except (OSError,ValueError,TypeError,AttributeError):
            skipped.append(now)
        if self.live_seed is None:
            self.live_seed = self.reports.copy_for_live()
        other = self.other_logs(sources)
        sizes = self.evidence_sizes()
        changed = set()
        for response,n in sizes.items():
            if self.evidence.get(response) != n:
                changed.update(self.owners.get(response,()))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("CREATE TEMP VIEW measured_batches AS "+MEASURED_ROWS)
            with db:
                archive_days(db,0,since,[],retiring=True)
                db.execute("DELETE FROM batches WHERE at<?",(since,))
                db.execute("DELETE FROM paired_batches WHERE at<?",(since,))
            for index, (thread,name,raw,updated,provider) in enumerate(rows):
                if self.stop.is_set():
                    return
                self.progress = [index,len(rows)]
                key = digest(thread)[:16]
                labels[key] = {"name":name_for(thread,name),"finished":None}
                current = Path((raw or "").removeprefix("\\\\?\\"))
                for path in [*sorted(other.get(thread,())),current]:
                    try:
                        segment,session,calls = self.read_segment(thread,key,path,now,key in changed)
                        if calls:
                            changed_at = min(changed_at, calls[0].at)
                            records = self.records(key,provider or "",calls,since)
                            with db:
                                self.save_records(db,records)
                        sessions[segment] = session
                        if path == current:
                            replay[thread] = session
                            labels[key]["finished"] = session.finished
                    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                        skipped.append(updated)
            if self.remote_usage:
                try:
                    changed_at = min(changed_at,self.remote_usage.sync(db,since,now,labels,skipped))
                except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError):
                    # A locked or incompatible Codex catalog cannot stall local accounting.
                    skipped.append(now)
            for key,device in db.execute("SELECT session,device FROM paired_batches GROUP BY session"):
                labels.setdefault(key,dict(name="历史会话 "+key[:6],origin="remote-control",device=device,finished=None))
            if now>=self.next_check:
                self.alerts,self.compared = detect(db,since,now)
                self.next_check = now+30
            self.observations = {at:r for at,r in self.observations.items() if since <= at <= now+60}
            cycles = weekly_cycles(self.observations)
            with db:
                refresh_cycles(db,cycles,since,now,changed_at,skipped)
                refresh_days(db,since,now,changed_at,skipped,not self.synced)
            if earlier < since and not self.stop.is_set():
                backfill(db,self.older_usage(sources,other,sessions,since),earlier,since)
        self.labels = labels
        self.replay = replay
        self.report = current_report(self.observations,cycles)
        self.sessions = sessions
        self.saved_counts = {segment:len(s.calls) for segment,s in sessions.items()}
        self.evidence = sizes
        self.skipped = skipped
        self.progress = [len(rows),len(rows)]
        self.synced = now
        self.error = False

    def older_usage(self, sources, other, sessions, since):
        base = (self.home/"sessions").resolve()
        for thread,_,raw,updated,provider in sources:
            if self.stop.is_set():
                return
            key = digest(thread)[:16]
            current = Path((raw or "").removeprefix("\\\\?\\"))
            for path in [*other.get(thread,()),current]:
                try:
                    if not path.is_relative_to(self.home/"sessions"):
                        continue
                    log = path.resolve()
                    if not log.is_relative_to(base) or log.suffix!=".jsonl":
                        continue
                    source = sessions.get((key,log))
                    if source is None and updated<since and log.is_file():
                        source = Session(thread)
                        source.read(log,full=True)
                    if source:
                        for call in source.calls:
                            if call.at<since:
                                yield key, digest("\0".join(identity(key,provider or "",call))), call
                except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                    # A migrated day is marked partial even when all readable files succeed.
                    continue

    def set_billing_day(self, anchor):
        if type(anchor) is not int or not 1<=anchor<=31:
            raise ValueError("invalid billing anchor")
        self.prepare_storage()
        with closing(sqlite3.connect(self.path,timeout=2)) as db,db:
            db.execute("INSERT OR REPLACE INTO subscription_preferences VALUES(1,?)",(anchor,))
        return anchor

    def session_info(self, key):
        info = self.labels.get(key,{"name":"历史会话 "+key[:6],"finished":None})
        return {"key":key,**info}

    def query(self, params, now):
        self.prepare_storage()
        start,end = bounds(params,now)
        view = params.get("view","calls")
        key,kind = params.get("key",""),params.get("kind","all")
        local_only = params.get("scope")=="local"
        if "scope" in params and (not local_only or view not in ("calls","choices")):
            raise ValueError("invalid history scope")
        sort = params.get("sort","at")
        if sort not in SUMMARY_ORDERS or ("sort" in params and view not in ("sessions","projects")):
            raise ValueError("invalid summary order")
        project = params.get("project")
        if project is not None and (view!="sessions" or not re.fullmatch("unknown|[0-9a-f]{16}",project)):
            raise ValueError("invalid project filter")
        page,size = int(params.get("page",1)),int(params.get("size",20))
        if key and not re.fullmatch("[0-9a-f]{16}",key):
            raise ValueError("invalid session key")
        if (view not in VIEWS or kind not in FILTERS or not 1<=page<=2**31 or size not in (10,20,50,100)
                or (view!="calls" and (key or kind!="all"))):
            raise ValueError("invalid history filter")
        quota_report = self.report
        legacy = "view" not in params and not key
        convert = view=="quota" or (legacy and params.get("quota")=="1")
        scope = " FROM quota_rows" if view=="quota" else " FROM priced_batches"
        if view=="projects" or project:
            scope += " LEFT JOIN session_projects USING(session)"
        scope += " WHERE at>=? AND at<?"
        if view=="quota":
            scope += " AND eligible"
            if quota_report and quota_report.get("since"):
                start = max(start,quota_report["since"])
        if local_only:
            scope += " AND device IS NULL"
        args = [start,end]
        if project:
            scope += " AND coalesce(project,'unknown')=?"
            args.append(project)
        if key:
            scope += " AND session=?"
            args.append(key)
        sessions,models,items = [],[],[]
        extra = {}
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True)) as db:
            # Random lookups by response digest otherwise churn SQLite's small
            # default page cache. Pages remain shared by concurrent readers.
            db.execute("PRAGMA mmap_size=134217728")
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            # Read older caches with the current query plan without migrating their stored view.
            db.execute("CREATE TEMP VIEW measured_batches AS "+MEASURED_ROWS)
            prepare_prices(db)
            if convert or view in PERIOD_VIEWS:
                remote_gap = self.prepare_quota_query(db,quota_report)
            if view in PERIOD_VIEWS:
                result = period_view(db,params,page,size,now,quota_report,self.skipped,remote_gap)
                result.update(ready=bool(self.synced or result["filtered"]),synced=self.synced,
                              refreshing=not self.synced,progress=self.progress,error=self.error)
                return result
            if view=="projects" or project:
                from preview.projects import prepare_projects
                project_names,extra["projectsPartial"] = prepare_projects(db,self.home,start,end,now)
            if view=="choices":
                # The selector needs names, not an aggregate for each session.
                source = "local_batches" if local_only else "measured_batches"
                keys = db.execute(f"SELECT session FROM {source} WHERE at>=? AND at<?"
                                  " GROUP BY session ORDER BY max(at) DESC,session",args)
                sessions = [self.session_info(r[0]) for r in keys]
                total = None
                filtered = len(sessions)
            else:
                total = dict(db.execute("SELECT "+PRICE_TOTAL+","+METRICS+scope,args).fetchone())
                filtered = total["count"]
            if view=="calls":
                if kind=="issues":
                    filtered = total["diff"]+total["unknown"]
                elif kind!="all":
                    filtered = total[kind]
                if key and not filtered and kind in ("issues","diff","unknown"):
                    extra["allIssues"] = db.execute(
                        "SELECT count(*) FROM local_batches WHERE at>=? AND at<?"+FILTERS["issues"],
                        (start,end)).fetchone()[0]
                page,_ = page_bounds(filtered,page,size)
                if filtered:
                    items = [dict(r) for r in db.execute(
                        "SELECT session AS key,at,selected,requested,reported,source,status,category,tokens,batch,"
                        "inputs,cached,writes,nano/1e9 AS usd"+
                        scope+FILTERS[kind]+" ORDER BY at DESC,seq DESC LIMIT ? OFFSET ?",
                        args+[size,(page-1)*size])]
                keys = [key] if key else dict.fromkeys(item["key"] for item in items)
                sessions = [self.session_info(k) for k in keys]
                if "view" not in params:
                    # Older local clients also read model pairs from the default endpoint.
                    models = [dict(r) for r in db.execute(
                        "SELECT requested,reported,count(*) AS count,sum(tokens) AS tokens,"+PRICE_TOTAL+scope+
                        " GROUP BY requested,reported ORDER BY count DESC,requested,reported LIMIT ? OFFSET ?",
                        args+[size,(page-1)*size])]
            elif view in GROUPED:
                rows,filtered = group_page(db,view,scope,args,page,size,sort)
                if view=="sessions":
                    sessions = [dict(r,**self.session_info(r["key"])) for r in rows]
                elif view=="projects":
                    extra["projects"] = [dict(r,name=project_names[r["key"]]) for r in rows]
                elif view=="models":
                    models = rows
                elif view=="performance":
                    model_details(db,start,end,rows)
                    extra.update(analysis=dict(models=rows),alerts=self.alerts,compared=self.compared)
                else:
                    day_details(rows)
                    extra["analysis"] = dict(days=rows)
            if view=="export" or (legacy and params.get("analysis")=="1"):
                extra["analysis"] = report(db,start,end)
                extra["analysis"]["cycles"] = [dict(r) for r in db.execute(
                    "SELECT * FROM weekly_usage WHERE start<? AND end>? ORDER BY start DESC",(end,start))]
                extra["alerts"] = self.alerts
            if convert:
                extra["quota"] = quota_view(db,quota_report,start,end,now,self.skipped,remote_gap)
                extra["quota"].update(cycle_page(db,page,size))
        page,pages = page_bounds(filtered,page,size) if view=="calls" or view in GROUPED else (1,1)
        return dict(sessions=sessions,total=total,models=models,items=items,filtered=filtered,
                    page=page,pages=pages,start=start,end=end,synced=self.synced,
                    skipped=sum(t>=start for t in self.skipped),error=self.error,
                    progress=self.progress,ready=bool(self.synced or self.cached),
                    refreshing=not self.synced,**extra)
