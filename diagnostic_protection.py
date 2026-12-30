"""Fixed, version-bound actions. The web view never provides paths, commands or TOML."""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

from browser_rules import browser_rules
from config_protection import CONFLICT, LIMIT, ProtectionError, file_token, fingerprint, read_file, replace_config
from disk_watch import local_directory

TOPICS = ("encoding", "browser", "compact", "mcp")
HEADER = re.compile(r"""^[ \t]*\[mcp_servers\.(?:"([\w.-]+)"|'([\w.-]+)'|([\w-]+))\][ \t]*(?:#[^\r\n]*)?$""")
TAG = "# CodexDetective:paused-"
SWITCH = re.compile(r"^([ \t]*enabled[ \t]*=[ \t]*)(true|false)([ \t]*(?:#.*)?)$")
SAFE_NAME = re.compile(r"[\w.-]{1,96}")


def server_edits(raw):
    """Offer only canonical single-table definitions. Reparse every candidate before writing."""
    text = (raw or b"").decode("utf-8-sig")
    config = tomllib.loads(text)
    services = config.get("mcp_servers", {})
    if not isinstance(services, dict):
        raise ProtectionError("服务配置格式异常，请先检查 config.toml。")
    lines = text.splitlines(keepends=True)
    for start, line in enumerate(lines):
        header = HEADER.fullmatch(line.rstrip("\r\n"))
        if not header:
            continue
        name = next(value for value in header.groups() if value)
        server = services.get(name)
        if (not SAFE_NAME.fullmatch(name) or not isinstance(server, dict)
                or server.get("required", False) is not False):
            continue
        enabled = server.get("enabled", True)
        if type(enabled) is not bool:
            continue
        switch = None
        for index in range(start+1, len(lines)):
            stripped = lines[index].rstrip("\r\n")
            if stripped.lstrip().startswith("["):
                break
            token = SWITCH.fullmatch(stripped)
            if token:
                switch = index, token
                break
        if not enabled and not (switch and switch[1][3].startswith("  " + TAG)):
            continue
        if not switch and ("enabled" in server or not line.endswith("\n")):
            continue
        selection = hashlib.sha256(name.encode()).hexdigest()[:32]
        yield dict(name=name, selection=selection, paused=not enabled), (config, lines, start, switch)


def update_service(raw, item, origin):
    config, lines, start, switch = origin
    values = config["mcp_servers"][item["name"]]
    if switch:
        i, token = switch
        tail = lines[i][len(token[0]):]
        if item["paused"]:
            if token[3] == "  " + TAG + "added" and token[1] == "enabled = ":
                del lines[i]
                del values["enabled"]
            elif token[3].startswith("  " + TAG + "true;"):
                lines[i] = token[1] + "true" + token[3][len("  " + TAG + "true;"):] + tail
                values["enabled"] = True
            else:
                raise ProtectionError("停用标记已修改，请手动检查。")
        else:
            lines[i] = token[1] + "false  " + TAG + "true;" + token[3] + tail
            values["enabled"] = False
    else:
        ending = "\r\n" if lines[start].endswith("\r\n") else "\n"
        lines.insert(start+1, "enabled = false  " + TAG + "added" + ending)
        values["enabled"] = False
    updated = "".join(lines)
    if tomllib.loads(updated) != config:
        raise ProtectionError("无法单独更新这项服务，请手动检查。")
    return (b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + updated.encode()


def hook_command(topic):
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args += ["-E", "-s", "-B", str(Path(__file__).with_name("tokki.py").resolve())]
    args.append("--detective-" + topic)
    if os.name == "nt":
        if any(re.search(r'[%^!&|<>"\r\n]', arg) for arg in args):
            raise ProtectionError("应用所在路径含有特殊字符，无法安全添加钩子。")
        return subprocess.list2cmdline(args)
    return shlex.join(args)


def unique_keys(items):
    if len(dict(items)) != len(items):
        raise ProtectionError("钩子配置有重复字段，请先手动核对。")
    return dict(items)


def hook_edit(raw, topic):
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys) if raw is not None else {}
    event, matcher, label = (("PreToolUse", "^Bash$", "浏览器启动检查") if topic == "browser"
                             else ("PostCompact", "^auto$", "自动压缩检查"))
    hooks = obj.setdefault("hooks", {})
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        raise ProtectionError("钩子格式异常，请检查 hooks.json。")
    command = hook_command(topic)
    title = "Codex 侦探姬 · " + label
    created = title + " · 独立配置"
    handler = dict(type="command", command=command, statusMessage=title, timeout=8)
    definition = dict(matcher=matcher, hooks=[handler])
    single = dict(matcher=matcher, hooks=[dict(handler, statusMessage=created)])
    standalone = (json.dumps({"hooks": {event: [single]}}, ensure_ascii=False, indent=2) + "\n").encode()
    if raw is None:
        return False, command, standalone
    if raw == standalone:
        return True, command, None
    installed = False
    for entry in entries:
        if entry in (definition, single) and not installed:
            definition = entry
            installed = True
        elif any(h.get("statusMessage") in (title, created) or "--detective-" + topic in h.get("command", "")
                 for h in entry.get("hooks", [])):
            raise ProtectionError("发现重复或经过修改的侦探姬钩子，请在 Codex 中核对。")
    if installed:
        entries.remove(definition)
        if not entries:
            del hooks[event]
        if not hooks:
            del obj["hooks"]
    else:
        entries.append(definition)
    data = (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    return installed, command, data


def protection(home, topic, op, revision=None, selection=None):
    try:
        local_directory(home)
        if topic == "encoding":
            return browser_rules(home, op, revision, encoding=True)
        if topic not in TOPICS:
            raise ProtectionError("未知检查项目。")
        service = topic == "mcp"
        path = home / ("config.toml" if service else "hooks.json")
        saved = read_file(path, LIMIT)
        raw, version = saved
        key = file_token(fingerprint(raw), version)
        view = dict(file=path.name, revision=key)
        if op != "inspect" and (revision != key or op not in ("apply", "undo")):
            raise ProtectionError(CONFLICT)
        if service:
            choices = list(server_edits(raw))[:64]
            if op == "inspect":
                return dict(view, items=[item for item, _ in choices])
            choice = next((pair for pair in choices if pair[0]["selection"] == selection), None)
            if not choice or choice[0]["paused"] != (op == "undo"):
                raise ProtectionError(CONFLICT)
            updated = update_service(raw, *choice)
        else:
            installed, command, updated = hook_edit(raw, topic)
            if op == "inspect":
                return dict(view, state="installed" if installed else "available", command=command,
                            create=raw is None, delete=updated is None)
            if installed != (op == "undo"):
                raise ProtectionError(CONFLICT)
        if updated is not None and len(updated) > LIMIT:
            raise ProtectionError("更新后文件过大，请手动核对。")
        replace_config(path, updated, saved)
        return protection(home, topic, "inspect")
    except ProtectionError as exc:
        return {"error": str(exc)}
    except (ValueError, TypeError, OSError, RecursionError, AttributeError, KeyError):
        return {"error": "无法安全更新，请检查配置格式和文件权限。"}
