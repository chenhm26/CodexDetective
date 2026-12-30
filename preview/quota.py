"""Read only the Codex usage meter and token counters. No account identifiers."""
from bisect import bisect_left
import math
import re

from pricing import BOOK, LIMIT, priced_rows, valid_counts


def accounting_row(uid, call):
    if not valid_counts(call):
        return None
    return uid, call.inputs, call.cached, call.writes


def prepare_quota(db):
    """Create the account filter once. Each query rolls back its own rows."""
    db.execute("CREATE TEMP TABLE quota_owners(session TEXT PRIMARY KEY, matched INTEGER) WITHOUT ROWID")
    eligible = "coalesce(o.matched,CASE WHEN b.device IS NULL THEN 1 END) AS eligible"
    db.execute(f"""CREATE TEMP VIEW quota_events AS
        SELECT b.*,{eligible} FROM measured_events b LEFT JOIN quota_owners o USING(session)""")
    db.execute(f"""CREATE TEMP VIEW quota_usage AS
        SELECT b.*,{eligible},
               b.inputs IS NOT NULL AND b.cached IS NOT NULL AND b.writes IS NOT NULL AS accounted
        FROM measured_batches b LEFT JOIN quota_owners o USING(session)""")
    db.execute("CREATE TEMP VIEW quota_rows AS "+priced_rows("quota_usage"))


def unfiltered_local(db, start, end):
    """Check the actual meter interval, which can extend past the selected period."""
    return db.execute("""SELECT NOT EXISTS (SELECT 1 FROM quota_owners)
        AND NOT EXISTS (SELECT 1 FROM remote_sessions)
        AND NOT EXISTS (SELECT 1 FROM paired_batches WHERE at>=? AND at<?)""",
        (start,end)).fetchone()[0]


# Only valid after checking unfiltered_local on the same read snapshot.
LOCAL_USAGE = """(SELECT b.at,b.requested,b.tokens,a.inputs,a.cached,a.writes,
    NULL AS device,1 AS eligible,
    a.inputs IS NOT NULL AND a.cached IS NOT NULL AND a.writes IS NOT NULL AS accounted
    FROM batches b LEFT JOIN accounting a USING(uid))"""


class Sample:
    def __init__(self):
        self.total = self.remote = self.accounted_remote = self.unknown = 0
        self.models = {}

    def add(self, row, edition=None):
        if row["eligible"] is None:
            self.unknown += row["count"]
            return
        if not row["eligible"]:
            return
        self.total += row["count"]
        self.remote += row["remote"]
        if not row["accounted"]:
            return
        self.accounted_remote += row["remote"]
        self.add_model(row, edition)

    def add_model(self, row, edition=None):
        key = row["model"], row["long"]
        group = dict(model=key[0], long=key[1])
        if edition is not None:
            key += (edition, row["floor"])
            group.update(edition=edition or None, floor=row["floor"])
        group = self.models.setdefault(key, group)
        for field in ("count","inputs","cached","writes","output"):
            group[field] = group.get(field,0)+row[field]

    def include(self, other):
        self.total += other.total
        self.remote += other.remote
        self.accounted_remote += other.accounted_remote
        self.unknown += other.unknown
        for row in other.models.values():
            self.add_model(row, (row["edition"] or "") if "edition" in row else None)

    def groups(self):
        return [self.models[k] for k in sorted(self.models)]


class QuotaCache:
    """Only the last set of meter intervals, never an account identifier."""
    def __init__(self):
        self.samples = {}
        self.versioned = False
        self.counts = {}

    def advance(self, changed):
        self.samples = {a:r for a,r in self.samples.items() if r[0]<=changed}
        self.counts = {a:r for a,r in self.counts.items() if r[0]<=changed}


def sample_ranges(db, ranges, cache=None, *, versioned=False):
    # Split at actual window boundaries. A batch may contribute to the
    # selected period and both meters, but is read and grouped only once.
    results = {span:Sample() for span in ranges}
    points = {point for span in results for point in span}
    columns = grouping = ""
    if versioned:
        # Split before grouping. Threshold crossings cannot be reconstructed from a
        # model's total input. A bucket's lower bound works for every saved edition.
        low, high = min(points), max(points)
        points.update(e["start"] for e in BOOK.editions if low < e["start"] < high)
        tiers = " ".join(f"WHEN inputs>{n} THEN {n+1}" for n in reversed(BOOK.floors))
        columns = f", CASE {tiers} ELSE 0 END AS floor"
        grouping = ",floor"
    if cache:
        if cache.versioned != versioned:
            cache.samples.clear()
            cache.versioned = versioned
        start,end = ranges[0]
        # Keep the selected period's moving lower edge out of stable intervals.
        anchor = math.ceil(start/60)*60
        if start<anchor<end:
            points.add(anchor)
    edges = sorted(points)
    updated = {}
    for a,b in zip(edges,edges[1:]):
        targets = [s for (lo,hi),s in results.items() if lo<=a and b<=hi]
        if not targets:
            continue
        lower,part = a,Sample()
        if cache and a in cache.samples:
            upper,previous = cache.samples[a]
            if upper<=b:
                part.include(previous)
                lower = upper
        if lower<b:
            source = LOCAL_USAGE if unfiltered_local(db,lower,b) else "quota_usage"
            rows = db.execute(f"""SELECT eligible,accounted,requested AS model,inputs>{LIMIT} AS long,
                count(*) AS count,count(device) AS remote,sum(inputs) AS inputs,
                sum(cached) AS cached,sum(writes) AS writes,sum(tokens) AS output{columns}
                FROM {source} WHERE at>=? AND at<?
                GROUP BY eligible,accounted,requested,inputs>{LIMIT}{grouping}""",(lower,b))
            edition = (BOOK.at(a) or {}).get("id", "") if versioned else None
            for row in rows:
                part.add(row, edition)
        for target in targets:
            target.include(part)
        if cache and len(part.models)<=128:
            updated[a] = b,part
    if cache:
        cache.samples = updated
    return results


def window(raw):
    if not isinstance(raw, dict):
        return None
    used, minutes, reset = (raw.get(k) for k in ("used_percent","window_minutes","resets_at"))
    if type(used) not in (float,int) or not 0 <= used <= 100:
        return None
    if type(minutes) is not int or not 0 < minutes <= 525600:
        return None
    if type(reset) is not int or not 0 < reset < 10**11:
        return None
    return dict(used=used, minutes=minutes, reset=reset)


def monthly_limit(raw):
    """Codex individual spend control, independent of the shared weekly meter."""
    if not isinstance(raw,dict):
        return None
    unit = raw.get("unit","credit")
    reset = raw.get("resets_at")
    remaining = raw.get("remaining_percent")
    used = raw.get("used")
    limit = raw.get("limit")
    amount = r"\d{1,16}(?:\.\d+)?"
    if (unit not in ("credit","usd") or type(reset) is not int or not 0<reset<10**11
            or not re.fullmatch(amount,str(used))):
        return None
    if limit == "unlimited":
        return dict(unit=unit,limit=None,used=float(used),remaining=None,reset=reset,unlimited=True)
    if (type(remaining) not in (float,int) or not 0<=remaining<=100
            or not re.fullmatch(amount,str(limit))):
        return None
    return dict(unit=unit,limit=float(limit),used=float(used),remaining=remaining,reset=reset)


def snapshot(at, raw):
    if not isinstance(raw,dict) or raw.get("limit_id") not in ("codex",None):
        return None
    plan = raw.get("plan_type")
    if not isinstance(plan,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",plan):
        plan = None
    wallets = raw.get("credits")
    credits = wallets if isinstance(wallets,dict) else {}
    unlimited = credits.get("unlimited") is True
    balance = credits.get("balance")
    if not re.fullmatch(r"\d{1,16}(?:\.\d+)?",str(balance)) or unlimited:
        balance = None
    else:
        balance = float(balance)
    windows = [window(raw.get(k)) for k in ("primary","secondary")]
    monthly = monthly_limit(raw.get("individual_limit"))
    if not (any(windows) or plan or credits or monthly):
        return None
    return dict(at=at, plan=plan, balance=balance, unlimited=unlimited,monthly=monthly,
                windows=[w for w in windows if w])


WEEK_MINUTES = 10080
WEEK_SECONDS = WEEK_MINUTES * 60
RESET_SKEW = 10  # Seconds of countdown rounding seen in concurrent replies.


def weekly_window(item):
    return next((w for w in item["windows"] if w["minutes"] == WEEK_MINUTES), None)


def weekly_cycles(observations, ordered=None):
    """Observed weekly windows only. A restored week replaces its old deadline."""
    cycles = []
    active = identity = None
    boundary = 0
    if ordered is None:
        ordered = sorted(observations)
    for at in ordered:
        item = observations[at]
        owner = (item.get("scope"), item["plan"])
        if identity is not None and owner != identity:
            if active and at < active["end"]:
                active.update(end=at, partial=True)
            active = None
            boundary = at
        identity = owner
        week = weekly_window(item)
        if not week or week["reset"] <= at:
            continue
        reset = week["reset"]
        if active:
            shift = reset - active["reset"]
            if shift < -RESET_SKEW:
                # A request from the previous period completed after the reset.
                continue
            if shift <= RESET_SKEW:
                active.update(last=at, used=week["used"])
                continue
        expected = max(0, reset - WEEK_SECONDS)
        start = max(boundary, min(at, expected))
        if active:
            if start <= active["start"]:
                start = at
            if abs(start-active["end"]) <= RESET_SKEW:
                start = active["end"]
            elif start < active["end"]:
                active.update(end=start, early=True)
        active = dict(start=start, end=reset, reset=reset, first=at, last=at,
                      used=week["used"], early=False, partial=boundary>expected,
                      renewed=active is not None)
        cycles.append(active)
    return cycles


def current_report(observations, cycles=None):
    """Measure between observed percentage changes, excluding partial edge steps."""
    if not observations:
        return None
    ordered = sorted(observations, reverse=True)
    latest = observations[ordered[0]]
    # A first observation on a different account begins a fresh sample. Only
    # timestamps and a boolean cross the UI boundary, never the identity hash.
    cut = next((i for i,at in enumerate(ordered)
                if observations[at].get("scope")!=latest.get("scope")),None)
    if cut is not None:
        ordered = ordered[:cut]
    if cycles is None:
        cycles = weekly_cycles(observations)
    windows = []
    for w in latest["windows"]:
        weekly = w["minutes"] == WEEK_MINUTES
        lower = w["reset"]-w["minutes"]*60
        if weekly and cycles and cycles[-1]["last"] >= ordered[-1]:
            cycle = cycles[-1]
            lower = cycle["first"]
            w = dict(w, reset=cycle["reset"], used=cycle["used"])
        points = []
        for at in ordered:
            old = observations[at]
            if BOOK.credit_start is not None and at < BOOK.credit_start:
                break
            if old["plan"] != latest["plan"] or at < lower:
                break
            prev = next((v for v in old["windows"] if v["minutes"] == w["minutes"]),None)
            if weekly and (not prev or prev["reset"] < w["reset"]-RESET_SKEW):
                continue
            if not prev or abs(prev["reset"] - w["reset"]) > (RESET_SKEW if weekly else 2):
                break
            points.append((at,prev["used"]))
        changes = []
        points.reverse()
        for i,(at,level) in enumerate(points):
            if changes and level == changes[-1][1]:
                continue
            if changes and level < changes[-1][1]:
                # A single old reply can arrive long after the previous change.
                # Require the next reading to confirm recovery on this same meter.
                if i+1<len(points) and points[i+1][0]-at<=90 and points[i+1][1]==changes[-1][1]:
                    continue
                # A concurrent request can briefly report the preceding percentage.
                if changes[-1][1]-level <= 1 and at-changes[-1][0] <= 90:
                    continue
                changes.clear()
            changes.append((at,level))
        first = last = None
        delta = 0
        if len(changes) >= 3 and changes[-1][1] == w["used"]:
            first, first_level = changes[1]
            last, last_level = changes[-1]
            delta = round(last_level-first_level,6)
        windows.append(dict(w, start=first, end=last, delta=delta))
    report = dict({k:v for k,v in latest.items() if k!="scope"},windows=windows,
                  identified=bool(latest.get("scope")),since=ordered[-1] if cut else None)
    if (report["identified"] and cycles and cycles[-1]["renewed"]
            and any(w["minutes"]==WEEK_MINUTES and w["reset"]==cycles[-1]["reset"] for w in windows)):
        # The boundary can precede the first local confirmation by hours.
        # Use the latter for one-shot feedback and the former for forecasts.
        report["weekConfirmedAt"] = cycles[-1]["first"]
        if cycles[-2]["early"]:
            report["earlyAt"] = cycles[-1]["start"]
    return report


class MeterHistory:
    """Advance a repeated observation without changing any percentage boundary."""
    def __init__(self):
        self.observations = {}
        self.ordered = []
        self.cycles = []
        self.report = None
        self.since = None
        self.dirty = True

    def add(self, item):
        at = item["at"]
        previous = self.report
        if not self.dirty and previous and at>previous["at"]:
            last = self.observations[previous["at"]]
            if dict(last,at=at)==item and self.repeat(last,at):
                # Keep the old samples for an out-of-order correction. Equal
                # samples can share the immutable window and billing details.
                self.observations[at] = dict(last,at=at)
                self.ordered.append(at)
                self.report = dict(previous,at=at)
                return
        self.observations[at] = item
        self.dirty = True

    def repeat(self, last, at):
        if any(w["reset"]<=at for w in last["windows"]):
            return False
        if any(w["minutes"]==WEEK_MINUTES for w in last["windows"]):
            # A delayed former week needs the regular classification again.
            if not self.cycles or self.cycles[-1]["last"]!=last["at"]:
                return False
            self.cycles = [*self.cycles[:-1],dict(self.cycles[-1],last=at)]
        return True

    def refresh(self, since, now):
        if self.dirty or self.since!=since or (self.report and self.report["at"]>now+60):
            self.observations = {at:r for at,r in self.observations.items() if since<=at<=now+60}
            self.ordered = sorted(self.observations)
            self.cycles = weekly_cycles(self.observations,self.ordered)
            self.report = current_report(self.observations,self.cycles)
            self.since = since
            self.dirty = False
        return self.cycles,self.report

    def weekly_before(self, cycle, end):
        """An old reply can land between the actual reset and its first confirmation."""
        if cycle["last"] < end:
            return cycle["last"],cycle["used"]
        for i in range(bisect_left(self.ordered,end)-1,-1,-1):
            at = self.ordered[i]
            if at < cycle["first"]:
                break
            week = weekly_window(self.observations[at])
            if week and at < week["reset"] and abs(week["reset"]-cycle["reset"])<=RESET_SKEW:
                return at,week["used"]
        return None


def sample_span(w, now):
    if now>=w["reset"] or w.get("delta",0)<=0 or w.get("start") is None:
        return None
    # A usage event precedes the percentage update. Match (start, end].
    return math.nextafter(w["start"],math.inf),math.nextafter(w["end"],math.inf)


def meter_counts(db, a, b, cache):
    lower,counts = a,(0,0,0)
    if cache and a in cache.counts:
        upper,previous = cache.counts[a]
        if upper<=b:
            lower,counts = upper,previous
    if lower<b:
        if unfiltered_local(db,lower,b):
            sql = "SELECT count(*),0,0 FROM batches WHERE at>=? AND at<?"
        else:
            sql = """SELECT count(*) FILTER(WHERE eligible),
                count(device) FILTER(WHERE eligible),count(*) FILTER(WHERE eligible IS NULL)
                FROM quota_events WHERE at>=? AND at<?"""
        added = db.execute(sql,(lower,b)).fetchone()
        counts = tuple(x+y for x,y in zip(counts,added))
    return counts


def usage_report(db, report, now, skipped, remote_gap, *, samples=None, cache=None):
    if report is None:
        return None
    windows = []
    updated = {}
    for w in report["windows"]:
        info = dict(w, expired=now >= w["reset"], total=0, remoteCount=0, incomplete=False)
        if samples is not None:
            info["sample"] = []
        span = sample_span(w,now)
        if span:
            a,b = span
            if samples is not None:
                sample = samples[span]
                info["sample"] = sample.groups()
                total,remote,unknown = sample.total,sample.remote,sample.unknown
            else:
                total,remote,unknown = meter_counts(db,a,b,cache)
            updated[a] = b,(total,remote,unknown)
            missing = bool(unknown) or remote_gap>=a
            info.update(total=total,remoteCount=remote,remoteIncomplete=missing,
                        incomplete=missing or any(t>=a for t in skipped))
        windows.append(info)
    if cache:
        cache.counts = updated
    return dict(report,windows=windows)


def quota_view(db, report, start, end, now, skipped, remote_gap, cache=None, *, tariff=None):
    after = report.get("since") if report else None
    start = max(start,after or 0)
    spans = [(start,end)]
    if report:
        spans.extend(span for w in report["windows"] if (span:=sample_span(w,now)))
    versioned = tariff == BOOK.editions[-1]["id"]
    samples = sample_ranges(db,spans,cache,versioned=versioned)
    period = samples[start,end]
    details = {}
    if tariff is not None:
        details["tariff"] = tariff if versioned else "mismatch"
        details["creditStart"] = BOOK.credit_start
    return dict(**details, period=period.groups(),remoteCount=period.accounted_remote,unverified=period.unknown,
                remoteIncomplete=remote_gap>0 and remote_gap>=start,
                report=usage_report(db,report,now,skipped,remote_gap,samples=samples,cache=cache))
