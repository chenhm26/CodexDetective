"""Local, bounded checks. Only labels, counts and fixed advice leave this module."""
import json
import os
import re
import sqlite3
import stat
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections import Counter
from contextlib import closing
from http.client import HTTPException
from pathlib import Path

from config_protection import LIMIT, read_file
from disk_watch import local_directory
from process_watch import snapshot


def finding(summary, lines=(), risk=False, *, unavailable=False):
    return dict(summary=summary, lines=list(lines), risk=risk, unavailable=unavailable)


def unavailable():
    return finding("暂时无法检查", unavailable=True)


def settings(home):
    local_directory(home)
    raw, _ = read_file(home / "config.toml", LIMIT)
    return tomllib.loads((raw or b"").decode("utf-8-sig"))


def safe_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x441400:
        raise OSError("not a regular local file")
    return info.st_size


def query(path, statement, params=()):
    local_directory(path.parent)
    safe_file(path)
    for suffix in ("-shm", "-wal", "-journal"):
        try:
            safe_file(path.with_name(path.name + suffix))
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.15)) as db:
        deadline = time.monotonic() + .3
        db.set_progress_handler(lambda: time.monotonic() >= deadline, 5000)
        db.execute("PRAGMA trusted_schema=OFF")
        return db.execute(statement, params).fetchall()


def inspect_history(home, config):
    location = config.get("sqlite_home")
    current = Path(location) if isinstance(location, str) else home
    if not current.is_absolute():
        return finding("存储位置待确认", unavailable=True)
    lines = []
    counts = {}
    for folder in dict.fromkeys([current, home, home / "sqlite"]):
        label = "当前目录" if folder == current else "默认目录" if folder == home else "sqlite 子目录"
        try:
            total, active = query(folder / "state_5.sqlite",
                                  "SELECT count(*), count(CASE WHEN archived=0 THEN 1 END) FROM threads")[0]
        except FileNotFoundError:
            total = active = 0
            lines.append(label + " · 未找到索引")
        except (sqlite3.Error, OSError):
            lines.append(label + " · 索引无法读取")
            continue
        else:
            lines.append(f"{label} · {active} 条未归档，{total-active} 条已归档")
        counts[folder] = active
    active = counts.get(current)
    risk = active == 0 and any(counts.values())
    summary = "其他目录仍有会话" if risk else "索引不可读" if active is None else f"{active} 条未归档"
    return finding(summary, lines, risk, unavailable=active is None)


def session_files(home):
    """Manual lookup only. No transcript contents or paths from the renderer."""
    lines = []
    for name, label in (("sessions", "会话"), ("archived_sessions", "归档")):
        root = home / name
        stack = [(root, 0)]
        seen = count = latest = 0
        try:
            local_directory(root)
            while stack and seen < 12000:
                folder, depth = stack.pop()
                local_directory(folder)
                with os.scandir(folder) as entries:
                    for entry in entries:
                        seen += 1
                        if seen >= 12000:
                            break
                        if depth < 3 and entry.name.isdigit() and entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), depth + 1))
                        elif (entry.name.startswith("rollout-") and entry.name.endswith((".jsonl", ".jsonl.zst"))
                              and entry.is_file(follow_symlinks=False)):
                            count += 1
                            latest = max(latest, entry.stat(follow_symlinks=False).st_mtime)
            stamp = time.strftime(" · 最近写入 %Y-%m-%d %H:%M", time.localtime(latest)) if count else ""
            lines.append(f"{label}目录 · {'至少 ' if seen>=12000 else ''}{count} 份记录{stamp}")
        except FileNotFoundError:
            lines.append(label + "目录 · 未找到")
        except OSError:
            lines.append(label + "目录 · 无法读取")
    return {"lines": lines}


def _probe(url):
    class FixedDestination(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    summary = url.startswith("https://status.openai.com/")
    request = urllib.request.Request(url, method="GET" if summary else "HEAD")
    try:
        with urllib.request.build_opener(FixedDestination).open(request, timeout=4) as response:
            return response.status, response.read(8192) if summary else b""
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, b""


def network_check(probe=_probe):
    proxies = urllib.request.getproxies()
    active = any(proxies.get(k) for k in ("http", "https", "all"))
    lines = ["系统代理 · " + ("已检测到" if active else "未检测到")]
    try:
        code, _ = probe("https://chatgpt.com/")
        lines.append(f"ChatGPT 网页 · 收到 HTTP {code}，未验证登录或流式连接")
    except (OSError, HTTPException, ValueError):
        lines.append("ChatGPT 网页 · 未能建立 HTTPS 连接")
    try:
        code, body = probe("https://status.openai.com/api/v2/status.json")
        state = json.loads(body)["status"]["indicator"] if code == 200 else None
        levels = {"none": "未报告异常", "minor": "部分服务异常", "major": "较大范围异常", "critical": "严重异常"}
        lines.append("OpenAI 整体状态 · " + levels.get(state, "无法确认"))
    except (OSError, HTTPException, KeyError, TypeError, ValueError, RecursionError):
        lines.append("OpenAI 整体状态 · 暂时无法读取")
    return {"lines": lines}


def classify_logs(home, now):
    # Narrow the source before looking for fixed errors. Exclude model, tool and SSE payloads.
    try:
        rows = query(home / "logs_2.sqlite", """
            SELECT target,substr(feedback_log_body,1,512) FROM logs
            WHERE id>(SELECT coalesce(max(id),0)-8000 FROM logs)
            AND ts BETWEEN ? AND ? AND
            (target LIKE '%sandbox%' OR target LIKE 'codex_core::client%'
             OR target LIKE 'codex_api::transport%' OR target LIKE 'codex_core::session%'
             OR target LIKE 'codex_app_server%')
            ORDER BY id DESC LIMIT 800""", (now-600, now+2))
    except (OSError, sqlite3.Error):
        return {k: finding("暂无可用日志", unavailable=True) for k in ("sandbox", "network")}
    errors = {}
    disconnects = 0
    for target, body in rows:
        if not isinstance(body, str) or not isinstance(target, str):
            continue
        if re.search(r"tool[_ ](?:call|output)|sse event|response_item|prompt[:=]", body, re.I):
            continue
        code = re.search(r"CreateProcessWithLogonW failed:\s*(1326|1909|1907)\b", body)
        if code:
            key = code[1]
        elif "sandbox" in target and re.search("helper_sandbox_lock_failed|sandbox setup required|sandbox setup failed", body, re.I):
            key = "初始化"
        else:
            if re.search(r"stream disconnected|websocket (?:connection )?(?:failed|timed out|closed)|reconnecting\W+\d/5", body, re.I):
                disconnects += 1
            continue
        errors[key] = errors.get(key, 0) + 1
    labels = {"1326": "登录验证失败", "1909": "所指账户被锁定", "1907": "需要更新密码", "初始化": "重复安装或初始化失败"}
    sandbox = [f"{k} · {labels[k]} · {v} 次" for k, v in errors.items()]
    failed = any(k in errors for k in ("1326", "1909", "1907")) or errors.get("初始化", 0) >= 3
    return {
        "sandbox": finding("启动异常" if failed else "未见连续失败", sandbox, failed),
        "network": finding(f"断线或重试 {disconnects} 次" if disconnects else "未见连续断线",
                           [f"近 10 分钟 · {disconnects} 条连接异常记录"], disconnects >= 3),
    }


def project_chain(path):
    """From repository root to current directory, or just cwd outside Git."""
    local_directory(path)
    chain = []
    for folder in [path, *path.parents][:20]:
        chain.append(folder)
        try:
            marker = (folder / ".git").lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(marker.st_mode) or stat.S_ISREG(marker.st_mode):
            return chain[::-1]
    return [path]


def guidance(folder):
    for name in ("AGENTS.override.md", "AGENTS.md"):
        try:
            size = safe_file(folder / name)
            if size:
                return name, size
        except FileNotFoundError:
            continue
    return None, 0


def inspect_projects(home, workspaces, config, sessions=()):
    limit = config.get("project_doc_max_bytes", 32768)
    if type(limit) is not int or limit < 0:
        limit = 32768
    info, trees, projects = [], [], []
    total_sessions = Counter(s.workspace for s in sessions)
    unfinished = Counter(s.workspace for s in sessions if not s.finished)
    global_name, size = guidance(home)
    info.append(f"全局 · {global_name or '无规则'} · {size} B")
    over = broken = False
    for path in workspaces[:8]:
        activity = f" · {total_sessions[path]} 个会话，{unfinished[path]} 个未结束" if total_sessions[path] else ""
        path = Path(str(path).removeprefix("\\\\?\\")) if os.name == "nt" else path
        if not path.is_absolute() or path.drive.startswith("\\\\") or ".." in path.parts:
            continue
        managed = path.is_relative_to(home / "worktrees")
        try:
            chain = project_chain(path)
            root = chain[0]
            if root.name and root.name not in projects:
                projects.append(root.name)
            files = [guidance(folder) for folder in chain]
            total = sum(length for _, length in files)
            over |= total > limit
            names = " → ".join(name for name, _ in files if name)
            info.append(f"{path.name} · {names or '无项目规则'} · {total} / {limit} B")
            marker = None
            try:
                if stat.S_ISREG((root / ".git").lstat().st_mode):
                    marker, _ = read_file(root / ".git", 4096)
                if not marker:
                    if managed:
                        trees.append(path.name + " · 目录存在" + activity)
                    continue
                text = marker.decode("utf-8").strip()
                if not text.startswith("gitdir: "):
                    continue
                # Don't follow arbitrary paths. Check only the local directory, never run Git.
                target = Path(os.path.abspath(root / text[8:]))
                local_directory(target)
                try:
                    safe_file(target / "index.lock")
                    lock = " · 存在索引锁，请先核对 Git 操作"
                except FileNotFoundError:
                    lock = ""
                trees.append(root.name + " · 工作树目录存在" + activity + lock)
            except FileNotFoundError:
                if managed or marker:
                    trees.append(root.name + " · 找不到 Git 元数据" + activity)
                    broken = True
        except FileNotFoundError:
            if managed:
                trees.append(path.name + " · 最近的工作目录已移除" + activity)
                broken = True
        except (ValueError, OSError):
            info.append(path.name + " · 无法核对")
    return {
        "rules": finding("项目指令超限" if over else global_name or "未设全局规则", info, over),
        "trees": finding("路径待核对" if broken else f"{len(trees)} 个工作树" if trees else "近期未发现", trees, broken),
        "projects": projects,
    }


class Diagnostics:
    def __init__(self, home):
        self.home = home
        self.lock = threading.Lock()
        self.clear()

    def clear(self):
        self.baseline = None
        self.process_alerts = False, False, False

    def processes(self, rows, now, active):
        if rows is None:
            self.clear()
            return {k: unavailable() for k in ("git", "mcp")}
        git = {r.pid: r.cpu for r in rows if r.name.startswith("git")}
        nodes = sum(r.name == "node" for r in rows)
        seconds = load = None
        high = many = crowded = False
        evidence = [f"Codex 进程树内 · {len(git)} 个 Git 进程"]
        if self.baseline:
            when, before, prior_nodes, prior_active = self.baseline
            seconds = now - when
            if 30 <= seconds <= 150:
                same = git.keys() & before.keys()
                if same:
                    load = sum(max(0, git[pid]-before[pid]) for pid in same) / seconds
                    if load:
                        evidence.append(f"近 {seconds} 秒 · 持续运行的 Git 平均占单核 CPU 的 {load:.0%}")
                if not (active or prior_active):
                    high = load is not None and load >= .5
                    many = min(len(git), len(before)) >= 6
                    crowded = min(nodes, prior_nodes) >= 24
            elif 0 <= seconds < 30 and not (active or prior_active):
                # A quick recheck cannot establish a new trend or disprove a sustained one.
                was_high, was_many, was_crowded = self.process_alerts
                high = was_high and bool(git.keys() & before.keys())
                many = was_many and len(git) >= 6
                crowded = was_crowded and nodes >= 24
                if high:
                    evidence.append("上次采样时 CPU 偏高，距上次采样不足 30 秒。")
        self.process_alerts = high, many, crowded
        if seconds is None or seconds < 0 or seconds >= 30:
            self.baseline = now, git, nodes, active
        if many:
            evidence.append(f"空闲时连续两次检测到多个进程 · {len(before)} → {len(git)}")
        node_info = finding(f"{nodes} 个 Node 进程", ["数量包含其他 Node 任务，无法仅凭数量确认是哪项服务。"], crowded)
        if nodes >= 24 and not crowded and not active:
            node_info["pending"] = True
        return {
            "git": finding("空闲时 CPU 偏高" if high else f"{len(git)} 个进程", evidence, high or many),
            "mcp": node_info,
        }

    def check(self, sessions, now):
        with self.lock:
            try:
                config = settings(self.home)
            except (OSError, ValueError, RecursionError):
                config = {}
            try:
                paths = list(dict.fromkeys(s.workspace for s in sessions if s.workspace))
                results = inspect_projects(self.home, paths, config, sessions)
            except (ValueError, OSError):
                results = {"trees": unavailable(), "rules": unavailable(), "projects": []}
            results.update(self.processes(snapshot(), now, any(not s.finished for s in sessions)))
            results["git"]["lines"].extend("近期项目 · " + project for project in results.pop("projects"))
            results["history"] = inspect_history(self.home, config)
            results.update(classify_logs(self.home, now))
            if os.name == "nt":
                results["encoding"] = finding("查看保护规则")
            else:
                results.pop("sandbox")
            return results
