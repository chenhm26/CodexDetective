import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from preview.analysis import SpeedReview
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

    def project_groups(self, count=2400):
        with closing(sqlite3.connect(self.index)) as db,db:
            db.executescript("""
                ALTER TABLE threads ADD project_id;
                CREATE TABLE projects(id TEXT PRIMARY KEY,name);
            """)
            db.executemany("INSERT INTO projects VALUES(?,?)",[(str(i),f"Tool {i}") for i in range(24)])
            db.executemany("INSERT INTO threads(id,updated_at,project_id) VALUES(?,100,?)",
                           ((str(i),str(i%24)) for i in range(72)))
        with closing(sqlite3.connect(self.file)) as db,db:
            keys = [sha256(str(i).encode()).hexdigest()[:16] for i in range(72)]
            db.executemany("""INSERT INTO batches VALUES(?,?,?,'','gpt-6.3-astra','','','',
                               'missing',?,?)""",
                           ((str(i),keys[i%72],10+i%80,i%7,i%13 if i%4 else None) for i in range(count)))
            db.executemany("INSERT INTO accounting VALUES(?,0,0,0)",((str(i),) for i in range(count) if i%5))
        return dict(view="projects",size=10,start=0,end=100)

    def test_project_pages_and_resorts_do_not_reprice_an_unchanged_period(self):
        q = self.project_groups()
        with self.h.reuse_queries() as reader:
            first = self.h.query(q,100)
            self.assertEqual(first["filtered"],24)
            expected = []
            for sort,page in (("at",2),("tokens",999),("avg",1),("usd",3),("at",1)):
                params = dict(q,sort=sort,page=page)
                with self.h.reader_lock:
                    expected.append((params,self.h.query(params,100)))
            # No new history reader or price lookup is needed for another page.
            with patch.object(self.h,"open_reader",side_effect=AssertionError("reopening history")):
                reader.set_progress_handler(lambda:1,25000)
                for params,result in expected:
                    self.assertEqual(self.h.query(params,100),result)
            self.assertFalse(reader.in_transaction)

    def test_project_queries_follow_renames_reassignments_and_external_writes(self):
        q = self.project_groups()
        with self.h.reuse_queries():
            def check(params):
                data = self.h.query(params,100)
                with self.h.reader_lock:
                    self.assertEqual(data,self.h.query(params,100))
                return data
            q.update(size=50)
            first = check(q)
            with closing(sqlite3.connect(self.index)) as db,db:
                db.execute("UPDATE projects SET name='Renamed' WHERE id='0'")
            renamed = check(q)
            self.assertIn("Renamed",[p["name"] for p in renamed["projects"]])
            with closing(sqlite3.connect(self.index)) as db,db:
                db.execute("UPDATE threads SET project_id='1' WHERE project_id='0'")
            moved = check(q)
            self.assertEqual((moved["filtered"],moved["total"]),(23,first["total"]))
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("UPDATE batches SET tokens=tokens+1 WHERE uid='0'")
                db.execute("""INSERT INTO paired_batches VALUES('remote','aaaaaaaaaaaaaaaa','remote',
                              55,'','m',11,30,NULL,NULL,NULL,'direct','')""")
            self.assertEqual(check(q)["total"]["tokens"],first["total"]["tokens"]+12)
            check(dict(q,start=70))
            check(dict(q,start=92))
            check(q)

    def test_failed_project_refresh_does_not_replace_the_previous_mapping(self):
        q = self.project_groups()
        with self.h.reuse_queries() as db:
            first = self.h.query(q,100)
            with closing(sqlite3.connect(self.index)) as writer,writer:
                writer.execute("UPDATE threads SET project_id='1' WHERE project_id='0'")
            with patch("preview.history.format_totals",side_effect=sqlite3.OperationalError("interrupted")):
                with self.assertRaisesRegex(sqlite3.OperationalError,"interrupted"):
                    self.h.query(dict(q,start=16),100)
            self.assertFalse(db.in_transaction)
            self.assertEqual(self.h.query(q,100)["filtered"],first["filtered"]-1)
            for params in (dict(q,page=2),dict(q,start=16),dict(q,sort="usd")):
                data = self.h.query(params,100)
                with self.h.reader_lock:
                    self.assertEqual(data,self.h.query(params,100))

    def test_narrow_project_drill_avoids_unrelated_batches_and_reuses_grouped_sessions(self):
        q = self.project_groups(4800)
        with self.h.reuse_queries() as db:
            first,second = self.h.query(q,100)["projects"][:2]
            detail = dict(q,view="sessions",project=first["key"])
            with self.h.reader_lock:
                expected = self.h.query(detail,100)
            # Three sessions have only 1/24 of the batches. A scan of all
            # history or a fresh connection for each click exceeds the budget.
            with patch.object(self.h,"open_reader",side_effect=AssertionError("reopening history")):
                db.set_progress_handler(lambda:1,60000)
                try:
                    self.assertEqual(self.h.query(detail,100),expected)
                finally:
                    db.set_progress_handler(None,0)
                all_sessions = self.h.query(dict(q,view="sessions"),100)
                self.assertEqual(all_sessions["filtered"],72)
                db.set_progress_handler(lambda:1,9000)
                other = self.h.query(dict(detail,project=second["key"]),100)
                self.assertEqual(other["total"],{k:second[k] for k in other["total"]})
                selected = self.h.query(dict(detail,sort="tokens"),100)
                self.assertEqual(selected["total"],expected["total"])
                self.assertFalse(db.in_transaction)

    def test_selected_project_paging_rechecks_membership_and_keeps_global_totals_separate(self):
        q = self.project_groups()
        with closing(sqlite3.connect(self.index)) as writer,writer:
            writer.execute("UPDATE threads SET project_id=CASE WHEN CAST(project_id AS INTEGER)<12 THEN '0' ELSE '2' END")
        with self.h.reuse_queries():
            def check(params):
                data = self.h.query(params,100)
                with self.h.reader_lock:
                    self.assertEqual(data,self.h.query(params,100))
                return data
            all_sessions = dict(q,view="sessions")
            first,second = check(q)["projects"]
            for key in (first["key"],second["key"],"unknown",first["key"]):
                for page,sort in ((1,"tokens"),(2,"usd"),(999,"avg")):
                    check(dict(all_sessions,project=key,page=page,sort=sort))
            self.assertEqual(check(all_sessions)["filtered"],72)
            with closing(sqlite3.connect(self.index)) as writer,writer:
                writer.execute("UPDATE threads SET project_id=NULL WHERE project_id='0'")
            self.assertGreater(check(dict(all_sessions,project="unknown"))["filtered"],10)
            for p in (first,second):
                check(dict(all_sessions,project=p["key"],page=2,sort="usd"))
            self.assertEqual(check(q)["total"],check(all_sessions)["total"])
            self.assertEqual(check(dict(q,view="choices"))["filtered"],72)
            check(dict(q,view="calls"))

    def test_fixed_project_window_ignores_newer_output_but_includes_late_evidence(self):
        self.append(2,1802)
        with closing(sqlite3.connect(self.index)) as writer,writer:
            writer.execute("ALTER TABLE threads ADD cwd")
            writer.execute("UPDATE threads SET cwd='/private/current'")
        with self.h.reuse_queries() as db:
            self.h.sync(1802)
            q = dict(view="projects",start=0,end=1802)
            first = self.h.query(q,1802)
            detail = dict(q,view="sessions",project=first["projects"][0]["key"])
            self.h.query(detail,1802)
            self.append(1802,1804)
            self.h.sync(1804)
            with patch.object(self.h,"open_reader",side_effect=AssertionError("reopening history")):
                db.set_progress_handler(lambda:1,12000)
                try:
                    for params in (q,detail):
                        self.assertEqual(self.h.query(params,1804)["total"],first["total"])
                finally:
                    db.set_progress_handler(None,0)
            self.assertEqual(self.h.query(dict(detail,end=1804),1804)["total"]["count"],1802)
            self.h.reports.add_response({"object":"response","id":"hidden-response-8","model":"other"})
            self.h.sync(1805)
            for params in (detail,q):
                self.assertEqual(self.h.query(params,1805)["total"]["diff"],1)

    def test_alternating_projects_and_all_sessions_prices_each_batch_just_once(self):
        q = self.project_groups()
        for first,next_view in (("projects","sessions"),("sessions","projects")):
            with self.subTest(first=first),self.h.reuse_queries() as db:
                data = self.h.query(dict(q,view=first),100)
                def no_prices(action,table,*_):
                    if action==sqlite3.SQLITE_READ and table=="api_rates":
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                db.set_authorizer(no_prices)
                other = self.h.query(dict(q,view=next_view,sort="tokens"),100)
                self.assertEqual(other["total"],data["total"])
                with self.h.reader_lock:
                    self.assertEqual(other,self.h.query(dict(q,view=next_view,sort="tokens"),100))

    def test_project_rollup_preserves_zero_missing_and_half_step_speeds(self):
        q = self.project_groups(144)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET batch=CASE WHEN rowid<=72 THEN 1.1 ELSE 3.0 END, tokens=0")
            db.execute("DELETE FROM accounting WHERE CAST(uid AS INTEGER)%24=0")
            db.execute("UPDATE batches SET batch=NULL WHERE CAST(uid AS INTEGER)%24=1")
        q.update(sort="avg",size=50)
        with self.h.reuse_queries():
            data = self.h.query(q,100)
            with self.h.reader_lock:
                self.assertEqual(data,self.h.query(q,100))
            rows = {r["name"]:r for r in data["projects"]}
            self.assertIsNone(rows["Tool 0"]["usd"])
            self.assertEqual(rows["Tool 1"]["usd"],0)
            self.assertIsNone(rows["Tool 1"]["avg"])
            for row in data["projects"]:
                result = self.h.query(dict(q,view="sessions",project=row["key"]),100)
                self.assertEqual(result["total"],{k:row[k] for k in result["total"]})

    def test_project_resolution_only_parses_each_shared_folder_once_per_query(self):
        from preview import projects
        self.append(2,4)
        self.h.sync(100)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd='/private/Shared'")
            db.executemany("INSERT INTO threads(id,updated_at,cwd) VALUES(?,90,'/private/Shared')",
                           ((str(i),) for i in range(100)))
        with patch.object(projects,"directory",wraps=projects.directory) as resolve:
            first = self.h.query(dict(view="projects"),100)
            self.assertEqual(resolve.call_count,1)
        self.assertEqual(first["projects"][0]["name"],"Shared")
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("UPDATE threads SET cwd='/private/Other' WHERE id='abc'")
        self.assertEqual(self.h.query(dict(view="projects"),100)["projects"][0]["name"],"Other")

    def test_malformed_project_settings_keep_valid_assignments_and_fallbacks(self):
        self.append(2,4)
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("ALTER TABLE threads ADD cwd")
            db.execute("UPDATE threads SET cwd='/private/One'")
            for i in (4,5):
                path = self.path.with_name(f"{i}.jsonl")
                path.write_bytes(usage(i,i,i,thread=str(i)))
                db.execute("INSERT INTO threads VALUES(?,'task','model',?,90,0,'test','/private/Two')",
                           (str(i),str(path)))
        self.h.sync(100)
        settings = self.home/".codex-global-state.sqlite"
        with closing(sqlite3.connect(settings)) as db,db:
            db.execute("CREATE TABLE settings(scope,key,value)")
            db.executemany("INSERT INTO settings VALUES('global',?,?)",[
                ("local-projects",json.dumps({"ok":{"name":"Current"}})),
                ("thread-project-assignments",json.dumps({"abc":{"projectKind":"local","projectId":"ok"},
                                                         "4":None})),
                ("projectless-thread-ids",'["5"]'),
                ("app-server-project-id-by-legacy-project-id-by-host","{")])
        data = self.h.query(dict(view="projects"),100)
        self.assertTrue(data["projectsPartial"])
        self.assertEqual({p["name"]:p["tokens"] for p in data["projects"]},
                         {"Current":5,"Two":4,"未识别项目":5})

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

    def test_detail_merges_tied_times_without_losing_or_double_counting_paired_rows(self):
        key = "b"*16
        self.append(2,27)
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            uid,local = db.execute("SELECT uid,session FROM batches LIMIT 1").fetchone()
            db.execute("UPDATE batches SET at=50")
            db.executemany("""INSERT INTO paired_batches VALUES(?,?,'device',50,'','m',?,2,
                              NULL,NULL,NULL,'direct','')""",
                           [(f'p{i}',key,100+i) for i in range(21)]+[(uid,key,8000),('shadow',local,9000)])
        q = dict(view="calls",size=10)
        pages = [self.h.query(dict(q,page=p),100) for p in range(1,6)]
        self.assertEqual([r["tokens"] for page in pages for r in page["items"]],
                         list(range(26,1,-1))+list(range(100,121)))
        self.assertFalse(any("seq" in r or "uid" in r for page in pages for r in page["items"]))
        self.assertEqual(self.h.query(dict(q,scope="local"),100)["filtered"],25)
        self.assertEqual(self.h.query(dict(q,key=key),100)["filtered"],21)

    def test_local_views_only_check_paired_timestamps_until_a_remote_batch_is_in_range(self):
        self.priced(10)
        self.h.sync(20)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("""INSERT INTO paired_batches VALUES('r','bbbbbbbbbbbbbbbb','R',30,
                          '','demo',12,3,NULL,NULL,NULL,'direct','')""")
        with self.h.reuse_queries() as db:
            def timestamps_only(action,table,column,*_):
                if action==sqlite3.SQLITE_READ and table=="paired_batches" and column!="at":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(timestamps_only)
            for view in ("calls","sessions","models","performance","daily","choices"):
                with self.subTest(view=view):
                    self.assertEqual(self.h.query(dict(view=view,end=30),35)["filtered"],1)
            local = self.h.query(dict(view="calls",scope="local"),35)
            self.assertEqual(local["total"]["count"],1)
            db.set_authorizer(None)
            merged = self.h.query(dict(view="calls"),35)
            self.assertEqual((merged["total"]["count"],merged["total"]["remoteCount"]),(2,1))

    def test_local_summary_and_detail_share_one_price_calculation_when_no_paired_rows_apply(self):
        self.append(2,1502)
        self.h.sync(1600)
        with self.h.reuse_queries() as db:
            first = self.h.query(dict(view="calls"),1600)
            db.set_progress_handler(lambda:1,30000)
            self.assertEqual(self.h.query(dict(view="calls",scope="local"),1600),first)

    def test_next_page_and_sparse_issue_filter_do_not_rescan_the_period(self):
        self.append(2,2002)
        self.h.sync(3000)
        self.h.reports.add_response({"object":"response","id":"hidden-response-3","model":"other"})
        self.h.sync(3001)
        q = dict(view="calls",size=20)
        with self.h.reuse_queries() as db:
            self.h.query(q,3001)
            self.h.query(dict(q,scope="local"),3001)
            # Bound SQLite instructions, not elapsed time. A full rescan exceeds this.
            db.set_progress_handler(lambda:1,30000)
            following = self.h.query(dict(q,page=2),3002)
            issues = self.h.query(dict(q,scope="local",kind="issues"),3002)
            self.assertEqual((following["items"][0]["tokens"],issues["items"][0]["tokens"]),(1981,3))
            self.assertFalse(db.in_transaction)

    def test_last_detail_page_starts_at_the_nearest_end_and_prices_only_its_rows(self):
        self.append(2,2005)
        self.h.sync(3000)
        with self.h.reuse_queries() as db:
            q = dict(view="calls",size=20)
            self.h.query(q,3000)
            db.set_progress_handler(lambda:1,30000)
            last = self.h.query(dict(q,page=9999),3001)
            self.assertEqual((last["page"],last["pages"],last["filtered"]),(101,101,2003))
            self.assertEqual([r["tokens"] for r in last["items"]],[4,3,2])
            self.assertEqual([r["tokens"] for r in self.h.query(dict(q,page=100),3001)["items"]],
                             list(range(24,4,-1)))

    def test_middle_page_skips_accounting_for_batches_before_the_requested_page(self):
        self.append(2,3002)
        self.h.sync(3200)
        with self.h.reuse_queries() as db:
            q = dict(view="calls",size=20)
            self.assertEqual(self.h.query(q,3200)["filtered"],3000)
            db.set_progress_handler(lambda:1,100000)
            middle = self.h.query(dict(q,page=76),3200)
            self.assertEqual([r["tokens"] for r in middle["items"]],list(range(1501,1481,-1)))

    def test_ongoing_output_only_totals_new_and_expiring_batches(self):
        self.append(2,2402)
        with self.h.reuse_queries() as db:
            self.h.sync(2402)
            first = self.h.query(dict(view="calls"),2402)
            key = first["items"][0]["key"]
            windows = [dict(view="calls"),dict(view="calls",scope="local"),
                       dict(view="calls",key=key,start=102.5)]
            for q in windows:
                self.h.query(q,2402)
            for now in (2403,2404,2405):
                self.append(now-1,now)
                self.h.sync(now)
                for q in windows:
                    if "start" in q:
                        q["start"] += 1
                    db.set_progress_handler(lambda:1,35000)
                    try:
                        result = self.h.query(q,now)
                    finally:
                        db.set_progress_handler(None,0)
                    with self.h.reader_lock:
                        self.assertEqual(result,self.h.query(q,now))

    def test_reused_totals_recover_from_late_replies_older_inserts_and_external_edits(self):
        self.append(2,10)
        with self.h.reuse_queries():
            def verify(now):
                self.h.sync(now)
                q = dict(view="calls",kind="issues")
                actual = self.h.query(q,now)
                with self.h.reader_lock:
                    self.assertEqual(actual,self.h.query(q,now))
                return actual["total"]
            verify(11)
            self.h.reports.add_response({"object":"response","id":"hidden-response-3","model":"other"})
            self.append(12,13)
            self.assertEqual(verify(13)["diff"],1)
            self.append(10,12)
            self.assertEqual(verify(14)["count"],11)
            with closing(sqlite3.connect(self.file)) as other,other:
                other.execute("UPDATE batches SET tokens=9000,batch=NULL WHERE at=6")
            self.append(15,16)
            self.assertEqual(verify(16)["tokens"],sum(range(2,13))+8994+15)
            self.append(17,18)
            with self.h.reader_lock:
                self.h.sync(18)
            self.append(19,20)
            self.assertEqual(verify(20)["at"],19)

    def test_interrupted_sync_does_not_publish_unverified_summary_changes(self):
        self.append(2,8)
        q = dict(view="calls")
        with self.h.reuse_queries():
            self.h.sync(10)
            self.assertEqual(self.h.query(q,10)["total"]["missing"],6)
            self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"other"})
            with patch("preview.history.refresh_days",side_effect=sqlite3.OperationalError("busy")):
                with self.assertRaisesRegex(sqlite3.OperationalError,"busy"):
                    self.h.sync(11)
            self.append(12,13)
            self.h.sync(13)
            total = self.h.query(q,13)["total"]
            self.assertEqual((total["count"],total["diff"],total["missing"]),(7,1,6))

    def test_empty_leading_minute_does_not_consume_the_saved_charges(self):
        self.priced(80)
        with self.h.reuse_queries():
            q = dict(view="calls",start=2)
            for now in (81,83,85):
                self.priced(now)
                self.h.sync(now)
                actual = self.h.query(q,now)
                with self.h.reader_lock:
                    self.assertEqual(actual,self.h.query(q,now))

    def test_rolling_summary_keeps_integer_charges_nulls_and_sql_speed_rounding(self):
        for i in range(58,64):
            self.priced(i,100,100,0)
        with self.h.reuse_queries():
            self.h.sync(65)
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("UPDATE batches SET batch=CASE WHEN at<60 THEN 3.15 ELSE 1.05 END")
            for now in (66,67,68,69):
                self.priced(now,50,60 if now==67 else 10,5)
                self.h.sync(now)
                for start in (56.5,59,60,61):
                    q = dict(view="calls",start=start)
                    result = self.h.query(q,now)
                    with self.h.reader_lock:
                        self.assertEqual(result,self.h.query(q,now))

    def test_reused_summaries_follow_window_boundaries_writes_and_session_names(self):
        self.append(2,8)
        self.h.sync(100)
        q = dict(view="calls")
        with self.h.reuse_queries():
            for start,end,n in [(1,5,3),(2,5,3),(2.1,5,2),(2,5.1,4),(1,5,3)]:
                data = self.h.query(dict(q,start=start,end=end),100)
                self.assertEqual((data["filtered"],data["total"]["count"],len(data["items"])),(n,n,n))
            summary = self.h.query(dict(view="sessions"),100)
            key = summary["sessions"][0]["key"]
            self.h.labels[key]["name"] = "Renamed"
            summary["total"]["tokens"] = -1
            summary["sessions"][0]["tokens"] = -1
            fresh = self.h.query(dict(view="sessions"),101)
            self.assertEqual((fresh["total"]["tokens"],fresh["sessions"][0]["tokens"],
                              fresh["sessions"][0]["name"]),(27,27,"Renamed"))
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("UPDATE batches SET tokens=17 WHERE at=7")
            self.assertEqual(self.h.query(q,102)["total"]["tokens"],37)
            self.assertEqual(self.h.query(dict(view="sessions"),102)["sessions"][0]["tokens"],37)
            self.h.reports.add_response({"object":"response","id":"hidden-response-4","model":"other"})
            self.h.sync(103)
            self.assertEqual(self.h.query(dict(q,kind="issues"),103)["filtered"],1)
            self.assertEqual(self.h.query(dict(view="models"),103)["filtered"],2)
            self.append(8,9)
            self.h.sync(104)
            self.assertEqual(self.h.query(q,104)["total"]["count"],7)

    def test_reused_reader_advances_paired_time_bounds_and_does_not_block_another_read(self):
        with closing(sqlite3.connect(self.file)) as db,db:
            db.executemany("""INSERT INTO paired_batches VALUES(?,'bbbbbbbbbbbbbbbb','device',?,'','m',10,
                              NULL,NULL,NULL,NULL,'direct','')""",[("x",50),("y",70)])
        q = dict(view="calls")
        with self.h.reuse_queries():
            self.assertEqual(self.h.query(q,60)["filtered"],1)
            self.assertEqual(self.h.query(q,70)["filtered"],2)
            self.assertEqual(self.h.query(dict(q,start=51),80)["filtered"],1)
            self.assertEqual(self.h.query(dict(q,scope="local"),80)["filtered"],0)
            with self.h.reader_lock:
                self.assertEqual(self.h.query(q,80)["total"]["tokens"],20)

    def test_cold_group_pages_and_export_price_each_breakdown_once(self):
        now = self.insert_groups(41)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET requested='gpt-6.3-astra' WHERE rowid%3=0")
            db.execute("INSERT INTO accounting SELECT uid,272001,150,10 FROM batches WHERE rowid%2=0")
            db.execute("UPDATE batches SET batch=CASE WHEN rowid%3=0 THEN 1.05 ELSE 3.15 END")
            db.execute("""INSERT INTO paired_batches VALUES('p','bbbbbbbbbbbbbbbb','remote',?,
                          '','gpt-6.3-astra',20,NULL,100,0,0,'direct','')""",(now-1,))
        params = dict(hours=360,page=999,size=10)
        expected = self.h.query(dict(params,view="calls"),now)["total"]
        statements = []
        connect = sqlite3.connect
        def traced(*args,**kwargs):
            db = connect(*args,**kwargs)
            db.set_trace_callback(statements.append)
            return db
        for view in ("sessions","projects","models","daily","performance","export"):
            with self.subTest(view=view),patch("sqlite3.connect",side_effect=traced):
                statements.clear()
                data = self.h.query(dict(params,view=view),now)
                self.assertEqual(data["total"],expected)
                self.assertNotIn("nano",json.dumps(data))
                self.assertEqual(sum("sum(nano)" in sql for sql in statements),2 if view=="export" else 1)

    def test_group_total_preserves_rounding_and_seeds_incremental_detail_queries(self):
        self.append(2,2002)
        with self.h.reuse_queries() as db:
            self.h.sync(2002)
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("UPDATE batches SET batch=CASE WHEN rowid%2=0 THEN 1.1 ELSE 3.0 END")
                writer.execute("UPDATE batches SET session='aaaaaaaaaaaaaaaa' WHERE rowid%2=0")
            self.h.sync(2003)
            first = self.h.query(dict(view="sessions"),2003)
            with self.h.reader_lock:
                self.assertEqual(first["total"],self.h.query(dict(view="calls"),2003)["total"])
            self.append(2004,2005)
            self.h.sync(2005)
            db.set_progress_handler(lambda:1,35000)
            self.assertEqual(self.h.query(dict(view="calls"),2005)["filtered"],2001)

    def test_empty_group_page_still_reports_zero_counts_and_unknown_price(self):
        expected = self.h.query(dict(view="calls"),100)["total"]
        with self.h.reuse_queries():
            for view in ("sessions","projects","models","daily","performance","export"):
                self.assertEqual(self.h.query(dict(view=view),100)["total"],expected)

    def test_daily_converts_only_the_edges_of_each_local_day(self):
        now = self.insert_groups(3003)
        q = dict(view="daily",hours=360)
        expected = self.h.query(q,now)
        converted = []
        def local_day(at,*_):
            converted.append(at)
            return datetime.fromtimestamp(at).date().isoformat()
        with self.h.reuse_queries() as db:
            db.create_function("date",3,local_day)
            self.assertEqual(self.h.query(q,now),expected)
            self.assertLessEqual(len(converted),30)

    def test_daily_splits_a_range_when_sqlite_observes_a_different_midnight(self):
        start = datetime(2026,12,22).timestamp()
        self.add_speeds(("model","high",150,start+i,10) for i in (0,3599.9999,3600,3601))
        with self.h.reuse_queries() as db:
            db.create_function("date",3,lambda at,*_:datetime.fromtimestamp(at-3600).date().isoformat())
            days = self.h.query(dict(view="daily",start=start,end=start+3601),start+5000)["analysis"]["days"]
            self.assertEqual([(d["day"],d["count"]) for d in days],[("2026-12-22",1),("2026-12-21",2)])

    def test_daily_pages_share_the_period_and_return_independent_model_lists(self):
        now = self.insert_groups(3003)
        q = dict(view="daily",hours=360,size=10)
        first = self.h.query(q,now)
        last = self.h.query(dict(q,page=999),now+2)
        with self.h.reuse_queries() as db:
            data = self.h.query(q,now)
            self.assertEqual(data,first)
            data["analysis"]["days"][0]["models"].clear()
            data["analysis"]["days"][0]["tokens"] = -1
            db.set_progress_handler(lambda:1,20000)
            self.assertEqual(self.h.query(dict(q,page=999),now+2),last)
            self.assertEqual(self.h.query(q,now),first)

    def test_daily_appends_read_only_new_batches_and_merge_model_names(self):
        self.append(2,2002)
        q = dict(view="daily")
        with self.h.reuse_queries() as db:
            self.h.sync(2100)
            self.h.query(q,2100)
            self.priced(2101)
            self.append(2102,2103)
            self.h.sync(2103)
            db.set_progress_handler(lambda:1,30000)
            result = self.h.query(q,2103)
            with self.h.reader_lock:
                self.assertEqual(result,self.h.query(q,2103))
            self.assertEqual(result["analysis"]["days"][-1]["models"],["gpt-6.3-astra","req"])

    def test_daily_windows_track_fractional_edges_and_remote_corrections(self):
        now = self.insert_groups(47)
        q = dict(view="daily",hours=360,size=10)
        def compare(**params):
            opts = dict(q,**params)
            with self.h.reader_lock:
                expected = self.h.query(opts,now)
            self.assertEqual(self.h.query(opts,now),expected)
        with self.h.reuse_queries():
            compare()
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("""INSERT INTO paired_batches VALUES('r','bbbbbbbbbbbbbbbb','remote',?,
                    '','gpt-6.3-astra',20,1.05,100,0,0,'direct','')""",(now-1.5,))
            for end in (now-1.5,now,now-1.5,now,now-10,now-9.99,now):
                compare(end=end,page=2)
            compare(start=now-86400)
            compare(start=now-20*86400)
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("UPDATE batches SET requested='edited',tokens=17 WHERE uid='0'")
                db.execute("UPDATE paired_batches SET uid='2'")
            compare()
            compare(page=999)

    def test_daily_regroups_when_only_the_local_calendar_changes(self):
        midnight = datetime(2026,12,22).timestamp()
        self.add_speeds(("model","high",150,midnight+i,10) for i in (-60,60))
        now = midnight+600
        q = dict(view="daily",hours=24)
        class Shifted(datetime):
            @classmethod
            def fromtimestamp(cls, at):
                return super().fromtimestamp(at)+timedelta(hours=2)
            def timestamp(self):
                return super().timestamp()-7200
        with self.h.reuse_queries() as db:
            # Change only this reader and the Python clock, never the system timezone.
            clock = datetime
            db.create_function("date",3,lambda at,*_:clock.fromtimestamp(at).date().isoformat())
            self.assertEqual(self.h.query(q,now)["filtered"],2)
            clock = Shifted
            with patch("preview.history.datetime",Shifted):
                data = self.h.query(q,now)
            self.assertEqual([(d["day"],d["count"]) for d in data["analysis"]["days"]],[("2026-12-22",2)])

    def test_daily_preserves_zero_missing_and_late_updates_at_the_previous_end(self):
        start = self.speed_day(0,0)
        self.add_speeds([("unknown","high",100,start-5,10),
                         ("gpt-6.3-astra","high",0,start+5,10)])
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("INSERT INTO accounting VALUES('speed-2',0,0,0)")
        now = start+100
        q = dict(view="daily")
        with self.h.reuse_queries():
            self.h.sync(now)
            result = self.h.query(q,now)
            self.assertEqual([r["usd"] for r in result["analysis"]["days"]],[0,None])
            self.append_speeds(start+4,1,20)
            self.h.sync(now+1)
            result = self.h.query(q,now+1)
            self.assertEqual([r["count"] for r in result["analysis"]["days"]],[2,1])
            with self.h.reader_lock:
                self.assertEqual(result,self.h.query(q,now+1))

    def test_first_session_page_limits_sorted_results_without_ranking_every_session(self):
        now = self.insert_groups(1200)
        with self.h.reuse_queries() as db:
            db.set_progress_handler(lambda:1,425000)
            result = self.h.query(dict(view="sessions",hours=360,sort="tokens",size=10),now)
            self.assertEqual((result["pages"],result["sessions"][0]["tokens"]),(120,1200))

    def test_new_session_pages_seek_without_regrouping_or_reading_skipped_rows(self):
        now = self.insert_groups(3003)
        q = dict(view="sessions",hours=360,size=20,sort="tokens")
        with self.h.reuse_queries() as db:
            self.h.query(q,now)
            db.set_progress_handler(lambda:1,25000)
            middle = self.h.query(dict(q,page=76),now)
            last = self.h.query(dict(q,page=9999,size=100),now)
            self.assertEqual([r["tokens"] for r in middle["sessions"]],list(range(1503,1483,-1)))
            self.assertEqual([r["tokens"] for r in last["sessions"]],[3,2,1])
            self.assertEqual((last["page"],last["pages"],last["total"]["count"]),(31,31,3003))
            self.assertFalse(db.in_transaction)

    def test_resorted_session_pages_keep_ties_nulls_and_zero_prices_without_repricing(self):
        now = self.insert_groups(57)
        with closing(sqlite3.connect(self.file)) as writer,writer:
            writer.execute("UPDATE batches SET requested='gpt-6.3-astra',tokens=rowid%3")
            writer.execute("UPDATE batches SET batch=CASE WHEN rowid%2 THEN rowid%4 END")
            writer.execute("INSERT INTO accounting SELECT uid,0,0,0 FROM batches WHERE rowid%5!=0")
        q = dict(view="sessions",hours=360,size=10)
        with self.h.reuse_queries() as db:
            self.h.query(q,now)
            def no_prices(action,table,*_):
                if action==sqlite3.SQLITE_READ and table=="api_rates":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(no_prices)
            for sort in ("avg","tokens","usd","at"):
                for page in (1,3,6,999):
                    params = dict(q,sort=sort,page=page)
                    result = self.h.query(params,now)
                    with self.h.reader_lock:
                        self.assertEqual(result,self.h.query(params,now))

    def test_opening_details_and_the_selector_reuses_a_long_sessions_summary(self):
        self.append(2,2002)
        self.h.sync(2010)
        self.h.reports.add_response({"object":"response","id":"hidden-response-9","model":"other"})
        self.h.sync(2011)
        with self.h.reuse_queries() as db:
            first = self.h.query(dict(view="sessions",sort="avg"),2011)
            key = first["sessions"][0]["key"]
            db.set_progress_handler(lambda:1,35000)
            choices = self.h.query(dict(view="choices"),2012)
            details = self.h.query(dict(view="calls",key=key,kind="issues"),2012)
            self.assertEqual([row["key"] for row in choices["sessions"]],[key])
            self.assertEqual(details["total"],first["total"])
            self.assertEqual((details["filtered"],details["items"][0]["tokens"]),(1,9))

    def test_reusing_choices_preserves_recency_names_local_scope_and_time_filters(self):
        self.priced(20)
        self.priced(30)
        self.h.sync(40)
        remote = "b"*16
        with closing(sqlite3.connect(self.file)) as writer,writer:
            writer.execute("""INSERT INTO paired_batches VALUES('r',?,'R',10,'','gpt-6.3-astra',
                              990,1.25,0,0,0,'direct','')""",(remote,))
        with self.h.reuse_queries():
            self.assertEqual(self.h.query(dict(view="sessions",sort="tokens"),40)["sessions"][0]["key"],remote)
            self.h.labels[remote] = dict(name="renamed",finished=None)
            for params in (dict(view="choices"),dict(view="choices",scope="local"),
                           dict(view="calls",key=remote),dict(view="calls",key=remote,scope="local"),
                           dict(view="calls",key=remote,start=11),dict(view="choices",end=25)):
                data = self.h.query(params,41)
                with self.h.reader_lock:
                    self.assertEqual(data,self.h.query(params,41))

    def test_returning_to_a_recent_sort_keeps_both_page_and_next_page_correct(self):
        now = self.insert_groups(1500)
        q = dict(view="sessions",hours=360,sort="tokens")
        with self.h.reuse_queries() as db:
            first = self.h.query(q,now)
            self.h.query(dict(q,sort="at"),now)
            db.set_progress_handler(lambda:1,10000)
            self.assertEqual(self.h.query(q,now),first)
            db.set_progress_handler(None,0)
            second = self.h.query(dict(q,page=2),now)
            self.assertEqual(second["sessions"][0]["tokens"],1480)

    def test_pinned_session_pages_survive_appends_but_live_pages_see_the_new_rows(self):
        self.append(2,1802)
        with closing(sqlite3.connect(self.file)) as writer,writer:
            writer.executemany("""INSERT INTO batches VALUES(?, ?, 100,'','','','','','missing',1,NULL)""",
                               [(f"extra-{i}",f"{i:016x}") for i in range(35)])
        with self.h.reuse_queries() as db:
            self.h.sync(1802)
            q = dict(view="sessions",start=0,end=1802,size=10)
            first = self.h.query(q,1802)
            for stamp in (1802,1803,1804):
                self.append(stamp,stamp+1)
                self.h.sync(stamp+1)
                page = dict(q,page=stamp-1800)
                db.set_progress_handler(lambda:1,18000)
                try:
                    actual = self.h.query(page,stamp+1)
                finally:
                    db.set_progress_handler(None,0)
                with self.h.reader_lock:
                    self.assertEqual(actual,self.h.query(page,stamp+1))
                self.assertEqual(actual["total"],first["total"])
            self.append(1805,1806)
            self.h.sync(1806)
            live = self.h.query(dict(view="sessions"),1806)
            self.assertEqual(live["total"]["count"],first["total"]["count"]+4)
            self.assertEqual(live["sessions"][0]["at"],1805)

    def test_pinned_sessions_recheck_earlier_rows_corrections_and_external_changes(self):
        self.append(2,8)
        q = dict(view="sessions",start=1,end=12)
        with self.h.reuse_queries():
            def check(now):
                self.h.sync(now)
                data = self.h.query(q,now)
                with self.h.reader_lock:
                    self.assertEqual(data,self.h.query(q,now))
                return data["total"]
            check(12)
            self.append(15,16)
            check(16)
            self.append(9,10)
            self.assertEqual(check(17)["count"],7)
            self.h.reports.add_response({"object":"response","id":"hidden-response-3","model":"other"})
            self.assertEqual(check(18)["diff"],1)
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("""INSERT INTO paired_batches VALUES('p','aaaaaaaaaaaaaaaa','remote',11,
                                  '','m',700,42,NULL,NULL,NULL,'direct','')""")
            self.assertEqual(check(19)["remoteCount"],1)
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("UPDATE paired_batches SET tokens=800")
            self.assertEqual(check(20)["tokens"],sum(range(2,8))+9+800)

    def test_failed_session_refresh_never_publishes_a_partial_window(self):
        now = self.insert_groups()
        wide = dict(view="sessions",hours=360,size=10)
        narrow = dict(wide,hours=24)
        with self.h.reuse_queries() as db:
            self.h.query(wide,now)
            with patch("preview.history.format_totals",side_effect=sqlite3.OperationalError("interrupted")):
                with self.assertRaisesRegex(sqlite3.OperationalError,"interrupted"):
                    self.h.query(narrow,now)
            self.assertFalse(db.in_transaction)
            for params in (dict(wide,page=2),narrow,dict(wide,sort="tokens")):
                result = self.h.query(params,now)
                with self.h.reader_lock:
                    self.assertEqual(result,self.h.query(params,now))

    def test_out_of_range_page_only_groups_once_and_returns_the_actual_last_page(self):
        now = self.insert_groups(41)
        statements = []
        with self.h.reuse_queries() as db:
            db.set_trace_callback(statements.append)
            result = self.h.query(dict(view="sessions",hours=360,sort="tokens",size=20,page=999),now)
        self.assertEqual((result["page"],result["pages"],result["sessions"][0]["tokens"]),(3,3,1))
        self.assertEqual(sum("GROUP BY session" in statement for statement in statements),1)

    def test_full_export_computes_medians_during_grouping_even_above_the_binding_limit(self):
        from preview.analysis import report
        now = self.insert_groups(1010)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET batch=NULL WHERE uid IN ('0','1','5')")
            db.execute("UPDATE batches SET requested='pair' WHERE uid IN ('1','2','3')")
            db.execute("UPDATE batches SET batch=1.0 WHERE uid='2'")
            db.execute("UPDATE batches SET batch=1.5 WHERE uid='3'")
        with self.h.open_reader() as db:
            def no_second_sample_pass(action,table,column,_,source):
                if (action==sqlite3.SQLITE_READ and column=="batch" and source is None
                        and table in ("local_batches","measured_events")):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(no_second_sample_pass)
            for local in (True,False):
                models = report(db,0,now,local=local)["models"]
                rates = {row["model"]:row["median"] for row in models}
                self.assertEqual(len(rates),1008)
                self.assertEqual((rates["pair"],rates["model-000"],rates["model-1009"]),(1.2,None,1010))

    def test_model_page_without_timed_batches_needs_no_sample_query(self):
        from preview.analysis import model_details
        now = self.insert_groups(20)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE batches SET batch=NULL")
        with self.h.open_reader() as db:
            rows = [dict(model="model-001",timed=0)]
            db.set_authorizer(lambda action,*_:sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ
                              else sqlite3.SQLITE_OK)
            model_details(db,0,now,rows)
            self.assertIsNone(rows[0]["median"])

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

    def test_each_refresh_checks_one_directory_but_not_one_resolve_per_log(self):
        from codex_speed import Monitor
        root = self.path.parent
        with closing(sqlite3.connect(self.index)) as db,db:
            for i in range(30):
                path = root/f"log{i}.jsonl"
                path.write_bytes(usage(i+3,20,20,thread=str(i)))
                db.execute("INSERT INTO threads VALUES(?,'n','m',?,90,0,'p')",(str(i),str(path)))
        monitor = Monitor(self.home)
        monitor.capture_dir = self.home/"capture"
        self.h.sync(100)
        monitor.refresh(100)
        resolve = Path.resolve
        checked = []
        def count(path,*args,**kwargs):
            if path==root or root in path.parents:
                checked.append(path)
            return resolve(path,*args,**kwargs)
        with patch.object(Path,"resolve",count):
            for read in (self.h.sync,monitor.refresh):
                checked.clear()
                read(102)
                self.assertEqual(checked,[root])
        self.assertEqual(self.h.query(dict(view="sessions"),103)["filtered"],30)
        self.assertEqual(len(monitor.sessions),31)

    def test_shared_parent_is_rechecked_after_redirection_and_restoration(self):
        from codex_speed import Monitor
        monitor = Monitor(self.home)
        monitor.capture_dir = self.home/"capture"
        self.append(2,4)
        self.h.sync(100)
        monitor.refresh(100)
        self.append(4,5)
        resolve = Path.resolve
        def redirected(path,*args,**kwargs):
            if path==self.path.parent or path==self.path:
                return self.home/"outside"/path.name
            return resolve(path,*args,**kwargs)
        with patch.object(Path,"resolve",redirected):
            self.h.sync(102)
            self.assertEqual(self.h.query(dict(view="calls"),102)["total"]["tokens"],5)
            self.assertEqual(len(monitor.refresh(102)),1)
            self.assertFalse(monitor.sessions)
        self.h.sync(104)
        self.assertFalse(monitor.refresh(104))
        self.assertEqual(self.h.query(dict(view="calls"),104)["total"]["tokens"],9)

    def test_unresolvable_directory_does_not_interrupt_other_sessions(self):
        from codex_speed import Monitor
        monitor = Monitor(self.home)
        monitor.capture_dir = self.home/"capture"
        self.append(2,4)
        bad = self.path.parent/"loop"
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("INSERT INTO threads VALUES('bad','n','m',?,100,0,'p')",(str(bad/"log.jsonl"),))
        resolve = Path.resolve
        def resolve_path(path,*args,**kwargs):
            if path==bad:
                raise RuntimeError("symlink loop")
            return resolve(path,*args,**kwargs)
        with patch.object(Path,"resolve",resolve_path):
            self.h.sync(101)
            self.assertEqual(self.h.skipped,[100])
            self.assertEqual(self.h.query(dict(view="calls"),101)["total"]["tokens"],5)
            self.assertEqual(len(monitor.refresh(101)),1)
            self.assertEqual(list(monitor.sessions),["abc"])

    def test_steady_sync_reuses_directory_listing_but_reads_appends_and_new_paths(self):
        self.append(2,4)
        with patch.object(self.h, "other_logs", wraps=self.h.other_logs) as scan:
            self.h.sync(100)
            self.append(4,6)
            self.h.sync(102)
            self.assertEqual(scan.call_count,1)
            self.assertEqual(self.h.query({},102)["total"]["count"],4)
            new = self.path.with_name("resume.jsonl")
            new.write_bytes(usage(7, 30, 30))
            with closing(sqlite3.connect(self.index)) as db, db:
                db.execute("UPDATE threads SET rollout_path=?", (str(new),))
            self.h.sync(104)
            self.assertEqual(scan.call_count,2)
            older = self.home / "sessions/1970/01/01/rollout-1970-01-01T00-00-01-abc.jsonl"
            older.parent.mkdir(parents=True)
            older.write_bytes(usage(1,10,10))
            self.h.sync(136)
            self.assertEqual(self.h.query({},136)["total"]["count"],6)
            self.h.sync(80)
            self.assertEqual(scan.call_count,4)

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

    def test_history_indexes_and_matches_each_receipt_once(self):
        self.append(2, 4)
        response = b"hidden-response-2"
        self.h.reports.captured[sha256(response).hexdigest()] = frozenset({("req", "WS response.model")})
        with patch("model_audit.hashlib.sha256", wraps=sha256) as hashed:
            self.h.sync(100)
        self.assertEqual(self.h.query({}, 100)["total"]["matched"], 1)
        self.assertEqual(sum(c.args == (response,) for c in hashed.call_args_list), 1)

    def test_capture_replacement_rechecks_the_right_receipt_without_recounting(self):
        self.append(2, 4)
        self.h.capture.mkdir()
        path = self.h.capture / "test.jsonl"
        def evidence(number):
            key = sha256(f"hidden-response-{number}".encode()).hexdigest()
            return (json.dumps(dict(sha256=key, protocol="WS", model="other")) + "\n").encode()
        path.write_bytes(evidence(1))
        self.h.sync(100)
        before = self.h.query({}, 100)["total"]
        replacement = path.with_suffix(".tmp")
        replacement.write_bytes(evidence(2))
        replacement.replace(path)
        self.h.sync(101)
        self.h.sync(102)
        result = self.h.query({"kind":"issues"}, 102)
        self.assertEqual([item["at"] for item in result["items"]], [2])
        self.assertEqual(result["total"], {**before, "diff":1, "missing":1})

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

    def test_bad_and_duplicate_index_entries_cannot_hide_updates_or_change_account(self):
        self.append(2,4)
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("ALTER TABLE threads ADD creator_account_id")
            db.execute("UPDATE threads SET creator_account_id='current'")
            db.executemany("INSERT INTO threads VALUES (?,?,NULL,?,?,0,'test','other')",[
                (None,"missing",str(self.path),100),
                ("abc","obsolete",str(self.path),99),
                ("broken","invalid path",42,99),
                ("bad-time","invalid time",str(self.path),"invalid"),
            ])
        with self.h.reuse_queries():
            self.h.sync(100)
            self.append(4,5)
            self.h.sync(101)
            data = self.h.query({"view":"calls"},101)
        self.assertEqual((data["total"]["count"],data["skipped"]),(3,4))
        self.assertEqual(data["sessions"][0]["name"],"private-name")
        self.assertEqual(self.h.accounts["abc"],sha256(b"current").hexdigest())

    def test_history_keeps_valid_batches_around_a_bad_line_and_reports_partial_data(self):
        self.append(2,4)
        with self.path.open("ab") as f:
            f.write(usage(4, 20, 25)[:-8] + b"\n")
        self.append(5,7)
        self.h.sync(100)
        self.append(7,8)
        for now in (101,102):
            self.h.sync(now)
            data = self.h.query({"view":"calls"},now)
            self.assertEqual((data["total"]["count"],data["total"]["tokens"],data["skipped"]),(5,23,1))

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

    def add_logs(self, count):
        logs = {}
        with closing(sqlite3.connect(self.index)) as db, db:
            for i in range(count):
                thread = f"extra-{i:03}"
                path = self.path.with_name(thread+".jsonl")
                path.write_bytes(event(1,"task_started",turn_id="t1"))
                db.execute("INSERT INTO threads VALUES(?,?,?,?,90,0,'test')",
                           (thread,thread,"model",str(path)))
                logs[thread] = path
        return logs

    def test_small_appends_share_a_commit_without_locking_during_file_reads(self):
        logs = self.add_logs(36)
        with self.h.reuse_queries():
            self.h.sync(100)
            for i,(thread,path) in enumerate(logs.items(),2):
                with path.open("ab") as f:
                    f.write(usage(i,i,i,thread=thread))
            commits = []
            writer = self.h.writer
            read = self.h.read_segment
            def checked_read(*args):
                self.assertFalse(writer.in_transaction)
                return read(*args)
            writer.set_trace_callback(lambda q: commits.append(q) if q=="COMMIT" else None)
            with patch.object(self.h,"read_segment",checked_read):
                self.h.sync(101)
            self.assertEqual(self.h.query({},101)["total"]["tokens"],sum(range(2,38)))
            self.assertLessEqual(len(commits),3)

    def test_failed_group_of_appends_retries_once_including_newer_lines(self):
        logs = self.add_logs(3)
        self.append(2,4)
        self.h.sync(100)
        for i,(thread,path) in enumerate(logs.items(),4):
            with path.open("ab") as f:
                f.write(usage(i,i,i,thread=thread))
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("""CREATE TRIGGER blocked BEFORE INSERT ON batches WHEN NEW.at=5
                          BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.Error):
            self.h.sync(101)
        self.assertEqual(self.h.query({},101)["total"]["tokens"],5)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("DROP TRIGGER blocked")
        with logs["extra-000"].open("ab") as f:
            f.write(usage(7,7,11,thread="extra-000"))
        self.h.sync(102)
        self.h.sync(103)
        total = self.h.query({},103)["total"]
        self.assertEqual((total["count"],total["tokens"]),(6,sum(range(2,8))))

    def test_group_boundary_preserves_committed_logs_and_retries_the_whole_next_log(self):
        logs = self.add_logs(2)
        self.h.sync(100)
        self.append(2,402)
        for i,(thread,path) in enumerate(logs.items()):
            start = 402+i*150
            with path.open("ab") as f:
                for at in range(start,start+150):
                    f.write(usage(at,1,at-start+1,thread=thread))
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("""CREATE TRIGGER blocked BEFORE INSERT ON batches WHEN NEW.at=540
                          BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.Error):
            self.h.sync(800)
        self.assertEqual(self.h.query({},800)["total"]["count"],400)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("DROP TRIGGER blocked")
        self.h.sync(801)
        self.h.sync(802)
        total = self.h.query({},802)["total"]
        self.assertEqual((total["count"],total["tokens"]),(700,sum(range(2,402))+300))

    def test_bad_model_in_one_log_does_not_block_other_sessions(self):
        logs = self.add_logs(3)
        for i,(thread,path) in enumerate(logs.items(),4):
            row = json.loads(usage(i,i,i,thread=thread))
            row["payload"]["model"] = "\ud800" if i==5 else "模型"
            with path.open("ab") as f:
                f.write(json.dumps(row,separators=(",",":")).encode()+b"\n")
        self.h.sync(100)
        result = self.h.query({},100)
        self.assertEqual((result["total"]["tokens"],result["skipped"]),(10,1))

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

    def test_long_running_history_releases_saved_batches_and_keeps_the_turn(self):
        self.append(2,1202)
        self.h.sync(1300)
        self.append(1202,1212)
        self.h.sync(1301)
        replay = self.h.replay["abc"]
        self.assertEqual((replay.latest.at,replay.turn_output),(1211,sum(range(2,1212))))
        self.assertEqual(len(replay.calls),0)
        self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"req"})
        self.h.sync(1302)
        total = self.h.query({"view":"calls"},1302)["total"]
        self.assertEqual((total["count"],total["matched"],total["tokens"]),(1210,1,sum(range(2,1212))))

    def test_expired_batch_links_leave_memory_and_monthly_totals_survive(self):
        self.append(2,11)
        self.h.sync(100)
        self.assertTrue(self.h.owners)
        now = 17*86400
        self.h.sync(now)
        self.assertEqual(len(self.h.owners),0)
        self.assertEqual(self.h.query({"view":"calls","hours":360},now)["filtered"],0)
        self.assertEqual(sum(r["count"] for r in self.h.query({"view":"months"},now)["items"]),9)

    def test_late_write_error_rolls_back_the_whole_segment_and_retries_it_once(self):
        self.append(2,4)
        self.h.sync(100)
        self.append(4,1200)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("""CREATE TRIGGER blocked BEFORE INSERT ON batches WHEN NEW.at=1100
                          BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.Error):
            self.h.sync(1300)
        self.assertEqual(self.h.query({"view":"calls"},1300)["filtered"],2)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("DROP TRIGGER blocked")
        self.h.sync(1301)
        self.h.sync(1302)
        self.assertEqual(self.h.query({"view":"calls"},1302)["total"]["tokens"],sum(range(2,1200)))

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

    def test_history_recovers_new_batches_after_replacement_and_does_not_drop_older_usage(self):
        self.path.write_bytes(usage(2,111,111))
        self.h.sync(10)
        other = self.path.with_name("next.jsonl")
        other.write_bytes(usage(3,222,222)+usage(4,333,555))
        other.replace(self.path)
        self.h.sync(12)
        self.h.sync(14)
        result = self.h.query(dict(view="calls"),14)
        self.assertEqual([r["tokens"] for r in result["items"]],[333,222,111])
        self.assertEqual(self.h.replay["abc"].minute_tokens(14),555)

    def test_replaced_archive_with_identical_length_and_timestamp_is_read_once(self):
        from test_codex_speed import zstd_frame
        self.path.unlink()
        archive = self.path.with_suffix(".jsonl.zst")
        archive.write_bytes(zstd_frame(usage(2,111,111)))
        self.h.sync(10)
        before = archive.stat()
        other = self.path.with_name("next.jsonl.zst")
        other.write_bytes(zstd_frame(usage(3,222,222)))
        os.utime(other,ns=(before.st_atime_ns,before.st_mtime_ns))
        other.replace(archive)
        with patch.object(self.h,"read_archive",wraps=self.h.read_archive) as read:
            self.h.sync(12)
            self.h.sync(14)
            self.assertEqual(read.call_count,1)
        self.assertEqual(self.h.query(dict(view="calls"),14)["total"]["tokens"],333)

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

    def test_late_reply_only_reclassifies_its_batch_even_without_the_source_log(self):
        self.append(2,52)
        self.h.sync(100)
        before = self.h.query({"view":"calls"},100)["total"]
        self.path.unlink()
        self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"other"})
        self.h.sync(101)
        result = self.h.query({"view":"calls","kind":"issues"},101)
        self.assertEqual([r["at"] for r in result["items"]],[2])
        self.assertEqual(result["total"],{**before,"diff":1,"missing":49})

    def test_late_reply_never_reinserts_history_and_survives_a_failed_update(self):
        self.append(2,52)
        self.h.sync(100)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.executescript("""
                CREATE TRIGGER no_replay BEFORE INSERT ON batches BEGIN SELECT RAISE(ABORT,'replayed'); END;
                CREATE TRIGGER blocked BEFORE UPDATE ON batches BEGIN SELECT RAISE(ABORT,'locked'); END;
            """)
        self.h.reports.add_response({"object":"response","id":"hidden-response-17","model":"req"})
        with self.assertRaisesRegex(sqlite3.Error,"locked"):
            self.h.sync(101)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("DROP TRIGGER blocked")
        self.h.sync(102)
        result = self.h.query({"view":"calls","kind":"matched"},102)
        self.assertEqual([r["at"] for r in result["items"]],[17])

    def test_late_evidence_matches_both_providers_without_merging_their_usage(self):
        self.append(2,3)
        other=self.path.with_name("other.jsonl")
        other.write_bytes(self.path.read_bytes().replace(b'"abc"',b'"other"').replace(b'"req"',b'"other"'))
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("INSERT INTO threads VALUES (?,?,?,?,?,0,?)",
                       ("other","other","model",str(other),91,"another"))
        self.h.sync(100)
        self.h.reports.add_response({"object":"response","id":"hidden-response-2","model":"req"})
        self.h.sync(101)
        total = self.h.query({"view":"calls"},101)["total"]
        self.assertEqual((total["count"],total["matched"],total["diff"]),(2,1,1))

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

    def test_reset_remaining_uses_the_last_weekly_reading_strictly_before_each_reset(self):
        self.limit(2,15,reset=604800)
        self.limit(18,73.4,reset=604803,secondary=dict(used_percent=98,window_minutes=300,resets_at=500))
        self.limit(20,97,reset=604800)  # Old reply at the inferred boundary.
        self.limit(25,1,reset=604820)
        self.limit(26,84,reset=604800)  # Another old reply after confirmation.
        self.limit(38,100,reset=604820)
        self.limit(41,0,reset=604840)
        self.h.sync(50)
        for view in ("weeks","weeks_export","quota","export"):
            with self.subTest(view=view):
                data=self.h.query(dict(view=view),50)
                rows=data.get("quota",data.get("analysis",data))
                cycles=rows.get("cycles",rows.get("items"))
                self.assertEqual([(r["remainingAtReset"],r["remainingReportedAt"]) for r in cycles],
                                 [(None,None),(0,38),(26.6,18)])

    def test_regular_expiry_saves_remaining_even_without_new_usage(self):
        self.limit(10,0,reset=120)
        with self.h.reuse_queries():
            self.h.sync(100)
            self.assertIsNone(self.h.query(dict(view="weeks"),100)["items"][0]["remainingAtReset"])
            self.h.sync(120)
            self.assertEqual(self.h.query(dict(view="weeks"),120)["items"][0]["remainingAtReset"],100)

    def test_switching_plan_does_not_waste_quota_and_late_only_readings_are_unknown(self):
        self.limit(2,40,reset=604800)
        self.limit(12,85,reset=604810,plan="plus")
        self.limit(61,75,reset=604840,plan="plus")
        self.limit(65,1,reset=604860,plan="plus")
        self.h.sync(70)
        rows=self.h.query(dict(view="weeks"),70)["items"]
        self.assertEqual([r["remainingAtReset"] for r in rows],[None,None,15,None])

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
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("DROP TABLE IF EXISTS weekly_unused")
        self.h=History(self.home,self.file)
        self.h.sync(103)
        self.assertEqual(cycles(103)[1]["remainingAtReset"],90)
        self.h=History(self.home,self.file)
        self.h.sync(17*86400)
        self.assertEqual([r["count"] for r in cycles(17*86400)],[2,3])
        self.assertEqual(cycles(17*86400)[1]["remainingAtReset"],90)

    def period_counts(self, now):
        weeks = self.h.query(dict(view="weeks"),now)["items"]
        month = self.h.query(dict(view="months"),now)["current"]
        return month["count"],sum(w["count"] for w in weeks)

    def test_periods_admit_future_batches_only_when_the_clock_reaches_them(self):
        self.limit(1,5,reset=604800)
        for at in (2,4,105):
            self.priced(at)
        with self.h.reuse_queries():
            for now,count in [(100,2),(104,2),(105,3),(103,2),(106,3)]:
                self.h.sync(now)
                self.assertEqual(self.period_counts(now),(count,count))

    def test_periods_refresh_external_edits_and_preserve_real_zero_and_missing_costs(self):
        self.limit(1,5,reset=604800)
        self.priced(2,100,110)
        with self.h.reuse_queries():
            self.h.sync(100)
            self.assertIsNone(self.h.query(dict(view="weeks"),100)["items"][0]["usd"])
            self.priced(101,0,0,0)
            self.h.sync(102)
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("UPDATE batches SET tokens=0 WHERE at=101")
            self.h.sync(103)
            for view in ("weeks","months"):
                row=self.h.query(dict(view=view),103)["items"][0]
                self.assertEqual((row["tokens"],row["priced"],row["usd"],row["inputs"]),(30,1,0,0))

    def test_continuous_period_totals_match_full_replay_with_restarts_and_rollbacks(self):
        self.limit(1,5,reset=604800)
        for at in (2,4,6):
            self.priced(at)
        with self.h.reuse_queries():
            self.h.sync(100)
            for at in (101,103,105,107):
                self.priced(at,200,150 if at!=103 else 201)
                self.limit(at,10,reset=604800)
                self.h.sync(at+1)
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("CREATE TRIGGER blocked BEFORE INSERT ON usage_days BEGIN SELECT RAISE(ABORT,'test'); END")
            self.priced(109)
            with self.assertRaises(sqlite3.Error):
                self.h.sync(110)
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("DROP TRIGGER blocked")
            self.h.sync(111)
            other = History(self.home,self.file.with_name("rebuilt.sqlite"))
            other.capture = self.h.capture
            other.sync(111)
            for view in ("weeks","months"):
                self.assertEqual(self.h.query(dict(view=view),111)["items"],other.query(dict(view=view),111)["items"])

    def test_append_does_not_rescan_all_old_rows_for_daily_and_weekly_totals(self):
        self.limit(1,5,reset=604800)
        self.append(2,2002)
        with self.h.reuse_queries():
            self.h.sync(2100)
            self.append(2101,2102)
            self.h.sync(2102)
            self.append(2103,2104)
            self.limit(2103,6,reset=604800)
            self.h.writer.set_progress_handler(lambda:1,40000)
            self.h.sync(2104)
            self.assertEqual(self.period_counts(2104),(2002,2002))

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

    def test_versioned_query_separates_different_thresholds_and_leaves_current_aggregates_intact(self):
        from pricing import BOOK, RateBook
        book = RateBook([dict(BOOK.editions[0], id="first", start=3, standardLimit=100),
                         dict(BOOK.editions[-1], id="second", start=5)])
        for t, n in ((2,100), (3,100), (4,101), (5,101), (6,272001)):
            self.priced(t,n,0,0)
        self.h.sync(20)
        request = dict(view="quota", start=2, end=7)
        with patch("preview.quota.BOOK", book):
            plain = self.h.query(request,20)
            updated = self.h.query(dict(request,tariff="second"),20)
            self.assertEqual(updated["total"],plain["total"])
            self.assertEqual(updated["quota"]["tariff"], "second")
            groups = updated["quota"]["period"]
            self.assertCountEqual([(g["edition"],g["floor"],g["count"]) for g in groups],
                [(None,0,1),("first",0,1),("first",101,1),("second",101,1),("second",272001,1)])
            self.assertEqual(self.h.query(request,20)["quota"]["period"],plain["quota"]["period"])
            self.assertEqual(self.h.query(dict(request,tariff="second"),20)["quota"]["period"],groups)
            self.assertEqual(self.h.query(dict(request,tariff="stale"),20)["quota"]["tariff"],"mismatch")
            with self.assertRaises(ValueError):
                self.h.query(dict(request,view="calls",tariff="second"),20)

    def test_credit_repricing_cannot_reuse_a_percentage_step_before_the_change(self):
        from preview.quota import current_report
        from pricing import BOOK, RateBook
        models = {k:dict(v, credits=[1,2,3]) for k,v in BOOK.editions[-1]["models"].items()}
        book = RateBook([dict(BOOK.editions[0], id="first", start=1),
                         dict(BOOK.editions[-1], id="second", start=5, models=models)])
        readings = {i:dict(scope="abc", plan="pro", windows=[dict(minutes=300, used=i, reset=900)])
                    for i in (1,2,3,5,6,7)}
        with patch("preview.quota.BOOK", book):
            window = current_report(readings)["windows"][0]
            self.assertEqual((window["start"],window["end"],window["delta"]), (6,7,1))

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

    def test_overlapping_quota_samples_charge_each_interval_once_at_exact_boundaries(self):
        for at in range(2,10):
            self.priced(at,272001 if at%2 else 200)
        self.h.sync(100)
        self.h.report = dict(at=10,windows=[
            dict(minutes=300,reset=800,start=2,end=6,delta=2),
            dict(minutes=10080,reset=900,start=4,end=8,delta=1),
            dict(minutes=90,reset=90,start=1,end=9,delta=3)])
        q = self.h.query(dict(view="quota",start=4,end=7),100)["quota"]
        a,b,expired = q["report"]["windows"]
        self.assertEqual([(r["long"],r["count"]) for r in q["period"]],[(0,2),(1,1)])
        self.assertEqual([r["count"] for r in a["sample"]],[2,2])
        self.assertEqual([r["count"] for r in b["sample"]],[2,2])
        self.assertEqual((a["total"],b["total"],expired["sample"]),(4,4,[]))
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("DELETE FROM accounting WHERE uid IN (SELECT uid FROM batches WHERE at=7)")
        a,b,_ = self.h.query(dict(view="quota",start=4,end=7),100)["quota"]["report"]["windows"]
        self.assertEqual((a["total"],b["total"],sum(r["count"] for r in b["sample"])),(4,4,3))

    def test_quota_windows_advance_without_regrouping_already_verified_batches(self):
        self.limit(1,0,reset=6000)
        self.limit(2,1,reset=6000)
        self.append(3,2003)
        self.limit(2004,2,reset=6000)
        with self.h.reuse_queries() as db:
            self.h.sync(2005)
            for view in ("months","weeks","quota"):
                self.h.query(dict(view=view),2005)
            self.priced(2006)
            self.limit(2007,3,reset=6000)
            self.h.sync(2008)
            for view in ("months","weeks","quota"):
                params = dict(view=view)
                with self.h.reader_lock:
                    expected = self.h.query(params,2008)
                db.set_progress_handler(lambda:1,45000)
                try:
                    with patch.object(self.h,"open_reader",side_effect=AssertionError("additional reader")):
                        actual = self.h.query(params,2008)
                finally:
                    db.set_progress_handler(None,0)
                self.assertEqual(actual,expected)
                report = actual["quota"]["report"] if view=="quota" else actual["report"]
                self.assertEqual(report["windows"][0]["total"],2001)

    def test_cached_samples_follow_account_matches_gaps_and_expiry_without_a_write(self):
        from types import SimpleNamespace
        self.priced(10)
        self.h.sync(20)
        self.h.report = dict(at=18,windows=[dict(minutes=300,reset=80,start=3,end=18,delta=1)])
        key = "b"*16
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("""INSERT INTO paired_batches VALUES('r',?,'device',15,'','gpt-6.3-astra',
                          17,10,100,10,0,'direct','')""",(key,))
        self.h.remote_usage = SimpleNamespace(quota_sources=lambda profile:(owners.copy(),gap))
        with self.h.reuse_queries():
            for owners,gap,now,n in [({key:True},0,20,2),({key:True},10,21,2),
                                      ({key:False},0,22,1),({},0,23,1),({key:True},0,80,2)]:
                for view in ("calls","quota","weeks","months"):
                    params = dict(view=view)
                    actual = self.h.query(params,now)
                    with self.h.reader_lock:
                        self.assertEqual(actual,self.h.query(params,now))
                    if view=="calls":
                        self.assertEqual(actual["total"]["count"],2)
                    elif view=="quota":
                        self.assertEqual(actual["total"]["count"],n)
                        actual["quota"]["period"][0]["count"] = -1
                    else:
                        meter, = actual["report"]["windows"]
                        self.assertEqual((meter["total"],meter["expired"]),(n if now<80 else 0,now>=80))

    def test_all_local_quota_reuses_the_identical_detail_charge_until_a_remote_batch_arrives(self):
        self.priced(10)
        with self.h.reuse_queries() as db:
            self.h.sync(20)
            details = self.h.query(dict(view="calls"),20)
            def no_new_prices(action,table,*_):
                if action==sqlite3.SQLITE_READ and table=="api_rates":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(no_new_prices)
            converted = self.h.query(dict(view="quota"),20)
            self.assertEqual(converted["total"],details["total"])
            db.set_authorizer(None)
            with closing(sqlite3.connect(self.file)) as other,other:
                other.execute("""INSERT INTO paired_batches VALUES('r','bbbbbbbbbbbbbbbb','device',15,
                               '','test',20,NULL,NULL,NULL,NULL,'direct','')""")
            self.assertEqual(self.h.query(dict(view="calls"),21)["total"]["count"],2)
            self.assertEqual(self.h.query(dict(view="quota"),21)["total"]["count"],1)

    def test_reused_meter_reader_keeps_schema_but_never_keeps_query_ownership_rows(self):
        from types import SimpleNamespace
        self.priced(10)
        self.h.sync(15)
        self.h.remote_usage = SimpleNamespace(quota_sources=lambda profile:({"b"*16:True},0))
        with self.h.reuse_queries() as db:
            def fixed_schema(action,*_):
                if action in (sqlite3.SQLITE_CREATE_TEMP_TABLE,sqlite3.SQLITE_CREATE_TEMP_VIEW):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(fixed_schema)
            for view in ("weeks","quota","months","quota"):
                self.h.query(dict(view=view),20)
                self.assertFalse(db.in_transaction)
                self.assertEqual(db.execute("SELECT count(*) FROM quota_owners").fetchone()[0],0)

    def test_session_choices_and_speed_samples_do_not_load_accounting(self):
        from preview.analysis import model_details
        self.append(2,30)
        self.h.sync(31)
        with self.h.reuse_queries() as db:
            def authorize(action,table,column,*_):
                if action==sqlite3.SQLITE_READ and table=="accounting":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            models = [dict(model="req")]
            model_details(db,0,31,models)
            self.assertEqual(models[0]["median"],15.5)
            with patch.object(self.h,"open_reader",side_effect=AssertionError("additional reader")):
                self.assertEqual(self.h.query(dict(view="choices"),31)["filtered"],1)

    def test_first_local_meter_counts_use_the_time_index_even_with_out_of_range_paired_rows(self):
        self.append(2,2002)
        self.h.sync(2100)
        self.h.report = dict(at=2050,windows=[dict(minutes=300,reset=3000,start=2,end=2001,delta=8)])
        with closing(sqlite3.connect(self.file)) as db,db:
            db.executemany("""INSERT INTO paired_batches VALUES(?,'bbbbbbbbbbbbbbbb','R',?,
                '','m',1,NULL,NULL,NULL,NULL,'direct','')""",[('early',2),('late',2002)])
        for view in ("weeks","months"):
            with self.h.reuse_queries() as db:
                db.set_progress_handler(lambda:1,35000)
                meter, = self.h.query(dict(view=view),2100)["report"]["windows"]
                self.assertEqual((meter["total"],meter["remoteCount"],meter["incomplete"]),(1999,0,False))

    def test_local_samples_and_counts_resume_filtering_after_owner_and_legacy_changes(self):
        from types import SimpleNamespace
        self.priced(10)
        self.priced(12,50,100)
        self.h.sync(18)
        self.h.report = dict(at=18,windows=[dict(minutes=300,reset=80,start=9,end=12,delta=1)])
        key = self.h.query(dict(view="calls"),20)["items"][0]["key"]
        owners = {}
        self.h.remote_usage = SimpleNamespace(quota_sources=lambda profile:(owners.copy(),0))
        def verify(count,priced):
            meter, = self.h.query(dict(view="weeks"),20)["report"]["windows"]
            sample, = self.h.query(dict(view="quota",start=15),20)["quota"]["report"]["windows"]
            self.assertEqual((meter["total"],sample["total"],sum(r["count"] for r in sample["sample"])),
                             (count,count,priced))
        with self.h.reuse_queries() as db:
            def timestamps_only(action,table,column,*_):
                if action==sqlite3.SQLITE_READ and table=="paired_batches" and column!="at":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(timestamps_only)
            verify(2,1)
            db.set_authorizer(None)
            owners[key] = False
            verify(0,0)
            owners.clear()
            verify(2,1)
            with closing(sqlite3.connect(self.file)) as writer,writer:
                writer.execute("INSERT INTO remote_sessions VALUES(?,'old')",(key,))
            verify(0,0)

    def test_week_and_month_meter_counts_do_not_read_per_request_cost_fields(self):
        self.append(2,102)
        self.h.sync(110)
        self.h.report = dict(at=109,windows=[dict(minutes=300,reset=800,start=10,end=90,delta=8)])
        connect = sqlite3.connect
        def counted(*args,**kwargs):
            db = connect(*args,**kwargs)
            def authorize(action,table,column,*_):
                if action==sqlite3.SQLITE_READ and table=="accounting":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db
        with patch("sqlite3.connect",side_effect=counted):
            for view in ("weeks","months"):
                w, = self.h.query(dict(view=view),110)["report"]["windows"]
                self.assertEqual(w["total"],80)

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

    def add_speeds(self, rows, session="local"):
        with closing(sqlite3.connect(self.file)) as db,db:
            start = db.execute("SELECT coalesce(max(rowid),0) FROM batches").fetchone()[0]
            for i,(model,effort,tokens,at,rate) in enumerate(rows,start+1):
                uid = f"speed-{i}"
                db.execute("INSERT INTO batches VALUES(?,?,?,'',?,'','','','missing',?,?)",
                           (uid,session,at,model,tokens,rate))
                db.execute("INSERT INTO efforts VALUES(?,?)",(uid,effort))

    def speed_day(self, count=20, history=30):
        start = datetime(2026,12,22).timestamp()
        self.add_speeds(("model","high",150,start-86400*(1+i%3)+i,40) for i in range(history))
        self.add_speeds(("model","high",150,start+i,20) for i in range(count))
        return start

    def append_speeds(self, at, count, rate, model="model"):
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("UPDATE threads SET updated_at=max(updated_at,?)",(at+count,))
        with self.path.open("a",encoding="utf-8") as f:
            def write(when, kind, **payload):
                data = dict(timestamp=datetime.fromtimestamp(when).isoformat(),type=kind,payload=payload)
                f.write(json.dumps(data,separators=(",",":"))+"\n")
            turn = str(at)
            write(at,"event_msg",type="task_started",turn_id=turn)
            write(at,"turn_context",turn_id=turn,effort="high",model=model)
            for i in range(1,count+1):
                write(at+i,"token_usage_record",thread_id="abc",turn_id=turn,
                      response_id=f"{turn}-{i}",model=model,usage=dict(output_tokens=rate),
                      turn_token_usage=dict(output_tokens=i*rate))

    def test_review_reads_only_the_new_interval_and_remembers_insufficient_history(self):
        now = self.speed_day(3000,3000)+3100
        self.add_speeds(("rare","high",150,now,20) for _ in range(20))
        with self.h.reuse_queries():
            self.h.sync(now)
            self.assertEqual(len(self.h.alerts),1)
            self.append_speeds(now,10,40)
            self.h.sync(now+15)
            self.assertEqual(len(self.h.alerts),1)
            self.h.writer.set_progress_handler(lambda:1,30000)
            self.h.sync(now+30)
            self.h.sync(now+60)
            self.assertEqual(self.h.alerts,[])
            self.assertEqual([r["recent"] for r in self.h.compared],[40])

    def test_review_revisits_late_history_and_same_time_samples_between_checks(self):
        start = self.speed_day(20,29)
        now = start+100
        with self.h.reuse_queries():
            self.h.sync(now)
            self.assertFalse(self.h.compared)
            self.append_speeds(start-100,1,40)
            self.h.sync(now+1)
            self.h.sync(now+30)
            self.assertEqual(len(self.h.alerts),1)
            self.append_speeds(now+20,10,50)
            self.h.sync(now+31)
            self.h.sync(now+60)
            self.assertEqual(self.h.alerts,[])
            self.assertEqual(self.h.compared[0]["recent"],50)

    def test_review_loads_a_new_group_and_admits_future_samples_once(self):
        start = self.speed_day()
        now = start+100
        self.add_speeds(("second","high",150,start-86400*(1+i%3),80) for i in range(30))
        self.add_speeds(("second","high",150,start+i,20) for i in range(19))
        self.add_speeds(("model","high",150,now+30.0005,60) for _ in range(10))
        with self.h.reuse_queries():
            self.h.sync(now)
            self.append_speeds(now,1,20,"second")
            self.h.sync(now+30)
            self.assertEqual([r["model"] for r in self.h.alerts],["model","second"])
            self.h.sync(now+60)
            self.h.sync(now+90)
            self.assertEqual([r["model"] for r in self.h.alerts],["second"])
            self.assertEqual(self.h.compared[0]["previous"],20)

    def test_review_refreshes_after_external_changes_and_writer_replacement(self):
        start = self.speed_day()
        now = start+100
        with self.h.reuse_queries():
            self.h.sync(now)
            with closing(sqlite3.connect(self.file)) as db,db:
                db.execute("UPDATE batches SET batch=25 WHERE at<?",(start,))
            self.h.sync(now+2)
            self.h.sync(now+30)
            self.assertEqual(self.h.alerts,[])
            self.assertEqual(self.h.compared[0]["baseline"],25)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("INSERT INTO remote_sessions VALUES('local','old')")
        with self.h.reuse_queries():
            self.h.sync(now+60)
            self.assertEqual(self.h.compared,[])

    def test_review_includes_timing_restored_by_replay_only_once(self):
        now = self.speed_day(19)+100
        self.append_speeds(now-10,1,20)
        lines = self.path.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(b"".join(lines[-2:]))
        with self.h.reuse_queries():
            self.h.sync(now)
            self.assertFalse(self.h.compared)
            for offset in (30,60):
                replacement = self.path.with_suffix(".new")
                replacement.write_bytes(b"".join(lines[-3:]))
                replacement.replace(self.path)
                self.h.sync(now+offset)
                self.assertEqual(len(self.h.alerts),1)
                self.assertEqual(self.h.query(dict(view="performance",hours=1),now+offset)["total"]["timed"],20)

    def test_review_retries_from_a_clean_window_after_an_interrupted_read(self):
        now = self.speed_day()+100
        with self.h.reuse_queries():
            self.h.sync(now)
            self.append_speeds(now,10,50)
            self.h.sync(now+11)
            def deny_effort(action,table,*_):
                if action==sqlite3.SQLITE_READ and table=="efforts":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            self.h.writer.set_authorizer(deny_effort)
            with self.assertRaises(sqlite3.DatabaseError):
                self.h.sync(now+30)
            self.h.writer.set_authorizer(None)
            self.assertFalse(self.h.writer.in_transaction)
            self.h.sync(now+31)
            self.assertEqual((self.h.compared[0]["previous"],self.h.compared[0]["recent"]),(20,50))

    def test_review_skips_prior_days_without_twenty_local_samples(self):
        start = self.speed_day(19,3000)
        self.add_speeds([("model","high",150,start+19,20)],"import")
        self.add_speeds([("model","high",256,start+19,20),("model","",150,start+19,20),
                         ("model","high",0,start+19,20),("model","high",150,start+19,0),
                         ("model","low",150,start+19,20),("model","high",150,start+21,20)])
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("INSERT INTO remote_sessions VALUES('import','old')")
            db.set_progress_handler(lambda:1,10000)
            review = SpeedReview(retention_start(start),start)
            self.assertEqual(review.detect(db,start+20),([],[]))

    def test_review_clears_yesterdays_warning_on_the_first_sync_after_midnight(self):
        start = self.speed_day()
        with self.h.reuse_queries():
            self.h.sync(start+86395)
            self.assertEqual(len(self.h.alerts),1)
            self.h.sync(start+86400)
            result = self.h.query(dict(view="performance"),start+86400)
            self.assertEqual((result["alerts"],result["compared"]),([],[]))

    def test_review_drops_future_samples_when_clock_rolls_back(self):
        start = self.speed_day()
        with self.h.reuse_queries():
            self.h.sync(start+100)
            self.assertEqual(len(self.h.alerts),1)
            self.h.sync(start+18)
            self.assertEqual((self.h.alerts,self.h.compared),([],[]))
            self.h.sync(start+48)
            self.assertEqual(len(self.h.alerts),1)

    def test_review_keeps_tie_order_and_compares_before_rounding(self):
        start = self.speed_day(0)
        for model,rate in [("model",28),("other",27.99)]:
            if model=="other":
                self.add_speeds((model,"high",150,start-86400*(1+i%3),40) for i in range(30))
            self.add_speeds((model,"high",150,start,speed) for speed in [80]*10+[19]*10+[rate]*10)
        self.h.sync(start)
        self.assertEqual([(r["model"],r["previous"],r["recent"]) for r in self.h.compared],
                         [("model",19,28),("other",19,28)])
        self.assertEqual([r["model"] for r in self.h.alerts],["other"])

    def test_slowdown_needs_two_groups_and_enough_comparable_history(self):
        start=datetime(2026,12,22).timestamp()
        def review(rows):
            with self.h.open_writer() as db,db:
                db.execute("DELETE FROM batches")
            self.add_speeds(rows)
            with self.h.open_writer() as db:
                return SpeedReview(retention_start(start),start).detect(db,start+30)
        def row(at,rate,model="model"):
            return (model,"high",150,at,rate)
        prior=[row(start-86400*(1+i%3)-i,40) for i in range(30)]
        sample=[row(start+i,22) for i in range(19)]
        self.assertFalse(review(prior+sample+[row(start+20,21,"other-model")])[0])
        sample.append(row(start+20,21))
        self.assertFalse(review(prior[:-1]+sample)[0])
        self.assertEqual(review(prior+sample)[0][0]["baseline"],40)
        alerts,compared = review(prior+sample+[row(start+21+i,40) for i in range(10)])
        self.assertFalse(alerts)
        self.assertEqual((compared[0]["baseline"],compared[0]["recent"]),(40,40))

    def test_retention_and_invalid_queries(self):
        date=datetime(2026,12,21,15,33)
        self.assertEqual(retention_start(date.timestamp()),(date.replace(hour=0,minute=0)-timedelta(days=14)).timestamp())
        for query in [{"page":"0"},{"key":"raw-id"},{"kind":"other"},{"size":"5000"},
                      {"start":"10","end":"5"},{"hours":"-1"}]:
            with self.assertRaises(ValueError):
                self.h.query(query,100)
