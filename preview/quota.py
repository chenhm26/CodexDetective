"""Read only the Codex usage meter and token counters. No account identifiers."""
import math
import re

from pricing import LIMIT, valid_counts


def accounting_row(uid, call):
    if not valid_counts(call):
        return None
    return uid, call.inputs, call.cached, call.writes


def prepare_quota(db,owners):
    """Keep the account filter local to this query, after cross-device deduplication."""
    db.execute("CREATE TEMP TABLE quota_owners(session TEXT PRIMARY KEY, matched INTEGER) WITHOUT ROWID")
    db.executemany("INSERT INTO quota_owners VALUES(?,?)",owners.items())
    db.execute("""CREATE TEMP VIEW quota_rows AS
        SELECT b.*,coalesce(o.matched,CASE WHEN b.device IS NULL THEN 1 END) AS eligible,
               b.inputs IS NOT NULL AND b.cached IS NOT NULL AND b.writes IS NOT NULL AS accounted
        FROM priced_batches b LEFT JOIN quota_owners o USING(session)""")


def groups(db, start, end):
    # Compare each request to the API's context boundary before aggregating.
    rows = db.execute(f"""
        SELECT requested AS model, inputs > {LIMIT} AS long, count(*) AS count,
               sum(inputs) AS inputs, sum(cached) AS cached, sum(writes) AS writes,
               sum(tokens) AS output
        FROM quota_rows
        WHERE at >= ? AND at < ? AND eligible AND accounted
        GROUP BY requested, inputs > {LIMIT} ORDER BY requested, long
    """, (start, end))
    return [dict(row) for row in rows]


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


def weekly_cycles(observations):
    """Observed weekly windows only. A restored week replaces its old deadline."""
    cycles = []
    active = identity = None
    boundary = 0
    for at in sorted(observations):
        item = observations[at]
        owner = (item.get("scope"), item["plan"])
        if identity is not None and owner != identity:
            if active and at < active["end"]:
                active.update(end=at, partial=True)
            active = None
            boundary = at
        identity = owner
        week = next((w for w in item["windows"] if w["minutes"] == WEEK_MINUTES), None)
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
                      used=week["used"], early=False, partial=boundary>expected)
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
    return dict({k:v for k,v in latest.items() if k!="scope"},windows=windows,
                identified=bool(latest.get("scope")),since=ordered[-1] if cut else None)


def usage_report(db, report, now, skipped, remote_gap, *, samples=False):
    if report is None:
        return None
    windows = []
    for w in report["windows"]:
        info = dict(w, expired=now >= w["reset"], total=0, remoteCount=0, incomplete=False)
        if samples:
            info["sample"] = []
        if not info["expired"] and w.get("delta",0)>0 and w.get("start") is not None:
            # A usage event precedes the percentage update. Match (start, end].
            a, b = (math.nextafter(w[k],math.inf) for k in ("start","end"))
            if samples:
                info["sample"] = groups(db,a,b)
            total,remote,unknown = db.execute("""SELECT count(*) FILTER(WHERE eligible),
                count(device) FILTER(WHERE eligible),count(*) FILTER(WHERE eligible IS NULL)
                FROM quota_rows WHERE at>=? AND at<?""",(a,b)).fetchone()
            missing = bool(unknown) or remote_gap>=a
            info.update(total=total,remoteCount=remote,remoteIncomplete=missing,
                        incomplete=missing or any(t>=a for t in skipped))
        windows.append(info)
    return dict(report,windows=windows)


def quota_view(db, report, start, end, now, skipped, remote_gap):
    after = report.get("since") if report else None
    start = max(start,after or 0)
    remote,unknown = db.execute("""SELECT count(device) FILTER(WHERE eligible AND accounted),
        count(*) FILTER(WHERE eligible IS NULL) FROM quota_rows WHERE at>=? AND at<?""",(start,end)).fetchone()
    return dict(period=groups(db,start,end),remoteCount=remote,unverified=unknown,
                remoteIncomplete=remote_gap>0 and remote_gap>=start,
                report=usage_report(db,report,now,skipped,remote_gap,samples=True))
