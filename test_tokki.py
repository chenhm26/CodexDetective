import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from desktop_capture import capture_directory
from model_audit import Reports
from desktop_actions import parse_request
from tokki import Instance, desktop_server, run, self_check


class DesktopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        local = patch.dict(os.environ, LOCALAPPDATA=str(self.home / "local"), XDG_DATA_HOME=str(self.home / "data"))
        local.start()
        self.addCleanup(local.stop)
        self.page = self.home / "monitor.html"
        self.page.write_text('<div id="root"></div>', encoding="utf-8")
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads(id,name,model,rollout_path,updated_at,archived)")

    def fetch(self, server, path, headers=None):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as conn:
            conn.request("GET", path, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read()

    def test_startup_reads_fresh_counts_before_history_setup_and_ssh_finish(self):
        from preview.history import History
        from test_codex_speed import usage
        now = int(time.time())
        log = self.home/"sessions"/"sample.jsonl"
        log.parent.mkdir()
        record = json.loads(usage(2,600,600))
        record["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(now-2))
        log.write_text(json.dumps(record,separators=(",",":"))+"\n")
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("INSERT INTO threads VALUES('abc','example','demo',?,?,0)",(str(log),now))
        storage,ssh,release = threading.Event(),threading.Event(),threading.Event()
        setup=History.prepare_storage
        def blocked_setup(history):
            storage.set()
            if not release.wait(4):
                raise AssertionError("history setup blocked startup")
            setup(history)
        def blocked_sync():
            ssh.set()
            release.wait(4)
            return set()
        with patch.object(History,"prepare_storage",blocked_setup), \
             patch("preview.autosync.AutoSync.refresh",side_effect=blocked_sync), \
             patch("socket.getfqdn",side_effect=AssertionError("loopback startup should not use DNS")), \
             desktop_server(self.home,self.page,sync_root=self.home/"sync",preload=True) as server:
            try:
                self.assertTrue(storage.wait(2) and ssh.wait(2))
                self.assertTrue(server.first_ready.wait(2))
                self.assertIn("10.0 tok/s",server.startup_text())
                cached = server.cache[1][1]
                with patch("preview.live.time.time",return_value=server.cache[1][0]+.1):
                    self.assertIs(server.read_sessions(1),cached)
                with patch("preview.live.time.time",return_value=server.cache[1][0]+60):
                    self.assertNotIn("10.0 tok/s",server.startup_text())
            finally:
                release.set()
            self.assertEqual(self.fetch(server,"/history?view=choices",{"X-Codex-Monitor":"1"})[0],200)
        self.assertFalse(server.history.worker.is_alive())
        self.assertFalse(server.remote.sync.worker.is_alive())

    def test_startup_totals_exclude_finished_and_unknown_sessions(self):
        from preview.live import startup_text
        rows=[dict(minute_tokens=180,rate=3,finished=False),
              dict(origin="remote-control",minute_tokens=720,rate=12,finished=False),
              dict(origin="remote-control",minute_tokens=None,finished=None),
              dict(minute_tokens=1200,rate=20,finished=True)]
        self.assertIn("15.0 tok/s",startup_text(rows))
        self.assertNotIn("tok/s",startup_text(rows[2:]))
        self.assertIn("0.0 tok/s",startup_text([dict(minute_tokens=0,rate=0,finished=False)]))
        self.assertIn("0.3 tok/s",startup_text([dict(minute_tokens=10),dict(minute_tokens=5)]))

    def test_desktop_records_unfiltered_live_peaks_even_in_history_and_after_restart(self):
        from test_codex_speed import usage
        now = int(time.time())
        (self.home/"sessions").mkdir()
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db, db:
            for key, updated, tokens in (("first", now, 6000), ("second", now, 6462),
                                         ("earlier", now-7200, 0)):
                path = self.home/"sessions"/(key+".jsonl")
                item = json.loads(usage(3, tokens, tokens, thread=key))
                item["payload"]["model"] = "gpt-6-luna" if key == "second" else "gpt-6.3-astra"
                item["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(updated-2))
                path.write_text(json.dumps(item, separators=(",", ":"))+"\n", "utf-8")
                db.execute("INSERT INTO threads VALUES(?,?,?,?,?,0)", (key, key, "demo", str(path), updated))
        with patch("leaderboard.fetch") as send, patch("reset_feed.fetch", side_effect=TimeoutError):
            with desktop_server(self.home, self.page, watch_resets=True) as server:
                first = json.loads(server.read_sessions(24))
                self.assertEqual(len(first["rows"]), 3)
                self.assertEqual(first["peaks"]["speed"], 2077)
                self.assertEqual(first["peaks"]["sessions"], 2)
                self.assertEqual(first["peaks"]["single"], 1077)
                self.assertEqual(sorted(row["peak"]["speed"] for row in first["rows"] if "peak" in row),
                                 [1000, 1077])
                fastest = next(row for row in first["rows"] if row["rate"] == 107.7)
                self.assertEqual(first["peaks"]["singleKey"], fastest["key"])
                self.assertEqual(first["peaks"]["singleModel"], dict(name="gpt-6-luna", source="requested"))
                self.assertEqual(fastest["peak"]["model"], first["peaks"]["singleModel"])
                self.assertEqual([item["speed"] for item in first["peaks"]["byModel"]], [1077, 1000])
                self.assertEqual(server.leaderboard.scores, (2077, 2, 1077))
                self.assertNotIn("token", first["peaks"])
            self.assertFalse(server.leaderboard.worker.is_alive())
            with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db, db:
                db.execute("UPDATE threads SET archived=1")
            with desktop_server(self.home, self.page, watch_resets=True) as reopened:
                self.assertEqual(json.loads(reopened.read_sessions(1))["peaks"], first["peaks"])
            with desktop_server(self.home, self.page) as check:
                self.assertIsNone(check.leaderboard)
                self.assertNotIn("peaks", json.loads(check.read_sessions(1)))
            send.assert_not_called()

    def test_tray_sampling_only_fills_pauses_in_page_refreshes(self):
        from peak_records import save_json
        from test_codex_speed import usage
        now = int(time.time())
        log = self.home/"sessions"/"sample.jsonl"
        log.parent.mkdir()
        record = json.loads(usage(2, 900, 900))
        record["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now-2))
        log.write_text(json.dumps(record, separators=(",", ":"))+"\n", "utf-8")
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads VALUES('abc','task','model',?,?,0)", (str(log), now))
        saved = threading.Event()
        def wrote(path, values):
            save_json(path, values)
            saved.set()
        with patch("peak_records.save_json", side_effect=wrote), \
             patch("reset_feed.fetch", side_effect=TimeoutError), \
             desktop_server(self.home, self.page, watch_resets=True) as server:
            self.assertTrue(saved.wait(4), "a hidden WebView cannot be the only source of refreshes")
            with server.lock:
                self.assertEqual(server.peaks.view()["speed"], 150)
                server.read_sessions(1)
            with patch.object(server, "read_sessions", side_effect=AssertionError):
                server.sample_if_idle()

    def test_failed_preload_is_retried_by_first_request(self):
        from codex_speed import Monitor
        with patch.object(Monitor,"refresh",side_effect=sqlite3.OperationalError("locked")), \
             desktop_server(self.home,self.page,preload=True) as server:
            self.assertTrue(server.first_ready.wait(2))
            self.assertFalse(server.cache)
            self.assertNotIn("tok/s",server.startup_text())
            with patch.object(Monitor,"refresh",return_value=[]):
                code,data=self.fetch(server,"/sessions/1",{"X-Codex-Monitor":"1"})
            self.assertEqual(code,200)
            self.assertEqual(json.loads(data)["rows"],[])

    def test_live_speed_does_not_wait_for_first_model_scan(self):
        from test_codex_speed import usage
        import hashlib
        now = int(time.time())
        log = self.home / "sessions" / "sample.jsonl"
        log.parent.mkdir()
        data = json.loads(usage(2,600,600))
        data["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(now-2))
        data["payload"].update(model="demo",response_id="example")
        log.write_text(json.dumps(data,separators=(",",":"))+"\n",encoding="utf-8")
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("INSERT INTO threads VALUES('abc','example','demo',?,?,0)",(str(log),now))
        folder = capture_directory(self.home)
        folder.mkdir(parents=True)
        (folder/"test.active").touch()
        (folder/"sample.jsonl").write_text(json.dumps(dict(protocol="WS",model="demo",
            sha256=hashlib.sha256(b"example").hexdigest()))+"\n")
        started,release = threading.Event(),threading.Event()
        def block_initial(reports,path):
            if threading.current_thread() is threading.main_thread() and not release.is_set():
                self.fail("live reads must not scan the full evidence log")
            started.set()
            release.wait(5)
        with patch.object(Reports,"update",block_initial), desktop_server(self.home,self.page) as server:
            try:
                self.assertTrue(started.wait(4))
                first = json.loads(server.read_sessions(1))
                self.assertEqual(first["rows"][0]["rate"],10)
                self.assertTrue(first["capturing"])
                self.assertEqual(first["rows"][0]["status"],"核对中")
                server.monitor.reports.add_response({"object":"response","id":"import","model":"manual"})
            finally:
                release.set()
            server.history.worker.join(.05)
            deadline = time.monotonic()+4
            while not server.history.synced and time.monotonic()<deadline:
                time.sleep(.01)
            server.cache.clear()
            updated = json.loads(server.read_sessions(1))
            self.assertEqual(updated["rows"][0]["status"],"同名")
            self.assertNotIn("import",server.history.reports.by_id)
            self.assertIn("import",server.monitor.reports.by_id)
            self.assertEqual(len(server.monitor.reports.offsets),1)

    def test_desktop_never_creates_sync_or_changes_previous_user_files(self):
        app = self.home / "侦探姬 便携版"
        app.mkdir()
        def serve(home, **kwargs):
            return desktop_server(home,self.page,**kwargs)
        with patch.object(sys, "platform", "win32"), patch("tokki.Instance") as instance, patch("desktop_window.show"), \
             patch("tokki.ResetFeed"), patch("account_quota.read_quota",side_effect=TimeoutError), \
             patch("tokki.desktop_server",side_effect=serve), patch.object(sys,"frozen",True,create=True), \
             patch.object(sys,"executable",str(app/"CodexDetective.exe")):
            instance.return_value.__enter__.return_value.primary = True
            run(self.home)
            self.assertFalse((app/"sync").exists())
            (app/"sync").mkdir()
            marker = app / "sync" / "已有文件"
            marker.write_bytes(b"preserve")
            run(self.home)
            self.assertEqual(marker.read_bytes(),b"preserve")
            self.assertFalse((self.home/"sync").exists())

    def test_desktop_quota_is_asynchronous_and_uses_the_private_bridge_only(self):
        from account_quota import decode_limits
        from desktop_actions import DesktopActions
        from test_account_quota import response
        from unittest.mock import Mock
        now = int(time.time())
        entered,release = threading.Event(),threading.Event()
        def lookup(home,stop):
            entered.set()
            release.wait(5)
            return decode_limits(response(0,now+604798),now)
        with patch("account_quota.read_quota",side_effect=lookup) as query, \
             patch("reset_feed.fetch",side_effect=TimeoutError), \
             desktop_server(self.home,self.page,watch_resets=True,watch_quota=True) as server:
            actions = DesktopActions(server,Mock(),None,None)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(json.loads(server.read_sessions(1))["quotaCheck"]["state"],"checking")
                self.assertEqual(self.fetch(server,"/quota.refresh",{"X-Codex-Monitor":"1"})[0],404)
                actions.request({"id":1,"action":"quota.refresh"})
                self.assertEqual(query.call_count,1)
                release.set()
                deadline = time.monotonic()+5
                while server.history.report is None and time.monotonic()<deadline:
                    time.sleep(.02)
                result = json.loads(server.read_sessions(24))
                self.assertEqual(result["quotaCheck"],dict(state="ok",checked=now))
                self.assertEqual(result["meter"]["used"],0)
                self.assertNotIn("private-account",json.dumps(result))
                actions.request({"id":2,"action":"quota.refresh"})
                self.assertEqual(server.history.quota_check.view()["state"],"checking")
            finally:
                release.set()
                actions.close()
        self.assertTrue(server.history.stop.is_set())
        self.assertFalse(server.history.quota_check.request())

    def test_reset_network_never_blocks_first_session_and_stops_with_desktop(self):
        entered, release = threading.Event(), threading.Event()
        def block(url, limit):
            entered.set()
            release.wait(timeout=6)
            raise TimeoutError()
        with patch("reset_feed.fetch", side_effect=block), \
             desktop_server(self.home,self.page,watch_resets=True) as server:
            try:
                self.assertTrue(entered.wait(4))
                self.assertIs(server.resets.preferences, server.preferences)
                self.assertIn(b'data-activity="1"', server.page)
                self.assertIn(b'data-sync="1"', server.page)
                code, body = self.fetch(server, "/sessions/1", {"X-Codex-Monitor":"1"})
                self.assertEqual(code,200)
                self.assertEqual(json.loads(body)["resets"]["state"],"checking")
                self.assertEqual(json.loads(body)["resets"]["deviceSync"],{"enabled":False})
                self.assertNotIn("quotaCheck",json.loads(body))
            finally:
                release.set()
        self.assertTrue(server.resets.stop.is_set())

    def test_packaged_page_uses_loopback_and_existing_history_directory(self):
        with patch.dict(os.environ, CODEX_SPEED_PORT="invalid"):
            with desktop_server(self.home, self.page) as server:
                self.assertEqual(server.server_address[0], "127.0.0.1")
                self.assertEqual(server.history.path, capture_directory(self.home) / "history.sqlite3")
                self.assertEqual(self.fetch(server, "/health"), (200, b"codex-speed-preview"))
                status, body = self.fetch(server, "/")
                self.assertEqual(status, 200)
                self.assertIn(b'data-live="1"', body)
                self.assertIn(b'data-desktop="1"', body)
                self.assertNotIn(b'data-activity', body)
                self.assertNotIn(b'data-sync', body)
                self.assertEqual(self.fetch(server, "/sessions/1")[0], 403)
                code, data = self.fetch(server, "/sessions/1", {"X-Codex-Monitor": "1"})
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(data)["rows"], [])
                self.assertNotIn("resets",json.loads(data))
                self.assertNotIn("remote",json.loads(data))

    def test_only_public_artwork_is_served_alongside_the_lightweight_page(self):
        from tokki import PAGE
        public = Path(__file__).parent/"preview/public"
        with desktop_server(self.home,self.page) as server:
            for name in ("monitor.png","dragon.png","detective.png","lens-frame.webp","lens-expressions.webp",
                         "week-sun.webp","week-cloud.webp","cloud-base.webp","cloud-heads.webp",
                         "cloud-parts.webp","cloud-detail.webp","cloud-collar.webp"):
                with self.subTest(name=name):
                    with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=3)) as conn:
                        conn.request("GET","/"+name)
                        response=conn.getresponse()
                        self.assertEqual(response.status,200)
                        self.assertEqual(response.getheader("Content-Type"),"image/"+name.split(".")[-1])
                        self.assertEqual(response.read(),(public/name).read_bytes())
            for path in ("/public/dragon.png","/../tokki.py","/%2e%2e/monitor.png","/history.sqlite3",
                         "/unknown.webp","/public/lens-frame.webp"):
                self.assertEqual(self.fetch(server,path)[0],404)
            self.assertEqual(self.fetch(server,"/dragon.png",{"Host":"example.invalid"})[0],403)
        self.assertEqual(PAGE.name,"desktop.html")

    def test_failure_in_window_disposes_service_and_history(self):
        with self.assertRaisesRegex(RuntimeError, "window"):
            with desktop_server(self.home, self.page) as server:
                raise RuntimeError("window")
        self.assertFalse(server.history.worker.is_alive())
        self.assertEqual(server.socket.fileno(), -1)
        with self.assertRaises(OSError):
            self.fetch(server, "/health")

    def test_bad_assets_cannot_silently_open_demo_mode(self):
        self.page.write_text("<div>no root</div>", encoding="utf-8")
        with self.assertRaises(ValueError):
            with desktop_server(self.home, self.page):
                self.fail("invalid page served")
        self.assertFalse((capture_directory(self.home) / "history.sqlite3").exists())

    def test_native_commands_only_from_own_document(self):
        url = "http://127.0.0.1:41111/"
        pin = json.dumps(dict(id=1, action="pin", enabled=True))
        self.assertTrue(parse_request(url, url, pin))
        for payload in ('"tools"', '"capture"', '"tools --capture"', '{"method":"tools"}', 'null'):
            self.assertFalse(parse_request(url, url, payload))
        for other in [None, "https://example.org/", url + "other", url + "?test",
                      url.replace("41111", "41000"), url.replace("127.0.0.1", "localhost")]:
            self.assertFalse(parse_request(url, other, pin))

    def test_legacy_tools_flag_cannot_launch_a_second_gui_or_a_shell(self):
        from tokki import main
        with patch.object(sys, "argv", ["CodexDetective.exe", "--tools"]), patch("tokki.run") as run, \
             patch("tokki.ctypes.windll", create=True), \
             patch("tokki.codex_home", return_value=self.home), patch("subprocess.Popen") as popen:
            self.assertEqual(main(), 0)
        run.assert_called_once_with(self.home)
        popen.assert_not_called()

    def test_hidden_check_uses_a_synthetic_request_in_an_isolated_profile(self):
        def inspect(home, check):
            self.assertTrue(check)
            self.assertEqual(home, Path(os.environ["LOCALAPPDATA" if sys.platform == "win32" else "HOME"]))
            with desktop_server(home, self.page) as server:
                data = json.loads(server.read_sessions(1))
            self.assertEqual([r["requested"] for r in data["rows"]], ["selfcheck-model"])
            self.assertFalse(data["capturing"])
        with patch("tokki.run", side_effect=inspect) as run:
            self_check()
        run.assert_called_once()

    def test_package_check_uses_synthetic_data_without_opening_a_window_or_browser(self):
        from tokki import main
        from desktop_actions import SessionTools
        inspected = []

        def inspect(tools, key):
            inspected.append(tools.server.monitor.home)
            self.assertEqual(inspected[0], Path(os.environ["LOCALAPPDATA" if sys.platform == "win32" else "HOME"]))
            return original(tools, key)

        popen = subprocess.Popen

        def decoder_only(command, **kwargs):
            self.assertEqual(sys.platform, "linux")
            self.assertEqual(command, ["/usr/bin/zstd", "-qdc"])
            return popen(command, **kwargs)

        original = SessionTools.records
        with patch.object(sys, "argv", ["CodexDetective.exe", "--check-package"]), \
             patch("tokki.ctypes.windll", create=True), patch("tokki.run") as run, \
             patch("tokki.codex_home") as profile, patch("subprocess.Popen", side_effect=decoder_only) as start, \
             patch("tokki.desktop_server", side_effect=lambda home: desktop_server(home, self.page)), \
             patch.object(SessionTools, "records", inspect):
            self.assertEqual(main(), 0)
        profile.assert_not_called()
        run.assert_not_called()
        if sys.platform == "linux":
            self.assertLessEqual(start.call_count, 1)
        else:
            start.assert_not_called()
        self.assertEqual(len(inspected), 1)
        self.assertFalse(inspected[0].exists())

    def test_package_check_requires_the_bundled_archive_reader(self):
        with patch("preview.usage_stream.open_rollout",side_effect=OSError("bad archive")), \
             patch("tokki.desktop_server") as serve:
            with self.assertRaisesRegex(OSError,"bad archive"):
                self_check(package_only=True)
            serve.assert_not_called()

    def test_package_check_exercises_packaged_tls_without_network(self):
        with patch("ssl.create_default_context", side_effect=FileNotFoundError("missing TLS data")), \
             patch("tokki.desktop_server") as serve, patch("reset_feed.fetch") as fetch:
            with self.assertRaisesRegex(FileNotFoundError,"missing TLS data"):
                self_check(package_only=True)
            serve.assert_not_called()
            fetch.assert_not_called()

    def test_explicit_forecast_check_is_headless_and_uses_no_user_profile(self):
        from tokki import main
        with patch.object(sys,"argv",["CodexDetective.exe","--check-forecast"]), \
             patch("tokki.ctypes.windll",create=True) as dll, patch("tokki.run") as run, \
             patch("tokki.codex_home") as profile, patch("tokki.ResetFeed") as feed:
            for state, expected in [("ok",0),("offline",1),("stale",1)]:
                feed.return_value.view.return_value={"state":state}
                self.assertEqual(main(),expected)
            self.assertEqual(feed.return_value.refresh.call_count,3)
            profile.assert_not_called()
            run.assert_not_called()
            dll.user32.MessageBoxW.assert_not_called()

    def test_package_check_rejects_a_missing_response(self):
        with patch("tokki.run"), patch("tokki.desktop_server", side_effect=lambda home: desktop_server(home, self.page)), \
             patch("desktop_actions.SessionTools.records", return_value={"rows": []}):
            with self.assertRaisesRegex(RuntimeError, "模拟请求"):
                self_check(package_only=True)

    @unittest.skipUnless(os.name == "nt", "Windows application")
    def test_relaunch_signals_the_existing_instance_and_resets_on_exit(self):
        with Instance(self.home, "main") as owner:
            self.assertTrue(owner.primary)
            self.assertFalse(owner.activated())
            with Instance(self.home, "main") as second:
                self.assertFalse(second.primary)
            self.assertTrue(owner.activated())
            self.assertFalse(owner.activated())
            with Instance(self.home, "tools") as tools:
                self.assertTrue(tools.primary)
            with Instance(self.home / "other", "main") as other:
                self.assertTrue(other.primary)
        with Instance(self.home, "main") as fresh:
            self.assertTrue(fresh.primary)

    @unittest.skipUnless(os.name == "nt", "Windows application")
    def test_second_process_notifies_owner_instead_of_starting_another_monitor(self):
        child = ("from pathlib import Path\n"
                 "import sys\n"
                 "from tokki import Instance\n"
                 "with Instance(Path(sys.argv[1]), 'main') as inst:\n"
                 "    sys.exit(1 if inst.primary else 0)\n")
        with Instance(self.home, "main") as primary:
            subprocess.run([sys.executable, "-B", "-c", child, str(self.home)],
                           cwd=Path(__file__).parent, check=True, timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertTrue(primary.activated())
