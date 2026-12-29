"""Shared build inputs for the native desktop packages."""

import gzip
import subprocess
import sys
from importlib import metadata
from pathlib import Path


def client_notices(root):
    directory = root / "publishing/public"
    if not directory.is_dir():
        directory = root
    return {"Codex Detective": directory / "LICENSE", "Artwork": directory / "ARTWORK.md"}


def shared_licenses(root):
    go = Path(subprocess.check_output(["go", "env", "GOROOT"], text=True).strip())
    files = {"Go": go / "LICENSE"}
    for file in metadata.distribution("cryptography").files:
        if file.name.startswith("LICENSE"):
            files["cryptography / "+file.name] = file.locate()
    if sys.version_info < (3,14):
        for file in metadata.distribution("backports.zstd").files:
            if file.name in ("LICENSE.txt","LICENSE_zstd.txt"):
                files["backports.zstd / "+file.name] = file.locate()
    return {**web_licenses(root), **files}


def web_licenses(root):
    files = client_notices(root)
    for name in ("react", "react-dom", "lucide-react", "scheduler", "number-flow", "@number-flow/react",
                 "esm-env", "fflate", "framework7", "framework7-react", "dom7", "htm", "path-to-regexp",
                 "ssr-window", "swiper"):
        files[name] = next((root / "preview/node_modules" / name).glob("LICENSE*"))
    return files


def desktop_files(page, destination):
    """Keep the offline preview self-contained. Split only the packaged desktop module."""
    html = page.read_bytes()
    header = b'<script type="module">'
    if html.count(header) != 1:
        raise ValueError("桌面入口需要一个内嵌模块")
    before, _, body = html.partition(header)
    script, end, after = body.partition(b"</script>")
    if not script or not end:
        raise ValueError("桌面入口脚本不完整")
    destination.mkdir(parents=True, exist_ok=True)
    entry = destination / "desktop.html"
    module = destination / "desktop.js.gz"
    entry.write_bytes(before + b'<script type="module" src="./desktop.js"></script>' + after)
    module.write_bytes(gzip.compress(script, mtime=0))
    return entry, module
