"""Build Windows x64 packages. Use a fresh venv and build preview assets first."""
import argparse
import hashlib
import os
import shutil
import ssl
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from desktop_build import desktop_files, shared_licenses
from preview.artwork import ARTWORK_FILES
from updates import GITHUB_LATEST, INSTALLER, PORTABLE, UpdateChannel

CACHE = ROOT / ".tokki-build"
SDK = "1.0.4370.26"
SDK_URL = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{SDK}/microsoft.web.webview2.{SDK}.nupkg"
SDK_SHA = "1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4"
ZH_URL = "https://raw.githubusercontent.com/jrsoftware/issrc/d65fe00f2fbe05acad95cf810c3b28b5402853a4/Files/Languages/ChineseSimplified.isl"
ZH_SHA = "e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d"


def dependency(name, url, expected):
    path = CACHE / name
    if path.exists():
        data = path.read_bytes()
    else:
        with urlopen(url, timeout=60) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{name} 校验失败，请核实版本和来源")
    if not path.exists():
        path.write_bytes(data)
    return path


def sdk_files():
    target = CACHE / "webview2"
    target.mkdir(parents=True, exist_ok=True)
    files = []
    with zipfile.ZipFile(dependency("webview.nupkg", SDK_URL, SDK_SHA)) as z:
        for entry in ("lib/net462/Microsoft.Web.WebView2.Core.dll",
                      "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
                      "runtimes/win-x64/native/WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"):
            path = target / Path(entry).name
            path.write_bytes(z.read(entry))
            files.append((path, "webview2"))
    return files


def third_party():
    files = {"Python": Path(sys.base_prefix) / "LICENSE.txt", **shared_licenses(ROOT)}
    for name in ("pythonnet", "clr_loader", "cffi", "pycparser", "pyinstaller"):
        dist = metadata.distribution(name)
        files[name] = next(f.locate() for f in dist.files if f.name in ("LICENSE", "COPYING.txt"))
    target = CACHE / "ThirdPartyNotices.txt"
    target.write_text("\n\n".join(name + "\n" + file.read_text("utf-8-sig")
                                    for name, file in files.items()), encoding="utf-8")
    return target


def tls_files(module):
    # Some Python builds load a certificate distrust list beside ssl.py even
    # before connecting. Carry that exact file, without altering validation.
    bundle = Path(module).with_name("codex-rejected-cas.pem")
    return [(bundle, ".")] if bundle.is_file() else []


def write_channel(cache, update_url):
    channel = cache / "update-channel.txt"
    channel.write_text(UpdateChannel(update_url or GITHUB_LATEST).feed, encoding="utf-8")
    return channel


def freeze(update_url=""):
    page = ROOT / "preview" / "exports" / "desktop.html"
    if not page.is_file() or "Codex 侦探姬" not in page.read_text("utf-8"):
        raise RuntimeError("请先运行 npm --prefix preview run offline")
    helper = CACHE / "CodexSpeedCapture.exe"
    relaunch = CACHE / "relaunch.exe"
    subprocess.run(["go", "build", "-trimpath", "-ldflags=-s -w -H=windowsgui", "-o", relaunch,
                    "./windows/relaunch.go"], cwd=ROOT, check=True)
    subprocess.run(["go", "build", "-trimpath", "-o", helper, "./capture/main.go"],
                   cwd=ROOT, check=True)
    icon = ROOT / "assets" / "detective.ico"
    assets = desktop_files(page,CACHE/"desktop")
    files = [*sdk_files(), *tls_files(ssl.__file__), *((p,"preview/exports") for p in assets),
             *((ROOT / "preview/public" / name, "preview/public")
               for name in ARTWORK_FILES),
             (ROOT / "preview/usage_stream.py", "preview"),
             (ROOT / "preview/src/rates.json", "preview/src"),
             (helper, "capture"), (relaunch, "."), (icon, "assets"), (third_party(), "."),
             (write_channel(CACHE, update_url), ".")]
    args = [sys.executable, "-m", "PyInstaller", "--windowed", "--onedir", "--noupx",
            "--name", "CodexDetective", "--icon", icon, "--version-file", HERE / "version.txt",
            "--distpath", CACHE / "dist", "--specpath", CACHE, "--workpath", CACHE / "work",
            "--noconfirm", "--log-level", "WARN"]
    for path, target in files:
        args.extend(["--add-data", f"{path}:{target}"])
    subprocess.run([*args, ROOT / "tokki.py"], cwd=ROOT, check=True)
    return CACHE / "dist" / "CodexDetective"


def package(app, out):
    # Copy only application files. An existing sync tree belongs to the user.
    target = out / "CodexDetective"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out / PORTABLE, "w", zipfile.ZIP_DEFLATED) as bundle:
        for src in [app / "CodexDetective.exe", *sorted((app / "_internal").rglob("*"))]:
            if src.is_file():
                dest = target / src.relative_to(app)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                bundle.write(src, dest.relative_to(out))


def write_checksums(out, setup):
    names = [INSTALLER, PORTABLE] if setup else [PORTABLE]
    lines = []
    for name in names:
        with (out / name).open("rb") as package:
            digest = hashlib.file_digest(package, "sha256").hexdigest()
        lines.append(f"{digest}  {name}\n")
    (out / "SHA256SUMS.txt").write_text("".join(lines), encoding="ascii", newline="\n")


def main():
    from verify import verify

    parser = argparse.ArgumentParser()
    parser.add_argument("--setup", action="store_true", help="also build the per-user installer")
    parser.add_argument("--update-url", default="", help="optional HTTPS release feed ending in /latest.json")
    parser.add_argument("--output", type=Path, default=ROOT / "release",
                        help="destination for the app, ZIP and installer (default: release)")
    args = parser.parse_args()
    out = args.output.resolve()
    CACHE.mkdir(exist_ok=True)
    app = freeze(args.update_url)
    verify(app)
    package(app, out)
    if args.setup:
        dependency("ChineseSimplified.isl", ZH_URL, ZH_SHA)
        compiler = Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6" / "ISCC.exe"
        subprocess.run([os.environ.get("ISCC", str(compiler)), "/Qp", f"/O{out}", HERE / "Tokki.iss"], check=True)
    write_checksums(out, args.setup)
    print("Windows packages:", out)


if __name__ == "__main__":
    main()
