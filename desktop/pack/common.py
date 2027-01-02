"""Shared packaging checks, compatible with the Python 3.9 supplied by Xcode."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "preview"
EXPORTS = PREVIEW / "exports"
PAGE = EXPORTS / "desktop.html"
WEB_NOTICES = EXPORTS / "desktop-licenses.txt"
RECEIPT = EXPORTS / "desktop-inputs.json"
CACHE = ROOT / ".tokki-build"
NAME = "Codex 侦探姬"
TARGETS = {
    "win32": {"x86_64-pc-windows-gnu", "x86_64-pc-windows-msvc"},
    "linux": {"x86_64-unknown-linux-gnu"},
    "darwin": {"aarch64-apple-darwin"},
}
INSTALLER = "CodexDetective-Setup-x64.exe"
PORTABLE = "CodexDetective-Windows-x64.zip"
LIMIT = 128 * 1024 * 1024


def run(*args, **kwargs):
    return subprocess.run(args, check=True, cwd=ROOT, **kwargs)


def output(*args, **kwargs):
    return run(*args, stdout=subprocess.PIPE, **kwargs).stdout.decode("utf-8").strip()


def write(path, text, *, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    if os.name != "nt":
        path.chmod(0o755 if executable else 0o644)


def copy(source, destination, *, executable=False):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"缺少普通文件 {source.name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    if os.name != "nt":
        destination.chmod(0o755 if executable else 0o644)
    return destination


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checksums(out, names):
    entries = []
    for name in names:
        file = out / name
        if not 0 < file.stat().st_size <= LIMIT:
            raise ValueError(f"安装包大小超出更新器支持的范围 {name}")
        entries.append(f"{sha(file)}  {name}\n")
    sidecar = "SHA256SUMS.txt" if len(names) == 2 else names[0] + ".sha256"
    write(out / sidecar, "".join(entries))
    print("".join(entries), end="", flush=True)
    return [*names, sidecar]


def fingerprint(paths):
    result = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.relative_to(ROOT).as_posix()):
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"不支持的构建输入 {path.name}")
        name = path.relative_to(ROOT).as_posix()
        result.update((sha(path) + "  " + name + "\n").encode("utf8"))
    return result.hexdigest()


def inputs():
    files = [PREVIEW / name for name in ("package.json", "package-lock.json", "vite.config.mjs", "index.html")]
    for name in ("src", "scripts", "public"):
        files.extend(f for f in (PREVIEW / name).rglob("*") if f.is_file())
    return {"sources": fingerprint(files), "page": sha(PAGE), "licenses": sha(WEB_NOTICES)}


def verify_ui():
    if not RECEIPT.is_file() or json.loads(RECEIPT.read_bytes()) != inputs():
        raise ValueError("界面源文件、离线入口或许可有变化，请在同一份源码上运行 desktop/build.py --prepare。")
    html = PAGE.read_bytes()
    if (html.count(b'<script type="module">') != 1 or b"detectiveHost" not in html
            or b"codex-data" not in html or b'src="/assets/' in html):
        raise ValueError("桌面 React 入口不完整")


def source_id():
    files = [ROOT / name for name in ("Cargo.toml", "Cargo.lock", "build.rs", "assets/detective.png",
             "assets/detective.ico", "preview/usage_stream.py", "desktop/peaks.sql", "desktop/schema.sql",
             "desktop/build.py", "desktop/verify.py", "desktop/tests/transport.py", "desktop/tests/test_build.py",
             "desktop/tests/hooks.rs", "desktop/tests/replay.rs", "windows/Tokki.iss", "windows/icon.ps1")]
    for name in ("desktop/src", "desktop/windows", "desktop/pack", "desktop/licenses"):
        files.extend(f for f in (ROOT / name).rglob("*") if f.is_file() and "__pycache__" not in f.parts)
    return fingerprint([*files, RECEIPT, PAGE, WEB_NOTICES])


def host():
    info = output("rustc", "-vV")
    triple = next(line[6:] for line in info.splitlines() if line.startswith("host: "))
    if triple not in TARGETS.get(sys.platform, ()):
        raise ValueError("仅支持原生 Windows x64、Apple 芯片 macOS 和 Linux amd64 构建")
    return triple


def project(metadata):
    package, = [p for p in metadata["packages"] if p["name"] == "codex-detective" and p["source"] is None]
    if not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", package["version"]):
        raise ValueError("桌面版本号应为三段数字")
    return package


def verify_binary(exe, version):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "WEBVIEW2_", "CODEX_"))}
    if os.name == "nt":
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    elif sys.platform == "darwin":
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    actual = output(exe, "--version", env=env, timeout=15)
    if actual != f"CodexDetective {version}":
        raise ValueError(f"程序版本不符 {actual}")
    run(exe, "--check-package", timeout=45, env=env)
    if os.name != "nt":
        run(exe, "--check", timeout=60, env=env)


def deliver(build, out, names):
    out.mkdir(parents=True, exist_ok=True)
    if any((out / name).exists() or (out / name).is_symlink() for name in names):
        raise FileExistsError("目标目录已有同名成品，请换用空的输出目录。")
    for name in names:
        source = build / name
        with source.open("rb") as src, (out / name).open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if sha(source) != sha(out / name):
            raise ValueError(f"复制后摘要不同 {name}")
