"""Local USD estimates at https://developers.openai.com/api/docs/pricing/.

Standard USD per million, ordered as input, cached read, output, 30 min write.
Sum integer billionths of a dollar before formatting the displayed amount.
"""
import json
from pathlib import Path


CATALOG = json.loads((Path(__file__).parent/"preview/src/rates.json").read_text("utf-8"))
LIMIT = CATALOG["standardLimit"]
NANO = 1_000_000_000
RATES = {(model,long):tuple(round(price*1000) for price in rates[tier])
         for model,rates in CATALOG["models"].items()
         for long,tier in enumerate(("short","long"))}


def valid_counts(call):
    counts = (call.inputs, call.cached, call.writes, call.output)
    return (all(type(n) is int and 0 <= n < 2**53 for n in counts)
            and call.cached + call.writes <= call.inputs)


def cost_nano(call):
    if not valid_counts(call):
        return None
    rates = RATES.get((call.requested,call.inputs > LIMIT))
    if rates is None:
        return None
    fresh,read,out,write = rates
    return ((call.inputs-call.cached-call.writes)*fresh + call.cached*read
            + call.output*out + call.writes*write)


def batch_usd(call):
    cost = cost_nano(call)
    return cost / NANO if cost is not None else None


PRICE_TOTAL = "count(nano) AS priced, sum(nano)/1e9 AS usd"


def priced_rows(source):
    """Apply the same rates to a measured view or an individual source query."""
    return f"""SELECT b.*,
               (b.inputs-b.cached-b.writes)*r.fresh+b.cached*r.read+
               b.tokens*r.output+b.writes*r.write AS nano,
               (b.inputs-b.cached)*r.ci+b.cached*r.cr+b.tokens*r.co AS credit_units
        FROM {source} b
        LEFT JOIN api_rates r ON r.model=b.requested AND r.long=(b.inputs>{LIMIT})"""


def prepare_prices(db):
    """A connection-local view also prices batches saved by older versions."""
    if db.execute("SELECT 1 FROM sqlite_temp_master WHERE name='priced_batches'").fetchone():
        return
    db.execute("""CREATE TEMP TABLE api_rates(
        model TEXT, long INTEGER, fresh INTEGER, read INTEGER, output INTEGER,
        write INTEGER, ci INTEGER, cr INTEGER, co INTEGER, PRIMARY KEY(model,long)) WITHOUT ROWID""")
    # One unit = 1/100,000,000 of a standard credit.
    credits = {m:tuple(round(v*100) for v in prices["credits"])
               for m,prices in CATALOG["models"].items()}
    db.executemany("INSERT INTO api_rates VALUES(?,?,?,?,?,?,?,?,?)",
                   [(*key,*prices,*credits[key[0]]) for key,prices in RATES.items()])
    db.execute("CREATE TEMP VIEW priced_batches AS "+priced_rows("measured_batches"))
