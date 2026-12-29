"""Local performance diagnostics. No conversation contents or raw request identifiers."""
import json
import math
from collections import defaultdict, deque
from datetime import datetime
from statistics import median

from pricing import NANO, PRICE_TOTAL
from preview.usage_totals import ROLLUP, TOTALS, combine_totals, take_totals


SPEED_ROWS = """SELECT requested,effort,tokens,at,batch
    FROM local_batches JOIN efforts USING(uid) WHERE batch>0 AND """


def speeds(rows):
    for model,effort,tokens,at,rate in rows:
        if not model or model=="—" or not effort or not rate or rate<=0 or tokens<=0:
            continue
        length = "1–255" if tokens<256 else "256–1023" if tokens<1024 else "1024+"
        yield (model,effort,length),at,rate


def historical_speeds(db, since, midnight, keys):
    samples = defaultdict(list)
    dates = defaultdict(set)
    rows = db.execute(SPEED_ROWS+"at>=? AND at<?",(since,midnight))
    for key,at,rate in speeds(rows):
        if key not in keys:
            continue
        samples[key].append(rate)
        if len(dates[key])<3:
            dates[key].add(datetime.fromtimestamp(at).date())
    # Missing baselines are valid until a previous day changes too.
    return {key:median(samples[key]) if len(samples[key])>=30 and len(dates[key])>=3 else None
            for key in keys}


def slowdowns(today, baselines):
    """Compare the last two blocks of ten today to previous complete days."""
    alerts,compared = [],[]
    for key,recent in today.items():
        baseline = baselines.get(key)
        if len(recent)<20 or baseline is None:
            continue
        values = list(recent)
        first,last = median(values[:10]),median(values[10:])
        model,effort,length = key
        sample = dict(model=model,effort=effort,length=length,
                      baseline=round(baseline,1),previous=round(first,1),recent=round(last,1))
        compared.append(sample)
        if max(first,last)<baseline*.7:
            alerts.append(sample)
    return alerts,compared


class SpeedReview:
    """Keep only the latest twenty speeds and one historical median per group."""
    def __init__(self, since, midnight):
        self.since = since
        self.midnight = midnight
        self.today = defaultdict(lambda: deque(maxlen=20))
        self.baselines = {}
        self.through = None
        self.next_check = 0

    def invalidate(self, changed):
        # A late batch may arrive between two checks, including at the last
        # check's exact timestamp. Rebuild in (at,seq) order in that case.
        if changed < self.midnight:
            self.baselines.clear()
        if self.through is not None and changed <= self.through:
            self.today.clear()
            self.through = None

    def detect(self, db, now):
        if self.through is None:
            start,lower = self.midnight,"at>=?"
        else:
            start,lower = self.through,"at>?"
        rows = db.execute(SPEED_ROWS+lower+" AND at<=? ORDER BY at,seq",(start,now))
        for key,_,rate in speeds(rows):
            self.today[key].append(rate)
        missing = {key for key,recent in self.today.items()
                   if len(recent)==20 and key not in self.baselines}
        if missing:
            self.baselines.update(historical_speeds(db,self.since,self.midnight,missing))
        self.through = now
        self.next_check = now+30
        return slowdowns(self.today,self.baselines)


CHECK_COUNTS = PRICE_TOTAL + """,
    count(*) AS count,sum(tokens) AS tokens,
    count(CASE WHEN category IN ('matched','diff') THEN 1 END) AS checked,
    count(CASE WHEN category='diff' THEN 1 END) AS diff
"""
MODEL_STATS = f"""SELECT requested AS model,{CHECK_COUNTS},count(batch) AS timed,
    round(avg(batch),1) AS avg,round(max(batch),1) AS peak
    {{rollup}}{{scope}} GROUP BY requested"""
MODEL_ORDER = "count DESC,model"
LOCAL_DAY = "date(CAST({} AS INTEGER),'unixepoch','localtime')"
DAY = LOCAL_DAY.format("at")+" AS day"
DAY_MODELS = "json_group_array(DISTINCT requested) AS models"
DAILY_STATS = f"""SELECT {DAY},{CHECK_COUNTS},{DAY_MODELS}
    {{rollup}}{{scope}} GROUP BY day"""
DAY_ORDER = "day DESC"


class MedianRate:
    """Keep one model's samples at a time, using the original Python rounding."""
    def __init__(self):
        self.values = []

    def step(self, rate):
        if rate is not None:
            self.values.append(rate)

    def finalize(self):
        return round(median(self.values),1) if self.values else None


def model_details(db, start, end, models, *, local=False):
    """Fetch medians only for the visible page (at most 100 model names)."""
    names = [row["model"] for row in models if row.get("timed",1)]
    speeds = {}
    if names:
        source = "local_batches" if local else "measured_events"
        marks = ",".join("?" for _ in names)
        speeds = dict(db.execute(f"""SELECT requested,median_rate(batch) FROM {source}
            WHERE at>=? AND at<? AND batch IS NOT NULL AND requested IN ({marks})
            GROUP BY requested""",[start,end,*names]))
    for row in models:
        row["median"] = speeds.get(row["model"])


def day_details(days):
    """Daily costs and counts already share the same SQL local calendar day."""
    for row in days:
        row["models"] = sorted(json.loads(row["models"]))


def daily_counts(db, scope, start, end, calendar):
    """Use indexed local-day ranges and check their edges with the export clock."""
    if start>=end:
        return
    query = f"""SELECT {LOCAL_DAY.format("min(at)")} AS day,{LOCAL_DAY.format("max(at)")} AS last_day,
        {TOTALS},{DAY_MODELS}{scope} HAVING count(*)>0"""
    # Boundaries run backwards from today. A day need not last 24 hours.
    for lower in [t for t in calendar if start<t<end]+[start]:
        row = db.execute(query,(lower,end)).fetchone()
        if row and row["day"]==row["last_day"]:
            raw = dict(row)
            del raw["last_day"]
            yield raw
        elif row:
            # The OS and SQLite can disagree about a local midnight.
            split = f"SELECT {DAY},{TOTALS},{DAY_MODELS}{scope} GROUP BY day"
            for part in db.execute(split,(lower,end)):
                yield dict(part)
        end = lower


class DailySummary:
    """One in-memory period for the reader, including the partial days at either end."""
    def __init__(self, db, scope, args, edges, calendar, previous):
        start,end = args
        # Sliding the lower bound through an empty gap does not remove a batch.
        self.key = scope,edges[::2],calendar
        self.days = {}
        self.total = None
        if previous and previous.key==self.key and previous.total and previous.total["at"]<end:
            self.days = previous.days.copy()
            self.total = previous.total
            # A new batch can land between the last event and the old window end.
            start = math.nextafter(self.total["at"],math.inf)
        for raw in daily_counts(db,scope,start,end,calendar):
            day = raw.pop("day")
            saved,names = self.days.get(day,(None,()))
            models = sorted(set(names).union(json.loads(raw.pop("models"))))
            self.days[day] = combine_totals(saved,raw),models
            self.total = combine_totals(self.total,raw)

    def before(self, changed):
        return self if self.total and self.total["at"]<changed else None

    def page(self, page, size):
        start = (page-1)*size
        rows = []
        for day in sorted(self.days,reverse=True)[start:start+size]:
            raw,models = self.days[day]
            rows.append(dict(day=day,priced=raw["priced"],usd=raw["nano"]/NANO if raw["priced"] else None,
                             count=raw["count"],tokens=raw["tokens"],checked=raw["matched"]+raw["diff"],
                             diff=raw["diff"],models=models.copy()))
        return rows


def report(db, start, end, *, local=False, summarize=False):
    """Only an explicit export needs every day and every model."""
    source = "priced_local" if local else "priced_batches"
    scope = f" FROM {source} WHERE at>=? AND at<?"
    def rows(stats, order, rollup=""):
        sql = stats.format(scope=scope,rollup=rollup)+" ORDER BY "+order
        return [dict(row) for row in db.execute(sql,(start,end))]
    models = rows(MODEL_STATS,MODEL_ORDER,",median_rate(batch) AS median")
    days = rows(DAILY_STATS,DAY_ORDER,ROLLUP if summarize else "")
    day_details(days)
    result = dict(days=days,models=models)
    if summarize:
        result["total"] = take_totals(days)
    return result
