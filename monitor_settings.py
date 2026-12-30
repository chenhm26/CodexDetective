"""Small local preferences. Only fixed messages may leave the application window."""

import json
import logging
import os
import re
import secrets
import time
from html import escape

MINI_TRANSPARENCIES = range(0, 61, 10)
# Native content size and minimum, in logical pixels. Windows uses a shorter
# dashboard title bar and scales the other styles for each screen.
MINI_LAYOUTS = {
    "standard": ((368, 192), (308, 160)),
    "small": ((184, 216), (168, 196)),
    "cloud": ((342, 228), (288, 192)),
    "tech": ((280, 116), (240, 104)),
    "dial": ((224, 212), (200, 190)),
}
EXTRA_MINI_STYLES = ("cloud", "tech", "dial")
SHAPED_MINI_STYLES = ("small", "cloud", "tech", "dial")
NEW_ALERTS = ("compact", "disk", "config", "diagnostic")

NOTICES = {
    "done": "点击查看已完成的会话",
    "stall": "点击查看等待中的会话",
    "compact": "点击查看多次压缩且用量仍在增加的任务",
    "disk": "点击查看占用持续增长的位置",
    "diagnostic": "点击查看本机异常和处理建议",
    "config": "点击查看配置检查结果和恢复选项",
    "diff": "点击查看请求与回包的模型",
    "slow": "点击查看受影响的会话",
    "low": "点击查看剩余额度",
    "restored": "点击查看最新余量",
    "account": "点击查看本机登录风险和修复选项",
    "many": "点击查看全部提醒",
    "update": "新版已准备好，点击查看并确认重启侦探姬",
}


def notice_title(kind):
    labels = {
        "done": "任务完成", "stall": "暂时无输出", "compact": "频繁压缩", "diff": "模型名称不同",
        "slow": "持续降速", "low": "额度偏低", "restored": "额度恢复", "many": "多条新提醒",
        "update": "发现新版本", "account": "Windows 账户提醒",
        "disk": "磁盘空间持续减少", "config": "检查 Codex 配置",
        "diagnostic": "本机诊断提醒",
    }
    return labels[kind]


def valid_preferences(value):
    # Settings added after 0.2.13 are optional for existing profiles.
    optional = {"banner", "pinnedOnly", "appearance", "closeAction", "autoCheck", "shareActivity",
                "miniSize", "miniTransparency", "miniPinned"}
    if not isinstance(value, dict) or set(value) - optional != {
        "pins", "density", "low", "stall", "muteUntil", "system", "disabled"
    }:
        return False
    pins, disabled = value["pins"], value["disabled"]
    return (isinstance(pins, list) and len(pins) <= 64
            and all(isinstance(k, str) and re.fullmatch("[a-f0-9]{16}", k) for k in pins)
            and isinstance(disabled, list) and len(disabled) <= len(NOTICES) - 2
            and all(isinstance(k, str) and k in NOTICES and k not in ("many", "update") for k in disabled)
            and len(disabled) == len(set(disabled))
            and value["density"] in ("auto", "dense", "full")
            and value.get("appearance", "auto") in ("auto", "light", "dark")
            and value.get("closeAction", "ask") in ("ask", "tray", "exit")
            and isinstance(value.get("miniSize", "standard"), str)
            and value.get("miniSize", "standard") in MINI_LAYOUTS
            and type(value.get("miniPinned", True)) is bool
            and type(value.get("miniTransparency", 0)) is int
            and value.get("miniTransparency", 0) in MINI_TRANSPARENCIES
            and type(value.get("banner", True)) is bool
            and type(value.get("pinnedOnly", False)) is bool
            and type(value.get("autoCheck", True)) is bool
            and type(value.get("shareActivity", False)) is bool
            and type(value["system"]) is bool
            and type(value["muteUntil"]) is int and 0 <= value["muteUntil"] < 2**36
            and type(value["low"]) is int and value["low"] in (5, 10, 15, 20, 30)
            and type(value["stall"]) is int and value["stall"] in (1, 3, 5, 10, 15, 30))


def allowed_notice(value, kind, now):
    return bool(value.get("system") and kind in NOTICES and kind not in value["disabled"]
                and now >= value["muteUntil"])


def split_preferences(value):
    # Through 0.2.31 an unknown field or alert category invalidates the entire file.
    shared = dict(value, disabled=[k for k in value["disabled"] if k not in NEW_ALERTS])
    extra = {}
    # Older builds reject the entire settings file on an unknown style.
    if shared.get("miniSize") in EXTRA_MINI_STYLES:
        extra["miniSize"] = shared.pop("miniSize")
    if "pinnedOnly" in shared:
        extra["pinnedOnly"] = shared.pop("pinnedOnly")
    disabled = [k for k in value["disabled"] if k in NEW_ALERTS]
    if disabled:
        extra["disabled"] = disabled
    return shared, extra


def load_alert_options(path, shared):
    try:
        extra = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError):
        return shared
    if not isinstance(extra, dict) or set(extra) - {"disabled", "pinnedOnly", "miniSize"}:
        return shared
    if "miniSize" in extra and (extra["miniSize"] not in EXTRA_MINI_STYLES or "miniSize" in shared):
        del extra["miniSize"]
    disabled = extra.get("disabled", [])
    if not isinstance(disabled, list) or any(k not in NEW_ALERTS for k in disabled):
        return shared
    merged = {**shared, **extra, "disabled": shared["disabled"] + disabled}
    return merged if valid_preferences(merged) else shared


class Preferences:
    def __init__(self, profile):
        self.path = profile / "monitor-settings.json"
        self.alert_path = profile / "monitor-alerts.json"
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError, RecursionError):
            data = {}
        self.value = data if valid_preferences(data) else {}
        self.activity_paused = False
        if self.value:
            if split_preferences(self.value)[1]:
                # 0.2.32 stored its new options inline. Migrate even on a read-only visit
                # so an immediate rollback can still open the common settings.
                try:
                    self.save(self.value)
                except OSError as exc:
                    logging.getLogger(__name__).warning("Could not migrate alert preferences: %s", exc)
            else:
                self.value = load_alert_options(self.alert_path, self.value)
        # One random value per OS user. Consent remains specific to each Codex profile.
        self.activity_path = profile.parent / "activity-id.txt"
        self.notice_path = profile / "update-notified.txt"
        self.notified = None
        try:
            self.notified = self.notice_path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError) as exc:
            logging.getLogger(__name__).warning("Cannot read update reminder: %s", exc)

    @property
    def auto_check(self):
        return self.value.get("autoCheck", True)

    @property
    def watch_account(self):
        return "account" not in self.value.get("disabled", ())

    @property
    def mini_settings(self):
        return {"miniSize": self.value.get("miniSize", "standard"),
                "miniPinned": self.value.get("miniPinned", True),
                "miniTransparency": self.value.get("miniTransparency", 0)}

    @property
    def mini_opacity(self):
        return (100 - self.mini_settings["miniTransparency"]) / 100

    def with_mini_setting(self, key, value):
        # The tray can be the first control used, before the page has saved any settings.
        current = self.value or dict(pins=[], density="auto", low=10, stall=5,
                                     muteUntil=0, system=False, disabled=[])
        if self.activity_paused:
            current = dict(current, shareActivity=False)
        return {**current, key: value}

    def activity_id(self):
        if self.activity_paused or self.value.get("shareActivity") is not True:
            return None
        try:
            fd = os.open(self.activity_path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        except FileExistsError:
            with self.activity_path.open("rb") as stream:
                saved = stream.read(33)
            if not re.fullmatch(rb"[0-9a-f]{32}", saved):
                raise ValueError("设备统计编号无效")
            return saved.decode("ascii")
        with os.fdopen(fd, "wb") as stream:
            token = secrets.token_hex(16)
            stream.write(token.encode("ascii"))
        return token

    def save_error(self):
        if self.activity_paused:
            return {"miniSettings": self.mini_settings, "activityRestore": False,
                    "monitorError": "本次已暂停设备统计。偏好未保存，下次启动后请重新关闭。"}
        return {"miniSettings": self.mini_settings, "activityRestore": self.value.get("shareActivity"),
                "monitorError": "偏好未保存，请检查文件夹的写入权限。"}

    def notify_update(self, version, notify):
        if not version or version == self.notified or not self.auto_check:
            return
        if not allowed_notice(self.value, "update", time.time()):
            return
        # A visible mini window defers the tip until it can be shown unobtrusively.
        try:
            if not notify("update"):
                return
        except Exception as exc:
            # Native notification APIs can fail independently of the desktop monitor.
            self.notified = version
            logging.getLogger(__name__).warning("Cannot show update reminder: %s", exc)
            return
        self.notified = version
        try:
            self.notice_path.write_text(version, encoding="ascii")
        except OSError as exc:
            logging.getLogger(__name__).warning("Cannot persist update reminder: %s", exc)

    def embed(self, page):
        tag = b' data-desktop="1"'
        payload = escape(json.dumps(self.value, separators=(",", ":")), quote=True).encode()
        return page.replace(tag, tag + b' data-settings="' + payload + b'"', 1)

    def save(self, value):
        if not valid_preferences(value):
            raise ValueError("无效的监控偏好")
        if self.value.get("shareActivity") and not value.get("shareActivity"):
            self.activity_paused = True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        shared, extra = split_preferences(value)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(shared), encoding="utf-8")
        try:
            previous = self.alert_path.read_bytes()
        except FileNotFoundError:
            previous = None
        options = json.dumps(extra).encode() if extra or previous is not None else None
        alert_temp = self.alert_path.with_suffix(".tmp")
        if options != previous:
            alert_temp.write_bytes(options)
            alert_temp.replace(self.alert_path)
        try:
            temp.replace(self.path)
        except OSError:
            if options != previous:
                if previous is None:
                    self.alert_path.unlink(missing_ok=True)
                else:
                    alert_temp.write_bytes(previous)
                    alert_temp.replace(self.alert_path)
            raise
        self.value = value
        self.activity_paused = False
