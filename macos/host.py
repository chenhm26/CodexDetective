"""Mac desktop policy. The loopback server itself has no write operations."""

from contextlib import contextmanager

from desktop_actions import allowed_external, parse_request


def message(url, source, main_frame, payload, check):
    if not main_frame:
        return None
    data = parse_request(url, source, payload)
    if not data or data["action"].startswith("window.") or data["action"] in ("update.save", "update.zip"):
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


@contextmanager
def instance(profile):
    """Finder reopens the existing app. Also handle a second direct invocation."""
    import fcntl

    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = profile / "window.lock"
    with path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            path.touch()
            yield False
        else:
            yield True
