"""Actions exposed to the top-level Linux monitor document."""

from desktop_actions import parse_request

CHECK_ACTIONS = {"pin", "compact", "records", "preferences"}
ACTIONS = CHECK_ACTIONS | {
    "sync.control", "peaks.control", "records.close",
    "billing.day", "notice", "import", "export", "probe", "update.check", "update.deb",
}


def message(url, source, payload, check):
    data = parse_request(url, source, payload)
    if data and data["action"] in (CHECK_ACTIONS if check else ACTIONS):
        return data
