"""Actions exposed to the top-level Linux monitor document."""

from desktop_actions import parse_request
from desktop_health import ACTIONS as HEALTH_ACTIONS

CHECK_ACTIONS = {"pin", "compact", "records", "preferences"}
ACTIONS = CHECK_ACTIONS | set(HEALTH_ACTIONS) | {
    "sync.control", "peaks.control", "records.close",
    "billing.day", "quota.refresh", "notice", "import", "export", "probe", "update.check", "update.restart",
}


def message(url, source, payload, check):
    data = parse_request(url, source, payload, windows=False)
    if data and data["action"] in (CHECK_ACTIONS if check else ACTIONS):
        return data
