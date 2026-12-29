import errno
import json
import sqlite3
import tempfile
import time
import io
import os
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from datetime import datetime,timezone,timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock,patch

from preview import autosync
from preview.remote_live import RemoteLive
from preview.usage_stream import poll
from test_autosync import AutoSyncFixture, MAC, FIRST, SECOND, OTHER
from tokki import desktop_server


class SshSyncTests(AutoSyncFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.entries = autosync.read_entries(self.home)

    def targets(self):
        return autosync.targets(self.home,self.entries,self.hosts)

    def test_overlap_connects_one_approved_device_including_new_remote_only_thread(self):
        target, = self.targets()
        self.assertEqual(target.device,self.entries[SECOND].device)
        self.assertEqual(target.addresses,("demo@10.0.0.1","demo@192.168.1.5"))
        self.assertEqual({k for k,v in self.entries.items() if v.device==target.device},{FIRST,SECOND})
        args=autosync.ssh_args(target,target.addresses[1])
        for option in ("BatchMode=yes","ForwardAgent=no","StrictHostKeyChecking=yes",
                       "HostKeyAlias=10.0.0.1","PreferredAuthentications=publickey","ClearAllForwardings=yes"):
            self.assertIn(option,args)

    def test_disabled_or_invalid_target_never_connects(self):
        self.settings(False)
        self.assertEqual(self.targets(),[])
        for bad in ("-oProxyCommand=x","demo@10.0.0.1;other","not a host","user@host\n"):
            self.address=bad
            self.settings()
            self.assertEqual(self.targets(),[])

    def test_ssh_membership_can_match_by_thread_when_ssh_catalog_is_empty(self):
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db,db:
            db.execute("DELETE FROM local_thread_catalog WHERE host_id=?",(MAC,))
        self.assertFalse(self.targets())
        def membership(mapping):
            with closing(sqlite3.connect(self.home/".codex-global-state.sqlite")) as db,db:
                db.execute("INSERT OR REPLACE INTO settings VALUES('global','thread-project-membership-host-ids',?)",
                           (json.dumps(mapping),))
        membership({FIRST:MAC})
        self.assertEqual([t.device for t in self.targets()],[self.entries[FIRST].device])
        membership({FIRST:MAC,OTHER:MAC})
        self.assertFalse(self.targets())
        membership({FIRST:MAC})
        self.settings(False)
        self.assertFalse(self.targets())

    def test_junction_or_unwritable_app_cache_falls_back_to_private_storage(self):
        old = self.home.parent/"old-sync"
        old.mkdir()
        fallback = self.home.parent/"user"/"sync"
        sync = autosync.AutoSync(self.home,old,fallback=fallback)
        with patch("preview.autosync.is_link",side_effect=lambda path:path==old):
            self.assertTrue(sync.refresh())
            self.assertEqual(sync.sync_root,fallback)
            self.assertEqual(sync.summary()["state"],"ready")
            self.assertTrue(sync.summary()["fallback"])
            self.assertFalse(list(old.iterdir()))
        self.assertTrue(sync.refresh())
        self.assertEqual(sync.sync_root,fallback)
        blocked = autosync.AutoSync(self.home,old,fallback=fallback)
        with patch("preview.autosync.is_link",side_effect=lambda path:path in (old,fallback)):
            self.assertFalse(blocked.refresh())
            self.assertEqual(blocked.summary()["state"],"storage")
        with patch("preview.autosync.tempfile.TemporaryFile",side_effect=[PermissionError(),io.BytesIO()]):
            self.assertTrue(blocked.refresh())
            self.assertEqual(blocked.sync_root,fallback)

    def test_usage_preserves_only_valid_accounting_fields(self):
        self.now=time.time()
        data=json.loads(self.batch(1,345))
        fields=data["payload"]["usage"]
        fields.update(input_tokens=900,cached_input_tokens=600,cache_write_input_tokens=10)
        clean=autosync.project(data,FIRST)
        self.assertEqual(clean["payload"]["usage"],dict(output_tokens=345,input_tokens=900,
                         cached_input_tokens=600,cache_write_input_tokens=10))
        self.assertEqual(autosync.project(clean,FIRST),clean)
        for invalid in (True,901,-5):
            fields["cached_input_tokens"]=invalid
            self.assertEqual(autosync.project(data,FIRST)["payload"]["usage"],dict(output_tokens=345))

    def test_untrusted_or_ambiguous_alternative_is_not_used(self):
        with self.hosts.open("a") as file:
            file.write("192.168.1.5 ssh-ed25519 replaced\n")
        target, = self.targets()
        self.assertEqual(target.addresses,(self.address,))

    def test_do_not_send_posix_shell_commands_to_unidentified_or_windows_ssh_hosts(self):
        for path in (None,"C:/Project"):
            with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db,db:
                db.execute("UPDATE local_thread_catalog SET cwd=? WHERE host_id=?",(path,MAC))
            self.assertEqual(self.targets(),[])

    def test_declared_non_default_identity_does_not_try_a_different_default_key(self):
        with closing(sqlite3.connect(self.home/".codex-global-state.sqlite")) as db,db:
            entries=json.loads(db.execute("SELECT value FROM settings WHERE key=?",(autosync.CONNECTIONS,)).fetchone()[0])
            entries[0]["identity"]="/unavailable/ssh-file"
            db.execute("UPDATE settings SET value=? WHERE key=?",(json.dumps(entries),autosync.CONNECTIONS))
        self.assertEqual(self.targets(),[])

    def test_missing_settings_never_creates_a_database_or_source(self):
        path=self.home/".codex-global-state.sqlite"
        path.unlink()
        self.assertEqual(self.targets(),[])
        self.assertFalse(path.exists())

    def make_source(self):
        self.now = time.time()
        self.root = self.home.parent/"machine"
        self.path = self.root/"sessions"/("rollout-2026-12-25T10-01-02-"+FIRST+".jsonl")
        self.path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,rollout_path,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES (?,?,?,0)",(FIRST,str(self.path),int(self.now)))
        self.sync = self.home.parent/"sync"
        self.sync.mkdir()

    def event(self, kind, **payload):
        return json.dumps(dict(timestamp=datetime.fromtimestamp(self.now-1,timezone.utc).isoformat(),
                               type=kind,payload=payload),separators=(",",":"))+"\n"

    def batch(self, number, tokens, thread=FIRST):
        return self.event("token_usage_record",thread_id=thread,response_id="resp_"+str(number),
                          turn_id="t",model="test",usage={"output_tokens":tokens,"private":"secret-text"},
                          turn_token_usage={"output_tokens":tokens},secret="secret-text")

    def test_remote_read_is_incremental_private_and_reconnect_does_not_double_count(self):
        self.make_source()
        self.path.write_text(self.event("response_item",text="secret-text")+
            self.event("event_msg",type="task_started",turn_id="t",note="secret-text")+
            self.event("turn_context",turn_id="t",model="test",instructions="secret-text")+
            self.batch(1,5520)+self.batch(2,100000,OTHER)+self.batch(3,600).rstrip())
        cursor = {}
        packet = poll(self.root,[FIRST],cursor)
        self.assertNotIn("secret-text",json.dumps(packet))
        self.assertNotIn(OTHER,json.dumps(packet))
        self.assertEqual(poll(self.root,[FIRST],cursor),{})
        self.assertEqual(autosync.receive(self.sync,[FIRST],packet),1)
        with self.path.open("a") as out:
            out.write("\n"+self.event("event_msg",type="task_complete",last_agent_message="secret-text"))
        self.assertEqual(autosync.receive(self.sync,[FIRST],poll(self.root,[FIRST],cursor)),1)
        self.assertEqual(autosync.receive(self.sync,[FIRST],poll(self.root,[FIRST],{})),0)
        file, = self.sync.rglob("*.jsonl")
        self.assertEqual(file.read_text().count("token_usage_record"),2)
        self.assertNotIn("secret-text",file.read_text())

    def test_compressed_usage_pages_resume_and_replay_without_sending_conversations(self):
        from test_codex_speed import zstd_frame
        self.make_source()
        archive = self.path.with_suffix(".jsonl.zst")
        first = self.batch(1,200)
        raw = first+self.event("response_item",text="secret-text")+self.batch(2,300)+self.batch(3,400,OTHER)
        archive.write_bytes(zstd_frame(raw.encode()))
        offsets,progress = {},{}
        with patch("preview.usage_stream.MAX_READ",len(first)):
            packet = poll(self.root,[FIRST],offsets,progress)
        self.assertTrue(progress["more"])
        self.assertNotIn("secret-text",json.dumps(packet))
        self.assertEqual(autosync.receive(self.sync,[FIRST],packet),1)
        autosync.save_offsets(self.sync,"device",offsets)
        resumed = autosync.load_offsets(self.sync,"device")
        page = poll(self.root,[FIRST],resumed,progress)
        self.assertEqual([r["payload"]["usage"]["output_tokens"] for r in page[FIRST]],[300])
        self.assertFalse(progress["more"])
        self.assertEqual(autosync.receive(self.sync,[FIRST],page),1)
        self.assertEqual(poll(self.root,[FIRST],resumed,progress),{})
        self.assertEqual(autosync.receive(self.sync,[FIRST],poll(self.root,[FIRST],{})),0)
        self.assertEqual((progress["readable"],progress["failed"]),(1,0))
        self.assertFalse(self.path.exists())

    def test_corrupt_archive_never_marks_the_thread_complete(self):
        from test_codex_speed import zstd_frame
        self.make_source()
        archive = self.path.with_suffix(".jsonl.zst")
        archive.write_bytes(zstd_frame((self.batch(1,42)+self.batch(2,43)).encode())[:-2])
        offsets,progress = {},{}
        self.assertEqual(poll(self.root,[FIRST],offsets,progress),{})
        self.assertEqual(progress["issues"],{FIRST:"unreadable"})
        self.assertFalse(offsets)
        archive.write_bytes(zstd_frame(self.batch(1,42).encode()))
        self.assertEqual(len(poll(self.root,[FIRST],offsets,progress)[FIRST]),1)

    def test_compressed_log_checkpoint_tracks_replacement_and_rejects_a_link(self):
        from test_codex_speed import zstd_frame
        self.make_source()
        archive = self.path.with_suffix(".jsonl.zst")
        archive.write_bytes(zstd_frame(self.batch(1,42).encode()))
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db,db:
            db.execute("UPDATE threads SET rollout_path=?",(str(archive),))
        offsets,progress = {},{}
        self.assertEqual(len(poll(self.root,[FIRST],offsets,progress)[FIRST]),1)
        archive.write_bytes(zstd_frame(self.batch(2,321).encode()))
        result = poll(self.root,[FIRST],offsets,progress)
        self.assertEqual(result[FIRST][0]["payload"]["usage"]["output_tokens"],321)
        os.link(archive,self.root/"outside.zst")
        self.assertFalse(poll(self.root,[FIRST],{},progress))
        self.assertEqual(progress["failed"],1)

    def test_reader_rejects_unrelated_ids_and_files_outside_sessions(self):
        self.make_source()
        self.path.write_text(self.batch(1,15))
        self.assertEqual(poll(self.root,[OTHER],{}),{})
        outside=self.root/self.path.name
        outside.write_text(self.batch(1,300))
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db,db:
            db.execute("UPDATE threads SET rollout_path=?",(str(outside),))
        self.assertEqual(poll(self.root,[FIRST],{}),{})

    def test_quota_owner_is_thread_scoped_even_after_catchup_and_not_persisted(self):
        from preview.history import digest
        self.make_source()
        self.path.write_text(self.batch(1,15))
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db,db:
            db.executescript("""
                ALTER TABLE threads ADD creator_account_id;
                ALTER TABLE threads ADD creator_user_id;
                UPDATE threads SET creator_account_id='private-account',creator_user_id='private-user';
            """)
            db.execute("INSERT INTO threads SELECT ?,rollout_path,updated_at,0,creator_account_id,creator_user_id FROM threads",
                       (OTHER,))
        offsets,progress = {},{}
        page = poll(self.root,[FIRST],offsets,progress)
        self.assertEqual(poll(self.root,[FIRST],offsets,progress),{})
        scope = digest("private-account\0private-user")
        owners = {FIRST:digest(FIRST+"\0"+scope)}
        self.assertEqual(progress["owners"],owners)
        self.assertNotIn("private-",json.dumps(progress))
        self.assertNotIn(scope,json.dumps(progress))
        autosync.receive(self.sync,[FIRST],page)
        autosync.save_offsets(self.sync,"device",offsets)
        for path in (self.sync/"Tokki-SSH").iterdir():
            self.assertNotIn(owners[FIRST],path.read_text())

    def test_approved_channels_only_match_current_owner_and_never_publish_tags(self):
        from preview.history import digest
        self.make_source()
        sync = autosync.AutoSync(self.home,self.sync)
        target, = sync.refresh()
        stop = Event()
        scope = digest("account\0user")
        owners = {t:digest(t+"\0"+scope) for t in (FIRST,OTHER)}
        owners[SECOND] = digest(SECOND+"\0"+digest("account\0other-user"))
        with patch("preview.autosync.Channel") as factory:
            factory.return_value.read.return_value = {"_progress":{"owners":owners}}
            with patch.object(stop,"wait",return_value=True):
                autosync.follow(sync,target,stop)
        self.assertEqual(sync.quota_sessions(scope),{digest(FIRST)[:16]:True,digest(SECOND)[:16]:False})
        self.assertNotIn(owners[FIRST],json.dumps(sync.summary()))
        self.assertEqual(sync.quota_sessions(None),{})
        self.settings(False)
        sync.refresh()
        self.assertEqual(sync.quota_sessions(scope),{})

    def test_offline_transfer_keeps_previously_verified_history_pending_reconnect(self):
        from preview.history import digest
        self.make_source()
        sync = autosync.AutoSync(self.home,self.sync)
        target, = sync.refresh()
        stop = Event()
        scope = digest("account\0user")
        progress = {"owners":{FIRST:digest(FIRST+"\0"+scope)}}
        with patch("preview.autosync.Channel") as factory, patch.object(stop,"wait",side_effect=[False,True]):
            factory.return_value.read.side_effect = [{"_progress":progress},PermissionError()]
            autosync.follow(sync,target,stop)
        self.assertEqual(sync.quota_sessions(scope),{digest(FIRST)[:16]:True})

    def test_local_receiver_rechecks_fields_ids_and_destination(self):
        self.make_source()
        packet={FIRST:[json.loads(self.batch(1,62)),json.loads(self.batch(4,-1))],
                OTHER:[json.loads(self.batch(2,400,OTHER))],"../x":[{}]}
        self.assertEqual(autosync.receive(self.sync,[FIRST],packet),1)
        output, = self.sync.rglob("*.jsonl")
        self.assertNotIn("secret-text",output.read_text())
        self.assertEqual(output.read_text().count("token_usage_record"),1)
        self.assertNotIn(OTHER,output.read_text())
        with patch("preview.autosync.is_link",return_value=True),self.assertRaises(OSError):
            autosync.receive(self.sync,[FIRST],packet)

    def test_background_uses_one_connection_and_only_device_sessions_then_stops(self):
        self.make_source()
        target, = self.targets()
        index=SimpleNamespace(entries=self.entries,sync_state="ready",sync_root=self.sync,
                              stop=Event(),transfers={},failed=False)
        stop=Event()
        channel=Mock()
        def read(threads):
            if channel.read.call_count==1:
                raise TimeoutError()
            if channel.read.call_count==2:
                return {FIRST:[json.loads(self.batch(1,140))]}
            stop.set()
            return {}
        channel.read.side_effect=read
        with patch("preview.autosync.Channel",return_value=channel) as connect:
            autosync.follow(index,target,stop,interval=0)
        self.assertEqual([c.args[1] for c in connect.call_args_list],list(target.addresses))
        self.assertEqual(channel.read.call_count,3)
        self.assertEqual(set(channel.read.call_args.args[0]),{FIRST,SECOND})
        self.assertEqual(len(list(self.sync.rglob("*.jsonl"))),1)
        self.assertEqual(channel.close.call_count,2)

    def test_stop_during_read_does_not_commit_pending_transfer(self):
        self.make_source()
        target, = self.targets()
        index=SimpleNamespace(entries=self.entries,sync_state="ready",sync_root=self.sync,
                              stop=Event(),transfers={},failed=False)
        stop=Event()
        def read(threads):
            index.sync_state="paused"
            return {FIRST:[json.loads(self.batch(1,40))]}
        with patch("preview.autosync.Channel") as factory:
            factory.return_value.read.side_effect=read
            autosync.follow(index,target,stop,interval=0)
            factory.return_value.close.assert_called_once()
        self.assertFalse(list(self.sync.iterdir()))

    def test_channel_protocol_sends_only_selected_ids_and_rejects_untrusted_session(self):
        target, = self.targets()
        process = Mock(stdin=io.BytesIO(),stdout=io.BytesIO(b'{}\n'),stderr=io.BytesIO())
        with patch("preview.autosync.subprocess.Popen",return_value=process):
            channel=autosync.Channel(target,target.addresses[0])
            self.assertEqual(channel.read([FIRST]),{})
            self.assertEqual(json.loads(process.stdin.getvalue()),[FIRST])
            process.stderr=io.BytesIO(b"Host key verification failed.")
            with self.assertRaises(PermissionError):
                channel.read([SECOND])
            channel.close()

    def test_early_windows_pipe_close_with_saved_offsets_reaps_child_and_preserves_ssh_error(self):
        target, = self.targets()
        for message,expected in [(b"Connection timed out",ConnectionError),
                                 (b"Host key verification failed.",PermissionError)]:
            with self.subTest(expected=expected):
                process=Mock(stdout=io.BytesIO(),stderr=io.BytesIO(message))
                process.stdin.flush.side_effect=OSError(errno.EINVAL,"Invalid argument")
                process.stdin.close.side_effect=OSError(errno.EINVAL,"Invalid argument")
                with patch("preview.autosync.subprocess.Popen",return_value=process):
                    with closing(autosync.Channel(target,target.addresses[0])) as channel:
                        channel.offsets={FIRST:["a"*64,12000]}
                        with self.assertRaises(expected):
                            channel.read([FIRST])
                process.wait.assert_called_once()
                self.assertTrue(process.stdout.closed and process.stderr.closed)

    def test_large_backlog_survives_restart_and_missing_file_is_not_idle(self):
        from preview.usage_stream import MAX_READ
        self.make_source()
        self.path.write_text(self.batch(1,200)+"x"*MAX_READ+"\n"+self.batch(2,300))
        offsets = {}
        progress = {}
        page = poll(self.root,[FIRST],offsets,progress)
        self.assertTrue(progress["more"])
        self.assertEqual(page[FIRST][0]["payload"]["usage"]["output_tokens"],200)
        autosync.receive(self.sync,[FIRST],page)
        autosync.save_offsets(self.sync,"device",offsets)
        restored = autosync.load_offsets(self.sync,"device")
        self.assertNotIn(str(self.root),str(restored))
        page = poll(self.root,[FIRST],restored,progress)
        self.assertEqual([e["payload"]["usage"]["output_tokens"] for e in page[FIRST]],[300])
        self.assertFalse(progress["more"])
        self.assertEqual(poll(self.root,[FIRST],restored,progress),{})
        self.assertEqual(progress["failed"],0)
        self.path.rename(self.path.with_suffix(".missing"))
        self.assertEqual(poll(self.root,[FIRST],restored,progress),{})
        self.assertEqual(progress["failed"],1)
        self.assertEqual(progress["issues"],{FIRST:"missing"})

    def test_windows_uses_dedicated_python_reader_only_on_enabled_ssh(self):
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db,db:
            db.execute("UPDATE local_thread_catalog SET cwd='C:/Projects' WHERE host_id=?",(MAC,))
        target, = autosync.targets(self.home,self.entries,self.hosts,include_windows=True)
        self.assertTrue(target.windows)
        process = Mock(stdin=io.BytesIO(),stdout=io.BytesIO(b'{}\n'),stderr=io.BytesIO())
        with patch("preview.autosync.subprocess.Popen",return_value=process) as start:
            channel = autosync.Channel(target,target.addresses[0])
            channel.read([FIRST])
            self.assertNotIn("python3 -IBu",start.call_args.args[0][-1])
            self.assertEqual(json.loads(process.stdin.getvalue().splitlines()[-1]),[FIRST])
            channel.close()
        self.settings(False)
        self.assertFalse(autosync.targets(self.home,self.entries,self.hosts,include_windows=True))

    def test_partial_response_reported_even_without_any_new_batch(self):
        self.make_source()
        target, = self.targets()
        index=SimpleNamespace(entries=self.entries,sync_state="ready",sync_root=self.sync,
                              stop=Event(),transfers={},failed=False)
        stop=Event()
        def second(*args):
            if channel.read.call_count==1:
                return {"_progress":{"failed":1,"more":False,"offsets":{}}}
            stop.set()
            return {}
        with patch("preview.autosync.Channel") as factory:
            channel=factory.return_value
            channel.read.side_effect=second
            autosync.follow(index,target,stop,interval=0)
        self.assertEqual(index.transfers[target.device]["state"],"partial")

    def test_windows_bootstrap_roundtrip_with_isolated_interpreter_and_restart(self):
        from dataclasses import replace
        self.make_source()
        self.path.write_text(self.batch(1,321))
        target=replace(self.targets()[0],windows=True)
        spawn=subprocess.Popen
        def interpreter(args,**kwargs):
            program=args[-1].split(' -c "',1)[1][:-1]
            return spawn([sys.executable,"-IBu","-c",program],
                         env=dict(os.environ,CODEX_HOME=str(self.root)),**kwargs)
        offsets={}
        with patch("preview.autosync.subprocess.Popen",side_effect=interpreter):
            for attempt in range(2):
                with closing(autosync.Channel(target,target.addresses[0])) as channel:
                    channel.offsets=offsets
                    doc=channel.read([FIRST])
                    offsets=doc.pop("_progress")["offsets"]
                    if attempt==0:
                        self.assertEqual(doc[FIRST][0]["payload"]["usage"]["output_tokens"],321)
                        self.assertNotIn("secret-text",json.dumps(doc))
                    else:
                        self.assertEqual(doc,{})

    def test_counter_only_usage_is_preserved_without_quota_or_other_thread_data(self):
        self.make_source()
        data = {"total_token_usage":{"output_tokens":550,"input_tokens":99},
                "last_token_usage":{"output_tokens":50},"private":"secret-text"}
        record = json.loads(self.event("event_msg",type="token_count",info=data,rate_limits={"private":"secret-text"}))
        clean = autosync.project(record,FIRST)
        self.assertEqual(autosync.project(clean,FIRST),clean)
        self.assertEqual(clean["payload"]["info"],{"last_token_usage":{"output_tokens":50},
                                                  "total_token_usage":{"output_tokens":550}})
        self.assertNotIn("secret-text",json.dumps(clean))
        data = record["payload"]["info"]
        data["thread_id"] = OTHER
        self.assertIsNone(autosync.project(record,FIRST))
        del data["thread_id"]
        for bad in (-1,True,551,2**53):
            data["last_token_usage"]["output_tokens"] = bad
            self.assertIsNone(autosync.project(record,FIRST))

    def test_no_ssh_for_ambiguous_device_or_local_thread(self):
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db, db:
            db.execute("INSERT INTO local_thread_catalog VALUES (?,?,'other',100,'test',0,'/project')",(MAC,OTHER))
        self.assertFalse(self.targets())
        with closing(sqlite3.connect(self.home/"sqlite/codex.db")) as db, db:
            db.execute("INSERT INTO local_thread_catalog_hosts VALUES ('here','local')")
            db.execute("INSERT INTO local_thread_catalog VALUES ('here',?,'mine',100,'test',0,'/project')",(FIRST,))
        self.assertNotIn(FIRST,autosync.read_entries(self.home))

    def test_refresh_only_creates_cache_for_enabled_devices_and_revokes_on_disable(self):
        sync = autosync.AutoSync(self.home,self.home.parent/"sync")
        self.settings(False)
        self.assertFalse(sync.refresh())
        self.assertFalse(sync.sync_root.exists())
        self.settings(True)
        target, = sync.refresh()
        self.assertTrue(sync.sync_root.is_dir())
        self.assertEqual(sync.summary()["enabled"],1)
        self.assertEqual(sync.summary()["known"],2)
        sync.transfers[target.device] = dict(state="online")
        self.assertEqual(sync.summary()["online"],1)
        self.assertEqual(sync.state_for(FIRST),"online")
        self.assertEqual(sync.state_for(OTHER),"local")
        sync.transfers[target.device] = dict(state="partial",issues={SECOND:"missing"})
        self.assertEqual(sync.state_for(FIRST),"online")
        self.assertEqual(sync.state_for(SECOND),"missing")
        self.assertEqual(sync.summary()["issues"],{"missing":1})
        self.assertNotIn(SECOND,json.dumps(sync.summary()))
        self.settings(False)
        self.assertFalse(sync.refresh())
        self.assertEqual(sync.state_for(FIRST),"local")
        self.assertEqual(sync.summary()["online"],0)

    def test_cache_listing_checks_date_and_device_in_one_directory_pass(self):
        sync = autosync.AutoSync(self.home,self.home.parent/"sync")
        sync.refresh()
        directory = sync.sync_root/"Tokki-SSH"
        now = datetime(2026,12,2,0,0,5,tzinfo=timezone.utc)
        def create(age,thread=FIRST,hour=0):
            day = (now-timedelta(days=age)).date()
            path = directory/f"rollout-{day}T{hour:02}-00-00-{thread}_tokki.jsonl"
            path.touch()
            return path
        current,prior,oldest = create(0),create(1),create(14)
        create(15)
        create(-1)
        create(1,OTHER)
        create(2,hour=1)
        entries = {t:(entry.device,"name",0) for t,entry in self.entries.items()}
        with patch("os.scandir",wraps=os.scandir) as scan:
            files = sync.files(entries,now.timestamp(),since=(now-timedelta(days=14)).timestamp())
        self.assertEqual(files,{FIRST:[oldest,prior,current]})
        self.assertEqual(scan.call_count,1)
        self.assertEqual(sync.files(entries,now.timestamp()),{FIRST:[prior,current]})
        self.assertFalse(sync.files(entries,now.timestamp(),since=now.timestamp()+86400))
        sync.enabled.clear()
        self.assertFalse(sync.files(entries,now.timestamp()))

    def test_desktop_connects_then_stops_and_keeps_history_local(self):
        self.make_source()
        page = self.home.parent/"index.html"
        page.write_text('<div id="root"></div>')
        with patch.dict(os.environ,LOCALAPPDATA=str(self.home.parent/"appdata")), \
             patch("preview.autosync.Channel") as channel:
            channel.return_value.read.return_value = {FIRST:[json.loads(self.batch(1,1200))]}
            with desktop_server(self.home,page,sync_root=self.sync) as server:
                job = server.remote.sync
                deadline = time.monotonic()+3
                while job.summary()["online"]!=1 and time.monotonic()<deadline:
                    time.sleep(.02)
                view = json.loads(server.read_sessions(1))
                self.assertEqual(view["ssh"]["online"],1)
                row, = view["rows"]
                self.assertEqual((row["sshState"],row["rate"]),("online",20))
                self.assertNotIn("10.0.0.",json.dumps(view))
                self.assertNotIn(self.entries[FIRST].device,json.dumps(view))
                channel.assert_called_once()
                self.assertFalse(server.monitor.sessions)
            self.assertFalse(job.worker.is_alive())
            channel.return_value.close.assert_called_once()
            self.assertFalse(server.history.worker.is_alive())

    def test_live_combines_same_batch_once_across_midnight_and_excludes_expired_and_disabled(self):
        self.make_source()
        live = RemoteLive(self.home)
        live.sync = autosync.AutoSync(self.home,self.sync)
        live.sync.refresh()
        utc = datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=1)
        start = utc.timestamp()
        self.now = start-2
        first = json.loads(self.batch(1,180))
        self.now = start+2
        second = json.loads(self.batch(2,420))
        done = json.loads(self.event("event_msg",type="task_complete",turn_id="t"))
        autosync.receive(self.sync,[FIRST,OTHER],{FIRST:[first,second,done],OTHER:[json.loads(self.batch(9,500,OTHER))]})
        path = self.home/"sessions/2026/12/24"/self.path.name
        path.parent.mkdir(parents=True)
        path.write_text(self.batch(2,420))
        (session,_,_,counter_only), = live.read(set(),start+2,1)
        self.assertEqual(session.minute_tokens(start+2),600)
        self.assertTrue(session.finished)
        self.assertFalse(counter_only)
        self.assertEqual(live.read({FIRST},start+2,1),[])
        self.assertFalse(live.read(set(),start+61,1))
        self.settings(False)
        live.sync.refresh()
        (local,_,_,_), = live.read(set(),start+2,1)
        self.assertEqual(local.minute_tokens(start+2),420)

    def test_synced_counter_only_can_supply_measured_speed_after_restart(self):
        self.make_source()
        info = dict(last_token_usage=dict(output_tokens=600),total_token_usage=dict(output_tokens=2000))
        event = json.loads(self.event("event_msg",type="token_count",info=info))
        autosync.receive(self.sync,[FIRST],{FIRST:[event]})
        live = RemoteLive(self.home)
        live.sync = autosync.AutoSync(self.home,self.sync)
        live.sync.refresh()
        (session,_,_,counter), = live.read(set(),self.now,1)
        self.assertTrue(counter)
        self.assertEqual(session.minute_rate(self.now),10)

    def test_authorized_ssh_cache_supplies_desktop_history_with_fees(self):
        from preview.history import History
        from preview.remote_history import RemoteHistory
        self.make_source()
        sync = autosync.AutoSync(self.home,self.sync)
        sync.refresh()
        h = History(self.home,self.home.parent/"history.db")
        h.remote_usage = RemoteHistory(self.home,sync)
        raw = json.loads(self.batch(1,600))
        raw["payload"]["model"]="gpt-6.3-astra"
        autosync.receive(self.sync,[FIRST],{FIRST:[raw]})
        h.sync(self.now)
        self.assertEqual(h.query({},self.now)["total"]["priced"],0)
        raw["payload"]["usage"].update(input_tokens=800,cached_input_tokens=200)
        autosync.receive(self.sync,[FIRST],{FIRST:[raw]})
        h.sync(self.now)
        item, = h.query({},self.now)["items"]
        self.assertEqual((item["tokens"],item["inputs"],item["cached"]),(600,800,200))
        self.assertGreater(item["usd"],0)
        self.settings(False)
        sync.refresh()
        autosync.receive(self.sync,[FIRST],{FIRST:[json.loads(self.batch(2,122))]})
        h.sync(self.now+2)
        self.assertEqual(h.query({},self.now+2)["total"]["tokens"],600)

    def quota_fixture(self):
        from preview.history import History
        from preview.remote_history import RemoteHistory
        from preview.usage_stream import creator_scope, owner_tag
        self.make_source()
        self.now = int(self.now)
        sync = autosync.AutoSync(self.home,self.sync)
        target, = sync.refresh()
        scope = creator_scope("work","self")
        owners = {FIRST:owner_tag(FIRST,scope),SECOND:owner_tag(SECOND,creator_scope("work","other"))}
        sync.transfers[target.device] = dict(state="online",owners=owners)
        path = self.home/"sessions"/"local.jsonl"
        path.parent.mkdir()
        with closing(sqlite3.connect(self.home/"state_5.sqlite")) as db,db:
            db.execute("CREATE TABLE threads(id,name,rollout_path,updated_at,archived,model_provider,creator_account_id,creator_user_id)")
            db.execute("INSERT INTO threads VALUES('local','test',?,?,0,'test','work','self')",(str(path),self.now))

        def stamp(seconds):
            return datetime.fromtimestamp(self.now+seconds,timezone.utc).isoformat()

        def call(t,thread,number):
            row = json.loads(self.batch(number,100,thread))
            row["timestamp"] = stamp(t)
            row["payload"]["model"] = "gpt-6.3-astra"
            row["payload"]["usage"].update(input_tokens=1000,cached_input_tokens=600)
            return row

        with path.open("w") as f:
            for t,p in [(-500,0),(-400,1),(-25,6)]:
                meter = dict(plan_type="pro",account_id="work",credits=dict(balance="350"),
                             primary=dict(used_percent=p,window_minutes=10080,resets_at=int(self.now)+600000))
                data = json.loads(self.event("event_msg",type="token_count",rate_limits=meter))
                data["timestamp"] = stamp(t)
                f.write(json.dumps(data,separators=(",",":"))+"\n")
            f.write(json.dumps(call(-80,"local",1),separators=(",",":"))+"\n")
        remote = [call(t,FIRST,i) for i,t in enumerate([-400,-25,-5]+list(range(-60,-42)),2)]
        remote.append(call(-80,FIRST,1))  # Same provider and response as the local batch.
        autosync.receive(self.sync,[FIRST,SECOND],{FIRST:remote,SECOND:[call(-70,SECOND,40)]})
        h = History(self.home,self.home.parent/"history.db")
        h.remote_usage = RemoteHistory(self.home,sync)
        h.sync(self.now)
        return h,sync.transfers[target.device]

    def test_quota_deduplicates_same_account_for_period_and_percentage_sample(self):
        h,transfer = self.quota_fixture()
        for _ in range(2):
            result = h.query(dict(view="quota",start=self.now-100,end=self.now),self.now)
            quota = result["quota"]
            self.assertEqual((result["total"]["count"],result["total"]["remoteCount"]),(21,20))
            self.assertEqual((quota["period"][0]["count"],quota["remoteCount"]),(21,20))
            self.assertEqual(quota["report"]["balance"],350)
            for view in ("months","weeks","quota"):
                data = h.query(dict(view=view),self.now)
                meter, = (data["quota"] if view=="quota" else data)["report"]["windows"]
                self.assertEqual((meter["total"],meter["remoteCount"],meter["incomplete"]),(20,19,False))
            self.assertEqual((meter["sample"][0]["output"],meter["delta"]),(2000,5))
            self.assertEqual(h.query({"quota":"1"},self.now)["quota"]["period"][0]["count"],22)
            self.assertEqual(h.query({"view":"calls"},self.now)["total"]["count"],23)
            for private in ("work",FIRST,*transfer["owners"].values()):
                self.assertNotIn(private,json.dumps(result))
            h.sync(self.now)

    def test_quota_does_not_guess_unknown_owners_or_count_unpriced_batches_as_free(self):
        h,transfer = self.quota_fixture()
        def read():
            return h.query(dict(view="quota"),self.now)["quota"]
        owner = transfer["owners"].pop(FIRST)
        local = read()
        self.assertEqual((local["period"][0]["count"],local["unverified"]),(1,21))
        self.assertTrue(local["report"]["windows"][0]["incomplete"])
        transfer["owners"][FIRST] = owner
        transfer["state"] = "catchingUp"
        self.assertTrue(read()["report"]["windows"][0]["incomplete"])
        transfer.update(state="partial",issues={FIRST:"missing"})
        self.assertFalse(read()["report"]["windows"][0]["incomplete"])  # Catalog entry predates this week.
        h.remote_usage.updated[FIRST] = self.now-50
        self.assertTrue(read()["report"]["windows"][0]["remoteIncomplete"])
        transfer.update(state="online",issues={})
        with closing(sqlite3.connect(h.path)) as db,db:
            db.execute("UPDATE paired_batches SET inputs=NULL WHERE at=?",(self.now-60,))
        q = read()
        w, = q["report"]["windows"]
        self.assertEqual((q["remoteCount"],w["total"],w["sample"][0]["count"]),(20,20,19))

    def test_quota_rechecks_cached_owners_after_restart_and_stops_at_account_change(self):
        from preview.history import History
        from preview.remote_history import RemoteHistory
        h,_ = self.quota_fixture()
        restored = History(h.home,h.path)
        restored.remote_usage = RemoteHistory(h.home,h.remote_usage.collector)
        restored.sync(self.now)
        self.assertEqual(restored.query(dict(view="quota"),self.now)["total"]["remoteCount"],21)
        restored.observe_limits(self.now-10,dict(plan_type="pro",account_id="different",
            primary=dict(used_percent=12,window_minutes=10080,resets_at=self.now+600000)),"local")
        restored.sync(self.now)
        result = restored.query(dict(view="quota"),self.now)
        self.assertEqual(result["total"]["count"],0)
        self.assertEqual(result["quota"]["period"],[])
        self.assertEqual(result["quota"]["report"]["windows"][0]["delta"],0)
