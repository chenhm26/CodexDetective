"""Request summaries and daily counters for months and observed reset windows."""

import math

from pricing import NANO, prepare_prices


COUNTS = {
    "count":"count(*)", "remoteCount":"count(device)", "tokens":"coalesce(sum(tokens),0)",
    "timed":"count(batch)", "at":"max(at)", "peak":"round(max(batch),1)",
    **{kind:f"count(CASE WHEN category='{kind}' THEN 1 END)"
       for kind in ("matched","diff","missing","unknown")},
}
RAW = dict(COUNTS,priced="count(nano)",nano="coalesce(sum(nano),0)",rates="total(batch)")
METRICS = ",".join(f"{expr} AS {key}" for key,expr in COUNTS.items())+",round(avg(batch),1) AS avg"
TOTALS = ",".join(f"{expr} AS {key}" for key,expr in RAW.items())
# Window functions see all groups before paging. Sum integer prices and the
# original speed samples, never the displayed dollars or group averages.
ROLLUP = "".join(f",{'max' if key in ('peak','at') else 'sum'}({expr}) OVER () AS _{key}"
                 for key,expr in RAW.items())
GROUP_ROLLUP = ",".join(f"{'max' if key in ('peak','at') else 'sum'}({key}) AS {key}"
                        for key in RAW)


def near_half_step(avg, timed):
    # Adding partial sums can change the rounded digit near a half step.
    return abs(avg*10 % 1 - .5) <= timed*math.ulp(avg*10)


def project_totals(db, scope, args):
    """Each session belongs to one project. Add its raw counters only once."""
    db.execute(f"""INSERT INTO project_totals
        SELECT coalesce(p.project,'unknown'),{GROUP_ROLLUP},
               round(sum(rates)/sum(timed),1),
               CASE WHEN sum(priced)>0 THEN sum(nano)/1e9 END,count(*)
        FROM session_totals s LEFT JOIN session_projects p ON p.session=s.key
        GROUP BY coalesce(p.project,'unknown')""")
    speeds = db.execute("SELECT rates,timed FROM project_totals WHERE timed>1")
    if any(near_half_step(rates/timed,timed) for rates,timed in speeds):
        # Restore the original sample order for ties in a single grouped pass.
        rows = db.execute("SELECT round(avg(batch),1),coalesce(project,'unknown') AS key"+
                          scope+" GROUP BY key",args)
        db.executemany("UPDATE project_totals SET avg=? WHERE key=?",rows)
    return db.execute("SELECT count(*) FROM project_totals").fetchone()[0]


class GroupSummary:
    """One time window and one ordering per grouping, never per page."""
    def __init__(self, db, scope, args, edges, previous, *, membership=None,project=None,all_sessions=None):
        self.start,self.end = args[:2]
        self.edges = edges
        self.membership = membership
        self.project = project
        self.table = "project" if membership is not None else "session"
        if project:
            self.table = "selected"
        if (previous is None or previous.membership!=membership or previous.project!=project
                or not previous.matches(self.start,self.end,edges)):
            self.count,self.total = self.build(db,scope,args,all_sessions)
            self.order = None
        else:
            self.count,self.total = previous.count,previous.total
            self.order = previous.order

    def matches(self, start, end, edges):
        return (start,end)==(self.start,self.end) or self.edges==edges

    def before(self, changed):
        if changed<self.end:
            return None
        # A later append can replace an empty upper edge. Only the exact
        # pinned range remains proven until a reader observes the new edges.
        self.edges = None
        return self

    def build(self, db, scope, args, all_sessions):
        column = ",sessionCount" if self.table=="project" else ""
        db.execute(f"""CREATE TEMP TABLE IF NOT EXISTS {self.table}_totals(
            key TEXT PRIMARY KEY,{','.join(RAW)},avg,usd{column}) WITHOUT ROWID""")
        db.execute(f"DELETE FROM {self.table}_totals")
        if self.table=="project":
            return project_totals(db,scope,args),all_sessions.total
        if self.project and all_sessions and all_sessions.matches(self.start,self.end,self.edges):
            # Copy unrounded counters, never displayed averages or dollars.
            if self.project=="unknown":
                db.execute("""INSERT INTO selected_totals SELECT * FROM session_totals
                    WHERE key NOT IN (SELECT session FROM session_projects)""")
            else:
                db.execute("""INSERT INTO selected_totals SELECT * FROM session_totals
                    WHERE key IN (SELECT session FROM session_projects WHERE project=?)""",(self.project,))
        else:
            db.execute(f"""INSERT INTO {self.table}_totals
                SELECT session,{TOTALS},round(avg(batch),1),sum(nano)/1e9
                {scope} GROUP BY session""",args)
        row = dict(db.execute(f"SELECT count(*) AS groups_found,{GROUP_ROLLUP} FROM {self.table}_totals").fetchone())
        count = row.pop("groups_found")
        return count,row if count else None

    def for_key(self, db, key):
        if not key:
            return self.total
        row = db.execute(f"SELECT {','.join(RAW)} FROM session_totals WHERE key=?",(key,)).fetchone()
        return dict(row) if row else None

    def choices(self, db, latest):
        # The selector always lists the most recent sessions first.
        if self.order==latest:
            rows = db.execute("SELECT key FROM session_order ORDER BY rowid")
        else:
            rows = db.execute("SELECT key FROM session_totals ORDER BY "+latest)
        return [r[0] for r in rows]

    def page(self, db, page, size, order):
        if self.order!=order:
            # The implicit rowids restart at 1 after DELETE. Sorting only the
            # keys lets later pages seek directly to their first position.
            db.execute(f"CREATE TEMP TABLE IF NOT EXISTS {self.table}_order(key TEXT NOT NULL)")
            db.execute(f"DELETE FROM {self.table}_order")
            db.execute(f"INSERT INTO {self.table}_order SELECT key FROM {self.table}_totals ORDER BY "+order)
            self.order = order
        start = (page-1)*size
        extra = ",sessionCount" if self.table=="project" else ""
        rows = db.execute(f"""SELECT key,{','.join(COUNTS)},priced,avg,usd{extra}
            FROM {self.table}_order o JOIN {self.table}_totals USING(key)
            WHERE o.rowid>? AND o.rowid<=? ORDER BY o.rowid""",(start,start+size))
        return [dict(row) for row in rows]


def take_totals(rows):
    """Keep the period totals once and remove private fields from every row."""
    if not rows or "_count" not in rows[0]:
        return None
    result = {key:rows[0]["_"+key] for key in RAW}
    for row in rows:
        for key in RAW:
            del row["_"+key]
    return result


def read_totals(db, scope, args):
    return dict(db.execute("SELECT "+TOTALS+scope,args).fetchone())


def combine_totals(left, right):
    if not left or not left["count"]:
        return right
    if not right["count"]:
        return left
    result = {k:left[k]+right[k] for k in ("priced","nano","count","remoteCount","tokens",
              "timed","rates","matched","diff","missing","unknown")}
    result["at"] = max(left["at"],right["at"])
    result["peak"] = max((v for v in (left["peak"],right["peak"]) if v is not None),default=None)
    return result


def format_totals(db, scope, args, saved):
    total = saved.copy()
    rates = total.pop("rates")
    nano = total.pop("nano")
    total["usd"] = nano/NANO if total["priced"] else None
    total["avg"] = None
    if total["timed"]:
        avg = rates/total["timed"]
        if near_half_step(avg,total["timed"]):
            total["avg"] = db.execute("SELECT round(avg(batch),1)"+scope,args).fetchone()[0]
        else:
            total["avg"] = db.execute("SELECT round(?,1)",(avg,)).fetchone()[0]
    return total


# count, output, accounted, input, cached, writes, priced, nano USD, credit units
EMPTY = (0,0,0,None,None,None,0,None,None)


def combine(rows):
    """Like SQL SUM, retain NULL for a field that was never reported."""
    result = list(EMPTY)
    for row in rows:
        for i,value in enumerate(row):
            if value is not None:
                result[i] = (result[i] or 0) + value
    return tuple(result)


def read_days(db, lower, upper):
    if lower>=upper:
        return {}
    prepare_prices(db)
    rows = db.execute("""SELECT date(CAST(at AS INTEGER),'unixepoch','localtime') AS day,
        count(*),sum(tokens),count(inputs),sum(inputs),sum(cached),sum(writes),
        count(nano),sum(nano),sum(credit_units)
        FROM priced_batches WHERE at>=? AND at<? GROUP BY day""",(lower,upper))
    return {r[0]:r[1:] for r in rows}


class UsageTotals:
    """Keep only the already counted prefix of each active period, in memory."""
    def __init__(self):
        self.ranges = {}

    def before(self, changed, since):
        # Do not mutate the previous snapshot until the new totals commit.
        result = UsageTotals()
        result.ranges = {start:entry for start,entry in self.ranges.items()
                         if start>=since and entry[0]<=changed}
        return result

    def days(self, db, start, end):
        lower, saved = self.ranges.get(start,(start,{}))
        if lower>end:
            # An early reset can shorten a previously observed week.
            lower,saved = start,{}
        days = saved.copy()
        for day,values in read_days(db,lower,end).items():
            days[day] = combine((saved[day],values)) if day in saved else values
        self.ranges[start] = end,days
        return days
