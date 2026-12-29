"""Retain only per-window counters once the underlying history has aged out."""
import sqlite3

from preview.quota import RESET_SKEW
from pricing import PRICE_TOTAL, prepare_prices


SCHEMA = """
CREATE TABLE IF NOT EXISTS weekly_usage(
    start REAL PRIMARY KEY, end REAL NOT NULL, reset REAL NOT NULL,
    last REAL NOT NULL, early INTEGER NOT NULL, partial INTEGER NOT NULL,
    count INTEGER NOT NULL, tokens INTEGER NOT NULL, accounted INTEGER NOT NULL,
    inputs INTEGER, cached INTEGER, writes INTEGER, priced INTEGER NOT NULL, usd REAL
);
CREATE TABLE IF NOT EXISTS weekly_days(start REAL PRIMARY KEY, usageDays INTEGER NOT NULL);
"""


def refresh_cycles(db, cycles, since, now, changed, skipped):
    """Recompute changed windows, never replace a saved week with a clipped tail."""
    db.row_factory = sqlite3.Row
    existing = {r["start"]:r for r in db.execute("SELECT * FROM weekly_usage WHERE end>?",(since,))}
    prepared = False
    for cycle in cycles:
        start,end = cycle["start"],cycle["end"]
        if end <= since:
            continue
        saved = existing.get(start)
        if saved is None and start < since:
            # The first retained observation can differ by a few countdown
            # seconds from the original one, or follow a prior account change.
            if any(abs(r["reset"]-cycle["reset"]) <= RESET_SKEW and r["end"]>start
                   for r in existing.values()):
                continue
        if saved and (start < since or (saved["last"] == cycle["last"] and
                       saved["end"] == end and changed >= end)):
            continue
        if not prepared:
            prepare_prices(db)
            prepared = True
        sums = db.execute(f"""SELECT count(DISTINCT date(at,'unixepoch','localtime')),
            count(*),coalesce(sum(tokens),0),count(inputs),
            sum(inputs),sum(cached),sum(writes),{PRICE_TOTAL}
            FROM priced_batches WHERE at>=? AND at<?""",(start,min(end,now+.001))).fetchone()
        partial = cycle["partial"] or start < since or any(start<=t<end for t in skipped)
        db.execute("""INSERT OR REPLACE INTO weekly_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (start,end,cycle["reset"],cycle["last"],cycle["early"],partial,*sums[1:]))
        db.execute("INSERT OR REPLACE INTO weekly_days VALUES(?,?)",(start,sums[0]))


def cycle_page(db, page, size):
    count = db.execute("SELECT count(*) FROM weekly_usage").fetchone()[0]
    pages = max(1,(count+size-1)//size)
    page = min(page,pages)
    rows = db.execute("SELECT * FROM weekly_usage LEFT JOIN weekly_days USING(start) ORDER BY start DESC LIMIT ? OFFSET ?",
                      (size,(page-1)*size))
    return dict(cycles=[dict(r) for r in rows],cycleCount=count,cyclePage=page,cyclePages=pages)
