"""Local subscription periods. Keep daily counters after detailed history expires."""
import calendar
import math
import sqlite3
from contextlib import closing
from datetime import date, datetime

from preview.weekly import cycle_page
from preview.quota import accounting_row, usage_report
from pricing import prepare_prices


SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_days(
    day TEXT PRIMARY KEY, count INTEGER NOT NULL, tokens INTEGER NOT NULL,
    accounted INTEGER NOT NULL, inputs INTEGER, cached INTEGER, writes INTEGER,
    priced INTEGER NOT NULL, nano INTEGER, credit_units INTEGER, partial INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS subscription_preferences(
    id INTEGER PRIMARY KEY CHECK(id=1), anchor INTEGER NOT NULL CHECK(anchor BETWEEN 1 AND 31)
);
"""


def month_bounds(day, anchor):
    """Clamp each boundary independently, so February never shifts March."""
    def boundary(offset):
        year,month = divmod(day.year*12 + day.month-1 + offset,12)
        return date(year,month+1,min(anchor,calendar.monthrange(year,month+1)[1]))
    return (boundary(-1),boundary(0)) if day < boundary(0) else (boundary(0),boundary(1))


def archive_days(db, lower, upper, skipped, *, retiring=False):
    """Replace whole local days by key. Never add a weekly total to a daily one."""
    if lower>=upper or not db.execute(
            "SELECT 1 FROM measured_batches WHERE at>=? AND at<? LIMIT 1",(lower,upper)).fetchone():
        return
    prepare_prices(db)
    gaps = {datetime.fromtimestamp(t).date().isoformat() for t in skipped if lower <= t < upper}
    rows = db.execute("""SELECT date(CAST(at AS INTEGER),'unixepoch','localtime') AS day,
        count(*),sum(tokens),count(inputs),sum(inputs),sum(cached),sum(writes),
        count(nano),sum(nano),sum(credit_units)
        FROM priced_batches WHERE at>=? AND at<? GROUP BY day""",(lower,upper)).fetchall()
    mode = "IGNORE" if retiring else "REPLACE"
    db.executemany(f"INSERT OR {mode} INTO usage_days VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   [(*row,row[0] in gaps) for row in rows])


def refresh_days(db, since, now, changed, skipped, first):
    if not first and not math.isfinite(changed):
        return
    lower = since
    if not first and changed>since:
        midnight = datetime.fromtimestamp(changed).replace(hour=0,minute=0,second=0,microsecond=0)
        if midnight > datetime.fromtimestamp(since):
            lower = midnight.timestamp()
    # A late primary batch can replace the only notification on another day.
    # Rebuild just the mutable dates, keeping archived days beyond retention.
    db.execute("DELETE FROM usage_days WHERE day BETWEEN ? AND ?",
               (datetime.fromtimestamp(lower).date().isoformat(),datetime.fromtimestamp(now).date().isoformat()))
    archive_days(db,lower,now+.001,skipped)


def backfill(db, calls, lower, upper):
    """Deduplicate older local counters in memory. Persist anonymous day sums only."""
    excluded = {r[0] for r in db.execute("SELECT session FROM remote_sessions")}
    with closing(sqlite3.connect(":memory:")) as scratch:
        scratch.executescript(SCHEMA+"""
            CREATE TABLE local_batches(uid TEXT PRIMARY KEY, at REAL, requested TEXT, tokens INTEGER);
            CREATE TABLE accounting(uid TEXT PRIMARY KEY, inputs INTEGER, cached INTEGER, writes INTEGER);
            CREATE VIEW measured_batches AS SELECT * FROM local_batches LEFT JOIN accounting USING(uid);
        """)
        for key,uid,c in calls:
            if lower<=c.at<upper and key not in excluded:
                scratch.execute("INSERT OR IGNORE INTO local_batches VALUES(?,?,?,?)",
                                (uid,c.at,c.requested,c.output))
                counts=accounting_row(uid,c)
                if counts:
                    scratch.execute("INSERT OR IGNORE INTO accounting VALUES(?,?,?,?)",counts)
        archive_days(scratch,lower,upper,[])
        with db:
            db.executemany("INSERT OR IGNORE INTO usage_days VALUES(?,?,?,?,?,?,?,?,?,?,1)",
                           scratch.execute("SELECT day,count,tokens,accounted,inputs,cached,writes,"
                                           "priced,nano,credit_units FROM usage_days"))


def get_anchor(db, requested):
    saved = db.execute("SELECT anchor FROM subscription_preferences WHERE id=1").fetchone()
    anchor = int(requested) if requested is not None else saved[0] if saved else 1
    if not 1<=anchor<=31:
        raise ValueError("invalid billing anchor")
    return anchor


def aggregate_months(db, today, anchor, page, size, export):
    def starts(day):
        return month_bounds(date.fromisoformat(day),anchor)[0].isoformat()
    db.create_function("month_start",1,starts,deterministic=True)
    current,until = month_bounds(today,anchor)
    start = current.isoformat()
    fields = """sum(count) AS count,sum(tokens) AS tokens,sum(accounted) AS accounted,
        sum(inputs) AS inputs,sum(cached) AS cached,sum(writes) AS writes,
        sum(priced) AS priced,sum(nano)/1e9 AS usd,sum(credit_units)/1e8 AS credits,
        max(partial) AS partial,min(day) AS first,max(day) AS last"""
    query = "SELECT month_start(day) AS start,"+fields+" FROM usage_days WHERE day<=? GROUP BY 1"
    data = db.execute("SELECT count(*),min(start) FROM ("+query+")",
                      (today.isoformat(),)).fetchone()
    count = data[0]
    pages = max(1,math.ceil(count/size))
    page = min(page,pages)
    rows = db.execute(query+" ORDER BY start DESC LIMIT ? OFFSET ?",
                      (today.isoformat(),-1 if export else size,0 if export else (page-1)*size))
    def decorate(r):
        row = dict(r)
        _,end = month_bounds(date.fromisoformat(row["start"]),anchor)
        row["end"] = end.isoformat()
        row["active"] = row["start"]==start
        row["partial"] = bool(row["partial"] or (row["start"]==data[1] and row["first"]>row["start"]))
        return row
    items = [decorate(r) for r in rows]
    days = [dict(r) for r in db.execute("""SELECT day,count,inputs,tokens,priced,accounted,
        nano/1e9 AS usd FROM usage_days WHERE day>=? AND day<=? ORDER BY day""",
        (start,today.isoformat()))]
    if days:
        active = decorate(db.execute("SELECT ? AS start,"+fields+
                          " FROM usage_days WHERE day>=? AND day<=?",(start,start,today.isoformat())).fetchone())
    else:
        active = dict(start=start,end=until.isoformat(),active=True,count=0,accounted=0,
                      tokens=0,inputs=None,cached=None,writes=None,priced=0,usd=None,credits=None)
    return dict(anchor=anchor,current=active,days=days,items=items,filtered=count,page=page,pages=pages)


def period_view(db, params, page, size, now, report, skipped=(), remote_gap=0):
    view = params["view"]
    export = view.endswith("_export")
    if view.startswith("months"):
        result = aggregate_months(db,datetime.fromtimestamp(now).date(),
                                  get_anchor(db,params.get("anchor")),page,size,export)
    else:
        weekly = cycle_page(db,1 if export else page,2**31 if export else size)
        result = dict(items=weekly["cycles"],filtered=weekly["cycleCount"],
                      page=weekly["cyclePage"],pages=weekly["cyclePages"])
    result.update(report=usage_report(db,report,now,skipped,remote_gap),now=now)
    return result
