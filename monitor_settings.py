"""Small local preferences. Only fixed messages may leave the application window."""

import json
import re
from html import escape

NOTICES = {
    "done": "点击查看已完成的会话",
    "stall": "点击查看等待中的会话",
    "diff": "点击查看请求与回包的模型",
    "slow": "点击查看受影响的会话",
    "low": "点击查看剩余额度",
    "restored": "点击查看最新余量",
    "many": "点击查看全部提醒",
}


def notice_title(kind):
    labels = {
        "done": "任务完成", "stall": "暂时无输出", "diff": "模型名称不同",
        "slow": "持续降速", "low": "额度偏低", "restored": "额度恢复", "many": "多条新提醒",
    }
    return labels[kind]


def valid_preferences(value):
    # Settings added after 0.2.13 are optional for existing profiles.
    if not isinstance(value, dict) or set(value) - {"banner", "appearance", "closeAction", "autoCheck"} != {
        "pins", "density", "low", "stall", "muteUntil", "system", "disabled"
    }:
        return False
    pins, disabled = value["pins"], value["disabled"]
    return (isinstance(pins, list) and len(pins) <= 64
            and all(isinstance(k, str) and re.fullmatch("[a-f0-9]{16}", k) for k in pins)
            and isinstance(disabled, list) and len(disabled) <= 6
            and all(isinstance(k, str) and k in NOTICES and k != "many" for k in disabled)
            and value["density"] in ("auto", "dense", "full")
            and value.get("appearance", "auto") in ("auto", "light", "dark")
            and value.get("closeAction", "ask") in ("ask", "tray", "exit")
            and type(value.get("banner", True)) is bool
            and type(value.get("autoCheck", True)) is bool
            and type(value["system"]) is bool
            and type(value["muteUntil"]) is int and 0 <= value["muteUntil"] < 2**36
            and type(value["low"]) is int and value["low"] in (5, 10, 15, 20, 30)
            and type(value["stall"]) is int and value["stall"] in (1, 3, 5, 10, 15, 30))


def allowed_notice(value, kind, now):
    return bool(value.get("system") and kind in NOTICES and kind not in value["disabled"]
                and now >= value["muteUntil"])


class Preferences:
    def __init__(self, profile):
        self.path = profile / "monitor-settings.json"
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError, RecursionError):
            data = {}
        self.value = data if valid_preferences(data) else {}

    @property
    def auto_check(self):
        return self.value.get("autoCheck", True)

    def embed(self, page):
        tag = b' data-desktop="1"'
        payload = escape(json.dumps(self.value, separators=(",", ":")), quote=True).encode()
        return page.replace(tag, tag + b' data-settings="' + payload + b'"', 1)

    def save(self, value):
        if not valid_preferences(value):
            raise ValueError("无效的监控偏好")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(value), encoding="utf-8")
        temp.replace(self.path)
        self.value = value
