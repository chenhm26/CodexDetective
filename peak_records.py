"""Personal bests for the default, unfiltered live monitor."""
import json
import sqlite3
import tempfile
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import NamedTuple


def reading(rows):
    """Tenths of a token/s, then count. Match totalRate and toFixed(1) in sessions.mjs."""
    tokens = count = 0
    single = None
    for row in rows:
        value = row.get("minute_tokens")
        if row.get("finished") or type(value) is not int or value < 0:
            continue
        tokens += value
        count += 1
        single = row.get("rate")
    rate = single if count == 1 and single is not None else tokens / 60
    return int(Decimal(rate).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) * 10), count


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, separators=(",", ":"))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def valid_records(data):
    if not isinstance(data, dict) or set(data) != {"speed", "sessions", "speedAt", "sessionsAt", "atSpeed"}:
        return False
    for name in ("speed", "sessions"):
        value, at = data[name], data[name+"At"]
        if type(value) is not int or not 0 <= value < 2**53:
            return False
        if value and (type(at) is not int or not 0 <= at < 2**36) or not value and at is not None:
            return False
    return (type(data["atSpeed"]) is int and 0 <= data["atSpeed"] <= data["sessions"]
            and bool(data["atSpeed"]) == bool(data["speed"]))


class Peak(NamedTuple):
    speed: int = 0
    at: int | None = None
    name: str | None = None
    source: str | None = None

    def view(self):
        item = dict(speed=self.speed, at=self.at)
        if self.source:
            item["model"] = dict(name=self.name, source=self.source)
        return item


class ModelWindow(NamedTuple):
    groups: dict
    batches: tuple = ()


class ActiveWindow(NamedTuple):
    window: ModelWindow
    peak: Peak
    scores: list
    owns_peak: bool


def include_scores(bests, scores):
    for score in scores:
        old = bests.get(score.name)
        if not old or score.speed > old.speed or (score.speed == old.speed and score.at < old.at):
            bests[score.name] = score


def peak_model(groups):
    if not groups:
        return None, None
    if len(groups) == 1:
        name, (_, source) = next(iter(groups.items()))
        return name, source
    names = " / ".join(sorted(name for name in groups if name))
    return names, "partial" if "" in groups else "mixed"


class SessionPeaks:
    """Keep only the visible rows in memory. The database uses the live list's opaque keys."""

    def __init__(self, profile):
        self.path = profile / "session-speeds.sqlite3"
        self.cache = {}
        self.pending = {}
        self.corrections = set()
        # A late reply can change the current window. Keep earlier winners
        # separate, so correcting a reply can restore the previous record.
        self.active = {}
        self.settled = {}
        self.by_model = {}
        self.saved_models = None
        self.best = None

    def _write(self, db):
        written = {}
        for key, peak in self.pending.items():
            changed = db.execute("""INSERT INTO peaks VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET speed=excluded.speed, at=excluded.at
                WHERE excluded.speed > peaks.speed""", (key, peak.speed, peak.at))
            if changed.rowcount or key in self.corrections:
                match = db.execute("""INSERT OR REPLACE INTO peak_models
                    SELECT key, speed, at, ?, ? FROM peaks WHERE key=? AND speed=? AND at=?""",
                    (peak.name, peak.source, key, peak.speed, peak.at))
                if match.rowcount:
                    written[key] = peak
        saved = self.saved_models
        if saved is None:
            saved = {r[2]: Peak(*r) for r in db.execute("SELECT speed, at, model, source FROM model_bests")}
            include_scores(self.settled, saved.values())
            include_scores(self.by_model, saved.values())
        if saved != self.by_model:
            db.executemany("DELETE FROM model_bests WHERE model=?",
                           ((name,) for name in saved.keys() - self.by_model.keys()))
            db.executemany("INSERT OR REPLACE INTO model_bests(speed, at, model, source) VALUES(?,?,?,?)",
                           (p for name, p in self.by_model.items() if saved.get(name) != p))
        return written

    def _sync(self, keys):
        wanted = keys - self.cache.keys()
        dirty = self.pending or self.by_model != (self.saved_models or {})
        if not dirty and self.best is not None and not wanted:
            return
        written, values = {}, {}
        best = Peak(), None
        if dirty or self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=0.05)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS peaks(
                    key TEXT PRIMARY KEY, speed INTEGER NOT NULL, at INTEGER NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS fastest ON peaks(speed DESC, at, key)")
                # Preserve the original three-column table for older clients. An older
                # writer may set a new high, so the model must also match speed and time.
                db.execute("""CREATE TABLE IF NOT EXISTS peak_models(
                    key TEXT PRIMARY KEY, speed INTEGER, at INTEGER, model TEXT, source TEXT)""")
                db.execute("""CREATE TABLE IF NOT EXISTS model_bests(
                    model TEXT PRIMARY KEY, speed INTEGER NOT NULL, at INTEGER NOT NULL, source TEXT NOT NULL)""")
                if dirty or self.saved_models is None:
                    written = self._write(db)
                # Read back only unseen keys and writes that lost to a saved
                # score. A previous failed read can hide a higher or tied peak.
                wanted = list((wanted | self.pending.keys()) - written.keys())
                values = dict.fromkeys(wanted, Peak())
                query = """SELECT p.key, p.speed, p.at, m.model, m.source
                    FROM peaks p LEFT JOIN peak_models m USING(key, speed, at)"""
                for start in range(0, len(wanted), 500):
                    batch = wanted[start:start+500]
                    slots = ",".join("?" for _ in batch)
                    for key, *fields in db.execute(query + f" WHERE p.key IN ({slots})", batch):
                        values[key] = Peak(*fields)
                fastest = db.execute(query + " ORDER BY p.speed DESC, p.at, p.key LIMIT 1").fetchone()
                if fastest:
                    best = Peak(*fastest[1:]), fastest[0]
        else:
            values = dict.fromkeys(wanted, Peak())
        for key in self.pending.keys() - written.keys():
            if key in self.active:
                self.active[key] = self.active[key]._replace(owns_peak=False)
        self.cache.update(values)
        self.cache.update(written)
        self.best, self.saved_models = best, self.by_model
        self.pending.clear()
        self.corrections.clear()

    def _record(self, row, at, window):
        key = row["key"]
        tokens = row.get("minute_tokens")
        if row.get("finished") or type(tokens) is not int or tokens <= 0:
            return
        previous = self.active.get(key)
        if (previous and window is previous.window and window.batches
                and row.get("rate") == previous.peak.speed / 10):
            return previous
        speed, _ = reading((row,))
        if not speed:
            return
        window = window or ModelWindow({})
        same = previous and window.batches and window.batches == previous.window.batches
        if same:
            at = previous.peak.at
        elif previous:
            include_scores(self.settled, previous.scores)
        peak = Peak(speed, at, *peak_model(window.groups))
        stored = self.pending.get(key, self.cache.get(key, Peak()))
        owns_peak = speed > stored.speed
        if owns_peak:
            self.pending[key] = peak
            self.corrections.discard(key)
        elif same and previous.owns_peak and previous.peak == stored:
            # Equal speed, time and model do not identify the winning batches.
            # A pending high still has to beat the value on disk before it wins.
            owns_peak = True
            if peak != stored:
                if key not in self.pending:
                    self.corrections.add(key)
                self.pending[key] = peak
        scores = []
        for name, (tokens, source) in window.groups.items():
            if not name:
                continue
            # A model competes only with its own share of this session's minute.
            score = speed if len(window.groups) == 1 else round(round(tokens / 60, 1) * 10)
            if score:
                scores.append(Peak(score, at, name, source))
        return ActiveWindow(window, peak, scores, owns_peak)

    def observe(self, rows, now, *, display=None, model_counts=None):
        """Only live rows compete. Older or unmeasurable rows can still display a previous best."""
        display = rows if display is None else display
        keys = {row["key"] for row in display}
        model_counts = model_counts or {}
        active = {}
        at = int(now)
        for row in rows:
            key = row["key"]
            current = self._record(row, at, model_counts.get(key))
            if current:
                active[key] = current
        if len(active) != len(self.active) or any(self.active.get(k) is not v for k, v in active.items()):
            for key in self.active.keys() - active.keys():
                include_scores(self.settled, self.active[key].scores)
            self.active = active
            self.by_model = self.settled.copy()
            for current in active.values():
                include_scores(self.by_model, current.scores)
        try:
            self._sync(keys)
            failed = False
        except (OSError, sqlite3.Error):
            # Preserve unsaved highs even if their rows disappear before the next refresh.
            failed = True
        self.cache = {k: self.cache[k] for k in keys if k in self.cache}
        best, best_key = self.best or (Peak(), None)
        for key, peak in self.pending.items():
            if peak.speed > best.speed or (key == best_key and key in self.corrections):
                best, best_key = peak, key
        for row in display:
            key = row["key"]
            peak = self.pending.get(key, self.cache.get(key))
            if peak and peak.speed:
                row["peak"] = peak.view()
        result = dict(single=best.speed, singleAt=best.at, singleKey=best_key, singleError=failed)
        if best.source:
            result["singleModel"] = best.view()["model"]
        if self.by_model:
            items = sorted(self.by_model.values(), key=lambda p: (-p.speed, p.at, p.name))
            result["byModel"] = [p.view() for p in items]
        return result


class PeakRecords:
    """One writer inside the live snapshot lock. Never overwrite unreadable records."""

    def __init__(self, profile):
        self.path = profile / "session-peaks.json"
        self.singles = SessionPeaks(profile)
        self.values = dict(speed=0, sessions=0, speedAt=None, sessionsAt=None, atSpeed=0)
        self.dirty = self.unreadable = False
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if not valid_records(data):
                raise ValueError("Invalid session records")
            self.values = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.unreadable = True

    def observe(self, scores, now):
        speed, sessions = scores
        if speed > self.values["speed"]:
            self.values.update(speed=speed, speedAt=int(now), atSpeed=sessions)
            self.dirty = True
        if sessions > self.values["sessions"]:
            self.values.update(sessions=sessions, sessionsAt=int(now))
            self.dirty = True
        if self.dirty and not self.unreadable:
            try:
                save_json(self.path, self.values)
            except OSError:
                # Retain the unsaved best in memory and try again at the next refresh.
                return
            self.dirty = False

    def view(self):
        return dict(self.values, storageError=self.dirty or self.unreadable)
