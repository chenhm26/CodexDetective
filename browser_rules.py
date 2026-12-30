"""Preview and reversibly add one fixed browser guard to the active global Codex file."""

import hashlib
import os
import stat
import tempfile
from pathlib import Path

RULE = """## Windows 浏览器自动化与账户保护

- 自动化测试优先复用 Playwright 自带的 Chromium Headless Shell（headless: true，省略 channel 和 executablePath），用独立上下文隔离用例。
- 不用工作账户反复以临时配置启动完整的 Chrome、Edge 或 Chromium。不自动回退到系统浏览器，不使用个人浏览器配置。
- 启动前、启动后和测试期间只读检查本机账户锁定状态及密码验证失败计数。账户已锁定、次数非零或状态不明时，停止自己的浏览器测试并报告，禁止自动重试。
- 不关闭用户的浏览器，不试密码、不改密码、不减弱锁定策略。"""
ENCODING = """## Windows 中文文件保护

- 先核对文件的编码和换行。读取已知为 UTF-8 的文件时，在 Windows PowerShell 5.1 中显式指定 -Encoding UTF8。
- 出现乱码时先用正确编码重新读取并对照原文，无法确认时停止写入并报告。不要根据乱码重写内容或批量转码。
- 修改时保留文件原编码、字节顺序标记和换行，写入后重新读取核对。"""
ENCODING_MARKER = b"CodexDetective:windows-encoding"
MARKER = b"CodexDetective:windows-browser"
LIMIT = 32 * 1024


class RuleConflict(ValueError):
    """Only fixed, user-facing messages. Don't expose other guidance or paths."""


def _read(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RuleConflict("规则文件是链接或非常规文件，请手动核对。")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise RuleConflict("规则文件超过 32 KiB，请先检查 Codex 的指令长度限制。")
    if b"\0" in data:
        raise RuleConflict("无法识别规则文件，请检查是否为 UTF-8 文本。")
    data.decode("utf-8-sig")
    return data


def _active(home):
    if home.drive.startswith("\\\\") or not home.is_dir():
        raise RuleConflict("找不到本机 Codex 目录，请检查 CODEX_HOME。")
    override = home / "AGENTS.override.md"
    raw = _read(override)
    if raw and raw.decode("utf-8-sig").strip():
        return override, raw
    path = home / "AGENTS.md"
    return path, _read(path)


def _block(create, newline, marker, rule):
    mode = b"create" if create else b"append"
    prefix = b"" if create else newline * 2
    body = rule.encode("utf-8").replace(b"\n", newline)
    return (prefix + b"<!-- " + marker + b":v1:" + mode + b" -->" + newline
            + body + newline + b"<!-- /" + marker + b" -->" + newline)


def _inspect(home, encoding=False):
    rule, marker = (ENCODING, ENCODING_MARKER) if encoding else (RULE, MARKER)
    path, raw = _active(home)
    data = raw or b""
    revision = hashlib.sha256(path.name.encode() + bytes([raw is not None]) + data).hexdigest()
    preview = dict(file=path.name, create=raw is None, revision=revision, rule=rule)
    if marker in data:
        if data.count(marker) == 2:
            for created in (False, True):
                for newline in (b"\n", b"\r\n"):
                    block = _block(created, newline, marker, rule)
                    if block in data:
                        # Never restore an old file over user edits made after installation.
                        remaining = data.replace(block, b"", 1)
                        delete = created and not remaining
                        return dict(preview, state="installed", delete=delete), path, None if delete else remaining
        raise RuleConflict("侦探姬添加的规则已被编辑，请手动核对。")
    text = data.decode("utf-8-sig")
    terms = (("Windows 中文文件保护", "UTF-8", "乱码", "原编码") if encoding else
             ("Windows 浏览器自动化与账户保护", "Chromium Headless Shell", "密码验证失败计数", "禁止自动重试"))
    if all(term in text for term in terms):
        return dict(preview, state="existing"), path, raw
    updated = data + _block(raw is None, b"\r\n" if b"\r\n" in data else b"\n", marker, rule)
    if len(updated) > LIMIT:
        raise RuleConflict("添加后将超过 Codex 默认的 32 KiB 指令限制，请手动核对。")
    return dict(preview, state="available"), path, updated


def _replace(path, temp, create):
    if create:
        # On Windows rename fails if a new target appeared since the last check.
        temp.rename(path)
    elif os.name == "nt":
        import ctypes
        # Preserve the existing file's Windows access permissions.
        if not ctypes.windll.kernel32.ReplaceFileW(str(path), str(temp), None, 0, None, None):
            raise ctypes.WinError()
    else:
        temp.replace(path)


def _write(path, updated, preview, encoding):
    if updated is None:
        path.unlink()
        return
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        current, _, _ = _inspect(path.parent, encoding)
        if current != preview:
            raise RuleConflict("规则已变化，请重新检查后再确认。")
        _replace(path, temp, preview["create"])
    finally:
        temp.unlink(missing_ok=True)


def browser_rules(home, operation, revision=None, *, encoding=False):
    try:
        preview, path, updated = _inspect(home, encoding)
        if operation == "inspect":
            return preview
        required = {"apply": "available", "undo": "installed"}.get(operation)
        if preview["state"] != required or revision != preview["revision"]:
            raise RuleConflict("规则已变化，请重新检查后再确认。")
        _write(path, updated, preview, encoding)
        if _active(home) != (path, updated):
            raise RuleConflict("写入后文件发生变化，请重新检查。")
        return _inspect(home, encoding)[0]
    except RuleConflict as exc:
        return {"state": "blocked", "error": str(exc)}
    except UnicodeError:
        return {"state": "blocked", "error": "规则文件不是 UTF-8 文本，请手动核对。"}
    except OSError:
        return {"state": "blocked", "error": "无法读写 Codex 全局规则，请检查文件权限后重试。"}
