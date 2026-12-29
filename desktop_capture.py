"""One-time, user-initiated desktop launch. Do not change user or machine settings."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree

from probe import HIDDEN, desktop_package


HELPER = Path(__file__).resolve().parent / "capture" / (
    "CodexSpeedCapture" if sys.platform == "darwin" else "CodexSpeedCapture.exe")
APP_EXEC_LINK = 0x8000001B  # Windows IO_REPARSE_TAG_APPEXECLINK


class DesktopAliasUnavailable(FileNotFoundError):
    def __init__(self):
        if sys.platform == "darwin":
            super().__init__("无法验证 Mac 上的 Codex 应用和内置命令行程序。")
        else:
            super().__init__("无法使用 Codex 的 Windows 应用执行别名，请检查桌面版注册状态。")


def is_app_alias(path):
    try:
        return getattr(path.lstat(), "st_reparse_tag", None) == APP_EXEC_LINK
    except OSError:
        return False


def capture_target():
    """Check the registered app before asking the user to quit Codex."""
    if not HELPER.is_file():
        raise FileNotFoundError("缺少回包采集程序，请检查侦探姬安装目录。")
    if sys.platform == "darwin":
        from macos.codex import package
        if not os.access(HELPER, os.X_OK):
            raise PermissionError("回包采集程序无法执行。")
        try:
            return package()
        except (OSError, subprocess.SubprocessError) as exc:
            raise DesktopAliasUnavailable() from exc
    try:
        binary, family = desktop_package()
        manifest = ElementTree.parse(binary.parents[2] / "AppxManifest.xml")
    except (ElementTree.ParseError, OSError) as exc:
        raise DesktopAliasUnavailable() from exc
    if not re.fullmatch(r"OpenAI\.Codex_[a-zA-Z0-9]+", family):
        raise DesktopAliasUnavailable()
    if not (binary.parent.parent / "ChatGPT.exe").is_file():
        raise DesktopAliasUnavailable()
    app = manifest.find("./{*}Applications/{*}Application[@Id='App']")
    if app is None:
        raise DesktopAliasUnavailable()
    extension = app.find("./{*}Extensions/{*}Extension[@Category='windows.appExecutionAlias']")
    if extension is None:
        raise DesktopAliasUnavailable()
    # An extension can override its parent application's executable.
    target = extension.get("Executable", app.get("Executable", ""))
    if PureWindowsPath(target) != PureWindowsPath("app/ChatGPT.exe"):
        raise DesktopAliasUnavailable()
    alias = extension.find("./{*}AppExecutionAlias/{*}ExecutionAlias")
    name = alias.get("Alias", "") if alias is not None else ""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.exe", name, re.IGNORECASE):
        raise DesktopAliasUnavailable()
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    # Resolve inside this package only, never from PATH or a different app.
    entry = local / "Microsoft" / "WindowsApps" / family / name
    if not is_app_alias(entry):
        raise DesktopAliasUnavailable()
    return binary, entry


def capture_directory(home):
    if sys.platform == "linux":
        base = Path(os.environ.get("XDG_DATA_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".local/share"
        key = hashlib.sha256(str(home).encode()).hexdigest()[:16]
        return base / "codex-detective" / key
    if sys.platform == "darwin":
        key = hashlib.sha256(str(home).encode()).hexdigest()[:16]
        return Path.home() / "Library/Application Support/CodexDetective" / key
    key = hashlib.sha256(str(home).casefold().encode()).hexdigest()[:16]
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "CodexSpeed" / key


def desktop_running():
    if sys.platform == "darwin":
        from macos.codex import running
        return running()
    tasklist = Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"
    result = subprocess.run(
        [str(tasklist), "/fi", "IMAGENAME eq ChatGPT.exe", "/fo", "csv", "/nh"],
        capture_output=True, check=True, timeout=8, creationflags=HIDDEN,
    )
    return b'"chatgpt.exe"' in result.stdout.lower()


def capture_environment(binary, home, inherited):
    env = inherited.copy()
    env["CODEX_CLI_PATH"] = str(HELPER)
    env["CODEX_SPEED_CLI"] = str(binary)
    env["CODEX_SPEED_STORE"] = str(capture_directory(home))
    script = home / "launch-codex-with-proxy.ps1"
    if script.is_file() and not any(env.get(key) for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")):
        # This user starts Codex with a local PowerShell proxy profile. Never execute it.
        text = script.read_text(encoding="utf-8-sig")
        proxy = re.search(r'(?mi)^\$proxy\s*=\s*"(https?://[a-z0-9.-]+:\d{1,5})"\s*$', text)
        skip = re.search(r'(?mi)^\$noProxy\s*=\s*"([a-z0-9.,:*-]+)"\s*$', text)
        if proxy:
            env.update(HTTP_PROXY=proxy[1], HTTPS_PROXY=proxy[1], ALL_PROXY=proxy[1])
            if skip:
                env.setdefault("NO_PROXY", skip[1])
    return env


def launch_desktop(home):
    # A desktop update may change the registration while we wait for exit.
    binary, entry = capture_target()
    if sys.platform == "darwin":
        from macos.codex import launch
        return launch(entry, binary, HELPER, capture_directory(home))
    desktop = binary.parent.parent / "ChatGPT.exe"
    env = capture_environment(binary, home, os.environ)
    Path(env["CODEX_SPEED_STORE"]).mkdir(parents=True, exist_ok=True)
    try:
        # The alias provides the MSIX identity. Match Windows notification launches
        # in argv[0] so Electron uses the same single-instance directory.
        subprocess.Popen([str(desktop)], executable=str(entry), cwd=desktop.parent, env=env)
    except OSError as exc:
        # Starting ChatGPT.exe directly would lose access to paired devices.
        raise DesktopAliasUnavailable() from exc
