"""Validate an Apple silicon DMG with synthetic data, without launching Codex."""

import gzip
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updates import VERSION

NAME = "Codex 侦探姬"
BUNDLE = "io.codexdetective.desktop"
BINARIES = ("MacOS/CodexDetective", "Frameworks/capture/CodexSpeedCapture")
REQUIRED = (*BINARIES, "Resources/preview/exports/desktop.html", "Resources/preview/exports/desktop.js.gz",
            "Resources/preview/src/rates.json", "Resources/preview/usage_stream.py",
            "Resources/preview/public/monitor.png", "Resources/preview/public/dragon.png",
            "Resources/preview/public/lens-frame.webp", "Resources/preview/public/lens-expressions.webp",
            "Resources/preview/public/detective.png", "Resources/detective.icns", "Resources/ThirdPartyNotices.txt")


def check_contents(app):
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (info.get("CFBundleExecutable") != "CodexDetective" or info.get("CFBundleIdentifier") != BUNDLE
            or info.get("CFBundleShortVersionString") != VERSION or info.get("CFBundleName") != NAME):
        raise ValueError("Mac 应用名称、版本或启动入口不匹配")
    for name in REQUIRED:
        path = contents / name
        if not path.is_file() or not path.resolve().is_relative_to(contents.resolve()):
            raise FileNotFoundError(path)
    for path in contents.rglob("*"):
        if (path.suffix.lower() in {".exe", ".dll", ".sqlite", ".sqlite3", ".jsonl", ".ps1", ".db"}
                or path.name in {"sync", "monitor-settings.json", "auth.json", "update-channel.txt",
                                 "activity-id.txt", "device-sync.key", "device-sync-id.key"}):
            raise ValueError(f"Mac 应用中包含不应分发的文件 {path.name}")
    page = contents / "Resources/preview/exports/desktop.html"
    html = page.read_bytes()
    module = page.with_name("desktop.js.gz").read_bytes()
    script = gzip.decompress(module)
    if (b'src="./desktop.js"' not in html or len(html) + len(module) > 500_000
            or any(name not in script for name in (b"codexDetective", b"monitor.png", b"dragon.png",
                                                   b"detective.png", b"lens-frame.webp", b"lens-expressions.webp"))):
        raise ValueError("请重新构建 Mac 桌面界面和独立图集")


def verify_app(app):
    check_contents(app)
    for name in BINARIES:
        exe = app / "Contents" / name
        if not os.access(exe, os.X_OK) or subprocess.check_output(["lipo", "-archs", exe]).strip() != b"arm64":
            raise ValueError(f"需要可执行的 arm64 程序 {name}")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    env = dict(os.environ, PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "CODEX_HOME", "SSL_CERT_FILE"):
        env.pop(key, None)
    for flag in ("--check-package", "--check"):
        subprocess.run([app / "Contents" / BINARIES[0], flag], cwd="/", env=env, timeout=55, check=True)
        print(f"通过 {flag}", flush=True)


def verify_image(image):
    subprocess.run(["hdiutil", "verify", "-quiet", image], check=True)
    with tempfile.TemporaryDirectory(prefix="detective-install-") as directory:
        root = Path(directory).resolve()
        mount = root / "disk"
        mount.mkdir()
        app = root / (NAME + ".app")
        subprocess.run(["hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-noautoopen",
                        "-mountpoint", mount, image], check=True)
        try:
            if (mount / "Applications").readlink() != Path("/Applications"):
                raise ValueError("磁盘映像缺少「应用程序」快捷方式")
            # Match the Finder installation. WebKit must also work with the disk ejected.
            subprocess.run(["ditto", mount / app.name, app], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", "-quiet", mount], check=True)
        verify_app(app)


if __name__ == "__main__":
    verify_image(Path(sys.argv[1]).resolve())
