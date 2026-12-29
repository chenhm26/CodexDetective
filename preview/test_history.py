import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from preview.history import History, retention_start
from test_codex_speed import event, usage


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "sessions").mkdir()
        self.path = self.home / "sessions" / "source.jsonl"
        self.index = self.home / "state_5.sqlite"
        self.file = self.home / "cache" / "history.sqlite"
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived,model_provider)")
            db.execute("INSERT INTO threads VALUES (?,?,?,?,?,0,?)",
                       ("abc","private-name","model",str(self.path),100,"test"))
        self.path.write_bytes(event(1,"task_started",turn_id="t1"))
        self.h = History(self.home, self.file)
        self.h.capture = self.home / "capture"

    def append(self, start, end):
        with self.path.open("ab") as f:
            for i in range(start, end):
                data = json.loads(usage(i, i, i*2))
                data["payload"].update(model="req",response_id="hidden-response-"+str(i))
                f.write(json.dumps(data,separators=(",",":")).encode()+b"\n")

    def insert_groups(self, count=47):
        finish = datetime(2026,12,21,12).timestamp()
        with closing(sqlite3.connect(self.file)) as db, db:
            for i in range(count):
                status,cat=[("名称不同","diff"),("未采集","missing"),("缺请求名","unknown")][i%3]
                at = finish-(i%13)*86400
                model = f"model-{i:03}"
                db.execute("INSERT INTO batches VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (str(i),f"{i:016x}",at,"sel",model,"reply","",status,cat,i+1,float(i+1)))
        return finish+10

    def test_empty_selected_session_shows_issue_count_across_local_sessions(self):
        now = self.insert_groups(3)
        result = self.h.query(dict(view="calls", kind="issues", key=f"{1:016x}", hours=360), now)
        self.assertEqual((result["filtered"],result["allIssues"]),(0,2))

    def test_sort_sessions_before_paging_and_validate_order(self):
        now = self.insert_groups()
        for sort in ("tokens", "avg"):
            params = dict(view="sessions", sort=sort, hours=360, page=2, size=10)
            rows = self.h.query(params, now)["sessions"]
            self.assertEqual([r["tokens"] for r in rows], list(range(37,27,-1)))
        for params in ({"view":"sessions","sort":"bad"}, {"view":"calls","sort":"usd"}):
            with self.assertRaises(ValueError):
                self.h.query(params, now)

    def test_project_uses_the_full_directory_and_drills_into_the_same_batches(self):
        self.priced(2)
        self.append(3,4)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd=?", (r"\\?\C:\private-root\Notes",))
            for i,cwd in enumerate(("c:/PRIVATE-root/notes/",r"D:\elsewhere\Notes",None),4):
                path = self.path.with_name(f"{i}.jsonl")
                path.write_bytes(usage(i,100,100,thread=str(i)))
                db.execute("INSERT INTO threads VALUES(?, 'same', 'model', ?, 90, 0, 'test', ?)",
                           (str(i),str(path),cwd))
        self.h.sync(100)
        data = self.h.query(dict(view="projects",sort="tokens"),100)
        self.assertEqual((data["filtered"],data["total"]["tokens"]),(3,333))
        self.assertEqual(len({p["name"] for p in data["projects"]}),3)
        self.assertNotIn("private-root",json.dumps(data).lower())
        self.assertNotIn("elsewhere",json.dumps(data))
        self.assertNotIn("private-name",json.dumps(data))
        project = data["projects"][0]
        self.assertTrue(project["name"].lower().startswith("notes"))
        self.assertEqual((project["sessionCount"],project["count"],project["tokens"]),(2,3,133))
        self.assertEqual((project["timed"],project["avg"],project["peak"]),(2,16.5,30))
        self.assertEqual((project["priced"],project["usd"]),(1,data["total"]["usd"]))
        query = dict(view="sessions",project=project["key"],sort="tokens")
        detail = self.h.query(query,100)
        self.assertEqual([s["tokens"] for s in detail["sessions"]],[100,33])
        self.assertEqual(detail["total"],{k:project[k] for k in detail["total"]})
        self.assertEqual(self.h.query(dict(query,start=3,end=4),100)["total"]["tokens"],3)
        unknown = next(p for p in data["projects"] if p["name"]=="未识别项目")
        self.assertEqual(self.h.query(dict(query,project=unknown["key"]),100)["filtered"],1)
        for file in self.file.parent.iterdir():
            self.assertNotIn(b"private-root",file.read_bytes().lower())

    def test_codex_assignments_split_shared_roots_and_combine_multiple_roots(self):
        self.append(2,4)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd=?", (r"\\?\C:\private-root\shared",))
            for i,directory in enumerate(("shared","other","shared","other"),4):
                path = self.path.with_name(f"{i}.jsonl")
                path.write_bytes(usage(i,100,100,thread=str(i)))
                db.execute("INSERT INTO threads VALUES(?, 'same', 'model', ?, 90, 0, 'test', ?)",
                           (str(i),str(path),"c:/private-root/"+directory))
        projects = {"hidden-a":{"name":"客户端","rootPaths":["C:/private-root/shared","C:/private-root/other"]},
                    "hidden-b":{"name":"管理端","rootPaths":["C:/private-root/shared"]}}
        assignments = {"abc":dict(projectKind="local",projectId="hidden-a"),
                       "4":dict(projectKind="local",projectId="hidden-b")}
        with closing(sqlite3.connect(self.home/".codex-global-state.sqlite")) as db,db:
            db.execute("CREATE TABLE settings(scope,key,value)")
            db.executemany("INSERT INTO settings VALUES('global',?,?)",
                           [("local-projects",json.dumps(projects)),
                            ("thread-project-assignments",json.dumps(assignments)),
                            ("projectless-thread-ids",'["7"]')])
        self.h.sync(100)
        data = self.h.query(dict(view="projects"),100)
        self.assertEqual({r["name"]:r["tokens"] for r in data["projects"]},
                         {"客户端":105,"管理端":100,"shared":100,"未识别项目":100})
        self.assertNotIn("hidden-",json.dumps(data))
        self.assertNotIn("private-root",json.dumps(data))
        self.assertNotIn("客户端",json.dumps(self.h.query(dict(view="export"),100),ensure_ascii=False))

    def test_native_project_id_overrides_the_directory_and_survives_archiving(self):
        self.append(2,4)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.executescript("""
                ALTER TABLE threads ADD cwd;
                ALTER TABLE threads ADD project_id;
                UPDATE threads SET cwd='/private/folder',project_id='hidden-id';
                CREATE TABLE projects(id,name);
                INSERT INTO projects VALUES('hidden-id','桌面工具');
            """)
        self.h.sync(100)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("UPDATE threads SET archived=1")
        self.h.sync(101)
        row, = self.h.query(dict(view="projects"),101)["projects"]
        self.assertEqual((row["name"],row["tokens"]),("桌面工具",5))

    def test_project_paging_sorts_all_groups_and_keeps_the_total(self):
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            for i in range(1,24):
                path = self.path.with_name(f"{i}.jsonl")
                path.write_bytes(usage(i,i,i,thread=str(i)))
                db.execute("INSERT INTO threads VALUES(?, 'same', 'model', ?, 90, 0, 'test', ?)",
                           (str(i),str(path),f"/home/project-{i}"))
        self.h.sync(100)
        q = dict(view="projects",sort="tokens",size=10)
        middle = self.h.query(dict(q,page=2),100)
        self.assertEqual([r["tokens"] for r in middle["projects"]],list(range(13,3,-1)))
        last = self.h.query(dict(q,page=99),100)
        self.assertEqual((last["filtered"],last["page"],len(last["projects"])),(23,3,3))
        self.assertEqual(last["total"],middle["total"])
        self.assertEqual(last["total"]["tokens"],sum(range(1,24)))

    def test_unreadable_project_settings_preserve_counts_and_directory_fallback(self):
        self.append(2,6)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd='/private/Tools'")
        self.h.sync(100)
        (self.home/".codex-global-state.sqlite").write_bytes(b"not a database")
        result = self.h.query(dict(view="projects"),100)
        self.assertTrue(result["projectsPartial"])
        self.assertEqual((result["projects"][0]["name"],result["total"]["count"]),("Tools",4))

    def test_projects_keep_old_rows_without_a_directory_and_validate_filters(self):
        now = self.insert_groups(3)
        self.h.sync(now)
        result = self.h.query(dict(view="projects",hours=360),now)
        row, = result["projects"]
        self.assertEqual((row["name"],row["sessionCount"],row["tokens"]),("未识别项目",3,6))
        self.assertEqual((row["diff"],row["unknown"],row["missing"]),(1,1,1))
        self.assertEqual(self.h.query(dict(view="projects",hours=360,start=now),now)["projects"],[])
        for params in (dict(view="sessions",project="../path"),dict(view="projects",key="a"*16),
                       dict(view="calls",project=row["key"]),dict(view="projects",sort="bad")):
            with self.assertRaises(ValueError):
                self.h.query(params,now)

    def test_project_query_avoids_rescanning_legacy_imports_for_every_paired_batch(self):
        from unittest.mock import patch
        key = "b"*16
        self.append(2,3)
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            uid,local = db.execute("SELECT uid,session FROM batches").fetchone()
            db.execute("INSERT INTO remote_sessions VALUES(?,'legacy')",(key,))
            db.executemany("""INSERT INTO batches VALUES(?,?,90,'','','','','','missing',99,NULL)""",
                           ((str(i),key) for i in range(600)))
            db.executemany("""INSERT INTO paired_batches VALUES(?,?,'remote',90,'','',1,NULL,
                               NULL,NULL,NULL,'direct','')""",
                           [(str(i),key) for i in range(600)]+[(uid,key),("shadow",local)])
            # Simulate an existing installation that still has the original view.
            db.executescript("""
                DROP VIEW measured_batches;
                CREATE VIEW measured_batches AS
                    SELECT b.*,a.inputs,a.cached,a.writes,NULL AS device
                    FROM local_batches b LEFT JOIN accounting a USING(uid)
                    UNION ALL
                    SELECT -p.rowid,p.uid,p.session,p.at,p.selected,p.requested,'','','','missing',
                           p.tokens,p.batch,p.inputs,p.cached,p.writes,p.device
                    FROM paired_batches p
                    WHERE NOT EXISTS (SELECT 1 FROM local_batches WHERE uid=p.uid)
                      AND NOT EXISTS (SELECT 1 FROM local_batches WHERE session=p.session);
            """)
        connect = sqlite3.connect
        def bounded(*args,**kwargs):
            db = connect(*args,**kwargs)
            # Bound SQLite work, independent of machine speed. A quadratic scan exceeds this.
            db.set_progress_handler(lambda:1,1_000_000)
            return db
        with patch("sqlite3.connect",side_effect=bounded):
            result = self.h.query(dict(view="projects"),100)
        row, = result["projects"]
        self.assertEqual((row["sessionCount"],row["count"],row["tokens"],row["remoteCount"]),(2,601,602,600))

    def test_paged_views_are_independent_and_totals_cover_the_whole_period(self):
        now = self.insert_groups()
        for view,field in [("sessions","sessions"),("models","models"),("performance","models"),
                           ("daily","days"),("calls","items")]:
            with self.subTest(view=view):
                params=dict(view=view,hours=360,size=10)
                pages=[self.h.query(dict(params,page=n),now) for n in range(1,3)]
                total = 13 if view=="daily" else 47
                rows = []
                for p in pages:
                    self.assertEqual(p["filtered"],total)
                    self.assertEqual(p["total"]["tokens"],1128)
                    self.assertEqual(p["pages"],(total+9)//10)
                    self.assertEqual(p["models"] if view!="models" else p["items"],[])
                    if view not in ("calls","sessions"):
                        self.assertEqual(p["sessions"],[])
                    if view in ("daily","performance"):
                        page = p["analysis"][field]
                        self.assertFalse(p["analysis"].get("models" if view=="daily" else "days"))
                    else:
                        page = p[field]
                    self.assertLessEqual(len(page),10)
                    rows.extend(page)
                self.assertEqual(len(rows),min(20,total))
                self.assertEqual(len(set(json.dumps(r,sort_keys=True) for r in rows)),len(rows))
                last=self.h.query(dict(params,page=900),now)
                self.assertEqual(last["page"],last["pages"])
                self.assertEqual(self.h.query(dict(params,page=1),now),pages[0])

    def test_issues_and_session_choices_are_not_limited_to_latest_ten(self):
        now=self.insert_groups()
        q=dict(view="calls",kind="issues",hours=360,page=2,size=10)
        data=self.h.query(q,now)
        self.assertEqual((data["filtered"],data["pages"],len(data["items"])),(31,4,10))
        self.assertTrue(all(r["category"] in ("diff","unknown") for r in data["items"]))
        self.assertEqual({r["key"] for r in data["items"]},{s["key"] for s in data["sessions"]})
        options=self.h.query({"view":"choices","hours":360},now)
        self.assertEqual(len(options["sessions"]),47)
        self.assertNotIn("tokens", options["sessions"][0])
        self.assertFalse(options["items"])
        self.assertEqual(self.h.query(dict(q,key=f"{45:016x}"),now)["filtered"],1)

    def test_export_includes_all_models_and_days_with_even_median(self):
        now=self.insert_groups()
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("UPDATE batches SET requested='model-000' WHERE uid='1'")
        q=dict(hours=360,size=10)
        data=self.h.query(dict(q,view="performance"),now)
        self.assertEqual(data["analysis"]["models"][0]["median"],1.5)
        full=self.h.query(dict(q,view="export"),now)
        self.assertEqual(len(full["analysis"]["models"]),46)
        self.assertEqual(len(full["analysis"]["days"]),13)
        self.assertFalse(full["items"])
        self.assertEqual(sum(r["tokens"] for r in full["analysis"]["days"]),1128)

    def test_cache_is_visible_during_initial_catchup(self):
        now=self.insert_groups()
        restarted=History(self.home,self.file)
        data=restarted.query({"view":"sessions","hours":360},now)
        self.assertTrue(data["ready"])
        self.assertTrue(data["refreshing"])
        self.assertEqual(data["filtered"],47)

    def test_validate_pagination_view(self):
        for q in (dict(view="other"),dict(view="daily",key="a"*16),dict(view="models",kind="issues")):
            with self.assertRaises(ValueError):
                self.h.query(q,100)

    def test_long_log_replay_and_paging(self):
        self.append(2,40)
        self.h.sync(100)
        self.h = History(self.home, self.file)
        self.h.sync(101)
        view = self.h.query({},101)
        self.assertEqual(view["total"]["count"],38)
        self.assertEqual(view["total"]["tokens"],sum(range(2,40)))
        self.assertEqual(view["total"]["peak"],39)
        self.assertEqual(view["total"]["avg"],20.5)
        self.assertEqual(view["total"]["timed"],38)
        self.assertEqual(len(view["items"]),20)
        second = self.h.query({"page":"2"},101)
        self.assertEqual([x["tokens"] for x in second["items"]], list(range(19,1,-1)))
        self.assertNotIn("hidden-response",json.dumps(view))
        for p in self.file.parent.iterdir():
            for private in (b"hidden-response-",b"private-name",b"source.jsonl"):
                self.assertNotIn(private,p.read_bytes())

    def test_short_tail_full_backfill_and_time_filter(self):
        self.append(2,22)
        with self.path.open("ab") as f:
            f.write(b'{"type":"response_item","body":"'+b"x"*600000+b'"}\n')
        self.append(22,25)
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["count"],23)
        view=self.h.query({"start":"20","end":"23"},100)
        self.assertEqual([x["tokens"] for x in view["items"]], [22,21,20])
        self.assertEqual(view["models"][0]["count"],3)
        self.assertEqual(self.h.query({"hours":"1"},3620)["total"]["count"],5)

    def test_resumed_thread_recovers_older_files_across_days_on_first_start(self):
        old = self.home / "sessions/1969/12/31/rollout-1969-12-31T23-59-59-abc.jsonl"
        new = self.home / "sessions/1970/01/01/rollout-1970-01-01T00-00-08-abc_123.jsonl"
        old.parent.mkdir(parents=True)
        new.parent.mkdir(parents=True)
        self.append(2,6)
        self.path.rename(old)
        with old.open("ab") as f:
            f.write(event(7,"task_complete"))
        self.path = new
        self.append(5,9)  # One response was copied when resuming.
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE threads SET rollout_path=?",(str(new),))
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["count"],7)
        self.assertFalse(self.h.query({},100)["sessions"][0]["finished"])
        self.append(9,10)
        self.h.sync(101)
        self.h = History(self.home, self.file)
        self.h.sync(102)
        self.assertEqual(self.h.query({},102)["total"]["tokens"],sum(range(2,10)))

    def test_old_synced_batches_are_preserved_but_excluded_from_all_local_views(self):
        self.append(2,5)
        self.h.sync(100)
        other = "b"*16
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS remote_sessions(session TEXT PRIMARY KEY, device TEXT NOT NULL)")
            db.execute("INSERT INTO remote_sessions VALUES (?,?)",(other,"legacy"))
            db.execute('''INSERT INTO batches VALUES('retired',?,88,'old','old','different','',
                        '名称不同','diff',9000,777)''',(other,))
            db.execute("INSERT INTO accounting VALUES('retired',99,99,0)")
        self.h = History(self.home,self.file)
        self.h.sync(101)
        data = self.h.query({"analysis":"1","quota":"1"},101)
        self.assertNotIn("devices",data)
        self.assertEqual(len(data["sessions"]),1)
        self.assertEqual((data["total"]["count"],data["total"]["tokens"]),(3,9))
        self.assertEqual([m["requested"] for m in data["models"]],["req"])
        self.assertEqual([m["model"] for m in data["analysis"]["models"]],["req"])
        self.assertEqual(sum(d["count"] for d in data["analysis"]["days"]),3)
        self.assertNotIn("old",json.dumps(data["quota"]))
        self.assertEqual(self.h.query({"kind":"issues"},101)["filtered"],0)
        self.assertEqual(self.h.query({"key":other},101)["filtered"],0)
        with closing(sqlite3.connect(self.file)) as db:
            self.assertEqual(db.execute("SELECT tokens FROM batches WHERE session=?",(other,)).fetchone(),(9000,))

    def test_uncaptured_batches_are_detail_only_even_across_pages(self):
        self.append(2,46)
        self.h.sync(100)
        detail = self.h.query({"kind":"missing","page":2},100)
        self.assertEqual((detail["filtered"],detail["pages"],len(detail["items"])),(44,3,20))
        result = self.h.query({"kind":"issues","key":detail["sessions"][0]["key"],"page":2},100)
        self.assertEqual((result["filtered"],result["page"],result["items"]),(0,1,[]))
        self.assertEqual(result["total"]["missing"],44)

    def test_capture_coverage_can_change_after_arrival(self):
        self.append(2,6)
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["total"]["missing"],4)
        self.h.capture.mkdir(parents=True, exist_ok=True)
        with (self.h.capture / "test.jsonl").open("w") as f:
            for i,model in [(2,"req"),(3,"other"),(4,None)]:
                digest=sha256(("hidden-response-"+str(i)).encode()).hexdigest()
                f.write(json.dumps(dict(sha256=digest,protocol="WS",model=model))+"\n")
        self.h.sync(101)
        result=self.h.query({"kind":"issues"},101)
        self.assertEqual(result["filtered"],2)
        self.assertEqual([r["category"] for r in result["items"]],["unknown","diff"])
        self.assertEqual(self.h.query({"kind":"missing"},101)["filtered"],1)
        self.assertEqual([result["total"][k] for k in ("matched","diff","missing","unknown")],[1,1,1,1])
        self.assertEqual(self.h.query({"kind":"diff"},101)["items"][0]["reported"],"other")

    def test_ended_session_is_still_queryable_without_source(self):
        self.append(2,6)
        self.h.sync(100)
        key=self.h.query({},100)["sessions"][0]["key"]
        with self.path.open("ab") as f:
            f.write(event(44,"task_complete"))
        self.h.sync(102)
        self.assertTrue(self.h.query({"key":key},102)["sessions"][0]["finished"])
        self.path.unlink()
        self.h.sync(103)
        self.assertEqual(self.h.query({"key":key},103)["total"]["count"],4)
        self.assertEqual(self.h.query({},103)["skipped"],1)
        self.h.sync(103+16*86400)
        self.assertEqual(self.h.query({},103+16*86400)["total"]["count"],0)

    def test_identical_responses_across_threads_count_once_and_incremental_append(self):
        self.append(2,12)
        other=self.path.with_name("other.jsonl")
        other.write_bytes(self.path.read_bytes().replace(b'"abc"',b'"other"'))
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("INSERT INTO threads VALUES (?,?,?,?,?,0,?)",
                       ("other","other","model",str(other),91,"test"))
        self.h.sync(101)
        self.append(12,13)
        self.h.sync(104)
        self.assertEqual(self.h.query({},104)["total"]["count"],11)

    def test_retry_after_index_write_error_does_not_lose_an_append(self):
        self.append(2,5)
        self.h.sync(100)
        self.append(5,6)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON batches BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.Error):
            self.h.sync(101)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("DROP TRIGGER blocked")
        self.h.sync(102)
        self.assertEqual(self.h.query({},102)["total"]["count"],4)

    def test_first_call_without_timing_contributes_tokens_but_not_zero_speed(self):
        self.path.write_bytes(usage(3,70,70)+usage(5,80,150))
        self.h.sync(100)
        total=self.h.query({},100)["total"]
        self.assertEqual((total["timed"],total["tokens"],total["avg"]),(1,150,40))

    def test_replay_recovers_only_missing_timing_without_losing_audit_evidence(self):
        self.path.write_bytes(usage(5,80,80)+usage(7,30,110))
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET status='同名',category='matched',reported='verified' WHERE at=5")
            db.execute("UPDATE batches SET batch=14.0 WHERE at=7")
        self.path.write_bytes(event(1,"task_started",turn_id="t1")+self.path.read_bytes())
        for _ in range(2):
            h = History(self.home,self.file)
            h.sync(100)
            data = h.query({"view":"projects"},100)["total"]
            self.assertEqual((data["timed"],data["matched"],data["tokens"],data["avg"]),(2,1,110,17))

    def test_compressed_resumed_segments_fill_a_missing_rate_once_and_stay_read_only(self):
        from test_codex_speed import zstd_frame
        folder = self.home/"sessions/1970/01/01"
        folder.mkdir(parents=True)
        older = folder/"rollout-1970-01-01T00-00-00-abc.jsonl.zst"
        older.write_bytes(zstd_frame(usage(2,11,11)))
        self.path.write_bytes(usage(5,80,80))
        self.h.sync(100)
        raw = event(1,"task_started",turn_id="t1")+self.path.read_bytes()
        compressed = self.path.with_suffix(".jsonl.zst")
        compressed.write_bytes(zstd_frame(raw))
        self.path.unlink()
        self.h.sync(101)
        self.h.sync(102)
        row = self.h.query({"view":"projects"},102)["total"]
        self.assertEqual((row["count"],row["tokens"],row["timed"],row["avg"]),(2,91,1,20))
        self.assertEqual(self.h.skipped,[])
        self.assertFalse(self.path.exists())
        self.assertEqual(compressed.read_bytes(),zstd_frame(raw))

    def test_bad_archive_does_not_partially_index_or_hide_a_replacement(self):
        from test_codex_speed import zstd_frame
        archive = self.path.with_suffix(".jsonl.zst")
        self.limit(2,10)
        full = self.path.read_bytes()+usage(4,99,99)
        self.path.unlink()
        archive.write_bytes(zstd_frame(full)[:-2])
        self.h.sync(100)
        self.assertEqual(self.h.query({},100)["filtered"],0)
        self.assertFalse(self.h.observations)
        self.assertEqual(len(self.h.skipped),1)
        archive.write_bytes(zstd_frame(usage(4,80,80)))
        self.h.sync(101)
        self.assertEqual(self.h.query({},101)["total"]["tokens"],80)

    def test_late_conflict_for_same_response_is_detected(self):
        self.append(2,3)
        self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"req"})
        self.h.sync(100)
        self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"other"})
        self.h.sync(101)
        self.assertEqual(self.h.query({},101)["total"]["diff"],1)

    def priced(self, second, inputs=200, cached=150, writes=10):
        data=json.loads(usage(second,30,30))
        data["payload"]["model"]="gpt-6.3-astra"
        data["payload"]["usage"].update(input_tokens=inputs,cached_input_tokens=cached,
                                         cache_write_input_tokens=writes)
        with self.path.open("ab") as f:
            f.write(json.dumps(data,separators=(",",":")).encode()+b"\n")

    def limit(self,second,percent,reset=900,plan="pro",bucket="codex",secondary=None):
        limits=dict(limit_id=bucket,plan_type=plan,account_id="private-account",secondary=secondary,
                    primary=dict(used_percent=percent,window_minutes=10080,resets_at=reset),
                    credits=dict(balance="250.50",has_credits=True,unlimited=False))
        with self.path.open("ab") as f:
            f.write(event(second,"token_count",rate_limits=limits))

    def test_legacy_history_backfills_usage_once_and_keeps_missing_costs_unknown(self):
        self.priced(2,272000)
        self.priced(3,272001)
        self.priced(4,120,150)
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("DROP TABLE IF EXISTS accounting")
        self.h=History(self.home,self.file)
        self.h.sync(102)
        self.h.sync(103)
        self.assertNotIn("quota",self.h.query({},103))
        quota=self.h.query({"quota":"1"},103)["quota"]
        self.assertIsNone(quota["report"])
        self.assertEqual(quota["period"],[
            dict(model="gpt-6.3-astra",long=0,count=1,inputs=272000,cached=150,writes=10,output=30),
            dict(model="gpt-6.3-astra",long=1,count=1,inputs=272001,cached=150,writes=10,output=30)])
        self.h.sync(16*86400)
        with closing(sqlite3.connect(self.file)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM accounting").fetchone()[0],0)

    def test_exact_costs_across_pages_and_grouped_views(self):
        for i in range(2,14):
            self.priced(i,272000 if i%2 else 272001)
        self.h.sync(100)
        short = (271840*8+150*.4+10*10+30*40)/1e6
        long = (271841*16+150*.8+10*20+30*60)/1e6
        calls=self.h.query(dict(view="calls",page=2,size=10),100)
        self.assertEqual([row["usd"] for row in calls["items"]],[short,long])
        self.assertEqual(calls["items"][0]["inputs"],272000)
        for view in ("sessions","projects","models","performance","daily","export"):
            data=self.h.query(dict(view=view),100)
            rows = data["sessions"]+data["models"]+data.get("projects",[])+[data["total"]]
            for group in data.get("analysis",{}).values():
                rows.extend(group)
            for row in rows:
                self.assertAlmostEqual(row["usd"],6*(short+long))
                self.assertEqual(row["priced"],12)

    def test_partial_pricing_and_unknown_values_are_visible(self):
        self.priced(2)
        self.priced(3,100,110)
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET requested='unknown' WHERE at=2")
        view=self.h.query(dict(view="calls"),100)
        self.assertEqual([r["usd"] for r in view["items"]],[None,None])
        self.assertEqual(view["total"]["priced"],0)
        self.assertIsNone(view["total"]["usd"])

    def test_week_costs_cover_whole_period_even_after_expiry_and_restart(self):
        self.limit(1,10,reset=604800)
        for t in [2,3,4,24]:
            self.priced(t)
        self.limit(25,0,reset=604824)
        self.priced(26)
        self.h.sync(100)
        self.h.sync(102)
        def cycles(now):
            return self.h.query(dict(view="quota",start=now-10,end=now),now)["quota"]["cycles"]
        rows=cycles(102)
        self.assertEqual([r["usageDays"] for r in rows],[1,1])
        self.assertEqual([r["count"] for r in rows],[2,3])
        self.assertEqual(rows[1]["end"],24)
        self.assertEqual((rows[1]["inputs"],rows[1]["cached"],rows[1]["tokens"]),(600,450,90))
        self.assertAlmostEqual(rows[1]["usd"],3*(40*8+150*.4+10*10+30*40)/1e6)
        self.h=History(self.home,self.file)
        self.h.sync(17*86400)
        self.assertEqual([r["count"] for r in cycles(17*86400)],[2,3])

    def test_weekly_pagination_keeps_missing_counts_and_zero_cost_distinct(self):
        self.limit(1,2,reset=604800)
        self.priced(2,100,110)
        for i in range(1,12):
            self.limit(30*i+1,1,reset=604800+30*i)
            self.priced(30*i+2)
        self.h.sync(400)
        old=self.h.query(dict(view="quota",page=2,size=10),401)["quota"]
        self.assertEqual((old["cycleCount"],old["cyclePages"],len(old["cycles"])),(12,2,2))
        self.assertEqual(old["cycles"][-1]["priced"],0)
        self.assertIsNone(old["cycles"][-1]["usd"])
        self.assertEqual(old["cycles"][-1]["tokens"],30)
        export=self.h.query(dict(view="export",start=31,end=64),401)["analysis"]
        self.assertEqual([w["start"] for w in export["cycles"]],[60,30])

    def test_quota_snapshot_uses_matching_limit_only_and_separate_period(self):
        self.limit(2,18,reset=880)
        self.limit(3,0)
        self.limit(4,1)
        self.priced(5)
        self.limit(6,7)
        self.priced(8)
        self.limit(9,7)
        self.limit(10,99,bucket="other")
        self.h.sync(100)
        q=self.h.query({"quota":"1","start":7,"end":10},100)["quota"]
        self.assertNotIn("private-account",json.dumps(q))
        self.assertEqual((q["report"]["plan"],q["report"]["balance"],q["report"]["at"]),("pro",250.5,9))
        w=q["report"]["windows"][0]
        self.assertEqual((w["minutes"],w["used"],w["reset"],w["delta"]),(10080,7,900,6))
        self.assertEqual((w["total"],w["sample"][0]["count"],q["period"][0]["count"]),(1,1,1))
        self.assertTrue(self.h.query({"quota":"1"},910)["quota"]["report"]["windows"][0]["expired"])

    def test_parallel_replies_can_lag_a_point_and_reset_times_round_differently(self):
        for t,p in enumerate([0,1,2,1,2,3,4,5,6,7],start=1):
            self.limit(t,p,reset=902 if t==6 else 900)
        self.h.sync(100)
        w=self.h.query({"quota":"1"},100)["quota"]["report"]["windows"][0]
        self.assertEqual((w["start"],w["end"],w["delta"]),(2,10,6))

    def test_limits_reset_independently_and_never_reuse_pre_reset_spend(self):
        week=dict(used_percent=32,window_minutes=10080,resets_at=999)
        self.limit(1,15,reset=660,plan="plus")
        self.limit(2,26,reset=660,plan="plus")
        self.limit(3,1,plan="plus")
        self.limit(4,2,plan="plus",secondary=dict(week,window_minutes=300))
        self.h.sync(100)
        windows=self.h.query({"quota":"1"},100)["quota"]["report"]["windows"]
        self.assertEqual([(w["minutes"],w["delta"]) for w in windows],[(10080,0),(300,0)])

    def test_retention_never_precedes_the_unix_epoch_on_windows(self):
        self.assertEqual(retention_start(100), 0)

    def test_account_switch_with_same_plan_and_reset_restarts_sample(self):
        self.limit(2,1)
        self.limit(3,12)
        self.priced(4)
        with self.path.open("ab") as f:
            f.write(event(5,"token_count",rate_limits=dict(plan_type="pro",account_id="second-private",
                    primary=dict(used_percent=18,window_minutes=10080,resets_at=900))))
        self.h.sync(100)
        view=self.h.query({"quota":"1"},100)["quota"]
        self.assertEqual(view["report"]["windows"][0]["delta"],0)
        self.assertNotIn("private",json.dumps(view))
        self.assertEqual(view["period"],[])

    def test_report_is_unpaged_and_excludes_private_fields(self):
        self.append(2,40)
        self.h.sync(100)
        report=self.h.query({"analysis":"1"},100)["analysis"]
        self.assertEqual(report["days"][0]["count"],38)
        self.assertEqual(report["models"][0]["median"],20.5)
        self.assertNotIn("private",json.dumps(report))
        self.assertNotIn("hidden-response",json.dumps(report))

    def test_slowdown_needs_two_groups_and_enough_comparable_history(self):
        from preview.analysis import slowdowns
        start=datetime(2026,12,22).timestamp()
        def row(at,rate,model="model"):
            return (model,"high",150,at,rate)
        prior=[row(start-86400*(1+i%3)-i,40) for i in range(30)]
        sample=[row(start+i,22) for i in range(19)]
        self.assertFalse(slowdowns(prior+sample+[row(start+20,21,"other-model")],start))
        sample.append(row(start+20,21))
        self.assertFalse(slowdowns(prior[:-1]+sample,start))
        self.assertEqual(slowdowns(prior+sample,start)[0]["baseline"],40)
        self.assertFalse(slowdowns(prior+sample+[row(start+21+i,40) for i in range(10)],start))
        compared = []
        self.assertFalse(slowdowns(prior+sample+[row(start+21+i,40) for i in range(10)],start,compared))
        self.assertEqual((compared[0]["baseline"],compared[0]["recent"]),(40,40))

    def test_retention_and_invalid_queries(self):
        date=datetime(2026,12,21,15,33)
        self.assertEqual(retention_start(date.timestamp()),(date.replace(hour=0,minute=0)-timedelta(days=14)).timestamp())
        for query in [{"page":"0"},{"key":"raw-id"},{"kind":"other"},{"size":"5000"},
                      {"start":"10","end":"5"},{"hours":"-1"}]:
            with self.assertRaises(ValueError):
                self.h.query(query,100)
