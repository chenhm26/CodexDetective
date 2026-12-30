import json
import unittest
from types import SimpleNamespace

from details import history_row, COLUMNS
from model_audit import Reports
from pricing import cost_nano
from codex_speed import Session
from preview.live import row
from test_codex_speed import usage


class PriceTests(unittest.TestCase):
    def test_model_switch_and_raw_export(self):
        s=Session("abc")
        for i,model in enumerate(["gpt-6.3-astra","gpt-6-astra"],1):
            record=json.loads(usage(i,10,i*10))
            record["payload"]["model"]=model
            record["payload"]["usage"].update(input_tokens=100,cached_input_tokens=10)
            s.feed(json.dumps(record,separators=(",",":")).encode())
        result=row(s,Reports(),3)
        self.assertAlmostEqual(result["turn_usd"],(724+400+910+500)/1e6)
        self.assertFalse(result["turn_partial"])
        self.assertEqual([r["usd"] for r in result["recent"]],[.001124,.00141])
        raw=dict(zip((key for key,_ in COLUMNS),history_row(s.latest,s,Reports())))
        self.assertEqual(float(raw["usd"]),.00141)

    def test_missing_counters_are_not_free(self):
        data=dict(requested="gpt-6.3-astra",inputs=1,cached=0,writes=0,output=0)
        self.assertEqual(cost_nano(SimpleNamespace(**data)),8000)
        for change in [dict(requested="x"),dict(cached=None),dict(cached=2),dict(output=-2)]:
            self.assertIsNone(cost_nano(SimpleNamespace(**(data|change))))
        self.assertEqual(cost_nano(SimpleNamespace(**(data|dict(inputs=0)))),0)

    def test_local_history_has_exact_half_open_adoption_times_and_no_invented_earlier_rates(self):
        from pricing import BOOK, cost_at
        call = SimpleNamespace(requested="gpt-6.3-astra", inputs=100, cached=10, writes=0, output=10)
        first, second = BOOK.editions[:2]
        self.assertIsNone(cost_at(call, first["start"]-1))
        self.assertEqual(cost_at(call, first["start"]), 1124000)
        self.assertEqual(BOOK.at(second["start"]-.001)["id"], first["id"])
        self.assertEqual(BOOK.at(second["start"])["id"], second["id"])
        self.assertEqual(cost_at(call, second["start"]), cost_nano(call))

    def test_a_changed_price_and_input_threshold_are_replayed_from_each_batch(self):
        from pricing import RateBook, cost_at
        old = {"id":"v1","start":1,"standardLimit":100,
               "models":{"m":{"short":[1,.1,5,1.25],"long":[2,.2,8,2.5],"credits":[25,1,125]}}}
        new = {"id":"v2","start":50,"standardLimit":200,
               "models":{"m":{"short":[3,.4,7,4.25],"long":[6,.8,10,8.5],"credits":[75,3,175]}}}
        book = RateBook([old,new])
        call = SimpleNamespace(requested="m",inputs=150,cached=50,writes=10,output=20)
        self.assertEqual(cost_at(call, 49, book), (90*2+50*.2+20*8+10*2.5)*1000)
        self.assertEqual(cost_at(call, 50, book), (90*3+50*.4+20*7+10*4.25)*1000)
        self.assertEqual(book.credit_start, 50)
        self.assertEqual(book.floors, (100,200))
        self.assertIsNone(RateBook([old,dict(old,id="v2",start=2)]).credit_start)
        for bad in ([old,old], [new,old], [dict(old,standardLimit=-1)], [dict(old,models={"bad":{}})]):
            with self.assertRaises(ValueError):
                RateBook(bad)

    def test_current_turn_uses_matching_replay_when_tail_is_incomplete(self):
        tail,full=Session("abc"),Session("abc")
        for i in (1,2):
            rec=json.loads(usage(i,10,i*10))
            rec["payload"]["model"]="gpt-6.3-astra"
            rec["payload"]["usage"].update(input_tokens=100,cached_input_tokens=10)
            line=json.dumps(rec,separators=(",",":")).encode()
            full.feed(line)
            if i==2:
                tail.feed(line)
        self.assertTrue(row(tail,Reports(),3)["turn_partial"])
        result=row(tail,Reports(),3,full=full)
        self.assertFalse(result["turn_partial"])
        self.assertEqual(result["turn_usd"],.002248)
