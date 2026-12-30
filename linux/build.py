"""Build the amd64 Debian package with the distribution's GTK and Python runtime."""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from desktop_build import desktop_files, web_licenses
from preview.artwork import ARTWORK_FILES
from updates import VERSION, linux_package

APP = "usr/share/codex-detective"
ENTRY = "usr/share/applications/codex-detective.desktop"
DEPENDENCIES = ("python3 (>= 3.11), python3-cryptography, python3-gi, zstd, gir1.2-gtk-3.0, "
                "gir1.2-webkit2-4.1 (>= 2.40), gir1.2-notify-0.7, ca-certificates, pkexec")
# Explicit runtime files only. Never copy an entire checkout, profile, or sync tree.
SOURCES = (
    "tokki.py", "codex_speed.py", "desktop_actions.py", "desktop_capture.py", "desktop_instance.py",
    "desktop_selfcheck.py", "details.py", "model_audit.py", "monitor_settings.py", "pricing.py",
    "desktop_health.py", "disk_watch.py", "config_protection.py",
    "diagnostic_hook.py", "diagnostic_protection.py", "local_checks.py", "process_watch.py", "browser_rules.py",
    "device_sync.py", "quota_wire.py", "peak_records.py", "leaderboard.py",
    "probe.py", "account_quota.py", "reset_feed.py", "updates.py", "desktop_update.py", "window_frame.py",
    "linux/host.py", "linux/install.py", "linux/window.py",
    "preview/analysis.py", "preview/autosync.py", "preview/history.py", "preview/live.py",
    "preview/monthly.py", "preview/projects.py", "preview/quota.py", "preview/remote_history.py",
    "preview/remote_live.py", "preview/usage_stream.py", "preview/usage_totals.py", "preview/weekly.py",
    "preview/src/rates.json",
    "preview/artwork.py", *("preview/public/" + name for name in ARTWORK_FILES),
)


def write(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(mode)


def stage(package, page, licenses):
    html = page.read_bytes()
    if b"codexDetective" not in html or VERSION.encode() not in html:
        raise ValueError("桌面界面版本不符，请运行 npm --prefix preview run offline")
    package.mkdir()
    app = package / APP
    desktop_files(page, app / "preview/exports")
    for name in SOURCES:
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    icon = package / "usr/share/pixmaps/codex-detective.png"
    icon.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "assets/detective.png", icon)
    write(package / "usr/bin/codex-detective",
          f'#!/bin/sh\nexec /usr/bin/python3 -EsB /{APP}/tokki.py "$@"\n', 0o755)
    write(package / ENTRY, """[Desktop Entry]
Type=Application
Name=Codex 侦探姬
GenericName=Codex Session Monitor
GenericName[zh_CN]=Codex 会话监控
Exec=codex-detective
Icon=codex-detective
Terminal=false
Categories=Development;
""")
    notices = "\n\n".join(name + "\n" + path.read_text("utf-8-sig") for name, path in licenses.items())
    write(package / "usr/share/doc/codex-detective/copyright", notices)
    size = sum((p.stat().st_size + 1023) // 1024 for p in package.rglob("*") if p.is_file())
    write(package / "DEBIAN/control", f"""Package: codex-detective
Version: {VERSION}
Section: utils
Priority: optional
Architecture: amd64
Maintainer: Codex Detective <chenhm26@users.noreply.github.com>
Homepage: https://github.com/chenhm26/CodexDetective
Installed-Size: {size}
Depends: {DEPENDENCIES}
Recommends: fonts-noto-cjk, openssh-client
Description: Local desktop monitor for Codex sessions
 View output speed, request details, usage and quota in a GTK desktop window.
""")


def verify(deb, temp):
    for field, expected in (("Package", "codex-detective"), ("Version", VERSION),
                            ("Architecture", "amd64"), ("Depends", DEPENDENCIES)):
        value = subprocess.check_output(["dpkg-deb", "--field", deb, field], text=True).strip()
        if value != expected:
            raise ValueError(f"DEB 字段不符 {field}={value}")
    root = temp / "unpacked"
    subprocess.run(["dpkg-deb", "--extract", deb, root], check=True)
    subprocess.run(["desktop-file-validate", root / ENTRY], check=True)
    if not os.access(root / "usr/bin/codex-detective", os.X_OK):
        raise ValueError("缺少可执行的启动入口")
    for flag in ("--check-package", "--check"):
        subprocess.run(["/usr/bin/python3", "-EsB", root / APP / "tokki.py", flag],
                       check=True, timeout=65)
        print("通过", flag)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "release" / VERSION / "linux")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("请在 Linux amd64 上构建 DEB。")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    deb = out / linux_package(VERSION)
    with tempfile.TemporaryDirectory(dir=out) as folder:
        temp = Path(folder)
        package, candidate = temp / "package", temp / deb.name
        stage(package, ROOT / "preview/exports/desktop.html", web_licenses(ROOT))
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", package, candidate], check=True)
        verify(candidate, temp)
        candidate.replace(deb)
    digest = hashlib.sha256(deb.read_bytes()).hexdigest()
    write(deb.with_suffix(".deb.sha256"), f"{digest}  {deb.name}\n")
    print(deb, digest)


if __name__ == "__main__":
    main()
