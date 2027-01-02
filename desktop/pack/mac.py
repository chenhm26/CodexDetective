"""Seal and inspect the actual Apple silicon bundle on the mounted disk image."""
from pathlib import Path
import os
import plistlib
import subprocess
import sys
import tempfile

from . import common as c
from . import notices

APP = c.NAME + ".app"
MAIN = "MacOS/CodexDetective"
HELPER = "Helpers/CodexSpeedCapture"


def bundle_info(version):
    return dict(CFBundleName=c.NAME, CFBundleDisplayName=c.NAME,
                CFBundleIdentifier="io.codexdetective.desktop", CFBundleExecutable="CodexDetective",
                CFBundleShortVersionString=version, CFBundleVersion=version, CFBundlePackageType="APPL",
                CFBundleDevelopmentRegion="zh_CN", CFBundleIconFile="detective.icns",
                LSMinimumSystemVersion="14.4", NSHighResolutionCapable=True)


def icon(work, target):
    folder = work / "detective.iconset"
    folder.mkdir()
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            path = folder / f"icon_{size}x{size}{suffix}.png"
            c.run("sips", "-Z", str(size * scale), c.ROOT / "assets/detective.png", "--out", path,
                  stdout=subprocess.DEVNULL)
    c.run("iconutil", "-c", "icns", folder, "-o", target)


def verify_image(image, version):
    c.run("hdiutil", "verify", "-quiet", image, timeout=90)
    # Keep a failed mount outside the recursively cleaned staging tree.
    mount = Path(tempfile.mkdtemp(prefix="detective-disk-"))
    try:
        c.run("hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-noautoopen",
              "-mountpoint", mount, image, timeout=90)
        try:
            bundle = mount / APP
            contents = bundle / "Contents"
            if (os.readlink(mount / "Applications") != "/Applications" or bundle.is_symlink()
                    or plistlib.loads((contents / "Info.plist").read_bytes()) != bundle_info(version)):
                raise ValueError("磁盘映像内的应用信息或安装入口不符")
            for binary in (contents / MAIN, contents / HELPER):
                if binary.is_symlink() or c.output("lipo", "-archs", binary) != "arm64":
                    raise ValueError(f"{binary.name} 必须只包含 arm64")
            c.run("codesign", "--verify", "--deep", "--strict", bundle)
            c.verify_binary(contents / MAIN, version)
            c.run(sys.executable, "-B", "desktop/tests/transport.py", contents / HELPER)
        finally:
            c.run("hdiutil", "detach", "-quiet", mount, timeout=90)
    finally:
        if mount.exists() and not mount.is_mount():
            mount.rmdir()


def build(work, out, binaries, version, packages):
    disk = work / "disk"
    app = disk / APP
    contents = app / "Contents"
    c.copy(binaries / "codex-detective", contents / MAIN, executable=True)
    c.copy(binaries / "codex-capture", contents / HELPER, executable=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps(bundle_info(version)))
    c.write(contents / "Resources/ThirdPartyNotices.txt", notices.collect(packages))
    icon(work, contents / "Resources/detective.icns")
    c.run("codesign", "--force", "--sign", "-", contents / HELPER)
    c.run("codesign", "--force", "--sign", "-", app)
    (disk / "Applications").symlink_to("/Applications")
    image = out / f"CodexDetective-{version}-macOS-arm64.dmg"
    c.run("hdiutil", "create", "-quiet", "-srcfolder", disk, "-volname", c.NAME,
          "-format", "UDZO", "-fs", "HFS+", image, timeout=120)
    verify_image(image, version)
    return c.checksums(out, [image.name])
