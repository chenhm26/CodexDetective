"""Regression checks for upgrading from a configuration with remote sync enabled."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tokki import desktop_server


MAC = "remote-ssh-codex-managed-1"
CONTROL = "remote-control:device1"
FIRST = "12345678-1111-2222-3333-555555555551"
SECOND = "12345678-1111-2222-3333-555555555552"
OTHER = "12345678-1111-2222-3333-555555555553"


class AutoSyncFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)/".codex"
        (self.home/"sqlite").mkdir(parents=True)
        self.hosts = self.home.parent/".ssh/known_hosts"
        self.hosts.parent.mkdir()
        self.hosts.write_text("10.0.0.1 ssh-ed25519 keyA\n10.0.0.2 ssh-ed25519 keyB\n"
                              "192.168.1.5 ssh-ed25519 keyA\nexample.org ssh-ed25519 keyA\n")
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db,db:
            db.executescript("""
                CREATE TABLE local_thread_catalog_hosts(host_id,host_kind);
                CREATE TABLE local_thread_catalog(host_id,thread_id,display_title,source_updated_at,
                  model_provider,missing_candidate DEFAULT 0,cwd DEFAULT '/project');
            """)
            db.executemany("INSERT INTO local_thread_catalog_hosts VALUES (?,?)",[
                (MAC,"ssh"),(CONTROL,"remote-control"),("detached","remote-control"),("unused","ssh")])
            db.executemany("INSERT INTO local_thread_catalog VALUES (?,?,'same title',100,'test',0,'/project')",[
                (MAC,FIRST),(CONTROL,FIRST),(CONTROL,SECOND),("detached",OTHER)])
        self.address="demo@10.0.0.1"
        self.settings()

    def settings(self,enabled=True):
        with closing(sqlite3.connect(self.home/".codex-global-state.sqlite")) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS settings(scope,key PRIMARY KEY,value)")
            db.executemany("INSERT OR REPLACE INTO settings VALUES ('global',?,?)",[
                ("codex-managed-remote-connections",json.dumps([
                    {"hostId":MAC,"source":"codex-managed","hostname":self.address,"sshPort":None},
                    {"hostId":"unused","source":"codex-managed","hostname":"admin@10.0.0.2"}])),
                ("electron-account-remote-preference:remote-connection-auto-connect-by-host-id:account",
                 json.dumps({MAC:enabled,CONTROL:True,"unused":True}))])


class AutoSyncTests(AutoSyncFixture,unittest.TestCase):
    def test_without_sync_root_enabled_ssh_settings_are_never_consulted_or_used(self):
        page = self.home.parent/"monitor.html"
        page.write_text('<div id="root"></div>',encoding="utf-8")
        original = sqlite3.connect
        with patch.dict(os.environ,LOCALAPPDATA=str(self.home.parent/"appdata")), \
             patch("sqlite3.connect",wraps=original) as connect, patch("subprocess.Popen") as launch:
            with desktop_server(self.home,page) as server:
                with patch("preview.live.time.time",return_value=101):
                    rows=json.loads(server.read_sessions(1))["rows"]
                self.assertEqual(len(rows),3)
                self.assertTrue(all(r["origin"]=="remote-control" and r["rate"] is None for r in rows))
            self.assertFalse(server.history.worker.is_alive())
        launch.assert_not_called()
        for call in connect.call_args_list:
            if "codex.db" in str(call.args[0]):
                self.assertIn("mode=ro",str(call.args[0]))
            self.assertNotIn(".codex-global-state",str(call.args[0]))
        self.assertFalse((self.home/"sync").exists())
