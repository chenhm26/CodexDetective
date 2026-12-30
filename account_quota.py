"""Read the local Codex account meter without creating a thread or starting a turn."""

import json
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from preview.history import digest
from preview.quota import RESET_SKEW, WEEK_MINUTES, current_report, snapshot
from probe import HIDDEN, desktop_cli
from updates import VERSION


def exchange(stdin, stdout):
    """Only this fixed set of messages can reach the app server."""
    def send(method, **fields):
        stdin.write(json.dumps(dict(method=method, **fields)).encode()+b"\n")
        stdin.flush()

    def receive(request):
        for _ in range(32):
            line = stdout.readline(131072)
            if not line.endswith(b"\n"):
                raise ValueError("incomplete Codex reply")
            event = json.loads(line)
            if not isinstance(event,dict):
                raise ValueError("invalid Codex reply")
            if "method" in event or event.get("id") != request:
                continue
            if "error" in event or not isinstance(event.get("result"),dict):
                raise ValueError("Codex did not return a result")
            return event["result"]
        raise ValueError("missing Codex reply")

    client = dict(name="codex_detective",title="Codex Detective",version=VERSION)
    send("initialize",id=1,params={"clientInfo":client})
    receive(1)
    send("initialized",params={})
    send("account/rateLimits/read",id=2)
    return receive(2)


def decode_limits(data, at):
    """Normalize camelCase fields through the same allowlist as local session logs."""
    if not isinstance(data,dict):
        raise ValueError("invalid account reading")
    account = data.get("accountId")
    if not isinstance(account,str) or not account.strip() or len(account)>256:
        raise ValueError("missing account identity")
    buckets = data.get("rateLimitsByLimitId")
    if buckets is not None and not isinstance(buckets,dict):
        raise ValueError("invalid limits")
    bucket = buckets.get("codex") if buckets is not None else data.get("rateLimits")
    if not isinstance(bucket,dict) or bucket.get("limitId") not in ("codex",None):
        raise ValueError("missing Codex limits")
    raw = dict(limit_id="codex",plan_type=bucket.get("planType"),credits=bucket.get("credits"))
    for key in ("primary","secondary"):
        w = bucket.get(key)
        if isinstance(w,dict):
            raw[key] = dict(used_percent=w.get("usedPercent"),window_minutes=w.get("windowDurationMins"),
                            resets_at=w.get("resetsAt"))
    month = bucket.get("individualLimit")
    if isinstance(month,dict):
        raw["individual_limit"] = dict(unit=month.get("unit","credit"),used=month.get("used"),
                                       limit=month.get("limit"),resets_at=month.get("resetsAt"),
                                       remaining_percent=month.get("remainingPercent"))
    item = snapshot(at,raw)
    if not item or not item["windows"] or not item["plan"]:
        raise ValueError("no usable usage window")
    windows = item["windows"]
    if (len({w["minutes"] for w in windows})!=len(windows) or
            any(not at<w["reset"]<=at+w["minutes"]*60+120 for w in windows)):
        raise ValueError("invalid usage window")
    return digest(account),item


def read_quota(home, stop, *, timeout=12):
    binary = desktop_cli()
    if stop.is_set():
        raise InterruptedError("quota check cancelled")
    env = os.environ.copy()
    for key in ("CODEX_CLI_PATH","CODEX_SPEED_CLI","CODEX_SPEED_STORE","RUST_LOG"):
        env.pop(key,None)
    env["CODEX_HOME"] = str(home)
    with tempfile.TemporaryDirectory(prefix="codex-quota-") as folder:
        command = [str(binary),"app-server","--listen","stdio://",
                   "-c","log_dir="+json.dumps(Path(folder).as_posix()),
                   "-c","analytics.enabled=false","-c","features.apps=false",
                   "-c","features.memories=false","-c","mcp_servers={}"]
        # A helper started by Codex can outlive stdio and retain its working directory on Windows.
        with subprocess.Popen(command,env=env,cwd=binary.parent,creationflags=HIDDEN,stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as child:
            done = threading.Event()
            deadline = time.monotonic()+timeout

            def watchdog():
                # Interrupt a blocked readline on timeout or desktop shutdown.
                while not done.wait(.1):
                    if stop.is_set() or time.monotonic()>=deadline:
                        child.kill()
                        return

            guard = threading.Thread(target=watchdog,daemon=True,name="quota-timeout")
            guard.start()
            try:
                result = exchange(child.stdin,child.stdout)
                return decode_limits(result,time.time())
            except (OSError,ValueError) as exc:
                if stop.is_set() or time.monotonic()>=deadline:
                    raise TimeoutError("Codex quota check interrupted") from exc
                raise
            finally:
                done.set()
                guard.join()
                try:
                    child.stdin.close()
                except BrokenPipeError:
                    pass  # Codex already closed its end of the pipe.
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def check_interval(report, feed, now):
    forecast = feed.get("forecast") or {}
    if (report and feed.get("state")=="ok" and forecast.get("type") in ("announced","day")
            and forecast.get("plan",report["plan"])==report["plan"]
            and any(w["used"]>=90 and w["reset"]>now for w in report["windows"])):
        return 30
    return 300


def account_matches(history, owner, scope):
    if owner==scope:
        return True  # Explicit account_id in the local event.
    profiles = {history.profiles[t] for t,value in history.accounts.items()
                if value==owner and t in history.profiles}
    return profiles=={scope}


class QuotaCheck:
    """One outstanding read. Only the history writer may consume its result."""

    def __init__(self, home, feed, stop, wake=None):
        self.home = home
        self.feed = feed
        self.stop = stop
        self.wake = wake
        self.lock = threading.Lock()
        self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix="quota-read")
        self.pending = None
        self.started = None
        self.checked = None
        self.scope = None
        self.state = "waiting"
        self.standalone = None

    def request(self, interval=0):
        with self.lock:
            if self.stop.is_set() or self.pending is not None:
                return False
            now = time.monotonic()
            if self.started is not None and now-self.started<interval:
                return False
            self.started = now
            self.pending = self.worker.submit(read_quota,self.home,self.stop)
            if self.wake:
                self.pending.add_done_callback(lambda _:self.wake.set())
            return True

    def schedule(self, report, now):
        feed = self.feed.for_account(now,report)
        self.request(check_interval(report,feed,now))

    def view(self):
        with self.lock:
            return dict(state="checking" if self.pending else self.state,checked=self.checked)

    def take(self):
        with self.lock:
            if not self.pending or not self.pending.done() or self.stop.is_set():
                return None
            pending,self.pending = self.pending,None
            try:
                return pending.result()
            except FileNotFoundError:
                self.state = "unavailable"
            except (OSError,subprocess.SubprocessError,ValueError,RecursionError,OverflowError):
                self.state = "failed"

    def apply(self, history, cycles, report, since, now):
        reading = self.take()
        scope = history.observations[report["at"]].get("scope") if report else None
        if self.scope and self.scope!=scope:
            self.scope,self.checked,self.state = None,None,"account"
        if reading and self.standalone and reading[0]==self.standalone[0]:
            if older_window(reading[1],self.standalone[1],now):
                self.state = "delayed"
                reading = None
        if self.standalone and report:
            # Reconcile the first local log even if it arrived after a newer CLI window.
            reading = reading or self.standalone
            self.standalone = None
        if reading:
            owner,item = reading
            at = item["at"]
            if not since<=at<=now+60:
                self.state = "delayed"
            elif not report:
                self.standalone = reading
                self.checked,self.state = at,"ok"
            elif not account_matches(history,owner,scope):
                self.scope,self.checked,self.state = None,None,"account"
            elif older_window(item,report,now):
                self.state = "delayed"
            else:
                history.meters.add(dict(item,scope=scope))
                cycles,report = history.meters.refresh(since,now)
                self.scope,self.checked,self.state = scope,at,"ok"
        if self.standalone:
            # No local identity evidence. Never attribute batches or enable device sync.
            _,item = self.standalone
            report = current_report({item["at"]:item})
        return cycles,report

    def close(self):
        self.stop.set()
        with self.lock:
            self.worker.shutdown(wait=False,cancel_futures=True)


def older_window(item, report, now):
    if item["plan"]!=report["plan"]:
        return False
    fresh = {w["minutes"]:w["reset"] for w in item["windows"]}
    for previous in report["windows"]:
        minutes = previous["minutes"]
        if previous["reset"]<=now:
            continue
        # A weekly-only reply is valid even if Codex stopped reporting the short meter.
        if minutes not in fresh and minutes!=WEEK_MINUTES and WEEK_MINUTES in fresh:
            continue
        if fresh.get(minutes,0)<previous["reset"]-RESET_SKEW:
            return True
    return False
