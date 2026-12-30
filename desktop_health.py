"""Background diagnostics for native desktop windows only."""
import hashlib
import logging
import os
import subprocess
import threading
import time

from config_protection import ConfigProtection
from diagnostic_protection import protection
from disk_watch import DiskWatch, INTERVAL, local_directory, open_local
from local_checks import Diagnostics, network_check, session_files

ACTIONS = {
    "checks.inspect": set(),
    "checks.refresh": set(),
    "checks.find": set(),
    "checks.open": {"selection"},
    "checks.probe": {"confirm"},
    "protection.inspect": {"topic"},
    "protection.apply": {"topic", "revision", "confirm", "selection"},
    "protection.undo": {"topic", "revision", "confirm", "selection"},
    "disk.inspect": set(),
    "disk.open": {"location"},
    "config.inspect": set(),
    "config.open": set(),
    "config.enable": {"confirm", "revision"},
    "config.disable": {"confirm", "revision"},
    "config.restore": {"confirm", "revision", "selection"},
    "config.undo": {"confirm", "revision"},
}


class DesktopHealth:
    def __init__(self, server, submit, send):
        self.monitor = server.monitor
        self.preferences = server.preferences
        self.submit = submit
        self.send = send
        profile = self.preferences.path.parent
        self.disk = DiskWatch(self.monitor.home, profile)
        self.config = ConfigProtection(self.monitor.home, profile)
        self.checks = Diagnostics(self.monitor.home)
        self.disk_lock = threading.Lock()
        self.pending = None
        self.generation = 0
        self.next_check = 0
        self.enabled = None

    def disk_status(self, *, track=True):
        folders = dict.fromkeys(s.workspace for s in self.monitor.sessions.values() if s.workspace)
        with self.disk_lock:
            return self.disk.sample(int(time.time()), list(folders)[:8], track=track)

    def projects(self):
        paths = dict.fromkeys(s.workspace for s in self.monitor.sessions.values() if s.workspace)
        for path in list(paths)[:8]:
            try:
                local_directory(path)
            except OSError:
                continue
            key = hashlib.sha256(os.fsencode(path)).hexdigest()[:32]
            yield key, path

    def inspect(self):
        at = int(time.time())
        sessions = list(self.monitor.sessions.values())
        items = self.checks.check(sessions, at)
        projects = [dict(selection=key, name=path.name) for key, path in self.projects()]
        return dict(at=at, items=items, projects=projects)

    def request(self, data):
        action = data["action"]
        if action == "checks.refresh":
            track = "disk" not in self.preferences.value.get("disabled", ())
            result = dict(checks=dict(self.inspect(), manual=True), disk=self.disk_status(track=track),
                          config=self.config.run("inspect"))
            self.generation += 1
            return result
        if action == "checks.inspect":
            result = self.inspect()
            self.generation += 1
            return result
        if action == "checks.find":
            return session_files(self.monitor.home)
        if action == "checks.probe":
            return network_check()
        if action == "checks.open":
            for key, folder in self.projects():
                if key == data["selection"]:
                    try:
                        open_local(folder)
                        return {"opened": True}
                    except (OSError, subprocess.SubprocessError):
                        break
            return {"error": "项目已变化或目录不可用，请重新检查。"}
        if action.startswith("protection."):
            with self.config.lock:
                result = protection(self.monitor.home, data["topic"], action.split(".")[1],
                                    data.get("revision"), data.get("selection"))
            if action != "protection.inspect":
                self.generation += 1
                self.next_check = 0
            return result
        if action == "config.open":
            try:
                open_local(self.config.path.parent)
            except (OSError, ValueError, subprocess.SubprocessError):
                return {"error": "无法打开配置所在文件夹，请检查本机目录权限。"}
            return {"opened": True}
        if action == "disk.open":
            with self.disk_lock:
                try:
                    self.disk.open_folder(data["location"])
                except (OSError, ValueError, subprocess.SubprocessError):
                    return {"error": "目录已变化或无法打开，请点「重新检查」后再试。"}
            return {"opened": True}
        if action == "disk.inspect":
            result = self.disk_status(track="disk" not in self.preferences.value.get("disabled", ()))
        else:
            result = self.config.run(action.removeprefix("config."), data.get("revision"), data.get("selection"))
        self.generation += 1
        return result

    def poll(self, enabled):
        disk_enabled, monitor = enabled
        if disk_enabled:
            disk = self.disk_status()
        else:
            with self.disk_lock:
                self.disk.reset_history()
            disk = None
        latest = max((s.last_output or 0 for s in self.monitor.sessions.values()), default=0)
        config = self.config.poll(latest)
        if monitor and config is None:
            # Syntax checks are read-only even when the user has opted out of backups.
            candidate = self.config.run("inspect")
            # Send the new state after a manual fix, even when no backup is enabled.
            if candidate.get("state") != "missing" or candidate.get("versions"):
                config = candidate
        result = {"disk": disk, "config": config}
        if monitor:
            try:
                result["checks"] = self.inspect()
            except Exception as exc:
                logging.getLogger(__name__).warning("Local checks unavailable (%s)", type(exc).__name__)
                result["checks"] = {"error": "暂时无法检查本机状态。"}
        else:
            self.checks.clear()
        return result

    def tick(self, now):
        disabled = self.preferences.value.get("disabled", ())
        enabled = ("disk" not in disabled, "diagnostic" not in disabled)
        if self.pending:
            generation, job = self.pending
            if not job.done():
                return
            self.pending = None
            try:
                result = job.result()
            except Exception as exc:
                logging.getLogger(__name__).warning("Diagnostic sample failed (%s)", type(exc).__name__)
                result = {"error": "暂时无法读取本机诊断信息，请稍后重新检查。"}
            if generation != self.generation:
                self.next_check = 0
            elif enabled == self.enabled:
                self.send({"healthStatus": result})
        if self.enabled != enabled or now >= self.next_check:
            self.enabled = enabled
            self.next_check = now + INTERVAL
            self.pending = self.generation, self.submit(self.poll, enabled)
