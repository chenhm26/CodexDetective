"""Local, incremental index of usage events. Conversation text stays in Codex."""
import hashlib
import math
import re
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path
from threading import Event, Lock, Thread

from codex_speed import LogVersion, Session
from desktop_capture import capture_directory
from model_audit import Reports
from preview.analysis import (DAILY_STATS, DAY_ORDER, MODEL_STATS, MODEL_ORDER, DailySummary,
                              MedianRate, SpeedReview, day_details, model_details, report)
from preview.quota import MeterHistory, QuotaCache, accounting_row, prepare_quota, quota_view, snapshot
from preview.usage_stream import RolloutFiles, creator_scope, open_rollout
from preview.usage_totals import (METRICS, ROLLUP, GroupSummary, UsageTotals, combine_totals,
                                  format_totals, read_totals, take_totals)
from preview.weekly import SCHEMA as WEEKLY_SCHEMA, cycle_page, refresh_cycles
from preview.monthly import SCHEMA as MONTH_SCHEMA, archive_days, refresh_days, period_view, backfill
from pricing import PRICE_TOTAL, prepare_prices, priced_rows


WRITE_BATCH = 512
PRIOR_DAYS = 14
ROLLOUT_NAME = re.compile(r"rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-([^_]+)(?:_.+)?\.jsonl")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def response_identity(provider, response):
    return "id",provider,response


def identity(key, provider, call):
    return response_identity(provider,call.response) if call.response else (
        "event",key,call.turn or "",str(call.at),str(call.output))


def day_start(now, days_ago=0):
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=days_ago)
    # Some Windows runtimes cannot convert local dates before the Unix epoch.
    return 0.0 if start <= datetime.fromtimestamp(0) else start.timestamp()


def retention_start(now):
    return day_start(now,PRIOR_DAYS)


def category(status):
    if status == "同名":
        return "matched"
    if status in ("名称不同", "回报有差异"):
        return "diff"
    return "missing" if status == "未采集" else "unknown"


def verdict(match):
    return {
        "reported": match.reported or ("未返回模型" if match.status == "未返回模型" else "未采集"),
        "source": match.source,
        "status": match.status if match.status != "未知" else "未采集",
    }


def audit(call, reports, *, receipt=None):
    return dict(verdict(reports.compare(call, receipt=receipt)),requested=call.requested or "—",
                at=call.at,tokens=call.output,batch=call.rate)


def name_for(thread, name):
    return name[:100] if name and name != thread[:8] else "未命名会话"


# If a session is marked as a legacy import, none of its old batches are local.
# Check that flag once per paired batch instead of rechecking every matching row.
LOCAL_ROWS = """
    SELECT b.*,a.inputs,a.cached,a.writes,NULL AS device
    FROM local_batches b LEFT JOIN accounting a USING(uid)
"""
PAIRED_ROWS = """
    SELECT -p.rowid AS seq,p.uid,p.session,p.at,p.selected,p.requested,
           '未采集' AS reported,'' AS source,'未采集' AS status,'missing' AS category,
           p.tokens,p.batch,p.inputs,p.cached,p.writes,p.device
    FROM paired_batches p
    WHERE NOT EXISTS (SELECT 1 FROM local_batches WHERE uid=p.uid)
      AND (EXISTS (SELECT 1 FROM remote_sessions WHERE session=p.session)
           OR NOT EXISTS (SELECT 1 FROM batches WHERE session=p.session))
"""
MEASURED_ROWS = LOCAL_ROWS+" UNION ALL "+PAIRED_ROWS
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
CREATE INDEX IF NOT EXISTS by_issues ON batches(at DESC) WHERE category IN ('diff','unknown');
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
FILTERS = {"all":"", "issues":" AND category IN ('diff','unknown')",
           **{name:" AND category='"+name+"'" for name in ("matched","diff","missing","unknown")}}


PERIOD_VIEWS = {"months","weeks","months_export","weeks_export"}
SESSION_STATS = "SELECT session AS key,"+PRICE_TOTAL+","+METRICS+"{rollup}{scope} GROUP BY session"
PROJECT_STATS = ("SELECT coalesce(project,'unknown') AS key,count(DISTINCT session) AS sessionCount,"
                 +PRICE_TOTAL+","+METRICS+"{rollup}{scope} GROUP BY key")
MODEL_PAIRS = ("SELECT requested,reported,count(*) AS count,sum(tokens) AS tokens,"+PRICE_TOTAL+
               "{rollup}{scope} GROUP BY requested,reported")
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


def call_page(db, start, end, key, local_only, kind, page, size, count):
    # Both ends of the ordered scans are indexed. Select the nearest end,
    # including the short last page, before reading accounting or joining rates.
    offset = (page-1)*size
    limit = min(size,count-offset)
    tail = count-offset-limit
    direction = "ASC" if tail<offset else "DESC"
    where = " WHERE at>=? AND at<?"
    args = [start,end]
    if key:
        where += " AND session=?"
        args.append(key)
    where += FILTERS[kind]
    ids = "SELECT uid,at,seq FROM local_batches"+where
    rows = LOCAL_ROWS+" JOIN chosen ON chosen.uid=b.uid"
    if not local_only and kind in ("all","missing"):
        ids += " UNION ALL SELECT uid,at,seq FROM ("+PAIRED_ROWS+")"+where
        rows += " UNION ALL SELECT p.* FROM ("+PAIRED_ROWS+") p JOIN chosen ON chosen.uid=p.uid"
        args = args+args
    query = f"""WITH chosen AS (
        {ids} ORDER BY at {direction},seq {direction} LIMIT ? OFFSET ?)
        SELECT session AS key,at,selected,requested,reported,source,status,category,
               tokens,batch,inputs,cached,writes,nano/1e9 AS usd
        FROM ({priced_rows("("+rows+")")}) ORDER BY at DESC,seq DESC"""
    return [dict(r) for r in db.execute(query,[*args,limit,min(offset,tail)])]


def group_page(db, view, scope, args, page, size, sort, summarize):
    columns,order = GROUPED[view]
    rollup = ",count(*) OVER () AS result_count"+(ROLLUP if summarize else "")
    columns = columns.format(scope=scope,rollup=rollup)
    if view in ("sessions","projects"):
        order = SUMMARY_ORDERS[sort]
    # Let SQLite keep just the best rows for the first page. Later pages
    # also need a clamped offset when the old last page has disappeared.
    if page==1:
        query = columns+f" ORDER BY {order} LIMIT ?"
        bindings = [*args,size]
    else:
        query = f"""WITH summary AS ({columns})
            SELECT * FROM summary ORDER BY {order} LIMIT ?
            OFFSET min(?,((SELECT count(*) FROM summary)-1)/?*?)"""
        bindings = [*args,size,(page-1)*size,size,size]
    result = [dict(row) for row in db.execute(query,bindings)]
    count = result[0]["result_count"] if result else 0
    for row in result:
        del row["result_count"]
    return result,count,take_totals(result)


def bounds(params, now):
    hours = int(params.get("hours", "24"))
    start = float(params.get("start", now-hours*3600))
    end = float(params.get("end", now+0.001))
    if hours not in (1,24,168,360) or not math.isfinite(start) or not math.isfinite(end) or end<=start:
        raise ValueError("invalid time window")
    return max(retention_start(now),start), min(end,now+0.001)


class SummaryCache:
    """One read-only connection. Only verified appends can reuse older totals."""
    def __init__(self):
        self.version = None
        self.groups = {}
        self.membership = None
        self.results = {}
        self.prefixes = {}
        self.owners = {}
        self.quota = QuotaCache()

    def check_owners(self, owners):
        # Account matches can change without a single write to this database.
        if self.owners != owners:
            self.results.clear()
            self.prefixes.clear()
            self.quota = QuotaCache()
            self.owners = owners.copy()

    def advance(self, version, changed=-math.inf):
        if self.version != version:
            self.results.clear()
            self.groups = {key:summary for key,summary in self.groups.items() if summary.before(changed)}
            self.prefixes = {key:entry for key,entry in self.prefixes.items() if entry[0]<=changed}
            self.quota.advance(changed)
            self.version = version

    def window(self, db, start, end):
        # An advancing clock does not change the set of rows until either
        # boundary crosses a timestamp. Include both sources, even on empty pages.
        edges = db.execute("""SELECT
            (SELECT at FROM batches WHERE at>=?1 ORDER BY at LIMIT 1),
            (SELECT at FROM batches WHERE at>=?2 ORDER BY at LIMIT 1),
            (SELECT at FROM paired_batches WHERE at>=?1 ORDER BY at LIMIT 1),
            (SELECT at FROM paired_batches WHERE at>=?2 ORDER BY at LIMIT 1)""",(start,end)).fetchone()
        self.advance(db.execute("PRAGMA data_version").fetchone()[0])
        return tuple(edges)

    def remember(self, key, saved):
        if saved["at"] is None:
            return
        if len(self.prefixes)>=8 and key not in self.prefixes:
            del self.prefixes[next(iter(self.prefixes))]
        # A fresh record can land in the empty gap before the previous
        # query's end. Only the actual last timestamp is accounted for.
        self.prefixes[key] = math.nextafter(saved["at"],math.inf),saved

    def totals(self, db, scope, args, edges, grouped):
        # The first partial minute rolls out of the window one record at a time.
        # Keep only the stable portion, with unrounded prices and speed sums.
        start,end,*filters = args
        first = min((at for at in edges[::2] if at is not None),default=end)
        anchor = min(end,max(first,math.ceil(start/60)*60))
        key = (scope,tuple(filters),anchor)
        if grouped is not None:
            # A full-period aggregate is reusable only if the partial first
            # minute contains no rows. Otherwise it would be counted twice.
            if first>=anchor:
                self.remember(key,grouped)
            return format_totals(db,scope,args,grouped)
        lower, saved = self.prefixes.get(key,(anchor,None))
        if end < lower:
            lower,saved = anchor,None

        if lower<end:
            saved = combine_totals(saved,read_totals(db,scope,[lower,end,*filters]))
            self.remember(key,saved)
        if first<anchor or saved is None:
            saved = combine_totals(saved,read_totals(db,scope,[start,anchor,*filters]))
        return format_totals(db,scope,args,saved)

    def read(self, key, load):
        if key not in self.results:
            if len(self.results) >= 16:
                del self.results[next(iter(self.results))]
            self.results[key] = load()
        return self.results[key]


class History:
    def __init__(self, home, path=None, *, defer_setup=False):
        self.home = home
        self.capture = capture_directory(home)
        self.path = path or self.capture / "history.sqlite3"
        self.storage_lock = Lock()
        self.reader_lock = Lock()
        self.reader = None
        self.writer = None
        self.totals = UsageTotals()
        self.writer_version = None
        self.reader_checkpoint = None
        self.cached = None
        if not defer_setup:
            self.prepare_storage()
        self.reports = Reports()
        self.remote_usage = None
        self.live_seed = None
        self.sessions = {}
        self.replay = {}
        self.retained_since = None
        self.scan_paths = None
        self.scan_time = 0
        self.segments = {}
        self.owners = {}
        self.labels = {}
        self.meters = MeterHistory()
        self.quota_check = None
        self.profiles = {}
        self.accounts = {}
        self.alerts = []
        self.compared = []
        self.review = None
        self.report = None
        self.skipped = []
        self.synced = 0
        self.progress = [0,0]
        self.error = False
        self.stop = Event()
        self.wake = Event()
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
                with self.reuse_queries():
                    while not self.stop.is_set():
                        self.wake.clear()
                        self.sync(time.time())
                        self.wake.wait(2)
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as exc:
                self.error = True
                print("History refresh failed:",type(exc).__name__,flush=True)
                self.stop.wait(2)

    @contextmanager
    def open_reader(self):
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True,check_same_thread=False)) as db:
            db.execute("PRAGMA mmap_size=134217728")
            db.row_factory = sqlite3.Row
            db.create_aggregate("median_rate",1,MedianRate)
            # Use the current query plan even when an older install created the stored view.
            db.execute("CREATE TEMP VIEW measured_batches AS "+MEASURED_ROWS)
            db.execute("""CREATE TEMP VIEW measured_events AS
                SELECT session,at,requested,batch,NULL AS device FROM local_batches UNION ALL
                SELECT session,at,requested,batch,device FROM ("""+PAIRED_ROWS+")")
            prepare_prices(db)
            db.execute("CREATE TEMP VIEW priced_local AS "+priced_rows("("+LOCAL_ROWS+")"))
            prepare_quota(db)
            db.commit()
            yield db

    @contextmanager
    def open_writer(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("CREATE TEMP VIEW measured_batches AS "+MEASURED_ROWS)
            yield db

    @contextmanager
    def reuse_queries(self):
        self.prepare_storage()
        with self.open_reader() as db, self.open_writer() as writer:
            self.writer = writer
            self.writer_version = None
            self.reader_checkpoint = None
            with self.reader_lock:
                self.reader = db,SummaryCache()
            try:
                yield db
            finally:
                self.writer = None
                self.review = None
                self.totals = UsageTotals()
                with self.reader_lock:
                    self.reader = None

    @contextmanager
    def query_snapshot(self, reuse):
        # Never queue a second request behind a slow reader or pin a WAL
        # snapshot between polls. SQLite data_version is connection-specific.
        if reuse and self.reader_lock.acquire(blocking=False):
            try:
                if self.reader:
                    db,cache = self.reader
                    db.execute("BEGIN")
                    try:
                        yield db,cache
                    finally:
                        db.rollback()
                    return
            finally:
                self.reader_lock.release()
        with self.open_reader() as db:
            db.execute("BEGIN")
            yield db,None

    def sources(self, since, now, skipped):
        if not (self.home / "state_5.sqlite").is_file():
            return []
        url = (self.home / "state_5.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(url,uri=True,timeout=1)) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            provider = "model_provider" if "model_provider" in cols else "NULL"
            account = "creator_account_id" if "creator_account_id" in cols else "NULL"
            user = "creator_user_id" if "creator_user_id" in cols else "NULL"
            rows = db.execute(f"""SELECT id,name,rollout_path,updated_at,{provider},{account},{user}
                FROM threads WHERE archived=0 AND updated_at>=?
                ORDER BY updated_at DESC,id""",(since,))
            # Resolve the log and its owner from the same index row and snapshot.
            sources, profiles, accounts = {}, {}, {}
            for thread,name,raw,updated,provider,account,user in rows:
                if not isinstance(updated,(int,float)) or not math.isfinite(updated):
                    skipped.append(now)
                    continue
                if not isinstance(thread,str) or not thread or thread in sources:
                    skipped.append(updated)
                    continue
                if account:
                    profiles[thread] = creator_scope(account,user)
                    accounts[thread] = digest(str(account))
                sources[thread] = (thread,name if isinstance(name,str) else "",
                                   raw if isinstance(raw,str) else "",updated,
                                   provider if isinstance(provider,str) else "")
            self.profiles, self.accounts = profiles, accounts
            return list(sources.values())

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

    def discover_segments(self, rows, now):
        # Check indexed paths on every pass. Only discovery of extra versions
        # of the same thread needs to walk the complete date tree.
        paths = {thread:raw for thread,_,raw,_,_ in rows}
        if paths != self.scan_paths or not 0 <= now - self.scan_time < 30:
            self.segments = self.other_logs(rows) if rows else {}
            self.scan_paths = paths
            self.scan_time = now
        return self.segments

    def records(self, key, provider, calls, since):
        # Group by provider just like the persistent UID. Keep only the lookup
        # needed to combine a hashed receipt with a structured response in RAM.
        owners = self.owners.setdefault(provider,{})
        for call in calls:
            if call.at < since:
                continue
            receipt = digest(call.response) if call.response else ""
            data = audit(call, self.reports, receipt=receipt)
            uid = digest("\0".join(identity(key,provider,call)))
            # JSON can contain lone surrogates. Reject them before a deferred
            # SQLite write could also roll back unrelated sessions.
            for value in (call.selected,call.requested,data["reported"],data["source"],call.effort):
                if value and not value.isascii():
                    value.encode("utf-8")
            if receipt and (receipt not in owners or call.at > owners[receipt][0]):
                owners[receipt] = call.at,call.response
            batch = (uid,key,call.at,call.selected or "—",data["requested"],data["reported"],
                     data["source"],data["status"],category(data["status"]),call.output,call.rate)
            yield batch, accounting_row(uid,call), (uid,call.effort)

    @staticmethod
    def flush_records(db, pending):
        if pending:
            with db:
                History.save_chunk(db,pending)
            pending.clear()

    @staticmethod
    def save_records(db, records, count, pending):
        # Keep a whole segment together and release the writer between files.
        if len(pending)+count > WRITE_BATCH:
            History.flush_records(db,pending)
        if count <= WRITE_BATCH:
            rows = list(records)  # Validate the entire segment before queuing any part of it.
            pending.extend(rows)
            return
        with db:
            while rows := list(islice(records,WRITE_BATCH)):
                History.save_chunk(db,rows)

    @staticmethod
    def save_chunk(db, rows):
        db.executemany(INSERT,(batch for batch,_,_ in rows))
        # A replay may contain the missing start event but no new model evidence.
        db.executemany("""UPDATE batches SET batch=? WHERE uid=? AND session=? AND at=?
                          AND tokens=? AND batch IS NULL""",
                       ((b[-1],b[0],b[1],b[2],b[-2]) for b,_,_ in rows if b[-1] is not None))
        db.executemany("INSERT OR IGNORE INTO efforts VALUES(?,?)",
                       (effort for _,_,effort in rows if effort[1]))
        db.executemany("INSERT OR IGNORE INTO accounting VALUES(?,?,?,?)",
                       (row for _,row,_ in rows if row))

    @property
    def observations(self):
        return self.meters.observations

    def observe_limits(self, at, raw, thread):
        report = snapshot(at,raw)
        if report:
            account = raw.get("account_id")
            scope = self.profiles.get(thread)
            if isinstance(account,str) and account and digest(account)!=self.accounts.get(thread):
                scope = digest(account)
            report["scope"] = scope
            self.meters.add(report)

    def prepare_quota_query(self,db,report,cache):
        profile = self.observations.get(report["at"],{}).get("scope") if report else None
        if profile not in self.profiles.values():
            profile = None
        owners,gap = self.remote_usage.quota_sources(profile) if self.remote_usage else ({},0)
        if profile:
            owners.update({digest(t)[:16]:False for t,owner in self.profiles.items() if owner!=profile})
        if cache:
            cache.check_owners(owners)
        db.executemany("INSERT INTO quota_owners VALUES(?,?)",owners.items())
        return gap

    def recheck(self, db):
        # Receipts never change timing or accounting. A missing model must not
        # overwrite a verified reply already saved by an earlier run.
        if not self.reports.changed:
            return
        for provider,owners in self.owners.items():
            for receipt in owners.keys() & self.reports.changed:
                _,response = owners[receipt]
                uid = digest("\0".join(response_identity(provider,response)))
                row = db.execute("SELECT requested FROM batches WHERE uid=?",(uid,)).fetchone()
                if not row:
                    continue
                requested = "" if row[0] == "—" else row[0]
                data = verdict(self.reports.compare_response(response, requested, receipt=receipt))
                kind = category(data["status"])
                if kind == "missing":
                    continue
                db.execute("""UPDATE batches SET reported=:reported, source=:source,
                    status=:status, category=:kind WHERE uid=:uid
                    AND (:kind!='unknown' OR category IN ('missing','unknown'))
                    AND (reported!=:reported OR source!=:source OR status!=:status)""",
                    dict(data,kind=kind,uid=uid))

    def expire_owners(self, since):
        if self.retained_since == since:
            return
        for provider,owners in list(self.owners.items()):
            kept = {k:v for k,v in owners.items() if v[0]>=since}
            if kept:
                self.owners[provider] = kept
            else:
                del self.owners[provider]
        self.retained_since = since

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

    def read_segment(self, thread, key, path, now, files):
        if not path.is_relative_to(files.base):
            raise ValueError("outside local sessions")
        log,info = files.inspect(path)
        version = LogVersion.from_stat(info)
        if log.suffix==".zst":
            segment = (key,log,version)
            session = self.sessions.get(segment) or self.read_archive(thread,log)
            session.version = version
        else:
            segment = (key,log)
            session = self.sessions.get(segment)
            if not session or session.replaced(log,version):
                session = Session(thread,lambda at,raw:self.observe_limits(at,raw,thread))
            session.read(log,now,full=True,version=version)
        session.minute_rate(now)
        return segment,session

    def period_changes(self, db, since, now, changed, skipped, last_seq, incoming, version):
        # Changes from another connection cannot be attributed to our append.
        if (not self.synced or now<self.synced or skipped!=self.skipped or
                (self.writer is not None and version!=self.writer_version)):
            return since
        if incoming:
            added = db.execute("SELECT count(*) FROM batches WHERE rowid>?",(last_seq,)).fetchone()[0]
            # A replay can fill in old accounting. Local rows also take
            # precedence over paired records by response or by session.
            if added!=incoming or db.execute("""SELECT 1 FROM batches b WHERE b.rowid>? AND
                    (EXISTS (SELECT 1 FROM paired_batches WHERE uid=b.uid)
                    OR EXISTS (SELECT 1 FROM paired_batches WHERE session=b.session)) LIMIT 1""",
                    (last_seq,)).fetchone():
                return since
        # A log can lead the local clock. It may already be indexed when the
        # batch first qualifies for totals, even if no new lines were written.
        lower = self.synced+.001
        upper = min(now+.001,changed)
        if lower<upper and db.execute("""
                SELECT 1 FROM batches WHERE at>=?1 AND at<?2
                UNION ALL SELECT 1 FROM paired_batches WHERE at>=?1 AND at<?2 LIMIT 1""",
                (lower,upper)).fetchone():
            return lower
        return changed

    def publish_totals(self, db, version, checkpoint, changed):
        # Don't wait for an active request. If either connection missed a
        # checkpoint, the next query will invalidate the entire cache.
        if self.writer is None or not self.reader_lock.acquire(blocking=False):
            return
        try:
            reader,cache = self.reader
            current = reader.execute("PRAGMA data_version").fetchone()[0]
            # data_version must only be compared on the same connection.
            # Check the writer last to catch a concurrent external commit.
            if db.execute("PRAGMA data_version").fetchone()[0] == version:
                if checkpoint is not None and cache.version==checkpoint:
                    cache.advance(current,changed)
                self.reader_checkpoint = current
        finally:
            self.reader_lock.release()

    def sync(self, now):
        self.prepare_storage()
        checkpoint,self.reader_checkpoint = self.reader_checkpoint,None
        # If a sync fails partway through an append, retry from the database.
        review,self.review = self.review,None
        since = retention_start(now)
        # On upgrade, a readable older rollout can cover the beginning of
        # this subscription period. Never restore expired request-level rows.
        earlier = max(0,now-63*86400) if not self.synced else since
        skipped = []
        sources = self.sources(earlier,now,skipped)
        rows = [r for r in sources if r[3]>=since]
        if not self.synced:
            self.progress = [0,len(rows)]
            self.labels = {digest(thread)[:16]:dict(name=name_for(thread,name),finished=None)
                           for thread,name,_,_,_ in rows}
        labels, sessions, replay = {}, {}, {}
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
        other = self.discover_segments(sources,now)
        files = RolloutFiles(self.home/"sessions")
        with (nullcontext(self.writer) if self.writer is not None else self.open_writer()) as db:
            db.row_factory = None
            before = db.total_changes
            with db:
                archive_days(db,0,since,[],retiring=True)
                db.execute("DELETE FROM batches WHERE at<?",(since,))
                db.execute("DELETE FROM paired_batches WHERE at<?",(since,))
                self.recheck(db)
            if db.total_changes != before:
                checkpoint = None
            self.reports.changed.clear()
            self.expire_owners(since)
            last_seq = db.execute("SELECT coalesce(max(rowid),0) FROM batches").fetchone()[0]
            incoming = 0
            pending = []
            for index, (thread,name,raw,updated,provider) in enumerate(rows):
                if self.stop.is_set():
                    return
                self.progress = [index,len(rows)]
                key = digest(thread)[:16]
                labels[key] = {"name":name_for(thread,name),"finished":None}
                current = Path((raw or "").removeprefix("\\\\?\\"))
                for path in [*sorted(other.get(thread,())),current]:
                    try:
                        segment,session = self.read_segment(thread,key,path,now,files)
                        if session.invalid_records:
                            skipped.append(updated)
                        if session.calls:
                            incoming += len(session.calls)
                            changed_at = min(changed_at,min(c.at for c in session.calls))
                            records = self.records(key,provider or "",session.calls,since)
                            self.save_records(db,records,len(session.calls),pending)
                            if not self.synced:
                                # Startup only needs older calls for the monthly backfill.
                                session.calls[:] = [c for c in session.calls if earlier <= c.at < since]
                        sessions[segment] = session
                        if path == current:
                            replay[thread] = session
                            labels[key]["finished"] = session.finished
                    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                        skipped.append(updated)
            self.flush_records(db,pending)
            if self.remote_usage:
                before = db.total_changes
                try:
                    changed_at = min(changed_at,self.remote_usage.sync(db,since,now,labels,skipped))
                except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError):
                    # A locked or incompatible Codex catalog cannot stall local accounting.
                    skipped.append(now)
                    changed_at = since
                if db.total_changes != before:
                    checkpoint = None
            for key,device in db.execute("SELECT session,device FROM paired_batches GROUP BY session"):
                labels.setdefault(key,dict(name="历史会话 "+key[:6],origin="remote-control",device=device,finished=None))
            cycles,report = self.meters.refresh(since,now)
            if self.quota_check:
                cycles,report = self.quota_check.apply(self,cycles,report,since,now)
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA data_version").fetchone()[0]
                changed_at = self.period_changes(db,since,now,changed_at,skipped,last_seq,incoming,version)
                totals = self.totals.before(changed_at,since) if self.writer is not None else UsageTotals()
                refresh_cycles(db,cycles,since,now,changed_at,skipped,totals,self.meters.weekly_before)
                refresh_days(db,since,now,changed_at,skipped,not self.synced,totals)
            if earlier < since and not self.stop.is_set():
                backfill(db,self.older_usage(sources,other,sessions,since,files),earlier,since)
            midnight = day_start(now)
            if review is None or now<self.synced or review.midnight!=midnight or review.since!=since:
                review = SpeedReview(since,midnight)
            review.invalidate(changed_at)
            if now>=review.next_check:
                # Both queries share a snapshot without holding the period write lock.
                with db:
                    db.execute("BEGIN")
                    if self.writer is None or db.execute("PRAGMA data_version").fetchone()[0]!=version:
                        review.invalidate(since)
                    self.alerts,self.compared = review.detect(db,now)
            if changed_at<=since:
                checkpoint = None
            self.publish_totals(db,version,checkpoint,changed_at)
        # Retain the last call and turn counters for the live view. Until sync
        # succeeds, appended calls remain available for retry at the same offset.
        for session in sessions.values():
            session.calls.clear()
        self.labels = labels
        self.replay = replay
        self.report = report
        self.sessions = sessions
        self.skipped = skipped
        self.progress = [len(rows),len(rows)]
        self.synced = now
        self.totals = totals
        self.review = review
        self.writer_version = version
        self.error = False
        if self.quota_check:
            self.quota_check.schedule(report,now)

    def older_usage(self, sources, other, sessions, since, files):
        for thread,_,raw,updated,provider in sources:
            if self.stop.is_set():
                return
            key = digest(thread)[:16]
            current = Path((raw or "").removeprefix("\\\\?\\"))
            for path in [*other.get(thread,()),current]:
                try:
                    if not path.is_relative_to(files.base) or path.suffix!=".jsonl":
                        continue
                    source = sessions.get((key,files.local_path(path)))
                    if source is None and updated<since:
                        log,info = files.inspect(path,archives=False)
                        source = Session(thread)
                        source.read(log,full=True,version=LogVersion.from_stat(info))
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
        if "tariff" in params and view != "quota":
            raise ValueError("tariff is only available for model conversion")
        quota_report = self.report
        legacy = "view" not in params and not key
        convert = view=="quota" or (legacy and params.get("quota")=="1")
        where = ""
        if view=="projects" or project=="unknown":
            where += " LEFT JOIN session_projects USING(session)"
        where += " WHERE at>=? AND at<?"
        if view=="quota" and quota_report and quota_report.get("since"):
            start = max(start,quota_report["since"])
        args = [start,end]
        if project:
            if project=="unknown":
                where += " AND project IS NULL"
            else:
                # Drive the session/time indexes with just this project's keys.
                where += " AND session IN (SELECT session FROM session_projects WHERE project=?)"
                args.append(project)
        if key:
            where += " AND session=?"
            args.append(key)
        sessions,models,items = [],[],[]
        extra = {}
        reuse = params.get("view") in ("calls","sessions","projects","models","performance","choices",
                                       "daily","quota","weeks","months")
        with self.query_snapshot(reuse) as (db,cache):
            if cache:
                edges = cache.window(db,start,end)
            if convert or view in PERIOD_VIEWS:
                remote_gap = self.prepare_quota_query(db,quota_report,cache)
                quota_cache = cache.quota if cache else None
            if view in PERIOD_VIEWS:
                result = period_view(db,params,page,size,now,quota_report,self.skipped,remote_gap,quota_cache)
                result.update(ready=bool(self.synced or result["filtered"]),synced=self.synced,
                              refreshing=not self.synced,progress=self.progress,error=self.error)
                return result
            # Check the half-open range on this snapshot. SQLite can then join
            # local prices directly, without passing every column through a UNION.
            if cache:
                paired = edges[2] is not None and edges[2]<end
            else:
                paired = db.execute("SELECT 1 FROM paired_batches WHERE at>=? AND at<? LIMIT 1",
                                    (start,end)).fetchone() is not None
            local_only = local_only or not paired
            source = " FROM priced_local" if local_only else " FROM priced_batches"
            scope = source+where
            if view=="quota" and (not cache or cache.owners or paired):
                scope = " FROM quota_rows WHERE at>=? AND at<? AND eligible"
            detail_summary = None
            if cache:
                window = edges,scope,key
                # Session statistics include all paired records. Never let a
                # local-only filter inherit a combined count or selector.
                all_sessions = cache.groups.get("sessions")
                if view=="projects":
                    # Project rows are sums of disjoint sessions. Keep this
                    # base available when the user switches back to sessions.
                    all_sessions = GroupSummary(db,source+" WHERE at>=? AND at<?",args,edges,all_sessions)
                if (view in ("calls","choices") and not (local_only and paired)
                        and all_sessions and all_sessions.matches(start,end,edges)):
                    detail_summary = all_sessions
            membership = None
            if view=="projects" or project:
                from preview.projects import prepare_projects
                project_names,extra["projectsPartial"],membership = prepare_projects(
                    db,self.home,start,end,now,cache.membership if cache else None)
                if cache:
                    window = edges,scope,project,membership
            grouped = None
            if view in ("sessions","projects") and cache:
                group = "selected" if project else view
                summary = GroupSummary(db,scope,args,edges,cache.groups.get(group),
                                       membership=membership,project=project,all_sessions=all_sessions)
                filtered,grouped = summary.count,summary.total
                page,_ = page_bounds(filtered,page,size)
                rows = cache.read((view,window,page,size,sort),
                                  lambda:summary.page(db,page,size,SUMMARY_ORDERS[sort]))
            elif view=="daily" and cache:
                # A timezone change can move a midnight without a database write.
                calendar = tuple(day_start(now,i) for i in range(PRIOR_DAYS+1))
                summary = DailySummary(db,scope,args,edges,calendar,cache.groups.get(view))
                filtered,grouped = len(summary.days),summary.total
                page,_ = page_bounds(filtered,page,size)
                rows = summary.page(page,size)
                cache.groups[view] = summary
            elif view in GROUPED:
                def groups():
                    summarize = not cache or ("total",window) not in cache.results
                    rows,count,raw = group_page(db,view,scope,args,page,size,sort,summarize)
                    if view=="performance":
                        model_details(db,start,end,rows,local=local_only)
                    return rows,count,raw
                if cache:
                    rows,filtered,grouped = cache.read((view,window,page,size,sort),groups)
                    rows = [r.copy() for r in rows]
                else:
                    rows,filtered,grouped = groups()
            if view=="export" or (legacy and params.get("analysis")=="1"):
                extra["analysis"] = report(db,start,end,local=not paired,summarize=view=="export")
                grouped = extra["analysis"].pop("total",None)
                extra["analysis"]["cycles"] = [dict(r) for r in db.execute(
                    "SELECT * FROM weekly_summary WHERE start<? AND end>? ORDER BY start DESC",(end,start))]
                extra["alerts"] = self.alerts
            if view=="choices":
                # The selector needs names, not an aggregate for each session.
                source = "local_batches" if local_only else "measured_events"
                def choices():
                    if detail_summary:
                        return detail_summary.choices(db,SUMMARY_ORDERS["at"])
                    rows = db.execute(f"SELECT session FROM {source} WHERE at>=? AND at<?"
                                      " GROUP BY session ORDER BY max(at) DESC,session",args)
                    return [r[0] for r in rows]
                keys = cache.read((view,window),choices) if cache else choices()
                sessions = [self.session_info(k) for k in keys]
                total = None
                filtered = len(sessions)
            else:
                if cache:
                    def totals():
                        # Project membership may change without a history write.
                        # Partial-minute prefixes are not keyed by membership.
                        if project:
                            return format_totals(db,scope,args,grouped or read_totals(db,scope,args))
                        raw = detail_summary.for_key(db,key) if detail_summary else grouped
                        return cache.totals(db,scope,args,edges,raw)
                    total = dict(cache.read(("total",window),totals))
                elif grouped is not None:
                    total = format_totals(db,scope,args,grouped)
                else:
                    total = dict(db.execute("SELECT "+PRICE_TOTAL+","+METRICS+scope,args).fetchone())
                if view not in GROUPED:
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
                    items = call_page(db,start,end,key,local_only,kind,page,size,filtered)
                keys = [key] if key else dict.fromkeys(item["key"] for item in items)
                sessions = [self.session_info(k) for k in keys]
                if "view" not in params:
                    # Older local clients also read model pairs from the default endpoint.
                    models = [dict(r) for r in db.execute(
                        "SELECT requested,reported,count(*) AS count,sum(tokens) AS tokens,"+PRICE_TOTAL+scope+
                        " GROUP BY requested,reported ORDER BY count DESC,requested,reported LIMIT ? OFFSET ?",
                        args+[size,(page-1)*size])]
            elif view in GROUPED:
                if view=="sessions":
                    sessions = [dict(r,**self.session_info(r["key"])) for r in rows]
                elif view=="projects":
                    extra["projects"] = [dict(r,name=project_names[r["key"]]) for r in rows]
                elif view=="models":
                    models = rows
                elif view=="performance":
                    extra.update(analysis=dict(models=rows),alerts=self.alerts,compared=self.compared)
                else:
                    if not cache:
                        day_details(rows)
                    extra["analysis"] = dict(days=rows)
                if cache and view in ("sessions","projects"):
                    # The main database is read-only. Publish the assignment
                    # and grouping together after all temporary writes succeed.
                    db.commit()
                    cache.groups[group] = summary
                    if view=="projects":
                        cache.groups["sessions"] = all_sessions
                    if membership is not None:
                        cache.membership = membership
            if convert:
                extra["quota"] = quota_view(db,quota_report,start,end,now,self.skipped,remote_gap,quota_cache,
                                            tariff=params.get("tariff"))
                extra["quota"].update(cycle_page(db,page,size))
        page,pages = page_bounds(filtered,page,size) if view=="calls" or view in GROUPED else (1,1)
        return dict(sessions=sessions,total=total,models=models,items=items,filtered=filtered,
                    page=page,pages=pages,start=start,end=end,synced=self.synced,
                    skipped=sum(t>=start for t in self.skipped),error=self.error,
                    progress=self.progress,ready=bool(self.synced or self.cached),
                    refreshing=not self.synced,**extra)
