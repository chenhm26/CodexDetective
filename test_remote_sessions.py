import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from codex_speed import Monitor
from preview.history import History, digest
from preview.live import LiveServer
from test_codex_speed import event, record, usage


def batch(t, tokens, total, thread="other-pc"):
    data = json.loads(usage(t, tokens, total, thread=thread))["payload"]
    data["model"] = "requested-model"
    data["usage"]["cached_input_tokens"] = 10
    return record(t, "token_usage_record", data)


def token_count(t, last, total, **fields):
    return event(t, "token_count", info={
        "last_token_usage": {"output_tokens": last, "input_tokens": 50000},
        "total_token_usage": {"output_tokens": total},
    }, **fields)


class RemoteLiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ,{"OneDrive":"","OneDriveCommercial":"","OneDriveConsumer":""}))
        self.catalog = self.home / "sqlite/codex.db"
        self.catalog.parent.mkdir()
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript("""
                CREATE TABLE local_thread_catalog_hosts(host_id,host_kind);
                INSERT INTO local_thread_catalog_hosts VALUES
                  ('host-private','remote-control'),('alias','ssh'),('here','local'),('cloud','chatgpt');
                CREATE TABLE local_thread_catalog(host_id,thread_id,display_title,source_updated_at,
                                                  model_provider,missing_candidate DEFAULT 0);
                INSERT INTO local_thread_catalog VALUES
                  ('alias','other-pc','SSH',88,'test',0),('host-private','other-pc','重复标题',90,'test',0),
                  ('alias','ssh-only','旧会话',5,'test',0),('cloud','online','云端',90,'test',0),
                  ('host-private','gone','已移除',90,'test',1),('here','abc','重复标题',92,'test',0),
                  ('host-private','abc','重复入口',92,'test',0);
            """)
        self.local = self.home / "sessions/local.jsonl"
        self.local.parent.mkdir()
        self.local.write_bytes(batch(85, 60, 60, "abc"))
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived,model_provider)")
            db.execute("INSERT INTO threads VALUES('abc','重复标题','model',?,92,0,'test')",(str(self.local),))
        self.root = self.home / "private-share/sessions"
        self.log = self.root / "1970/01/01/rollout-1970-01-01T00-00-03-other-pc.jsonl"
        self.log.parent.mkdir(parents=True)
        self.log.write_bytes(event(70,"task_started",turn_id="t1") +
                             record(71,"turn_context",{"turn_id":"t1","model":"chosen"}) +
                             batch(80,120,120) + batch(82,5000,5000,"unrelated") +
                             event(89,"token_count",rate_limits={"plan_type":"other"}))
        self.file = self.home / "cache/history.db"
        self.restart()

    def restart(self):
        self.h = History(self.home,self.file)
        self.h.capture = self.home / "capture"
        self.h.sync(100)

    def live(self, now=100, hours=1):
        with LiveServer(0,b"",Monitor(self.home),self.h) as server, patch("preview.live.time.time",return_value=now):
            server.monitor.capture_dir = self.h.capture
            view = json.loads(server.read_sessions(hours))
        for raw in ("host-private","other-pc","private-share","ssh-only"):
            self.assertNotIn(raw,json.dumps(view))
        return view

    def test_only_native_catalog_is_used_and_history_remains_local(self):
        config = self.file.parent / "remote-folders.json"
        config.write_text(json.dumps({"folders":[str(self.root)]}),encoding="utf-8")
        before = config.read_bytes(), self.log.read_bytes()
        with patch("subprocess.Popen") as command, patch.dict(os.environ, OneDrive=str(self.root.parent)):
            self.restart()
            view = self.live()
            result = self.h.query({"analysis":"1"},100)
        command.assert_not_called()
        local,remote=view["rows"]
        self.assertEqual(local["rate"],1.0)
        self.assertEqual(remote["origin"],"remote-control")
        self.assertEqual(remote["name"],"重复标题")
        self.assertIsNone(remote["rate"])
        self.assertIsNone(remote["minute_tokens"])
        self.assertIsNone(remote["finished"])
        self.assertEqual(remote["catalogAt"],90)
        self.assertNotIn("devices",result)
        self.assertEqual([r["key"] for r in result["sessions"]],[digest("abc")[:16]])
        self.assertEqual(result["total"]["tokens"],60)
        self.assertIsNone(self.h.report)
        self.assertEqual((config.read_bytes(),self.log.read_bytes()),before)

    def test_missing_catalog_is_not_created_or_required(self):
        self.catalog.unlink()
        self.restart()
        self.assertEqual(len(self.live()["rows"]),1)
        self.assertFalse(self.catalog.exists())

    def test_aliased_home_keeps_local_and_paired_usage(self):
        from preview.remote_history import RemoteHistory
        # Like a Windows short profile name, this spelling changes on resolve().
        home = self.home/"cache"/".."
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET rollout_path=?", (str(home/"sessions/local.jsonl"),))
        logs = home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs/self.log.name).write_bytes(batch(80,120,120))
        self.home = home
        self.h = History(home, self.file.parent/"alias.db")
        self.h.capture = home/"capture"
        self.h.remote_usage = RemoteHistory(home)
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["tokens"],180)
        self.assertEqual([r["minute_tokens"] for r in self.live()["rows"]],[60,120])

    def test_alias_never_allows_a_log_outside_sessions(self):
        from preview.remote_live import RemoteLive
        home = self.home/"cache"/".."
        outside = home/"sessions"/".."/self.log.relative_to(self.home)
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET rollout_path=?", (str(outside),))
        self.local.unlink()
        history = History(home, self.file.parent/"outside.db")
        history.capture = home/"capture"
        history.sync(100)
        self.assertTrue(history.skipped)
        self.assertFalse(RemoteLive(home).read_tail(home/"sessions",outside,100))

    def test_local_and_remote_use_the_same_snapshot_time_across_refreshes(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        for path, thread in [(self.local, "abc"), (logs / self.log.name, "other-pc")]:
            path.write_bytes(batch(85, 60, 60, thread) + batch(101, 394, 454, thread))

        with LiveServer(0, b"", Monitor(self.home), self.h) as server:
            server.monitor.capture_dir = self.h.capture
            for now, expected in [(100.978, (60, 60)), (101.978, (454, 454)),
                                  (145, (394, 394)), (161, (0, None))]:
                with self.subTest(now=now), patch("preview.live.time.time", return_value=now):
                    local, remote = json.loads(server.read_sessions(1))["rows"]
                    self.assertEqual((local["minute_tokens"], remote["minute_tokens"]), expected)

    def test_remote_catalog_is_visible_without_local_index_and_does_not_create_history(self):
        (self.home / "state_5.sqlite").unlink()
        self.file = self.file.parent / "empty.db"
        self.restart()
        rows=self.live()["rows"]
        self.assertEqual([r["origin"] for r in rows],["remote-control"])
        self.assertEqual([r["rate"] for r in rows],[None])
        self.assertEqual(self.h.query({},100)["sessions"],[])

    def test_catalog_is_read_only_and_never_used_for_history(self):
        original = sqlite3.connect
        with patch("sqlite3.connect",wraps=original) as connect:
            self.restart()
            self.assertFalse(any("codex.db" in str(c.args[0]) for c in connect.call_args_list))
            self.live()
        paths=[str(c.args[0]) for c in connect.call_args_list if "codex.db" in str(c.args[0])]
        self.assertTrue(paths and all("mode=ro" in p for p in paths))
        self.assertFalse(hasattr(self.h,"remote"))

    def test_local_rollout_for_remote_thread_is_live_only_and_deduplicated(self):
        logs=self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path=logs/self.log.name
        path.write_bytes(self.log.read_bytes()+batch(80,120,120))
        next_log=logs/"rollout-1970-01-01T00-01-20-other-pc.jsonl"
        next_log.write_bytes(batch(80,120,120)+batch(91,60,180))
        self.restart()
        row=self.live()["rows"][-1]
        self.assertEqual((row["minute_tokens"],row["rate"],row["total"]),(180,3,180))
        self.assertEqual(row["requested"],"requested-model")
        self.assertEqual(row["reported"],"未采集")
        self.assertFalse(row["finished"])
        self.assertEqual(self.h.query({},100)["total"]["tokens"],60)
        self.assertIsNone(self.h.report)
        next_log.write_bytes(event(96,"task_complete",turn_id="t1"))
        remote=self.live()["rows"][-1]
        self.assertEqual(remote["minute_tokens"],120)
        self.assertTrue(remote["finished"])
        self.assertIsNone(self.live(140)["rows"][-1]["rate"])

    def test_native_timeline_counts_valid_recent_output_only(self):
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,sequence,record_id,payload_json)")
            db.executemany("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?,?,?)",
                [(i,str(i),s) for i,s in enumerate([batch(40,700,700),batch(71,600,600),
                  batch(71,600,600),batch(86,60,660),batch(90,888,888,'zzz'),b'invalid',
                  batch(93,-20,640),batch(101,100,760)])])
        result=self.live()["rows"][-1]
        self.assertEqual((result["minute_tokens"],result["rate"]),(660,11))
        self.assertEqual(self.live(131)["rows"][-1]["minute_tokens"],160)
        self.assertIsNone(self.live(161)["rows"][-1]["minute_tokens"])

    def test_remote_counter_only_rollout_joins_total_then_expires(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        path = logs / self.log.name
        path.write_bytes(token_count(31, 600, 9000) + token_count(78, 600, 9000) +
                         token_count(80, 120, 9120) + token_count(91, 120, 9120))
        with LiveServer(0, b"", Monitor(self.home), self.h) as server:
            server.monitor.capture_dir = self.h.capture
            def read(now):
                with patch("preview.live.time.time", return_value=now):
                    return json.loads(server.read_sessions(1))["rows"]

            rows = read(100)
            self.assertEqual([r["minute_tokens"] for r in rows], [60, 120])
            self.assertEqual(sum(r["minute_tokens"] for r in rows) / 60, 3)
            self.assertEqual(rows[1]["counterSource"], "token_count")
            with path.open("ab") as stream:
                stream.write(token_count(101, 180, 9300))
            self.assertEqual(read(103)[1]["rate"], 5)
            self.assertEqual(read(140)[1]["minute_tokens"], 180)
            self.assertIsNone(read(161)[1]["rate"])
        self.assertEqual(self.h.query({}, 103)["total"]["tokens"], 60)

    def test_ledger_counter_requires_valid_output_and_thread_scope(self):
        records = [token_count(75, 120, 120), token_count(76, 800, 920, thread_id="abc"),
                   token_count(77, -1, 121), token_count(78, 4000, 3999),
                   token_count(79, True, 125), token_count(80, 13, None),
                   event(81, "token_count", info=None), token_count(101, 60, 180)]
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json)")
            db.executemany("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                           [(r,) for r in records])
            db.execute("INSERT INTO thread_timeline_ledger VALUES('alias','other-pc',?)",
                       (token_count(99, 1200, 1200),))
        self.assertEqual(self.live()["rows"][-1]["minute_tokens"], 120)
        self.assertEqual(self.live(103)["rows"][-1]["minute_tokens"], 180)

    def test_delayed_counter_cannot_resurrect_or_duplicate_primary_output(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs / self.log.name).write_bytes(batch(45, 420, 420) + token_count(95, 420, 420))
        row = self.live(100)["rows"][-1]
        self.assertEqual(row["minute_tokens"], 420)
        self.assertNotIn("counterSource", row)
        self.assertIsNone(self.live(110)["rows"][-1]["rate"])

    def test_counter_zero_is_measured_and_older_replay_is_ignored(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs / self.log.name).write_bytes(token_count(80, 0, 40) + token_count(90, 30, 30))
        self.assertEqual(self.live()["rows"][-1]["rate"], 0)

    def test_equal_timestamp_batches_use_cumulative_output_to_identify_replays(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs / self.log.name).write_bytes(token_count(80, 120, 500) + token_count(80, 240, 740) +
                                          token_count(84, 240, 740) + token_count(91, 120, 741))
        self.assertEqual(self.live()["rows"][-1]["minute_tokens"], 360)

    def test_ledger_notice_replay_cannot_refresh_expired_output(self):
        entry = dict(method="thread/tokenUsage/updated", params={
            "threadId": "other-pc", "turnId": "t1",
            "tokenUsage": {"last": {"outputTokens": 600}, "total": {"outputTokens": 8000}}})
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json)")
            for t in (30, 76):
                entry["timestamp"] = json.loads(batch(t, 1, 1))["timestamp"]
                db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                           (json.dumps(entry),))
        self.assertIsNone(self.live()["rows"][-1]["minute_tokens"])

    def test_recent_output_overrides_a_catalog_entry_older_than_a_day(self):
        logs = self.home / "sessions/1970/01/01"
        logs.mkdir(parents=True)
        path = logs / self.log.name
        path.write_bytes(batch(80, 240, 240).replace(b"1970-01-01", b"1970-01-03"))
        self.assertEqual([r["minute_tokens"] for r in self.live(172900)["rows"]], [240])
        self.assertEqual(self.live(172940, 24)["rows"], [])

    def test_only_live_catalog_rows_in_range_and_no_external_file_access(self):
        self.assertEqual([r["origin"] for r in self.live(4000,24)["rows"] if "origin" in r],["remote-control"])
        self.assertEqual(self.live(4000,1)["rows"],[])
        self.catalog.write_bytes(b"damaged")
        view=self.live()
        self.assertEqual([r["rate"] for r in view["rows"]],[1.0])
        self.assertTrue(view.get("remoteUnavailable"))

    def test_notification_replays_count_last_batch_once_and_yield_to_raw_log(self):
        def notice(t,out,total):
            payload=dict(method="thread/tokenUsage/updated",
                         timestamp=json.loads(batch(t,1,1))["timestamp"],
                         params=dict(threadId="other-pc",turnId="t1",
                                     tokenUsage=dict(last=dict(outputTokens=out),total=dict(outputTokens=total))))
            return json.dumps(payload)
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,sequence,record_id,payload_json)")
            db.executemany("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?,?,?)",
                [(i,str(i),s) for i,s in enumerate([notice(65,600,7000),notice(67,600,7000),notice(88,60,7060)])])
        self.assertEqual(self.live()["rows"][-1]["minute_tokens"],660)
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',4,'4',?)",
                       (batch(65,600,600),))
        self.assertEqual(self.live()["rows"][-1]["minute_tokens"],660)

    def test_catalog_refresh_crossing_hour_filter_and_runner_with_old_timestamp(self):
        logs=self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs/self.log.name).write_bytes(batch(1,120,120).replace(b"T00:00:",b"T01:00:"))
        with LiveServer(0,b"",Monitor(self.home),self.h) as server, patch("preview.live.time.time",return_value=3640):
            with closing(sqlite3.connect(self.catalog)) as db,db:
                db.execute("UPDATE local_thread_catalog SET source_updated_at=1 WHERE thread_id='other-pc'")
            for hours in (1,24):
                rows=json.loads(server.read_sessions(hours))["rows"]
                self.assertEqual([r["rate"] for r in rows if r.get("origin")],[2])

    def test_new_sample_and_aged_out_tail_within_one_live_server(self):
        logs=self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path=logs/self.log.name
        path.write_bytes(batch(90,0,0))
        with LiveServer(0,b"",Monitor(self.home),self.h) as server:
            def measure(now):
                with patch("preview.live.time.time",return_value=now):
                    return json.loads(server.read_sessions(1))["rows"][-1]["rate"]
            self.assertEqual(measure(100),0)
            with path.open("ab") as log:
                log.write(batch(101,600,600))
            self.assertEqual(measure(102),10)
            self.assertIsNone(measure(161))

    def test_remote_turn_activity_overrides_stale_catalog_without_estimating_output(self):
        now = 1798443371
        thread = "12345678-1234-1234-1234-123456789012"
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("UPDATE local_thread_catalog SET thread_id=? WHERE thread_id='other-pc'",(thread,))
        folder = self.home/"Codex/Logs"/datetime.fromtimestamp(now,timezone.utc).strftime("%Y/%m/%d")
        folder.mkdir(parents=True)
        log = folder/"codex-desktop-test.log"
        def routed(t,method,error="null"):
            at = datetime.fromtimestamp(t,timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            return (f"{at} info [AppServerConnection] response_routed broadcastFallback=false "
                    f"conversationId={thread} durationMs=20 errorCode={error} method={method} requestId=secret\n")
        log.write_text(routed(now-5,"thread/read")+routed(now-4,"turn/start","-1"))
        with patch.dict(os.environ,LOCALAPPDATA=str(self.home)), LiveServer(0,b"",Monitor(self.home),self.h) as server:
            def read(at,hours=1):
                with patch("preview.live.time.time",return_value=at):
                    return json.loads(server.read_sessions(hours))["rows"]
            self.assertEqual(read(now),[])
            with log.open("a") as f:
                f.write(routed(now+1,"turn/start"))
            row, = read(now+3)
            self.assertEqual((row["catalogAt"],row["activityAt"]),(90,now+1))
            self.assertIsNone(row["minute_tokens"])
            self.assertIsNone(row["rate"])
            self.assertNotIn("secret",json.dumps(row))
            log.rename(folder/"codex-desktop-test-1.log")
            at = datetime.fromtimestamp(now+120,timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            log.write_text(f"{at} info [host-app-server-manager] Reasoning summary item completed "
                           f"itemId=x summary=secret summaryPartCount=0 threadId={thread} turnId=t\n")
            self.assertEqual(read(now+3602)[0]["activityAt"],now+120)
            self.assertEqual(read(now+3721),[])
            self.assertEqual(len(read(now+3721,24)),1)
            self.assertEqual(read(now+86521,24),[])

    def test_recent_active_turn_or_start_is_visible_but_stale_future_and_unpaired_are_not(self):
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.executescript("""
                CREATE TABLE active_chat_turns(thread_id,observed_at_ms);
                INSERT INTO active_chat_turns VALUES ('other-pc',99999000),('gone',99999000),
                    ('ssh-only',99999000),('other-pc',100100000);
            """)
        row, = self.live(100000)["rows"]
        self.assertEqual((row["activityAt"],row["rate"]),(99999,None))
        self.assertFalse(self.live(104000)["rows"])
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json)")
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                       (event(20,"task_started",turn_id="t").replace(b"1970-01-01",b"1970-01-03"),))
        row, = self.live(173000)["rows"]
        self.assertEqual((row["activityAt"],row["rate"]),(172820,None))
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                       (event(30,"task_complete",turn_id="t").replace(b"1970-01-01",b"1970-01-03"),))
        self.assertTrue(self.live(173000)["rows"][0]["finished"])

    def test_project_totals_distinguish_local_and_paired_directories(self):
        from preview.remote_history import RemoteHistory
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd='/private-root/Tools'")
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.executescript("""
                ALTER TABLE local_thread_catalog ADD cwd;
                UPDATE local_thread_catalog SET cwd='/private-root/Tools' WHERE host_id='host-private';
                UPDATE local_thread_catalog SET cwd='/other/Ignore' WHERE host_id='alias';
                CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json);
            """)
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                       (batch(80,120,120),))
        self.h.remote_usage = RemoteHistory(self.home)
        self.h.sync(100)
        self.h.sync(101)
        result = self.h.query(dict(view="projects",sort="tokens"),101)
        self.assertEqual(result["total"]["tokens"],180)
        remote,local = result["projects"]
        self.assertEqual((remote["remoteCount"],remote["tokens"],local["tokens"]),(1,120,60))
        self.assertIn("Tools",remote["name"])
        self.assertNotEqual(remote["name"],local["name"])
        for private in ("private-root","host-private","other-pc","Ignore"):
            self.assertNotIn(private,json.dumps(result))
        detail = self.h.query(dict(view="sessions",project=remote["key"]),101)
        self.assertEqual(detail["sessions"][0]["origin"],"remote-control")
        self.assertEqual(detail["total"]["tokens"],120)

    def test_desktop_history_counts_remote_evidence_once_across_views_and_restart(self):
        from preview.remote_history import RemoteHistory
        from preview.test_cycles import reading
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path = logs/self.log.name
        path.write_bytes(self.log.read_bytes()+batch(80,120,120))
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json)")
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                       (batch(80,120,120),))
        key = digest("other-pc")[:16]
        for i in range(2):
            self.h=History(self.home,self.file)
            self.h.remote_usage=RemoteHistory(self.home)
            self.h.observations[90]=reading(90,0,5)
            self.h.sync(101)
            self.h.sync(102)
            for view in ("calls","sessions","projects","performance","models","daily","export"):
                result = self.h.query({"view":view},102)
                self.assertEqual((result["total"]["tokens"],result["total"]["count"]),(180,2))
            detail=self.h.query({"view":"calls","key":key},102)
            self.assertEqual(detail["sessions"][0]["origin"],"remote-control")
            self.assertEqual(detail["sessions"][0]["name"],"重复标题")
            self.assertEqual(detail["items"][0]["inputs"],9000)
            self.assertEqual(detail["total"]["missing"],1)
            self.assertEqual(detail["total"]["remoteCount"],1)
            self.assertEqual(len(self.h.query({"view":"choices"},102)["sessions"]),2)
            self.assertEqual(len(self.h.query({"view":"choices","scope":"local"},102)["sessions"]),1)
            self.assertEqual(self.h.query({"view":"calls","scope":"local"},102)["total"]["tokens"],60)
            self.assertEqual(self.h.query({"view":"calls","kind":"issues"},102)["filtered"],0)
            self.assertNotIn("host-private",json.dumps(detail))
            self.assertNotIn("other-pc",json.dumps(detail))
            for view in ("months","weeks","months_export","weeks_export"):
                self.assertEqual(self.h.query({"view":view},102)["items"][0]["tokens"],180)
            self.assertEqual(self.h.report["plan"],"pro")
            self.assertEqual(self.h.query({"view":"quota"},102)["total"]["tokens"],60)
        with path.open("ab") as stream:
            stream.write(batch(103,24,144))
        self.h.sync(104)
        self.assertEqual(self.h.query({"view":"months"},104)["current"]["tokens"],204)
        self.h.sync(17*86400)
        self.assertEqual(self.h.query({"view":"calls","hours":"360"},17*86400)["filtered"],0)
        self.assertEqual(self.h.query({"view":"months"},17*86400)["current"]["tokens"],204)

    def test_notice_only_remote_is_unpriced_and_late_full_batch_replaces_it(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path=logs/self.log.name
        path.write_bytes(token_count(70,120,450)+token_count(72,120,450))
        self.h.sync(100)
        key = digest("other-pc")[:16]
        item,=self.h.query({"key":key},100)["items"]
        self.assertEqual((item["at"],item["tokens"],item["usd"],item["inputs"]),(70,120,None,None))
        with path.open("ab") as out:
            out.write(batch(65,120,450)+batch(85,60,510))
        self.h.sync(105)
        # Response 85 is a local batch from this provider and must not be billed twice.
        rows=self.h.query({"key":key},105)["items"]
        self.assertEqual([(c["at"],c["tokens"]) for c in rows],[(65,120)])
        self.assertEqual(self.h.query({"view":"months"},105)["current"]["tokens"],180)
        self.catalog.write_bytes(b"bad-catalog")
        self.h.sync(108)
        self.assertFalse(self.h.error)
        self.assertEqual(self.h.query({},108)["total"]["tokens"],180)

    def test_late_remote_batch_on_previous_day_clears_the_replaced_daily_total(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path = logs/self.log.name
        now = 3*86400+100
        path.write_bytes(token_count(70,120,450).replace(b"1970-01-01",b"1970-01-03"))
        self.h.sync(now)
        self.assertEqual(self.h.query({"view":"months"},now)["current"]["tokens"],180)
        path.write_bytes(batch(65,120,450))
        self.h.sync(now+3)
        self.assertEqual(self.h.query({"view":"months"},now+3)["current"]["tokens"],180)

    def test_clock_skew_and_late_matching_notice_do_not_drop_or_double_bill_a_batch(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        notice = dict(method="thread/tokenUsage/updated",timestamp=json.loads(batch(80,1,1))["timestamp"],
                      params=dict(threadId="other-pc",turnId="t1",
                                  tokenUsage=dict(last=dict(outputTokens=120),total=dict(outputTokens=500))))
        with closing(sqlite3.connect(self.catalog)) as db,db:
            db.execute("CREATE TABLE thread_timeline_ledger(host_id,thread_id,payload_json)")
            db.execute("INSERT INTO thread_timeline_ledger VALUES('host-private','other-pc',?)",
                       (json.dumps(notice),))
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["tokens"],180)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        (logs/self.log.name).write_bytes(batch(80,120,500)+batch(105,45,545))
        self.h.sync(102)
        self.assertEqual(self.h.query({},102)["total"]["tokens"],180)
        self.h.sync(106)
        self.assertEqual(self.h.query({},106)["total"]["tokens"],225)

    def test_direct_replay_uses_first_counter_for_timing_only_like_local_logs(self):
        from preview.remote_live import recent_session
        records = [event(65,"task_started",turn_id="t1"),batch(70,100,100),
                   token_count(76,100,100),token_count(78,100,100),batch(80,120,220)]
        session,provisional = recent_session("other-pc",records,100,since=0)
        self.assertFalse(provisional)
        self.assertEqual([(c.output,c.rate) for c in session.calls],[(100,20),(120,30)])

    def test_only_proven_pre_wait_estimates_change_when_remote_log_gains_timestamps(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path=logs/self.log.name
        path.write_bytes(event(65,"task_started",turn_id="t1")+batch(70,100,100)
                         +batch(80,120,220)+batch(90,180,400))
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE paired_batches SET batch=22 WHERE at=90")
        with path.open("ab") as stream:
            stream.write(token_count(76,100,100)+token_count(86,120,220))
        self.h.sync(101)
        rows=self.h.query({"key":digest("other-pc")[:16]},101)["items"]
        self.assertEqual([r["batch"] for r in rows],[22,30,20])

    def test_late_remote_timing_repairs_the_same_batch_without_overwriting_accounting(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        path = logs/self.log.name
        path.write_bytes(batch(80,120,120))
        self.h.sync(100)
        key = digest("other-pc")[:16]
        self.assertIsNone(self.h.query({"key":key},100)["items"][0]["batch"])
        path.write_bytes(event(76,"task_started",turn_id="t1")+batch(80,120,120))
        self.h.sync(101)
        row, = self.h.query({"key":key},101)["items"]
        self.assertEqual((row["batch"],row["inputs"],row["tokens"]),(30,9000,120))

    def test_remote_usage_without_turn_or_response_identifier_keeps_valid_measurement(self):
        from preview.remote_history import RemoteHistory
        self.h.remote_usage=RemoteHistory(self.home)
        logs = self.home/"sessions/1970/01/01"
        logs.mkdir(parents=True)
        orphan = record(70,"token_usage_record",dict(thread_id="other-pc",usage={"output_tokens":20}))
        (logs/self.log.name).write_bytes(orphan+orphan)
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["tokens"],80)
