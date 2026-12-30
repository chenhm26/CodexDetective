"""Optional, profile-local protection of the single user-level config.toml file."""
import base64
import ctypes
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from typing import NamedTuple

from cryptography.fernet import Fernet, InvalidToken

from disk_watch import local_directory

LIMIT = 512 * 1024
SETTLE = 30
TOO_LARGE = "文件超出检查范围。用户配置最大支持 512 KiB。"
CONFLICT = "文件已变化，请重新检查后再确认。"


class ProtectionError(ValueError):
    """Only fixed messages can cross the desktop bridge."""


class FileVersion(NamedTuple):
    device: int
    inode: int
    modified: int
    changed: int

    @classmethod
    def from_stat(cls, info):
        return cls(info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)


def analyse(raw):
    if raw is None:
        return dict(state="missing", message="没有找到用户配置。未创建配置文件时，Codex 可沿用默认设置。")
    if b"\0" in raw:
        return dict(state="invalid", message="配置含有空字节，可能没有写入完整。")
    try:
        text = raw.decode("utf-8-sig")
        values = tomllib.loads(text)
    except UnicodeError:
        return dict(state="invalid", message="配置无法按 UTF-8 读取。请检查保存时使用的编码。")
    except tomllib.TOMLDecodeError as exc:
        # Never return an exception string. TOML errors may quote secret keys or values.
        where = re.search(r"at line (\d+), column (\d+)\)$", str(exc))
        location = f"第 {where[1]} 行第 {where[2]} 列" if where else "文件末尾附近"
        return dict(state="invalid", message=f"{location}的 TOML 语法有误。请检查引号、括号和路径中的反斜杠。")
    if not values:
        return dict(state="empty", message="配置为空或只有注释。若是主动清空，无需恢复。")
    return dict(state="valid", message="TOML 语法正常。还需由 Codex 核对具体设置。")


def read_file(path, limit, private=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, "st_file_attributes", 0) & 0x441400):
        raise ProtectionError("文件是链接、离线文件或非常规文件，请手动核对。")
    if private and os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ProtectionError("本机备份的访问权限异常，已停止读取。")
    if info.st_size > limit:
        raise ProtectionError(TOO_LARGE)
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(info, before):
            raise ProtectionError(CONFLICT)
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if len(data) > limit:
        raise ProtectionError(TOO_LARGE)
    if (len(data) != before.st_size or FileVersion.from_stat(before) != FileVersion.from_stat(after)
            or after.st_nlink != 1 or not os.path.samestat(after, path.lstat())):
        raise ProtectionError(CONFLICT)
    return data, FileVersion.from_stat(after)


def replace_config(path, data, expected):
    if data is None:
        # Undo is allowed to remove only a file that restore created in an empty location.
        if read_file(path, LIMIT) != expected:
            raise ProtectionError(CONFLICT)
        path.unlink()
        return
    return write_file(path, data, expected, LIMIT)


def write_file(path, data, expected, limit):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        identity = temp.lstat()
        if read_file(path, limit) != expected:
            raise ProtectionError(CONFLICT)
        if expected[0] is None:
            if os.name == "nt":
                temp.rename(path)  # Refuses to replace a destination that appeared concurrently.
            else:
                os.link(temp, path)
        elif os.name == "nt":
            # ReplaceFileW preserves the existing Windows ACL.
            if not ctypes.windll.kernel32.ReplaceFileW(str(path), str(temp), None, 0, None, None):
                raise ctypes.WinError()
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    actual, version = read_file(path, limit)
    if actual != data or not version or (version.device, version.inode) != (identity.st_dev, identity.st_ino):
        raise ProtectionError("写入后复核失败，请检查文件。本机仍保留恢复前的副本。")
    return version


def windows_protect(data, encrypt):
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.addressof(buf))
    dst = Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptProtectData if encrypt else api.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise ProtectionError("本机账户无法保护或读取这份备份。")
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))


def codex_running():
    # Only executable names, without command lines, user names or login files.
    if sys.platform == "win32":
        exe = Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"
        result = subprocess.run([str(exe), "/fo", "csv", "/nh"], check=True, timeout=6,
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        names = [line.split(b'","', 1)[0].strip(b'"').lower() for line in result.stdout.splitlines()]
        if not any(name.endswith(b".exe") for name in names):
            raise ProtectionError("无法确认 Codex 已退出，请稍后重试。")
        return any(n in (b"codex.exe", b"chatgpt.exe") or n.startswith(b"codex-x86_64-") for n in names)
    exe = "/bin/ps" if sys.platform == "darwin" else "/usr/bin/ps"
    result = subprocess.run([exe, "-A", "-o", "comm="], check=True, timeout=6, capture_output=True)
    if not result.stdout.strip():
        raise ProtectionError("无法确认 Codex 已退出，请稍后重试。")
    return any(os.path.basename(line.strip()).lower() in (b"codex", b"chatgpt")
               for line in result.stdout.splitlines())


def pack(data):
    return base64.b64encode(data).decode("ascii") if data is not None else None


def unpack(data):
    return base64.b64decode(data, validate=True) if data is not None else None


def fingerprint(raw):
    return hashlib.sha256(b"missing" if raw is None else b"file\0" + raw).hexdigest()


def file_token(digest, version):
    # A saved digest alone (including 0.2.32 undo records) cannot prove file identity.
    return hashlib.sha256(f"{digest}:{version}".encode()).hexdigest()


def diff_counts(current, target):
    a = tomllib.loads(current.decode("utf-8-sig"))
    b = tomllib.loads(target.decode("utf-8-sig"))
    return dict(added=len(b.keys() - a.keys()), removed=len(a.keys() - b.keys()),
                changed=sum(a[k] != b[k] for k in a.keys() & b.keys()))


class ConfigProtection:
    def __init__(self, home, profile, *, clock=time.time, running=codex_running):
        self.path = home / "config.toml"
        self.file = profile / "config-protection/history.bin"
        self.clock = clock
        self.running = running
        self.lock = threading.Lock()
        self.scope = hashlib.sha256(os.fsencode(os.path.normcase(home))).hexdigest()

    def check_folder(self, create=False):
        folder = self.file.parent
        if create:
            folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            local_directory(folder.parent)
            folder.mkdir(mode=0o700, exist_ok=True)
        try:
            local_directory(folder)
        except FileNotFoundError:
            return False
        if os.name != "nt":
            info = folder.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ProtectionError("请将备份目录设为仅当前用户可访问。")
        return True

    def crypt(self, data, encrypt):
        if sys.platform == "win32":
            return windows_protect(data, encrypt)
        # The key and encrypted history are restricted to this OS account.
        key_path = self.file.with_suffix(".key")
        key, _ = read_file(key_path, 128, private=True)
        if key is None:
            if not encrypt or self.file.exists():
                raise ProtectionError("本机备份密钥缺失，无法读取已有备份。")
            key = Fernet.generate_key()
            write_file(key_path, key, (None, None), 128)
        cipher = Fernet(key)
        return cipher.encrypt(data) if encrypt else cipher.decrypt(data)

    def vault(self):
        stored = read_file(self.file, 10 * LIMIT, private=True) if self.check_folder() else (None, None)
        if stored[0] is None:
            return stored, dict(scope=self.scope, enabled=False, versions=[], undo=None)
        data = json.loads(self.crypt(stored[0], False))
        if data["scope"] != self.scope:
            raise ProtectionError("备份属于其他 Codex 目录，已停止读取。")
        return stored, data

    def save(self, data, expected):
        self.check_folder(create=True)
        sealed = self.crypt(json.dumps(data, separators=(",", ":")).encode(), True)
        write_file(self.file, sealed, expected, 10 * LIMIT)
        sealed_file, verified = self.vault()
        if verified != data:
            raise ProtectionError("无法验证本机备份，请检查目录权限。")
        return sealed_file

    def poll(self, usage_at=None):
        return self.run("poll", usage_at=usage_at)

    def run(self, op, revision=None, selection=None, usage_at=None):
        with self.lock:
            try:
                return self._run(op, revision, selection, usage_at)
            except ProtectionError as exc:
                return {"error": str(exc)}
            except (ValueError, InvalidToken, TypeError, KeyError, RecursionError):
                return {"error": "无法解析或验证配置备份，请先检查本机文件。"}
            except (OSError, subprocess.SubprocessError):
                return {"error": "操作未完成，请重新检查本机文件、目录权限和剩余空间。"}

    def _run(self, op, revision, selection, usage_at):
        stored, data = self.vault()
        if op == "poll" and not data["enabled"]:
            return None
        # A stop-only preview is bound to the verified vault, never to the unreadable target.
        stop_token = file_token(fingerprint(stored[0]), stored[1])
        if op == "disable" and data["enabled"] and revision == stop_token:
            data["enabled"] = False
            self.save(data, stored)
            return dict(state="stopped", enabled=False)
        try:
            local_directory(self.path.parent)
            current = read_file(self.path, LIMIT)
            status = analyse(current[0])
        except (OSError, ValueError, RecursionError) as exc:
            if op not in ("inspect", "poll") or not data["enabled"]:
                raise
            reason = str(exc) if isinstance(exc, ProtectionError) else "无法读取用户配置，请检查文件和目录权限。"
            return dict(state="unavailable", enabled=True, revision=stop_token, message=reason)
        raw, version = current
        stamp = version.modified if version else 0
        now = int(self.clock())
        settled = now - stamp / 1e9 >= SETTLE
        versions = data["versions"]
        digest = fingerprint(raw)
        target_token = file_token(digest, version)
        token = hashlib.sha256(f"{target_token}:{fingerprint(stored[0])}".encode()).hexdigest()
        if op not in ("inspect", "poll") and token != revision:
            raise ProtectionError(CONFLICT)
        if op in ("enable", "disable", "poll"):
            changed = op != "poll"
            if changed:
                data["enabled"] = op == "enable"
            if data["enabled"] and settled and status["state"] == "valid":
                observed = bool(usage_at and stamp / 1e9 < usage_at <= now)
                existing = next((v for v in versions if v["hash"] == digest), None)
                if not existing or existing is not versions[0]:
                    if existing:
                        versions.remove(existing)
                    versions.insert(0, dict(id=secrets.token_hex(16), at=now, raw=pack(raw),
                                            hash=digest, observed=observed))
                    del versions[3:]
                    changed = True
                elif observed and not existing["observed"]:
                    existing["observed"] = True
                    changed = True
            if changed:
                if read_file(self.path, LIMIT) != current:
                    raise ProtectionError(CONFLICT)
                self.save(data, stored)
                return self._run("inspect", None, None, None)
        undo = data["undo"]
        can_undo = bool(undo and version and target_token == undo["expected"])
        if op in ("restore", "undo"):
            if op == "restore":
                target = next((v for v in versions if v["id"] == selection), None)
                if not target or target["hash"] == digest:
                    raise ProtectionError("请选择另一份可用的备份。")
                updated = unpack(target["raw"])
                if fingerprint(updated) != target["hash"] or analyse(updated)["state"] != "valid":
                    raise ProtectionError("备份未通过复核，请选择其他版本。")
            else:
                if not can_undo:
                    raise ProtectionError(CONFLICT)
                updated = unpack(undo["raw"])
            if self.running():
                raise ProtectionError("请先退出 Codex 桌面版和命令行，再确认恢复或撤销。")
            if op == "restore":
                # A safety copy is not an undo until the actual replacement has been verified.
                data["undo"] = dict(expected=None, raw=pack(raw), at=now)
                saved = self.save(data, stored)
            try:
                local_directory(self.path.parent)
                written = replace_config(self.path, updated, current)
            except (OSError, ProtectionError):
                # If replacement never happened, keep the previous successful restore reversible.
                # Never discard the new safety copy if the file did change or cannot be inspected.
                if op == "restore" and read_file(self.path, LIMIT) == current:
                    data["undo"] = undo
                    self.save(data, saved)
                raise
            if op == "restore":
                data["undo"]["expected"] = file_token(fingerprint(updated), written)
                try:
                    self.save(data, saved)
                except (OSError, ProtectionError) as exc:
                    raise ProtectionError("配置已恢复，但无法确认撤销记录。请重新检查文件和备份状态。") from exc
            else:
                data["undo"] = None
                self.save(data, stored)
            return self._run("inspect", None, None, None)
        if op not in ("inspect", "poll"):
            raise ProtectionError("无法识别本次操作。")
        items = []
        for v in versions:
            item = dict(id=v["id"], at=v["at"], same=v["hash"] == digest, observed=v["observed"])
            if status["state"] in ("valid", "empty"):
                item["changes"] = diff_counts(raw, unpack(v["raw"]))
            items.append(item)
        return dict(status, revision=token, enabled=data["enabled"], settled=settled,
                    versions=items, undo=can_undo, undoAt=undo["at"] if can_undo else None,
                    undoRemoves=can_undo and undo["raw"] is None)
