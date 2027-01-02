"""Create both Windows artifacts from the same restricted tree, without starting a browser."""
from pathlib import Path
from urllib.request import urlopen
import hashlib
import os
import struct
import sys
import zipfile

from . import common as c
from . import notices

SDK = "1.0.4370.26"
SDK_URL = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{SDK}/microsoft.web.webview2.{SDK}.nupkg"
SDK_SHA = "1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4"
ZH_URL = ("https://raw.githubusercontent.com/jrsoftware/issrc/"
          "d65fe00f2fbe05acad95cf810c3b28b5402853a4/Files/Languages/ChineseSimplified.isl")
ZH_SHA = "e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d"
CHANNEL = "https://api.github.com/repos/chenhm26/CodexDetective/releases/latest"
EXE = "CodexDetective.exe"
REQUIRED = {EXE, "_internal/ThirdPartyNotices.txt", "_internal/relaunch.exe",
            "_internal/capture-rust/CodexSpeedCapture.exe", "_internal/preview/exports/desktop.html",
            "_internal/update-channel.txt"}
LOADER = {"_internal/_internal.manifest", "_internal/WebView2Loader.dll"}


def dependency(name, url, expected):
    base = Path(os.environ.get("DETECTIVE_BUILD_CACHE", c.CACHE))
    base.mkdir(parents=True, exist_ok=True)
    path = base / name
    if not path.exists():
        with urlopen(url, timeout=60) as response:
            data = response.read(32 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"下载校验失败 {name}")
        with path.open("xb") as stream:
            stream.write(data)
    if path.is_symlink() or c.sha(path) != expected:
        raise ValueError(f"缓存校验失败 {name}")
    return path


def powershell(*args, **kwargs):
    exe = Path(os.environ.get("DETECTIVE_POWERSHELL", Path(os.environ["ProgramFiles"]) / "PowerShell/7/pwsh.exe"))
    if not exe.is_absolute() or not exe.is_file():
        raise FileNotFoundError("需要 PowerShell 7。自定义安装请设置 DETECTIVE_POWERSHELL 为 pwsh.exe 的完整路径。")
    return c.output(exe, "-NoLogo", "-NonInteractive", "-NoProfile", *args, **kwargs)


def verify_icons(work):
    for file in ("windows/icon.ps1", "assets/detective.png"):
        c.copy(c.ROOT / file, work / file)
    (work / "preview/public").mkdir(parents=True)
    powershell("-File", work / "windows/icon.ps1")
    for file in ("assets/detective.ico", "preview/public/detective.png"):
        if c.sha(work / file) != c.sha(c.ROOT / file):
            raise ValueError("Windows 图标与原稿不符。请先运行 windows/icon.ps1 并重新生成界面。")


def loader(target):
    with zipfile.ZipFile(dependency("webview.nupkg", SDK_URL, SDK_SHA)) as sdk:
        if target:
            target.mkdir(parents=True, exist_ok=True)
            dll = target / "WebView2Loader.dll"
            dll.write_bytes(sdk.read("runtimes/win-x64/native/WebView2Loader.dll"))
            env = dict(os.environ, DETECTIVE_DLL=str(dll))
            result = powershell("-Command", "(Get-AuthenticodeSignature -LiteralPath $env:DETECTIVE_DLL).Status.ToString()", env=env)
            if result != "Valid":
                raise ValueError("WebView2 加载器签名未通过系统验证")
        return ["Microsoft WebView2 SDK\n" + sdk.read(name).decode("utf-8-sig")
                for name in ("LICENSE.txt", "NOTICE.txt")]


def binary_version(file, version, gui=False):
    with file.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Windows 程序头无效")
        stream.seek(60)
        stream.seek(struct.unpack("<I", stream.read(4))[0])
        header = stream.read(94)
        if (not header.startswith(b"PE\0\0\x64\x86") or header[24:26] != b"\x0b\x02"
                or (gui and header[92:94] != b"\x02\x00")):
            raise ValueError("Windows 主程序必须是 x64 图形应用")
    result = powershell("-Command", "(Get-Item -LiteralPath $env:DETECTIVE_EXE).VersionInfo.FileVersionRaw.ToString()",
                        env=dict(os.environ, DETECTIVE_EXE=str(file)))
    if result != version + ".0":
        raise ValueError(f"Windows 版本资源不匹配 {file.name} {result}")


def zip_client(app, path, dynamic):
    # A portable upgrade replaces only the exe and _internal. No directory or user entries.
    files = {f.relative_to(app).as_posix(): f for f in app.rglob("*") if not f.is_dir()}
    expected = REQUIRED | (LOADER if dynamic else set())
    if set(files) != expected or any(p.is_symlink() for p in app.rglob("*")):
        raise ValueError("Windows 目录内的文件与程序清单不一致")
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, file in sorted(files.items()):
            archive.write(file, "CodexDetective/" + name)
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() or len(archive.namelist()) != len(expected):
            raise ValueError("Windows 免安装包校验失败")
        for name, file in files.items():
            if hashlib.sha256(archive.read("CodexDetective/" + name)).hexdigest() != c.sha(file):
                raise ValueError(f"压缩后校验失败 {name}")


def build(work, out, binaries, version, packages, host):
    dynamic = host.endswith("-gnu")
    verify_icons(work)
    app = work / ".tokki-build/dist/CodexDetective"
    private = app / "_internal"
    exe = c.copy(binaries / "codex-detective.exe", app / EXE)
    helper = c.copy(binaries / "codex-capture.exe", private / "capture-rust/CodexSpeedCapture.exe")
    c.copy(binaries / "codex-relaunch.exe", private / "relaunch.exe")
    c.copy(c.PAGE, private / "preview/exports/desktop.html")
    c.write(private / "update-channel.txt", CHANNEL)
    extra = loader(private if dynamic else None)
    if dynamic:
        c.copy(c.ROOT / "desktop/windows/_internal.manifest", private / "_internal.manifest")
    c.write(private / "ThirdPartyNotices.txt", notices.collect(packages, extra))
    binary_version(exe, version, gui=True)
    c.verify_binary(exe, version)
    c.run(sys.executable, "-B", "desktop/tests/transport.py", helper)
    zip_client(app, out / c.PORTABLE, dynamic)
    language = dependency("ChineseSimplified.isl", ZH_URL, ZH_SHA)
    c.copy(language, work / ".tokki-build/ChineseSimplified.isl")
    for name in ("windows/Tokki.iss", "desktop/windows/retire.iss"):
        c.copy(c.ROOT / name, work / name)
    compiler = Path(os.environ.get("ISCC", Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6/ISCC.exe"))
    c.run(compiler, "/DRustDesktop", "/Q", f"/O{out}", work / "windows/Tokki.iss", timeout=180)
    setup = out / c.INSTALLER
    raw = powershell("-Command", "(Get-Item -LiteralPath $env:DETECTIVE_EXE).VersionInfo.FileVersionRaw.ToString()",
                     env=dict(os.environ, DETECTIVE_EXE=str(setup)))
    if raw != version + ".0":
        raise ValueError("安装向导版本不符")
    return c.checksums(out, [c.INSTALLER, c.PORTABLE])
