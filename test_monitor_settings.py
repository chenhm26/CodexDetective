import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from desktop_actions import parse_request
from desktop_window import show_system_notice
from monitor_settings import Preferences, allowed_notice, NOTICES, notice_title


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.value = dict(pins=['a'*16], density='auto', low=10, stall=5, muteUntil=0,
                          system=True, disabled=['slow'])

    def test_only_fixed_fields_with_opaque_keys_are_accepted(self):
        def parse(action, **kw):
            return parse_request('u','u',json.dumps(dict(id=2,action=action,**kw)))
        self.assertTrue(parse('preferences',value=self.value))
        for patch in (dict(secret='x'),dict(system=1),dict(stall=True),dict(low=105),
                      dict(pins=['title']),dict(pins=['a'*16]*65),dict(disabled=[{}])):
            self.assertIsNone(parse('preferences',value=dict(self.value,**patch)))
        self.assertIsNone(parse('notice',kind='title'))
        self.assertIsNone(parse('notice',kind=['low']))
        self.assertIsNone(parse('notice',kind='update'))
        self.assertTrue(parse('notice',kind='low'))

    def test_update_tip_waits_for_opt_in_and_unmute_then_only_once_per_version_across_restarts(self):
        with TemporaryDirectory() as path:
            prefs = Preferences(Path(path))
            notify = Mock(return_value=True)
            prefs.notify_update("2.3.4", notify)
            prefs.save(dict(self.value, muteUntil=2**35))
            prefs.notify_update("2.3.4", notify)
            prefs.save(dict(self.value, autoCheck=False))
            prefs.notify_update("2.3.4", notify)
            notify.assert_not_called()
            prefs.save(self.value)
            prefs.notify_update("2.3.4", notify)
            prefs.notify_update("2.3.4", notify)
            reopened = Preferences(Path(path))
            reopened.notify_update("2.3.4", notify)
            notify.assert_called_once_with("update")
            reopened.notify_update("2.3.5", notify)
            self.assertEqual(notify.call_count, 2)
            self.assertEqual(reopened.value, self.value)

    def test_suppressed_mini_tip_does_not_count_as_delivered(self):
        with TemporaryDirectory() as path:
            prefs = Preferences(Path(path))
            prefs.save(self.value)
            tray = Mock(Visible=False)
            def show(kind):
                return show_system_notice(tray, Mock(), prefs.value, kind,
                                          compact=True, visible=visible, minimized=False)
            for visible in (True, False, False):
                prefs.notify_update("2.3.4", show)
            tray.ShowBalloonTip.assert_called_once()
            self.assertEqual(tray.ShowBalloonTip.call_args.args[1], "发现新版本")

    def test_unavailable_system_notifier_does_not_stop_monitoring_or_retry_every_tick(self):
        with TemporaryDirectory() as path:
            prefs = Preferences(Path(path))
            prefs.save(self.value)
            notify = Mock(side_effect=RuntimeError("notification service unavailable"))
            with self.assertLogs("monitor_settings", level="WARNING"):
                prefs.notify_update("2.3.4", notify)
                prefs.notify_update("2.3.4", notify)
            notify.assert_called_once()
            self.assertFalse(prefs.notice_path.exists())

    def test_host_checks_opt_in_and_sleep_before_showing_any_tip(self):
        self.assertTrue(allowed_notice(self.value,'done',50))
        self.assertFalse(allowed_notice(self.value,'slow',50))
        self.assertFalse(allowed_notice(dict(self.value,muteUntil=60),'done',50))
        self.assertFalse(allowed_notice(dict(self.value,system=False),'done',50))
        self.assertFalse(allowed_notice({},'done',50))

    def test_account_watch_is_local_optional_and_uses_a_fixed_notice(self):
        with TemporaryDirectory() as folder:
            prefs = Preferences(Path(folder))
            self.assertTrue(prefs.watch_account)
            disabled = ["account", "low", "slow", "diff", "done", "restored", "stall"]
            prefs.save(dict(self.value, disabled=disabled))
            self.assertFalse(Preferences(Path(folder)).watch_account)
            self.assertFalse(allowed_notice(prefs.value, "account", 1))
            with self.assertRaises(ValueError):
                prefs.save(dict(self.value, disabled=["account", "account"]))
        icons, tray = Mock(), Mock()
        show_system_notice(tray, icons, self.value, "account", compact=False, visible=True, minimized=False)
        tray.ShowBalloonTip.assert_called_once_with(5000, "Windows 账户提醒", NOTICES["account"], icons.Warning)
        self.assertIsNone(parse_request("u", "u", json.dumps(
            dict(id=2, action="notice", kind="account", failures=7))))

    def test_clicking_an_account_tip_opens_the_issue_not_the_quota_page(self):
        from window_tray import TrayWindow
        tray = Mock(balloon_kind="account")
        TrayWindow.balloon_clicked(tray)
        tray.show_main.assert_called_once()
        tray.send.assert_called_once_with({"showIssues": True})

    def test_automatic_update_checks_can_be_disabled_without_losing_old_preferences(self):
        with TemporaryDirectory() as path:
            store = Preferences(Path(path))
            store.save(self.value)
            self.assertTrue(store.auto_check)
            store.save(dict(self.value, autoCheck=False))
            self.assertFalse(Preferences(Path(path)).auto_check)
            with self.assertRaises(ValueError):
                store.save(dict(self.value, autoCheck=1))

    def test_device_counts_require_an_explicit_boolean_and_keep_id_out_of_the_page(self):
        with TemporaryDirectory() as root:
            profile = Path(root) / "profile"
            prefs = Preferences(profile)
            for choice in (None, 1, "true", {}):
                with self.assertRaises(ValueError):
                    prefs.save(dict(self.value, shareActivity=choice))
            prefs.save(self.value)
            self.assertIsNone(prefs.activity_id())
            prefs.save(dict(self.value, shareActivity=False))
            self.assertIsNone(prefs.activity_id())
            self.assertFalse((profile.parent / "activity-id.txt").exists())
            prefs.save(dict(self.value, shareActivity=True))
            key = prefs.activity_id()
            self.assertRegex(key, r"^[a-f0-9]{32}$")
            self.assertNotIn(key, prefs.path.read_text())
            self.assertNotIn(key.encode(), prefs.embed(b'<div data-desktop="1">'))
            self.assertEqual(Preferences(profile).activity_id(), key)
            other = Preferences(Path(root) / "second")
            self.assertIsNone(other.activity_id())
            other.save(dict(self.value, shareActivity=True))
            self.assertEqual(other.activity_id(), key)
            prefs.save(dict(self.value, shareActivity=False))
            self.assertIsNone(prefs.activity_id())
            self.assertIsNone(Preferences(profile).activity_id())

    def test_failed_opt_out_pauses_collection_and_warns_that_the_choice_was_not_saved(self):
        with TemporaryDirectory() as root:
            prefs = Preferences(Path(root) / "profile")
            prefs.save(dict(self.value, shareActivity=True))
            prefs.path.with_suffix(".tmp").mkdir()
            with self.assertRaises(OSError):
                prefs.save(dict(self.value, shareActivity=False))
            self.assertIsNone(prefs.activity_id())
            self.assertIn("下次启动", prefs.save_error()["monitorError"])
            self.assertFalse(prefs.save_error()["activityRestore"])
            prefs.path.with_suffix(".tmp").rmdir()
            prefs.save(prefs.with_mini_setting("miniTransparency", 30))
            self.assertFalse(prefs.value["shareActivity"])
            self.assertIsNone(prefs.activity_id())

    def test_pinned_only_round_trips_without_requiring_an_existing_favorite(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            store = Preferences(profile)
            for enabled in (True, False):
                saved = dict(self.value, pinnedOnly=enabled, pins=[])
                store.save(saved)
                self.assertEqual(Preferences(profile).value, saved)
            for invalid in ("false", None, 1):
                with self.assertRaises(ValueError):
                    store.save(dict(self.value, pinnedOnly=invalid))

    def test_common_file_remains_readable_when_new_alerts_change(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            store = Preferences(profile)
            base = dict(self.value, autoCheck=False, muteUntil=2**34, shareActivity=False)
            for pinned in (False, True):
                value = dict(base, pinnedOnly=pinned, disabled=["slow", "disk", "config", "compact"])
                store.save(value)
                self.assertEqual(json.loads(store.path.read_text()), base)
                self.assertEqual(Preferences(profile).value, value)
                # An older tray only knows the original fields.
                old = dict(base, miniPinned=False, disabled=["low"])
                store.path.write_text(json.dumps(old))
                self.assertEqual(Preferences(profile).value, dict(
                    old, pinnedOnly=pinned, disabled=["low", "disk", "config", "compact"]))
            store.save(base)
            self.assertEqual(Preferences(profile).value, base)

    def test_inline_032_settings_are_migrated_even_without_editing(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            shared = profile / "monitor-settings.json"
            for fields in ({"pinnedOnly": False}, {"disabled": ["slow", "compact"]}):
                value = {**self.value, **fields}
                shared.write_text(json.dumps(value))
                self.assertEqual(Preferences(profile).value, value)
                self.assertEqual(json.loads(shared.read_text()), self.value)
                self.assertEqual(Preferences(profile).value, value)

    def test_new_styles_survive_restart_without_invalidating_older_settings(self):
        for style in ("cloud", "tech", "dial"):
            with self.subTest(style=style), TemporaryDirectory() as path:
                profile = Path(path)
                prefs = Preferences(profile)
                value = dict(self.value, miniSize=style, miniPinned=False, miniTransparency=40,
                             pinnedOnly=True, disabled=["slow", "disk"])
                prefs.save(value)
                self.assertEqual(Preferences(profile).value, value)
                common = json.loads(prefs.path.read_text())
                self.assertNotIn("miniSize", common)
                self.assertEqual(common["miniTransparency"], 40)
                prefs.path.write_text(json.dumps(dict(common, miniSize="small")))
                self.assertEqual(Preferences(profile).mini_settings["miniSize"], "small")
                prefs.save(dict(value, miniSize="standard"))
                self.assertEqual(Preferences(profile).mini_settings["miniSize"], "standard")

    def test_invalid_alert_options_never_override_common_preferences(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            prefs = Preferences(profile)
            base = dict(self.value, autoCheck=False, shareActivity=False)
            prefs.save(base)
            for bad in ('{', '[]', '{"pinnedOnly":1}', '{"shareActivity":true}', '{"disabled":["low"]}',
                        '{"disabled":[{}]}', '{"disabled":["disk","disk"]}'):
                (profile / "monitor-alerts.json").write_text(bad)
                self.assertEqual(Preferences(profile).value, base)

    def test_rejected_common_save_does_not_commit_new_alert_options(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            prefs = Preferences(profile)
            value = dict(self.value, pinnedOnly=True)
            prefs.save(value)
            original = Path.replace
            def blocked(source, dest):
                if dest == prefs.path:
                    raise PermissionError
                return original(source, dest)
            with patch.object(Path, "replace", blocked), self.assertRaises(OSError):
                prefs.save(dict(value, pinnedOnly=False, autoCheck=False))
            self.assertEqual(Preferences(profile).value, value)

    def test_failed_inline_migration_keeps_original_file_and_choices(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            shared = profile / "monitor-settings.json"
            value = dict(self.value, pinnedOnly=True)
            shared.write_text(json.dumps(value))
            with patch.object(Path, "replace", side_effect=PermissionError), self.assertLogs(level="WARNING"):
                loaded = Preferences(profile)
            self.assertEqual(loaded.value, value)
            self.assertEqual(json.loads(shared.read_text()), value)

    def test_banner_is_optional_and_boolean_only(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            store = Preferences(profile)
            store.save(self.value)
            self.assertEqual(Preferences(profile).value, self.value)
            store.save(dict(self.value, banner=False))
            self.assertFalse(Preferences(profile).value['banner'])
            with self.assertRaises(ValueError):
                store.save(dict(self.value, banner='yes'))

    def test_close_action_preserves_old_preferences_and_round_trips(self):
        with TemporaryDirectory() as folder:
            profile = Path(folder)
            store = Preferences(profile)
            store.save(self.value)
            self.assertEqual(Preferences(profile).value.get('closeAction', 'ask'), 'ask')
            for choice in ('tray', 'exit', 'ask'):
                value = dict(self.value, closeAction=choice)
                store.save(value)
                self.assertEqual(Preferences(profile).value, value)
                self.assertIn(choice.encode(), store.embed(b'<div data-desktop="1">'))
            for bad in ('hide', True, None, []):
                with self.assertRaises(ValueError):
                    store.save(dict(self.value, closeAction=bad))
            self.assertEqual(Preferences(profile).value, value)

    def test_small_window_settings_are_optional_validated_and_local(self):
        with TemporaryDirectory() as folder:
            profile = Path(folder)
            prefs = Preferences(profile)
            prefs.save(self.value)
            self.assertEqual(prefs.mini_settings, dict(miniSize="standard", miniTransparency=0, miniPinned=True))
            self.assertEqual(prefs.mini_opacity, 1.0)
            for percent in range(0, 61, 10):
                value = dict(self.value, miniSize="small", miniTransparency=percent, miniPinned=percent == 0)
                prefs.save(value)
                loaded = Preferences(profile)
                self.assertEqual(loaded.value, value)
                self.assertEqual(loaded.mini_settings["miniPinned"], percent == 0)
                self.assertEqual(loaded.mini_opacity, (100 - percent) / 100)
                self.assertEqual(loaded.save_error()["miniSettings"], loaded.mini_settings)
            for key, bad in (("miniSize", ["mini", True, {}, None]),
                             ("miniPinned", [0, 1, "true", "false", None, []]),
                             ("miniTransparency", [-10, 15, 70, 100, 30.0, False, "10", None])):
                for invalid in bad:
                    with self.subTest(key=key, invalid=invalid):
                        request = dict(id=1, action="preferences", value={**self.value, key: invalid})
                        self.assertIsNone(parse_request("u", "u", json.dumps(request)))

    def test_close_reply_is_local_and_only_remembers_the_selected_action(self):
        def reply(choice, value=None, source='u', **kw):
            payload = dict(id=4, action='window.choose', choice=choice, value=value, **kw)
            return parse_request('u', source, json.dumps(payload))
        for choice in ('tray', 'exit'):
            self.assertTrue(reply(choice))
            self.assertTrue(reply(choice, dict(self.value, closeAction=choice)))
        self.assertTrue(reply('cancel'))
        for bad in ('ask', 'quit', False, [], None):
            self.assertIsNone(reply(bad))
        self.assertIsNone(reply('cancel', dict(self.value, closeAction='tray')))
        self.assertIsNone(reply('exit', dict(self.value, closeAction='tray')))
        self.assertIsNone(reply('exit', {'closeAction': 'exit'}))
        self.assertIsNone(reply('exit', source='v'))
        self.assertIsNone(reply('tray', hwnd=7))

    def test_system_titles_are_fixed_and_identify_the_event(self):
        for kind in NOTICES:
            self.assertNotIn('Codex 侦探姬', notice_title(kind))
            self.assertNotIn(notice_title(kind), NOTICES[kind])
            self.assertIn('点击', NOTICES[kind])
        self.assertIn('任务完成', notice_title('done'))
        self.assertIn('额度偏低', notice_title('low'))
        with self.assertRaises(KeyError):
            notice_title('sensitive title')

    def test_visible_mini_never_covers_itself_with_a_system_tip(self):
        tray = Mock(Visible=False)
        show_system_notice(tray, Mock(), self.value, 'done', compact=True, visible=True, minimized=False)
        tray.ShowBalloonTip.assert_not_called()
        self.assertFalse(tray.Visible)

    def test_minimized_or_hidden_mini_and_main_keep_opted_in_tips(self):
        icons = Mock()
        for compact, visible, minimized in [(True, True, True), (True, False, False), (False, True, False)]:
            with self.subTest(compact=compact, visible=visible, minimized=minimized):
                tray = Mock(Visible=False)
                show_system_notice(tray, icons, self.value, 'done', compact=compact,
                                   visible=visible, minimized=minimized)
                self.assertTrue(tray.Visible)
                tray.ShowBalloonTip.assert_called_once_with(5000, '任务完成', NOTICES['done'], getattr(icons, 'None'))

    def test_minimized_tips_still_respect_settings_and_preserve_warnings(self):
        tray, icons = Mock(), Mock()
        for change in [dict(system=False), dict(muteUntil=2**35), dict(disabled=['low'])]:
            show_system_notice(tray, icons, dict(self.value, **change), 'low',
                               compact=True, visible=True, minimized=True)
        tray.ShowBalloonTip.assert_not_called()
        show_system_notice(tray, icons, self.value, 'low', compact=True, visible=True, minimized=True)
        tray.ShowBalloonTip.assert_called_once_with(5000, '额度偏低', NOTICES['low'], icons.Warning)

    def test_private_settings_roundtrip_and_malformed_input(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            store = Preferences(profile)
            self.assertFalse(store.value)
            store.save(self.value)
            self.assertEqual(Preferences(profile).value,self.value)
            store.path.write_text('{"pins":["<iframe>"]}',encoding='utf8')
            self.assertFalse(Preferences(profile).value)
