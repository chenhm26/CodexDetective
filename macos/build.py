"""Prepare the shared resources and build the Apple silicon disk image on a Mac."""

import argparse
import hashlib
import os
import platform
import plistlib
import subprocess
import sys
import sysconfig
import tempfile
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from desktop_build import desktop_files, shared_licenses
from macos.verify import BUNDLE, NAME, verify_image
from updates import VERSION

CACHE = ROOT / ".tokki-build/mac"
HELPER = CACHE / "CodexSpeedCapture"
SHARED = CACHE / "shared-licenses.txt"


def prepare():
    CACHE.mkdir(parents=True, exist_ok=True)
    subprocess.run(["go", "build", "-trimpath", "-ldflags=-s -w", "-o", HELPER, "./capture/main.go"],
                   cwd=ROOT, env=dict(os.environ, GOOS="darwin", GOARCH="arm64", CGO_ENABLED="0"), check=True)
    SHARED.write_text("\n\n".join(name + "\n" + path.read_text("utf-8-sig")
                                  for name, path in shared_licenses(ROOT).items()), encoding="utf-8")


def notices():
    python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    texts = [SHARED.read_text("utf-8"), "Python\n" + python_license.read_text("utf-8")]
    for name in ("pyinstaller", "pyobjc-framework-Cocoa", "pyobjc-framework-WebKit", "certifi"):
        files = metadata.distribution(name).files
        license_file = next(f.locate() for f in files if f.name in ("LICENSE.txt", "LICENSE", "COPYING.txt"))
        texts.append(name + "\n" + license_file.read_text("utf-8-sig"))
    path = CACHE / "ThirdPartyNotices.txt"
    path.write_text("\n\n".join(texts), encoding="utf-8")
    return path


def icon():
    folder = CACHE / "detective.iconset"
    folder.mkdir(exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            path = folder / f"icon_{size}x{size}{suffix}.png"
            subprocess.run(["sips", "-Z", str(size * scale), ROOT / "assets/detective.png", "--out", path],
                           check=True, stdout=subprocess.DEVNULL)
    target = CACHE / "detective.icns"
    subprocess.run(["iconutil", "-c", "icns", folder, "-o", target], check=True)
    return target


def bundle_info(info):
    return dict(info, CFBundleName=NAME, CFBundleDisplayName=NAME, CFBundleIdentifier=BUNDLE,
                CFBundleShortVersionString=VERSION, CFBundleVersion=VERSION, CFBundleDevelopmentRegion="zh_CN",
                LSMinimumSystemVersion="14.4", NSHighResolutionCapable=True,
                NSAppTransportSecurity={"NSAllowsLocalNetworking": True})


def freeze():
    page = ROOT / "preview/exports/desktop.html"
    if not page.is_file() or b"codexDetective" not in page.read_bytes():
        raise RuntimeError("请先运行 npm --prefix preview run offline")
    HELPER.chmod(0o755)
    assets = desktop_files(page, CACHE / "desktop")
    files = [*((p, "preview/exports") for p in assets),
             *((ROOT / "preview/public" / name, "preview/public")
               for name in ("monitor.png", "dragon.png", "detective.png", "lens-frame.webp", "lens-expressions.webp")),
             (ROOT / "preview/src/rates.json", "preview/src"),
             (ROOT / "preview/usage_stream.py", "preview"), (notices(), ".")]
    args = [sys.executable, "-m", "PyInstaller", "--windowed", "--onedir", "--target-arch", "arm64",
            "--name", "CodexDetective", "--osx-bundle-identifier", BUNDLE, "--icon", icon(),
            "--distpath", CACHE / "dist", "--workpath", CACHE / "work", "--specpath", CACHE,
            "--exclude-module", "desktop_window", "--exclude-module", "tkinter", "--log-level", "WARN",
            "--noconfirm", "--add-binary", f"{HELPER}:capture"]
    for path, target in files:
        args.extend(["--add-data", f"{path}:{target}"])
    subprocess.run([*args, ROOT / "tokki.py"], check=True, cwd=ROOT)
    app = CACHE / "dist/CodexDetective.app"
    info = app / "Contents/Info.plist"
    info.write_bytes(plistlib.dumps(bundle_info(plistlib.loads(info.read_bytes()))))
    # PyInstaller has already signed the nested binaries. Seal the updated app bundle.
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    return app


def package(app, out):
    out.mkdir(parents=True, exist_ok=True)
    image = out / f"CodexDetective-{VERSION}-macOS-arm64.dmg"
    with tempfile.TemporaryDirectory(dir=out) as temp:
        staging = Path(temp) / "disk"
        staging.mkdir()
        subprocess.run(["ditto", app, staging / (NAME + ".app")], check=True)
        (staging / "Applications").symlink_to("/Applications")
        candidate = Path(temp) / image.name
        subprocess.run(["hdiutil", "create", "-quiet", "-srcfolder", staging, "-volname", NAME,
                        "-format", "UDZO", "-fs", "HFS+", candidate], check=True)
        verify_image(candidate)
        candidate.replace(image)
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    image.with_suffix(".dmg.sha256").write_text(f"{digest}  {image.name}\n", encoding="ascii")
    print(image, digest)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare-only", action="store_true", help="build the Go helper and gather web licenses")
    group.add_argument("--prepared", action="store_true", help="use files from --prepare-only")
    parser.add_argument("--output", type=Path, default=ROOT / "release" / VERSION / "macOS")
    args = parser.parse_args()
    if not args.prepare_only and (sys.platform != "darwin" or platform.machine() != "arm64"):
        parser.error("请在 Apple 芯片 Mac 上构建 DMG。其他平台可运行 --prepare-only。")
    if not args.prepared:
        prepare()
    if not args.prepare_only:
        package(freeze(), args.output.resolve())


if __name__ == "__main__":
    main()
