"""Smoke-test a distribution without touching a real Codex profile or showing the UI."""
import gzip
import os
import subprocess
import sys
from pathlib import Path

import pefile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preview.artwork import ARTWORK_FILES


def verify(folder):
    for name in ("activity-id.txt", "device-sync.key", "device-sync-id.key",
                 "monitor-settings.json", "monitor-alerts.json"):
        if any(folder.rglob(name)):
            raise ValueError(f"Local {name} must not ship in the desktop app")
    exe = folder / "CodexDetective.exe"
    internal = folder / "_internal"
    sdk = internal / "webview2"
    page = internal / "preview/exports/desktop.html"
    html = page.read_bytes()
    module = page.with_name("desktop.js.gz").read_bytes() if b'src="./desktop.js"' in html else b""
    source = html+gzip.decompress(module) if module else html
    if b"data:image/png;base64," in source or b"data:image/webp;base64," in source or len(html)+len(module)>500_000:
        raise ValueError("Desktop startup page must load artwork separately")
    for name in ARTWORK_FILES:
        if name.encode() not in source or not (internal/"preview/public"/name).is_file():
            raise ValueError(f"Missing desktop artwork: {name}")
    # pricing.py reads the catalog on import, before the GUI can handle errors.
    for item in (internal / "preview" / "src" / "rates.json",
                 exe, internal / "relaunch.exe", internal / "capture" / "CodexSpeedCapture.exe", internal / "assets" / "detective.ico",
                 internal / "preview" / "usage_stream.py",
                 sdk / "WebView2Loader.dll", sdk / "Microsoft.Web.WebView2.Core.dll",
                 sdk / "Microsoft.Web.WebView2.WinForms.dll"):
        if not item.is_file():
            raise FileNotFoundError(item)
    if any(f.suffix.lower() in {".bat", ".cmd", ".ps1"} for f in folder.rglob("*")):
        raise ValueError("Launcher scripts must not ship in the desktop app")
    if any(internal.rglob("_tkinter.pyd")):
        raise ValueError("Legacy Tk window must not ship in the desktop app")
    with pefile.PE(str(exe)) as pe:
        if pe.OPTIONAL_HEADER.Subsystem != 2 or pe.FILE_HEADER.Machine != 0x8664:
            raise ValueError("Expected a Windows x64 GUI executable")
        if not pe.VS_FIXEDFILEINFO or 14 not in {item.id for item in pe.DIRECTORY_ENTRY_RESOURCE.entries}:
            raise ValueError("Missing version or icon resource")
        # Older builds interpret unknown flags as a normal desktop launch.
        version = pe.VS_FIXEDFILEINFO[0]
        if (version.FileVersionMS, version.FileVersionLS) < (1, 3 << 16):
            raise ValueError("Browser-free package verification requires CodexDetective 0.1.3 or later")
    env = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "CODEX_HOME", "VIRTUAL_ENV"):
        env.pop(name, None)
    root = os.environ["SystemRoot"]
    env["PATH"] = os.path.join(root, "System32")
    subprocess.run([exe, "--check-package"], cwd=root, env=env, timeout=50, check=True)
    print("PASS: x64 GUI, no console, icon, version, WebView2 files, isolated sessions and records (no browser)")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve())
