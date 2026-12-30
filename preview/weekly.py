"""Retain only per-window counters once the underlying history has aged out."""
import sqlite3

from preview.quota import RESET_SKEW
from preview.usage_totals import combine
from pricing import NANO


SCHEMA = """
CREATE TABLE IF NOT EXISTS weekly_usage(
    start REAL PRIMARY KEY, end REAL NOT NULL, reset REAL NOT NULL,
    last REAL NOT NULL, early INTEGER NOT NULL, partial INTEGER NOT NULL,
    count INTEGER NOT NULL, tokens INTEGER NOT NULL, accounted INTEGER NOT NULL,
    inputs INTEGER, cached INTEGER, writes INTEGER, priced INTEGER NOT NULL, usd REAL
);
CREATE TABLE IF NOT EXISTS weekly_days(start REAL PRIMARY KEY, usageDays INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS weekly_unused(
    start REAL PRIMARY KEY, end REAL NOT NULL, remainingReportedAt REAL NOT NULL,
    remainingAtReset REAL NOT NULL CHECK(remainingAtReset BETWEEN 0 AND 100)
);
CREATE VIEW IF NOT EXISTS weekly_summary AS
    SELECT * FROM weekly_usage LEFT JOIN weekly_unused USING(start,end);
"""


def saved_boundaries(cycles, existing):
    """A CLI observation is memory-only. Replay may first see a rounded log deadline."""
    starts = {c["start"] for c in cycles}
    missing = [r for start,r in existing.items() if start not in starts]
    align = {}
    for cycle in cycles:
        if cycle["start"] in existing or cycle["partial"]:
            continue
        for row in missing:
            if (abs(row["start"]-cycle["start"])<=RESET_SKEW
                    and abs(row["reset"]-cycle["reset"])<=RESET_SKEW):
                align[cycle["start"]] = row["start"]
                align[cycle["reset"]] = row["reset"]
                break
    return align


def save_unused(db, start, end, reading, saved):
    if not reading or reading[0] < start:
        return
    at,used = reading
    remaining = round(100-used,6)
    if saved and saved["end"]==end and saved["remainingReportedAt"] is not None:
        # A newer account check may not be present in the logs after a restart.
        previous = saved["remainingReportedAt"]
        if previous>at or (previous==at and saved["remainingAtReset"]==remaining):
            return
    db.execute("INSERT OR REPLACE INTO weekly_unused VALUES(?,?,?,?)",(start,end,at,remaining))


def refresh_cycles(db, cycles, since, now, changed, skipped, totals, weekly_before):
    """Recompute changed windows, never replace a saved week with a clipped tail."""
    db.row_factory = sqlite3.Row
    existing = {r["start"]:r for r in db.execute("SELECT * FROM weekly_summary WHERE end>?",(since,))}
    align = saved_boundaries(cycles,existing)
    for cycle in cycles:
        start,end,reset = (align.get(cycle[k],cycle[k]) for k in ("start","end","reset"))
        if end <= since:
            continue
        saved = existing.get(start)
        early = cycle["early"]
        if saved and saved["early"] and saved["end"]<=end:
            # Waiting for the first new-period log after a restart. Never reopen a closed week.
            end = saved["end"]
            early = True
        if saved is None and start < since:
            # The first retained observation can differ by a few countdown
            # seconds from the original one, or follow a prior account change.
            if any(abs(r["reset"]-cycle["reset"]) <= RESET_SKEW and r["end"]>start
                   for r in existing.values()):
                continue
        if saved and start < since and saved["end"] != end:
            continue
        # A week can expire without a new batch. Account or plan changes only split usage.
        if end <= now and (early or end == reset):
            save_unused(db,start,end,weekly_before(cycle,end),saved)
        if saved and (start < since or (saved["last"] == cycle["last"] and
                       saved["end"] == end and changed >= end)):
            continue
        days = totals.days(db,start,min(end,now+.001))
        count,tokens,accounted,inputs,cached,writes,priced,nano,_ = combine(days.values())
        usd = nano/NANO if nano is not None else None
        partial = cycle["partial"] or start < since or any(start<=t<end for t in skipped)
        db.execute("""INSERT OR REPLACE INTO weekly_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (start,end,reset,cycle["last"],early,partial,count,
                    tokens,accounted,inputs,cached,writes,priced,usd))
        db.execute("INSERT OR REPLACE INTO weekly_days VALUES(?,?)",(start,len(days)))


def cycle_page(db, page, size):
    count = db.execute("SELECT count(*) FROM weekly_usage").fetchone()[0]
    pages = max(1,(count+size-1)//size)
    page = min(page,pages)
    rows = db.execute("SELECT * FROM weekly_summary LEFT JOIN weekly_days USING(start) ORDER BY start DESC LIMIT ? OFFSET ?",
                      (size,(page-1)*size))
    return dict(cycles=[dict(r) for r in rows],cycleCount=count,cyclePage=page,cyclePages=pages)
