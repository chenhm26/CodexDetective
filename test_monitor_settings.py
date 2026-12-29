import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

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
        self.assertTrue(parse('notice',kind='low'))

    def test_host_checks_opt_in_and_sleep_before_showing_any_tip(self):
        self.assertTrue(allowed_notice(self.value,'done',50))
        self.assertFalse(allowed_notice(self.value,'slow',50))
        self.assertFalse(allowed_notice(dict(self.value,muteUntil=60),'done',50))
        self.assertFalse(allowed_notice(dict(self.value,system=False),'done',50))
        self.assertFalse(allowed_notice({},'done',50))

    def test_automatic_update_checks_can_be_disabled_without_losing_old_preferences(self):
        with TemporaryDirectory() as path:
            store = Preferences(Path(path))
            store.save(self.value)
            self.assertTrue(store.auto_check)
            store.save(dict(self.value, autoCheck=False))
            self.assertFalse(Preferences(Path(path)).auto_check)
            with self.assertRaises(ValueError):
                store.save(dict(self.value, autoCheck=1))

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
