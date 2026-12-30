"""Mac desktop policy. The loopback server itself has no write operations."""

from desktop_actions import allowed_external, parse_request


def message(url, source, main_frame, payload, check):
    if not main_frame:
        return None
    data = parse_request(url, source, payload, windows=False)
    if not data or data["action"].startswith("window."):
        return None
    if check and data["action"] not in ("pin", "compact", "records", "preferences"):
        return None
    return data


def navigation(url, target, main_frame, download, clicked):
    if main_frame and target == url:
        return "allow"
    if main_frame and download and target.startswith("blob:" + url):
        return "download"
    if main_frame and clicked and allowed_external(target):
        return "external"
    return "cancel"
