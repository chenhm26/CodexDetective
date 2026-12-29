"""Single-instance activation for Linux and macOS windows."""

from contextlib import contextmanager


@contextmanager
def instance(profile):
    """Tell the first process to present its window when relaunched."""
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
