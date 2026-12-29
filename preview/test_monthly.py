import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from preview.history import History
from preview.monthly import month_bounds
from preview.quota import snapshot
from test_codex_speed import usage


def midnight(day):
    return datetime.fromisoformat(day).timestamp()


class MonthTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.path=self.home/"history.sqlite"
        self.h=History(self.home,self.path)

    def add(self,day,ident,priced=True):
        at=midnight(day)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO batches VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (ident,"1"*16,at,"m","gpt-6.3-astra","未采集","","未采集","missing",30,10))
            if priced:
                db.execute("INSERT INTO accounting VALUES(?,?,?,?)",(ident,200,150,10))

    def test_anchor_clamps_independently_in_february_and_returns_to_31(self):
        for day,start,end in (("2024-02-28","2024-01-31","2024-02-29"),
                              ("2024-02-29","2024-02-29","2024-03-31"),
                              ("2025-03-30","2025-02-28","2025-03-31"),
                              ("2025-12-31","2025-12-31","2026-01-31")):
            a,b=month_bounds(date.fromisoformat(day),31)
            self.assertEqual((a.isoformat(),b.isoformat()),(start,end))

    def test_valid_official_monthly_limit_only_and_no_fabricated_pro_budget(self):
        week=dict(used_percent=82,window_minutes=10080,resets_at=200)
        data=dict(plan_type="pro",primary=week)
        self.assertIsNone(snapshot(1,data).get("monthly"))
        limit=dict(unit="credit",limit="2000",used="800.5",remaining_percent=60,resets_at=500)
        monthly=snapshot(1,dict(data,individual_limit=limit))["monthly"]
        self.assertEqual((monthly["limit"],monthly["used"],monthly["remaining"],monthly["reset"]),
                         (2000,800.5,60,500))
        for patch in [dict(unit="other"),dict(remaining_percent=120),dict(limit="nan"),dict(used=True)]:
            self.assertIsNone(snapshot(1,dict(data,individual_limit=limit|patch)).get("monthly"))

    def test_unlimited_spend_cap_still_reports_usage_without_percentage(self):
        raw=dict(limit="unlimited",used="15.33",unit="usd",remaining_percent=100,resets_at=150)
        self.assertEqual(snapshot(1,dict(individual_limit=raw))["monthly"],
                         dict(limit=None,used=15.33,unit="usd",remaining=None,reset=150,unlimited=True))

    def test_rebuild_before_pruning_and_no_weekly_reset_double_count(self):
        for d in ["2024-02-01","2024-02-14","2024-02-29","2024-03-01"]:
            self.add(d,d)
        now=midnight("2024-03-02")
        self.h.sync(now)
        self.h.sync(now+1)
        result=self.h.query(dict(view="months"),now+1)
        self.assertEqual([(m["start"],m["count"]) for m in result["items"]],
                         [("2024-03-01",1),("2024-02-01",3)])
        feb=result["items"][1]
        self.assertEqual((feb["tokens"],feb["inputs"],feb["cached"]),(90,600,450))
        self.assertAlmostEqual(feb["usd"],3*.00168)
        self.assertAlmostEqual(feb["credits"],3*.0415)
        self.assertEqual(len(result["days"]),1)
        self.assertEqual(self.h.query(dict(view="months",anchor=29),now)["items"][0]["count"],2)
        self.assertEqual(self.h.query(dict(view="months",anchor=29),now)["items"][1]["count"],2)
        self.h=History(self.home,self.path)
        later=midnight("2024-05-02")
        self.h.sync(later)
        keep=self.h.query(dict(view="months"),later)
        self.assertEqual(sum(r["count"] for r in keep["items"]),4)
        self.assertEqual(keep["current"]["count"],0)
        self.assertEqual(keep["days"],[])

    def test_missing_counters_and_month_pagination(self):
        now=midnight("2026-12-26")
        for n in range(1,13):
            self.add(f"2026-{n:02}-15",str(n))
        self.add("2026-12-16","unpriced",False)
        self.h.sync(now)
        data=self.h.query(dict(view="months",size=10,page=2),now)
        self.assertEqual((data["filtered"],len(data["items"])),(12,2))
        self.assertEqual((data["current"]["priced"],data["current"]["count"]),(1,2))
        self.assertEqual(len(self.h.query(dict(view="months_export"),now)["items"]),12)
        self.assertEqual(data["current"]["usd"],.00168)
        with self.assertRaises(ValueError):
            self.h.query(dict(view="months",anchor=32),now)

    def test_month_excludes_legacy_remote_and_does_not_export_scope(self):
        now=midnight("2026-12-28")
        self.add("2026-12-01","remote")
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO remote_sessions VALUES(?,?)",("1"*16,"old"))
        self.h.observe_limits(now-2,dict(account_id="secret",individual_limit=dict(
            unit="usd",limit="40",used="7",remaining_percent=82.5,resets_at=int(now+50))),"t")
        self.h.sync(now)
        result=self.h.query(dict(view="months"),now)
        self.assertEqual(result["current"]["count"],0)
        self.assertEqual(result["report"]["monthly"]["remaining"],82.5)
        self.assertNotIn("scope",result["report"])
        self.assertNotIn("secret",json.dumps(result))

    def test_preference_survives_restart_and_readonly_overrides_do_not_save(self):
        self.h.set_billing_day(31)
        h=History(self.home,self.path)
        self.assertEqual(h.query(dict(view="months",anchor=16),1728000000)["anchor"],16)
        self.assertEqual(h.query(dict(view="months"),1728000000)["anchor"],31)
        for value in (True,0,32,"15"):
            with self.assertRaises(ValueError):
                h.set_billing_day(value)

    def test_older_rollouts_backfill_once_without_recreating_expired_details(self):
        sessions=self.home/"sessions"
        sessions.mkdir()
        file=sessions/"old.jsonl"
        when=midnight("2026-12-02")
        record=json.loads(usage(1,30,30))
        record.update(timestamp=datetime.fromtimestamp(when).isoformat())
        record["payload"].update(model="gpt-6.3-astra")
        record["payload"]["usage"].update(input_tokens=200,cached_input_tokens=150,cache_write_input_tokens=10)
        file.write_text(json.dumps(record,separators=(",",":"))+"\n",encoding="utf-8")
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,name,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES('abc','demo',?,?,0)",(str(file),when))
        now=midnight("2026-12-28")
        for _ in range(2):
            self.h=History(self.home,self.path)
            self.h.sync(now)
        row=self.h.query(dict(view="months"),now)["current"]
        self.assertEqual((row["count"],row["tokens"],row["usd"],row["credits"]),(1,30,.00168,.0415))
        self.assertTrue(row["partial"])
        self.assertEqual(self.h.query(dict(view="calls",hours=360),now)["filtered"],0)

    def current_log(self, now):
        path = self.home/"sessions/current.jsonl"
        path.parent.mkdir()
        path.touch()
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,name,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES('abc','demo',?,?,0)",(str(path),now))
        return path

    def append_days(self, path, *days):
        with path.open("a",encoding="utf-8") as log:
            for i,day in enumerate(days,1):
                data=json.loads(usage(i,20,20*i))
                data["timestamp"]=day+"T12:00:00"
                data["payload"]["response_id"]=f"usage-{day}-{i}"
                log.write(json.dumps(data,separators=(",",":"))+"\n")

    def test_active_file_includes_older_batches_in_backfill_before_releasing_them(self):
        now=midnight("2026-12-28")
        self.append_days(self.current_log(now),"2026-12-01","2026-12-27")
        for stamp in (now,now+1):
            self.h.sync(stamp)
            self.assertEqual(self.h.query(dict(view="months"),stamp)["current"]["tokens"],40)
            self.assertEqual(self.h.query(dict(view="calls",hours=360),stamp)["filtered"],1)

    def test_out_of_order_append_refreshes_the_earliest_affected_day(self):
        now=midnight("2026-12-28")
        path=self.current_log(now)
        self.h.sync(now)
        self.append_days(path,"2026-12-27","2026-12-24")
        self.h.sync(now+2)
        self.assertEqual(self.h.query(dict(view="months"),now+2)["current"]["tokens"],40)

    def test_clock_catches_up_before_midnight_while_another_day_is_appended(self):
        now=midnight("2026-12-23")
        path=self.current_log(now)
        self.append_days(path,"2026-12-23")
        with self.h.reuse_queries():
            self.h.sync(now+60)
            self.assertEqual(self.h.query(dict(view="months"),now+60)["current"]["count"],0)
            self.append_days(path,"2026-12-24")
            self.h.sync(now+2*86400)
            self.assertEqual(self.h.query(dict(view="calls",hours=360),now+2*86400)["filtered"],2)
            self.assertEqual(self.h.query(dict(view="months"),now+2*86400)["current"]["count"],2)

    def test_new_local_session_replaces_earlier_paired_day_without_double_counting(self):
        from preview.history import digest
        now=midnight("2026-12-23")
        path=self.current_log(now)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("""INSERT INTO paired_batches VALUES('r',?,'remote',?,'','m',55,1,
                          NULL,NULL,NULL,'direct','')""",(digest("abc")[:16],now-100))
        with self.h.reuse_queries():
            self.h.sync(now)
            self.assertEqual(self.h.query(dict(view="months"),now)["current"]["tokens"],55)
            self.append_days(path,"2026-12-23")
            self.h.sync(now+86400)
            month=self.h.query(dict(view="months"),now+86400)
            self.assertEqual([(r["day"],r["tokens"]) for r in month["days"]],[("2026-12-23",20)])
