"""Read-only local Windows account status for the private desktop bridge."""

import ctypes as ct
import logging
import ntpath
from xml.etree import ElementTree

DWORD = ct.c_uint32
PTR = ct.c_void_p
UF_LOCKOUT = 0x10
NERR_USER_NOT_FOUND = 2221
UNKNOWN = 0xffffffff


class _UserInfo4(ct.Structure):
    # lmaccess.h USER_INFO_4 through usri4_user_sid. Never dereference the strings.
    _fields_ = [
        ("name", PTR), ("password", PTR), ("password_age", DWORD), ("priv", DWORD),
        ("home_dir", PTR), ("comment", PTR), ("flags", DWORD), ("script_path", PTR),
        ("auth_flags", DWORD), ("full_name", PTR), ("usr_comment", PTR), ("parms", PTR),
        ("workstations", PTR), ("last_logon", DWORD), ("last_logoff", DWORD),
        ("acct_expires", DWORD), ("max_storage", DWORD), ("units_per_week", DWORD),
        ("logon_hours", PTR), ("bad_pw_count", DWORD), ("num_logons", DWORD),
        ("logon_server", PTR), ("country_code", DWORD), ("code_page", DWORD), ("user_sid", PTR),
    ]


class _LockoutPolicy(ct.Structure):
    _fields_ = [("duration", DWORD), ("window", DWORD), ("threshold", DWORD)]


def _threshold(net):
    net.NetUserModalsGet.argtypes = [ct.c_wchar_p, DWORD, ct.POINTER(PTR)]
    buffer = PTR()
    try:
        if net.NetUserModalsGet(None, 3, ct.byref(buffer)) or not buffer.value:
            return None
        value = _LockoutPolicy.from_address(buffer.value).threshold
        return value if value <= 999 else None  # Zero means no lockout threshold.
    finally:
        if buffer.value:
            net.NetApiBufferFree(buffer)


def _browser_from_event(xml, user, machine):
    data = {d.get("Name"): d.text or "" for d in ElementTree.fromstring(xml).findall(
        "./{*}EventData/{*}Data")}
    if (data.get("TargetUserName", "").casefold() != user.casefold()
            or data.get("TargetDomainName", "").casefold() not in (machine.casefold(), ".")
            or data.get("LogonType") != "2" or data.get("SubStatus", "").lower() != "0xc000006a"):
        return None
    process = ntpath.basename(data.get("ProcessName", "")).lower()
    return {"chrome.exe": "Chrome", "msedge.exe": "Edge", "chromium.exe": "Chromium",
            "msedgewebview2.exe": "WebView2"}.get(process)


def _recent_browser(user):
    # Optional corroboration only. Don't request elevation or change auditing.
    try:
        import clr
        clr.AddReference("System.Core")
        from System import Environment
        from System.Diagnostics.Eventing.Reader import EventLogQuery, EventLogReader, PathType
        query = EventLogQuery("Security", PathType.LogName,
                              "*[System[EventID=4625 and TimeCreated[timediff(@SystemTime) <= 120000]]]")
        query.ReverseDirection = True
        reader = EventLogReader(query)
        try:
            for _ in range(16):
                record = reader.ReadEvent()
                if record is None:
                    break
                try:
                    browser = _browser_from_event(record.ToXml(), user, Environment.MachineName)
                    if browser:
                        return browser
                finally:
                    record.Dispose()
        finally:
            reader.Dispose()
    except Exception as exc:
        # A standard user usually cannot read Security. Keep the verified counter.
        logging.getLogger(__name__).debug("Browser evidence unavailable (%s)", type(exc).__name__)
    return None


def read_account(previous=None):
    security, net = ct.windll.advapi32, ct.windll.netapi32
    security.GetUserNameW.argtypes = [ct.c_wchar_p, ct.POINTER(DWORD)]
    security.GetTokenInformation.argtypes = [PTR, DWORD, PTR, DWORD, ct.POINTER(DWORD)]
    security.EqualSid.argtypes = [PTR, PTR]
    net.NetUserGetInfo.argtypes = [ct.c_wchar_p, ct.c_wchar_p, DWORD, ct.POINTER(PTR)]
    net.NetApiBufferFree.argtypes = [PTR]
    name = ct.create_unicode_buffer(257)
    if not security.GetUserNameW(name, ct.byref(DWORD(len(name)))):
        return {"state": "unknown"}
    buffer = PTR()
    try:
        code = net.NetUserGetInfo(None, name.value, 4, ct.byref(buffer))
        if code or not buffer.value:
            return {"state": "unsupported" if code == NERR_USER_NOT_FOUND else "unknown"}
        user = _UserInfo4.from_address(buffer.value)
        # Compare the local record with the process token. Domain users may share a local name.
        process_token, token_user = -4, 1  # GetCurrentProcessToken(), TokenUser
        token = ct.create_string_buffer(256)  # TOKEN_USER plus SECURITY_MAX_SID_SIZE
        if not user.user_sid or not security.GetTokenInformation(
                process_token, token_user, token, len(token), ct.byref(DWORD())):
            return {"state": "unknown"}
        if not security.EqualSid(user.user_sid, PTR.from_buffer(token).value):
            return {"state": "unsupported"}
        count, locked = user.bad_pw_count, bool(user.flags & UF_LOCKOUT)
    finally:
        if buffer.value:
            net.NetApiBufferFree(buffer)
    status = {"state": "local", "locked": locked, "failures": None if count == UNKNOWN else count,
              "threshold": _threshold(net)}
    if locked or status["failures"]:
        changed = not previous or any(previous.get(k) != status[k] for k in ("locked", "failures"))
        browser = _recent_browser(name.value) if changed else previous.get("browser")
        if browser:
            status["browser"] = browser
    return status


class AccountWatch:
    """Poll off the UI thread. Send fresh samples even after the WebView reloads."""

    def __init__(self, submit, send):
        self.submit = submit
        self.send = send
        self.pending = None
        self.previous = None
        self.next_check = 0

    def tick(self, now, *, enabled):
        if not enabled:
            if self.pending:
                self.pending.cancel()
                self.pending = None
            self.next_check = 0
            self.previous = None
            return
        if not self.pending:
            if now >= self.next_check:
                self.next_check = now + 2
                self.pending = self.submit(read_account, self.previous)
            return
        if not self.pending.done():
            return
        job, self.pending = self.pending, None
        try:
            status = job.result()
        except Exception as exc:
            logging.getLogger(__name__).warning("Cannot check Windows account (%s)", type(exc).__name__)
            status = {"state": "unknown"}
        self.previous = status
        self.send({"accountStatus": status})
