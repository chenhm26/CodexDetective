"""Local account monitoring, without creating a user or trying a password."""

import ctypes as ct
import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch

from windows_account import AccountWatch, read_account, _UserInfo4, _LockoutPolicy, _browser_from_event


class ReadAccountTests(unittest.TestCase):
    def setUp(self):
        self.source = self.enterContext(patch("windows_account._recent_browser", return_value=None))
        self.user = _UserInfo4(flags=0x200, bad_pw_count=7, user_sid=123)
        self.policy = _LockoutPolicy(threshold=10)
        self.net, self.security = Mock(), Mock()
        self.net.NetApiBufferFree.return_value = 0
        self.security.EqualSid.return_value = True

        def username(buffer, size):
            buffer.value = "private"
            return True

        def token(handle, level, buffer, size, used):
            ct.c_void_p.from_buffer(buffer).value = 456
            return True

        def user(machine, name, level, output):
            self.assertEqual((machine, name, level), (None, "private", 4))
            ct.cast(output, ct.POINTER(ct.c_void_p))[0] = ct.addressof(self.user)
            return 0

        def policy(machine, level, output):
            self.assertEqual((machine, level), (None, 3))
            ct.cast(output, ct.POINTER(ct.c_void_p))[0] = ct.addressof(self.policy)
            return 0

        self.security.GetUserNameW.side_effect = username
        self.security.GetTokenInformation.side_effect = token
        self.net.NetUserGetInfo.side_effect = user
        self.net.NetUserModalsGet.side_effect = policy

    def read(self, previous=None):
        with patch("windows_account.ct.windll", create=True, advapi32=self.security, netapi32=self.net):
            return read_account(previous)

    def test_browser_hint_requires_local_target_wrong_password_and_an_exact_process(self):
        def browser(user="private", machine="pc", status="0xc000006a", process="chrome.exe", kind="2"):
            fields = dict(TargetUserName=user, TargetDomainName=machine, LogonType=kind, SubStatus=status,
                          ProcessName="C:\\folder\\" + process)
            xml = "<Event xmlns='test'><EventData>" + "".join(
                f'<Data Name="{k}">{v}</Data>' for k, v in fields.items()) + "</EventData></Event>"
            return _browser_from_event(xml, "PRIVATE", "PC")
        self.assertEqual(browser(), "Chrome")
        self.assertEqual(browser(process="MSEDGE.EXE"), "Edge")
        for change in [dict(user="other"), dict(machine="domain"), dict(status="0xc0000234"),
                       dict(process="notchrome.exe"), dict(kind="3")]:
            self.assertIsNone(browser(**change))

    def test_look_up_evidence_only_on_a_new_failure_and_drop_it_at_zero(self):
        self.user.bad_pw_count = 0
        clear = self.read()
        self.source.assert_not_called()
        self.source.return_value = "Chrome"
        self.user.bad_pw_count = 1
        risk = self.read(clear)
        self.assertEqual(risk["browser"], "Chrome")
        self.assertEqual(self.read(risk), risk)
        self.source.assert_called_once()
        self.user.bad_pw_count = 0
        self.assertEqual(self.read(risk), clear)

    def test_only_local_counts_and_lock_flag_leave_the_native_reader(self):
        self.assertEqual(self.read(), dict(state="local", locked=False, failures=7, threshold=10))
        self.security.EqualSid.assert_called_once_with(123, 456)
        self.assertEqual(self.net.NetApiBufferFree.call_count, 2)

    def test_lock_flag_is_independent_of_count_and_policy(self):
        self.user.flags |= 0x10
        self.user.bad_pw_count = 0xffffffff
        self.policy.threshold = 0
        self.assertEqual(self.read(), dict(state="local", locked=True, failures=None, threshold=0))

    def test_missing_policy_does_not_hide_an_actual_failure_or_guess_a_threshold(self):
        self.net.NetUserModalsGet.side_effect = None
        self.net.NetUserModalsGet.return_value = 5
        self.assertEqual(self.read(), dict(state="local", locked=False, failures=7, threshold=None))
        self.net.NetApiBufferFree.assert_called_once()

    def test_matching_name_with_a_different_sid_is_not_the_current_user(self):
        self.security.EqualSid.return_value = False
        self.assertEqual(self.read(), {"state": "unsupported"})
        self.net.NetApiBufferFree.assert_called_once()
        self.net.NetUserModalsGet.assert_not_called()

    def test_unverified_identity_never_shows_a_healthy_account(self):
        self.security.GetTokenInformation.side_effect = None
        self.security.GetTokenInformation.return_value = False
        self.assertEqual(self.read(), {"state": "unknown"})
        self.net.NetApiBufferFree.assert_called_once()

    def test_access_failure_and_absent_local_user_do_not_expose_a_name(self):
        self.net.NetUserGetInfo.side_effect = None
        for code, state in [(5, "unknown"), (2221, "unsupported"), (0, "unknown")]:
            self.net.NetUserGetInfo.return_value = code
            self.assertEqual(self.read(), {"state": state})
        self.net.NetUserModalsGet.assert_not_called()


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.job = Future()
        self.submit = Mock(return_value=self.job)
        self.send = Mock()
        self.watch = AccountWatch(self.submit, self.send)

    def test_one_job_at_a_time_and_only_private_messages(self):
        self.watch.tick(0, enabled=False)
        self.submit.assert_not_called()
        self.watch.tick(1, enabled=True)
        self.watch.tick(1.2, enabled=True)
        self.submit.assert_called_once_with(read_account, None)
        self.send.assert_not_called()
        sample = dict(state="local", locked=False, failures=0, threshold=5)
        self.job.set_result(sample)
        self.watch.tick(1.4, enabled=True)
        self.watch.tick(2, enabled=True)
        self.send.assert_called_once_with({"accountStatus": sample})
        self.submit.assert_called_once()
        self.watch.tick(3.1, enabled=True)
        self.assertEqual(self.submit.call_count, 2)

    def test_disable_discards_a_result_even_when_the_worker_is_already_running(self):
        self.watch.tick(1, enabled=True)
        self.job.set_running_or_notify_cancel()
        self.watch.tick(2, enabled=False)
        self.job.set_result({"state": "unknown"})
        self.submit.return_value = Future()
        self.watch.tick(3, enabled=True)
        self.send.assert_not_called()
        self.assertEqual(self.submit.call_count, 2)

    def test_failure_never_forwards_exception_text_or_stops_subsequent_checks(self):
        self.watch.tick(0, enabled=True)
        self.job.set_exception(OSError("private"))
        with self.assertLogs("windows_account") as logs:
            self.watch.tick(0.2, enabled=True)
        self.assertNotIn("private", str(logs.output))
        self.send.assert_called_once_with({"accountStatus": {"state": "unknown"}})
        self.watch.tick(3, enabled=True)
        self.assertEqual(self.submit.call_count, 2)
