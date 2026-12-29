"""Local performance diagnostics. No conversation contents or raw request identifiers."""
import json
from collections import defaultdict, deque
from datetime import datetime
from statistics import median

from pricing import PRICE_TOTAL


def slowdowns(rows, midnight, compared=None):
    """Compare the last two blocks of ten today to previous complete days."""
    samples = defaultdict(list)
    dates = defaultdict(set)
    today = defaultdict(lambda: deque(maxlen=20))
    for model,effort,tokens,at,rate in rows:
        if not model or model=="—" or not effort or not rate or rate<=0 or tokens<=0:
            continue
        length = "1–255" if tokens<256 else "256–1023" if tokens<1024 else "1024+"
        key = (model,effort,length)
        if at < midnight:
            samples[key].append(rate)
            dates[key].add(datetime.fromtimestamp(at).date())
        else:
            today[key].append(rate)
    result = []
    for key,recent in today.items():
        if len(recent)<20 or len(samples[key])<30 or len(dates[key])<3:
            continue
        baseline = median(samples[key])
        first,last = median(list(recent)[:10]),median(list(recent)[10:])
        model,effort,length = key
        sample = dict(model=model,effort=effort,length=length,
                      baseline=round(baseline,1),previous=round(first,1),recent=round(last,1))
        if compared is not None:
            compared.append(sample)
        if max(first,last)<baseline*.7:
            result.append(sample)
    return result


def detect(db, since, now):
    midnight = datetime.fromtimestamp(now).replace(hour=0,minute=0,second=0,microsecond=0)
    rows = db.execute("""SELECT requested,effort,tokens,at,batch
        FROM local_batches JOIN efforts USING(uid)
        WHERE at>=? AND at<=? AND batch>0 ORDER BY at,seq""",(since,now))
    compared = []
    alerts = slowdowns(rows,midnight.timestamp() if midnight>datetime.fromtimestamp(0) else 0,compared)
    return alerts,compared


CHECK_COUNTS = PRICE_TOTAL + """,
    count(*) AS count,sum(tokens) AS tokens,
    count(CASE WHEN category IN ('matched','diff') THEN 1 END) AS checked,
    count(CASE WHEN category='diff' THEN 1 END) AS diff
"""
MODEL_STATS = f"""SELECT requested AS model,{CHECK_COUNTS},count(batch) AS timed,
    round(avg(batch),1) AS avg,round(max(batch),1) AS peak
    FROM priced_batches WHERE at>=? AND at<? GROUP BY requested"""
MODEL_ORDER = "count DESC,model"
DAILY_STATS = f"""SELECT date(CAST(at AS INTEGER),'unixepoch','localtime') AS day,
    {CHECK_COUNTS},json_group_array(DISTINCT requested) AS models
    FROM priced_batches WHERE at>=? AND at<? GROUP BY day"""
DAY_ORDER = "day DESC"


def model_details(db, start, end, models):
    """Read timed samples only for the requested models, preserving exact medians."""
    if not models:
        return
    speeds = defaultdict(list)
    names = [row["model"] for row in models]
    # The explicit export can span more model names than SQLite allows bindings.
    for i in range(0,len(names),500):
        subset = names[i:i+500]
        marks = ",".join("?" for _ in subset)
        for model,rate in db.execute(f"""SELECT requested,batch FROM measured_batches
                WHERE at>=? AND at<? AND batch IS NOT NULL AND requested IN ({marks})""",
                [start,end,*subset]):
            speeds[model].append(rate)
    for row in models:
        values = speeds[row["model"]]
        row["median"] = round(median(values),1) if values else None


def day_details(days):
    """Daily costs and counts already share the same SQL local calendar day."""
    for row in days:
        row["models"] = sorted(json.loads(row["models"]))


def report(db, start, end):
    """Only an explicit export needs every day and every model."""
    models = [dict(row) for row in db.execute(MODEL_STATS+" ORDER BY "+MODEL_ORDER,(start,end))]
    days = [dict(row) for row in db.execute(DAILY_STATS+" ORDER BY "+DAY_ORDER,(start,end))]
    model_details(db,start,end,models)
    day_details(days)
    return dict(days=days,models=models)
