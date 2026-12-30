import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from local_checks import Diagnostics, classify_logs, inspect_history, inspect_projects, session_files, network_check
from process_watch import Process, descendants


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.diag = Diagnostics(self.home)

    def db(self, path, count):
        path.parent.mkdir(exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("create table threads(id text, archived integer, updated_at integer)")
        conn.executemany("insert into threads values(?,0,10)", [(str(i),) for i in range(count)])
        conn.execute("insert into threads values('private-title',1,10)")
        conn.commit()
        conn.close()

    def test_different_database_locations_show_a_clue_without_reading_titles(self):
        self.db(self.home/"state_5.sqlite", 0)
        other = self.home/"sqlite/state_5.sqlite"
        self.db(other, 5)
        before = other.read_bytes()
        item = inspect_history(self.home, {})
        self.assertTrue(item["risk"])
        self.assertIn("5", str(item["lines"]))
        self.assertNotIn("private-title", str(item))
        self.assertEqual(other.read_bytes(), before)
        self.assertFalse(inspect_history(self.home, {"sqlite_home": str(other.parent)})["risk"])

    def test_missing_db_is_not_created_by_checking(self):
        self.assertFalse(inspect_history(self.home, {})["risk"])
        self.assertEqual(list(self.home.iterdir()), [self.project])

    def test_incomplete_reads_are_reported_separately_from_confirmed_risks(self):
        (self.home / "state_5.sqlite").write_bytes(b"not a database")
        readings = [inspect_history(self.home, {}), *classify_logs(self.home, 100).values(),
                    *self.diag.processes(None, 100, False).values()]
        for reading in readings:
            self.assertTrue(reading["unavailable"])
            self.assertFalse(reading["risk"])
        self.assertFalse(self.diag.processes([], 100, False)["git"]["unavailable"])

    def test_manual_history_search_only_counts_rollouts(self):
        sub = self.home/"sessions/2026/10/11"
        sub.mkdir(parents=True)
        (sub/"rollout-test.jsonl.zst").write_bytes(b"private")
        (sub/"ignored.jsonl").touch()
        result = session_files(self.home)
        self.assertIn("1 份记录", result["lines"][0])
        self.assertNotIn("private", str(result))

    def test_optional_network_check_never_returns_proxy_secrets(self):
        def test(url):
            if "status.openai.com" in url:
                return 200, b'{"status":{"indicator":"minor"}}'
            return 403, b"private"
        with patch("urllib.request.getproxies", return_value={"https":"https://private@proxy.test"}):
            result = network_check(test)
        self.assertIn("403", str(result))
        self.assertNotIn("private", str(result))
        self.assertIn("部分", str(result))

    def test_rules_are_scoped_to_project_and_content_is_not_disclosed(self):
        (self.project/"AGENTS.md").write_text("secret"*12)
        (self.project/"AGENTS.override.md").write_text("override-secret")
        sub = self.project/"src"
        sub.mkdir()
        (sub/"AGENTS.md").write_text("private"*13)
        data = inspect_projects(self.home, [sub], {"project_doc_max_bytes": 90})
        self.assertTrue(data["rules"]["risk"])
        self.assertIn("override", str(data["rules"]))
        self.assertNotIn("secret", str(data))
        self.assertFalse(inspect_projects(self.home, [sub], {})["rules"]["risk"])

    def test_removed_managed_project_and_missing_git_target_are_reported(self):
        missing = self.home/"worktrees/id/repo"
        self.assertTrue(inspect_projects(self.home, [missing], {})["trees"]["risk"])
        folder = self.home/"worktrees/existing/repo"
        folder.mkdir(parents=True)
        (folder/".git").write_text("gitdir: ../../gone")
        self.assertTrue(inspect_projects(self.home, [folder], {})["trees"]["risk"])
        self.assertFalse(inspect_projects(self.home, [self.project], {})["trees"]["risk"])

    def test_worktree_shows_local_activity_without_assuming_a_clean_index(self):
        folder = self.home / "worktrees/id/repo"
        folder.mkdir(parents=True)
        meta = self.project / ".git/worktrees/repo"
        meta.mkdir(parents=True)
        (meta / "index.lock").touch()
        (folder / ".git").write_text("gitdir: " + meta.as_posix())
        sessions = [SimpleNamespace(workspace=folder, finished=done) for done in (True, False)]
        with patch("local_checks.snapshot", return_value=[]):
            trees = self.diag.check(sessions, 1000)["trees"]
        self.assertIn("2 个会话", str(trees))
        self.assertIn("1 个未结束", str(trees))
        self.assertIn("索引锁", str(trees))
        self.assertFalse(trees["risk"])

    def test_abundant_git_processes_do_not_prove_cpu_usage(self):
        rows = [Process(pid, 1, "git", 12) for pid in range(10, 16)]
        self.diag.processes(rows, 30, False)
        count = self.diag.processes(rows, 90, False)["git"]
        self.assertIn("进程", count["summary"])
        self.assertNotIn("繁忙", count["summary"])
        rows[0] = Process(10, 1, "git", 55)
        high = self.diag.processes(rows, 150, False)["git"]
        self.assertIn("CPU", high["summary"])
        self.assertIn("72%", str(high["lines"]))

    def test_ignore_conversation_sse_and_expire_failures(self):
        path = self.home/"logs_2.sqlite"
        db = sqlite3.connect(path)
        db.execute("create table logs(id integer primary key,ts integer,target text,feedback_log_body text)")
        db.executemany("insert into logs(ts,target,feedback_log_body) values(?,?,?)", [
            (1000, "codex_api::sse::responses", "SSE event: stream disconnected private"),
            (1001, "codex_core::tools", "tool output: CreateProcessWithLogonW failed: 1909"),
            (1002, "codex_core::client", "websocket connection failed, token=PRIVATE"),
            (1003, "codex_core::client", "stream disconnected before completion"),
            (1004, "codex_core::client", "stream disconnected before completion"),
            (1005, "codex_windows_sandbox::setup", "CreateProcessWithLogonW failed: 1909"),
        ])
        db.commit()
        db.close()
        result = classify_logs(self.home, 1020)
        self.assertTrue(result["network"]["risk"])
        self.assertIn("1909", str(result["sandbox"]))
        self.assertNotIn("PRIVATE", str(result))
        self.assertFalse(classify_logs(self.home, 2000)["network"]["risk"])
        self.assertFalse(classify_logs(self.home, 2000)["sandbox"]["risk"])

    def test_persistent_processes_require_codex_parent_and_two_distinct_samples(self):
        sample = [Process(1, 0, "codex", 0), Process(2, 1, "cmd", 0),
                  Process(3, 0, "node", 0), Process(4, 0, "git", 0)]
        sample += [Process(i, 2, "node", 0) for i in range(10, 35)]
        sample += [Process(i, 1, "git", 0) for i in range(35, 41)]
        self.assertNotIn(3, {p.pid for p in descendants(sample)})
        sample = list(descendants(sample))
        self.assertFalse(self.diag.processes(sample, 1, False)["git"]["risk"])
        self.assertFalse(self.diag.processes(sample, 2, False)["mcp"]["risk"])
        later = self.diag.processes(sample, 62, False)
        self.assertTrue(later["git"]["risk"])
        self.assertTrue(later["mcp"]["risk"])
        self.assertIn("25", later["mcp"]["summary"])
        self.assertFalse(self.diag.processes(sample, 140, True)["git"]["risk"])
        self.assertFalse(self.diag.processes([], 200, False)["mcp"]["risk"])
        self.assertFalse(self.diag.processes(None, 300, False)["git"]["risk"])

    def test_quick_repeat_does_not_create_or_hide_a_sustained_process_alert(self):
        tasks = [Process(i, 1, "node", 0) for i in range(2, 28)]
        tasks += [Process(i, 1, "git", 0) for i in range(30, 36)]
        for now, expected in ((0, False), (2, False), (60, True), (65, True), (89, True)):
            result = self.diag.processes(tasks, now, False)
            for key in ("mcp", "git"):
                self.assertEqual(result[key]["risk"], expected, (now, key))
            self.assertEqual(result["mcp"].get("pending", False), not expected)
        self.assertFalse(self.diag.processes(tasks[:2], 90, False)["mcp"]["risk"])
        self.assertFalse(self.diag.processes(tasks, 92, False)["mcp"]["risk"])
        self.assertFalse(self.diag.processes(tasks, 180, True)["mcp"]["risk"])
        self.diag.clear()
        self.assertFalse(self.diag.processes(tasks, 190, False)["mcp"]["risk"])

    def test_cpu_delta_and_interrupted_monitoring(self):
        task = [Process(1, 0, "codex", 0), Process(2, 1, "git", 0)]
        self.diag.processes(task, 0, False)
        task[-1] = Process(2, 1, "git", 45)
        self.assertTrue(self.diag.processes(task, 60, False)["git"]["risk"])
        self.diag.clear()
        self.assertFalse(self.diag.processes(task, 120, False)["git"]["risk"])

    def test_local_summary_has_no_credentials_or_raw_config(self):
        (self.home/"config.toml").write_text('[mcp_servers.demo]\nenv = {token = "PRIVATE"}')
        with patch("local_checks.snapshot", return_value=[]):
            result = self.diag.check([SimpleNamespace(workspace=self.project, finished=False)], 1000)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertTrue({"history", "rules", "trees", "network", "git", "mcp"}.issubset(result))
