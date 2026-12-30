"""Prepare the current desktop installation's update outside the running program."""

import ctypes
import hashlib
import json
import logging
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from updates import INSTALLER, PORTABLE, VERSION, NoPackage, linux_package, version

EXE = "CodexDetective.exe"
MAC_APP = "Codex 侦探姬.app"
LINUX_APP = Path("/usr/share/codex-detective")
UNINSTALL = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
             r"\{B0BE838E-D489-4470-B75B-057352326BD5}_is1")


def registered_directory():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL) as key:
            return Path(winreg.QueryValueEx(key, "InstallLocation")[0]).resolve()
    except FileNotFoundError:
        return None


def installation(platform):
    """The bridge never supplies a download, installation path or executable."""
    if platform == "linux" and Path(__file__).resolve().parent == LINUX_APP:
        return "update.deb", LINUX_APP
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        if platform == "win32" and exe.name == EXE and (exe.parent / "_internal").is_dir():
            action = "update.save" if registered_directory() == exe.parent else "update.zip"
            return action, exe.parent
        if platform == "darwin" and exe.parts[-3:] == ("Contents", "MacOS", "CodexDetective"):
            app = exe.parents[2]
            if app.suffix == ".app":
                return "update.dmg", app
    raise NoPackage("not a packaged desktop installation")


def windows_version(path):
    # Read VS_FIXEDFILEINFO, including for Inno Setup, without executing the file.
    api = ctypes.windll.version
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if not 0 < size <= 1024 * 1024:
        raise ValueError("missing file version")
    data = ctypes.create_string_buffer(size)
    words = ctypes.POINTER(ctypes.c_uint32)()
    length = ctypes.c_uint()
    if (not api.GetFileVersionInfoW(str(path), 0, size, data)
            or not api.VerQueryValueW(data, "\\", ctypes.byref(words), ctypes.byref(length))
            or length.value < 16 or words[0] != 0xFEEF04BD or words[3] & 0xffff):
        raise ValueError("invalid file version")
    return f"{words[2] >> 16}.{words[2] & 0xffff}.{words[3] >> 16}"


def unpack_portable(package, destination):
    seen = set()
    with zipfile.ZipFile(package) as archive:
        if len(archive.filelist) > 4096 or sum(f.file_size for f in archive.filelist) > 512 * 1024**2:
            raise ValueError("oversized portable update")
        for entry in archive.filelist:
            root, *parts = entry.orig_filename.split("/")
            if (root != "CodexDetective" or not (parts == [EXE] or len(parts) >= 2 and parts[0] == "_internal")
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or any(not p or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
                           or any(c in p for c in "\\:<>\0\"|?*") for p in parts)
                    or entry.filename.casefold() in seen):
                raise ValueError("unexpected portable update entry")
            seen.add(entry.filename.casefold())
            path = destination.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)
    if not (destination / EXE).is_file() or not (destination / "_internal/preview/exports/desktop.html").is_file():
        raise ValueError("incomplete portable update")


def verify_mac(app, tag):
    contents = app / "Contents"
    binary = contents / "MacOS/CodexDetective"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (app.is_symlink() or not binary.resolve().is_relative_to(app.resolve())
            or info.get("CFBundleIdentifier") != "io.codexdetective.desktop"
            or info.get("CFBundleExecutable") != "CodexDetective"
            or info.get("CFBundleShortVersionString") != tag):
        raise ValueError("unexpected Mac bundle")
    # A thin little-endian Mach-O executable with CPU_TYPE_ARM64. No Xcode tools required.
    with binary.open("rb") as stream:
        if stream.read(8) != bytes.fromhex("cf fa ed fe 0c 00 00 01"):
            raise ValueError("expected arm64")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], timeout=60, check=True)


def unpack_mac(package, destination, tag):
    mount = destination.parent / "disk"
    mount.mkdir()
    subprocess.run(["/usr/bin/hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-noautoopen",
                    "-mountpoint", mount, package], timeout=90, check=True)
    try:
        source = mount / MAC_APP
        if source.is_symlink() or not source.is_dir():
            raise ValueError("missing app")
        subprocess.run(["/usr/bin/ditto", source, destination], timeout=90, check=True)
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", mount], timeout=60, check=True)
    verify_mac(destination, tag)


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    """Remember the expanded payload in memory, including links in a Mac bundle."""
    entries = {}
    for path in root.rglob("*"):
        name = path.relative_to(root)
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(root):
                raise ValueError("external update link")
            entries[name] = ("link", path.readlink())
        elif path.is_file():
            entries[name] = ("file", file_hash(path))
        elif not path.is_dir():
            raise ValueError("unexpected update entry")
    return entries


@dataclass
class StagedUpdate:
    action: str
    target: Path
    version: str
    folder: Path
    files: dict
    keep: bool = False

    def verify(self):
        if self.folder.is_symlink() or inventory(self.folder) != self.files:
            raise ValueError("update changed while waiting for confirmation")

    def discard(self):
        if self.keep:
            return
        try:
            if self.folder.exists() and not (self.folder / "disk").is_mount():
                shutil.rmtree(self.folder)
        except OSError:
            logging.getLogger(__name__).warning("Could not remove staged update")


def prepare(channel):
    action, target = installation(channel.platform)
    tag = channel.release
    if action not in channel.assets or version(tag) <= version(VERSION):
        raise NoPackage("no matching upgrade")
    # The final rename must stay on the volume that contains the installed app.
    parent = {"update.dmg": target.parent, "update.deb": None}.get(action, target)
    folder = Path(tempfile.mkdtemp(prefix=".detective-", dir=parent)).resolve()
    staged = StagedUpdate(action, target, tag, folder, {})
    try:
        name = {"update.save": INSTALLER, "update.zip": PORTABLE, "update.deb": linux_package(tag),
                "update.dmg": f"CodexDetective-{tag}-macOS-arm64.dmg"}[action]
        package = folder / name
        channel.save(package, action)
        if action == "update.deb":
            from linux.install import verify_deb
            verify_deb(package, tag)
        elif action == "update.dmg":
            unpack_mac(package, folder / MAC_APP, tag)
        else:
            binary = package
            if action == "update.zip":
                unpack_portable(package, folder / "new")
                binary = folder / "new" / EXE
            if windows_version(binary) != tag:
                raise ValueError("wrong Windows file version")
        staged.files = inventory(folder)
        if staged.files[Path(name)] != ("file", channel.assets[action]["sha256"]):
            raise ValueError("download changed during preparation")
        return staged
    except Exception:
        staged.discard()
        raise


class AuthorizationError(PermissionError):
    """System authentication cancelled or unavailable."""


def fresh_environment():
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        env.pop("SSL_CERT_FILE", None)
    return env


def handoff_windows(staged):
    if windows_version(staged.target / EXE) != VERSION:
        raise ValueError("Windows installation changed")
    helper = staged.folder / "relaunch.exe"
    shutil.copyfile(staged.target / "_internal" / helper.name, helper)
    files = {path.as_posix(): digest for path, (kind, digest) in staged.files.items() if kind == "file"}
    message = json.dumps(dict(pid=os.getpid(), action=staged.action, files=files)).encode("ascii")
    child = subprocess.Popen([helper], cwd=staged.folder, env=fresh_environment(), stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    with child.stdin, child.stdout:
        child.stdin.write(message)
        child.stdin.close()
        if child.stdout.readline(16).strip() != b"ready":
            raise OSError("restart helper did not start")
    staged.keep = True


def finish_windows():
    # The helper cannot remove its own running executable on Windows.
    name = os.environ.pop("CODEX_DETECTIVE_RELAUNCH", "")
    failed = os.environ.pop("CODEX_DETECTIVE_UPDATE_FAILED", "") == "1"
    if getattr(sys, "frozen", False) and re.fullmatch(r"\.detective-[a-z0-9_]{8}", name):
        root = Path(sys.executable).resolve().parent
        folder = root / name
        try:
            if folder.resolve() == folder:
                (folder / "relaunch.exe").unlink(missing_ok=True)
                folder.rmdir()
        except OSError:
            logging.getLogger(__name__).warning("Could not remove restart helper")
        return failed
    return False


def swap_mac(left, right):
    # RENAME_SWAP exchanges both app bundles atomically on the same volume.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(left), os.fsencode(right), 2):
        raise OSError(ctypes.get_errno(), "could not swap app bundles")


def apply(staged):
    """Run only on explicit confirmation. The GUI exits only after success."""
    if installation(sys.platform) != (staged.action, staged.target):
        raise ValueError("installation changed")
    staged.verify()
    if staged.action == "update.deb":
        name = linux_package(staged.version)
        command = ["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/python3", "-I", "-B",
                   LINUX_APP / "linux/install.py", staged.version, staged.files[Path(name)][1]]
        with (staged.folder / name).open("rb") as stream:
            result = subprocess.run(command, stdin=stream)
        if result.returncode in (126, 127):
            raise AuthorizationError("authentication unavailable")
        result.check_returncode()
    elif staged.action == "update.dmg":
        replacement = staged.folder / MAC_APP
        verify_mac(staged.target, VERSION)
        verify_mac(replacement, staged.version)
        swap_mac(staged.target, replacement)
        try:
            subprocess.run([staged.target / "Contents/MacOS/CodexDetective", "--check-package"],
                           cwd="/", env=fresh_environment(), check=True, timeout=60)
        except Exception:
            staged.keep = True
            swap_mac(staged.target, replacement)
            staged.keep = False
            raise
    else:
        handoff_windows(staged)
        return
    staged.discard()
