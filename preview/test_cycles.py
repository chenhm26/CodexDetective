import unittest
from unittest.mock import patch

from preview.quota import MeterHistory, current_report, weekly_cycles


DAY = 86400
WEEK = DAY * 7


def reading(at, start, used, scope="account", short=None):
    windows = [dict(minutes=10080, reset=start+WEEK, used=used)]
    if short:
        windows.append(dict(minutes=300, reset=short, used=9))
    return dict(at=at, scope=scope, plan="pro", windows=windows)


class CycleTests(unittest.TestCase):
    def test_new_week_is_dated_by_first_report_even_after_late_replies(self):
        history = {30:reading(30,0,25), 905:reading(905,900,5), 906:reading(906,0,90)}
        for at, start, confirmed in [(907,902,905), (990,985,990), (WEEK+1000,WEEK+985,WEEK+1000)]:
            history[at] = reading(at,start,10)
            report = current_report(history)
            self.assertEqual(report["weekConfirmedAt"],confirmed)
        self.assertNotIn("earlyAt",report)

    def test_a_first_week_jitter_percentage_correction_or_owner_change_is_not_a_reset(self):
        for before, after in [
            (reading(30,0,99),reading(500,5,2)),
            (reading(30,0,99),reading(500,400,1,"other")),
            (reading(30,0,99,None),reading(500,400,1,None)),
            (reading(30,0,99),dict(reading(500,400,1),plan="plus")),
        ]:
            self.assertNotIn("weekConfirmedAt",current_report({30:before,500:after}))

    def test_repeating_readings_keep_the_latest_stamp_without_replaying_the_week(self):
        meter = MeterHistory()
        for t,n in [(1,0),(2,3),(3,8)]:
            meter.add(reading(t,0,n,short=8000))
        cycles,first = meter.refresh(0,3)
        with patch("preview.quota.weekly_cycles",side_effect=AssertionError("replayed weekly readings")), \
             patch("preview.quota.current_report",side_effect=AssertionError("replayed current report")):
            for t in range(4,304):
                meter.add(reading(t,0,8,short=8000))
                current,report = meter.refresh(0,t)
                self.assertEqual((current[-1]["last"],report["at"],report["windows"][0]["delta"]),(t,t,5))
                self.assertEqual(meter.refresh(0,t+1),(current,report))
        self.assertEqual((cycles[-1]["last"],first["at"]),(3,3))

    def test_meter_matches_full_replay_for_late_corrections_reset_and_owner_changes(self):
        meter = MeterHistory()
        events = [(1,0,0,"A"),(2,0,4,"A"),(4,0,8,"A"),(5,0,7,"A"),(95,0,7,"A"),
                  (96,0,9,"A"),(3,0,6,"A"),(96,0,4,"A"),(100,90,1,"A"),(101,90,1,"A"),
                  (102,0,100,"A"),(103,0,100,"A"),(107,90,1,"B"),(110,90,1,"B")]
        observed = {}
        for at,start,level,scope in events:
            observed[at] = reading(at,start,level,scope,short=8000)
            meter.add(observed[at])
            self.assertEqual(meter.refresh(0,120),(weekly_cycles(observed),current_report(observed)))
        retained = {at:v for at,v in observed.items() if at>=100}
        self.assertEqual(meter.refresh(100,150),(weekly_cycles(retained),current_report(retained)))
        self.assertEqual(meter.refresh(200,240),([],None))

    def test_daily_early_resets_and_week_expiry_use_real_boundaries(self):
        starts = [DAY, 2*DAY, 3*DAY, 10*DAY]
        history = {s+120:reading(s+120, s, 1) for s in starts}
        cycles = weekly_cycles(history)
        self.assertEqual([(c["start"], c["end"]) for c in cycles],
                         list(zip(starts, starts[1:]+[17*DAY])))
        self.assertEqual([c["early"] for c in cycles], [True,True,False,False])

    def test_late_previous_week_and_countdown_jitter_do_not_create_cycles(self):
        samples = [(1,0,90), (301,300,0), (305,305,1), (310,0,100), (315,301,7)]
        history = {t:reading(t,s,u,short=7200+t*100) for t,s,u in samples}
        self.assertEqual(len(weekly_cycles(history)),2)
        week, short = current_report(history)["windows"]
        self.assertEqual((week["delta"], week["start"],week["end"]), (6,305,315))
        self.assertEqual(short["delta"],0)
        del history[315]
        self.assertEqual(current_report(history)["windows"][0]["used"],1)

    def test_account_change_never_joins_or_backdates_prior_account_totals(self):
        cycles = weekly_cycles({20:reading(20,0,70), 30:reading(30,0,12,"second")})
        self.assertEqual([(c["start"],c["end"]) for c in cycles],[(0,30),(30,WEEK)])
        self.assertNotIn("second",str(cycles))

    def test_stable_reset_despite_quota_correction_does_not_split_week(self):
        values = [8,10,5,9,15]
        history = {i:reading(i,0,u) for i,u in enumerate(values,1)}
        self.assertEqual(len(weekly_cycles(history)),1)
        self.assertEqual(current_report(history)["windows"][0]["start"],4)

    def test_single_stale_reply_that_quickly_recovers_keeps_earlier_sample(self):
        history = {t:reading(t,0,n) for t,n in [(1,0),(100,1),(700,6),(1900,2),(1912,6),(2400,7)]}
        w, = current_report(history)["windows"]
        self.assertEqual((w["start"],w["end"],w["delta"]),(100,2400,6))

    def test_sustained_decrease_restarts_sampling_even_when_old_level_returns(self):
        history = {t:reading(t,0,n) for t,n in [(1,0),(100,1),(700,6),(1900,2),(2200,6),(2400,7)]}
        w, = current_report(history)["windows"]
        self.assertEqual((w["start"],w["delta"]),(2200,1))

    def test_does_not_invent_unobserved_weeks(self):
        history = {20:reading(20,0,30), 3*WEEK+120:reading(3*WEEK+120,3*WEEK,12)}
        self.assertEqual([c["end"] for c in weekly_cycles(history)],[WEEK,4*WEEK])
