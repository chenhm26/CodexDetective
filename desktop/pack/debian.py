"""Build a native amd64 DEB with runtime requirements from the two actual binaries."""
import os
import subprocess

from . import common as c
from . import notices

APP = "usr/lib/codex-detective"
ENTRY = "usr/share/applications/codex-detective.desktop"
LINK = "usr/bin/codex-detective"
DESKTOP = """[Desktop Entry]
Type=Application
Name=Codex 侦探姬
GenericName=Codex Session Monitor
GenericName[zh_CN]=Codex 会话监控
Exec=codex-detective
Icon=codex-detective
Terminal=false
Categories=Development;
"""


def dependencies(line):
    libs = line.removeprefix("shlibs:Depends=")
    if (libs == line or "\n" in libs or "libgtk-3-0" not in libs
            or "libwebkit2gtk-4.1-0" not in libs):
        raise ValueError("没有解析到 GTK 3 和 WebKitGTK 4.1 运行库")
    return libs + ", ca-certificates, procps, xdg-utils, libnotify-bin (>= 0.8), pkexec, apt, dpkg"


def stage(work, package, binaries, version, packages):
    for name in ("codex-detective", "codex-relaunch"):
        c.copy(binaries / name, package / APP / name, executable=True)
    link = package / LINK
    link.parent.mkdir(parents=True)
    link.symlink_to("../lib/codex-detective/codex-detective")
    c.copy(c.ROOT / "assets/detective.png", package / "usr/share/pixmaps/codex-detective.png")
    c.write(package / ENTRY, DESKTOP)
    c.write(package / "usr/share/doc/codex-detective/copyright", notices.collect(packages))
    size = sum((f.stat().st_size + 1023) // 1024 for f in package.rglob("*") if f.is_file() and not f.is_symlink())
    c.write(work / "debian/control", "Source: codex-detective\n\nPackage: codex-detective\nArchitecture: amd64\n")
    control = package / "DEBIAN/control"
    c.write(control, "Package: codex-detective\n")
    files = [(package / APP / name).relative_to(work) for name in ("codex-detective", "codex-relaunch")]
    libs = subprocess.check_output(["dpkg-shlibdeps", "-O", *files], cwd=work).decode("utf8").strip()
    depends = dependencies(libs)
    c.write(control, f"""Package: codex-detective
Version: {version}
Section: utils
Priority: optional
Architecture: amd64
Maintainer: chenhm26 <369927813+chenhm26@users.noreply.github.com>
Homepage: https://github.com/chenhm26/CodexDetective
Installed-Size: {size}
Depends: {depends}
Recommends: fonts-noto-cjk, fonts-noto-color-emoji, openssh-client
Description: Local desktop monitor for Codex sessions
 View output speed, request details, usage and quota in a GTK desktop window.
""")
    return depends


def build(work, out, binaries, version, packages):
    package = work / "debian/codex-detective"
    depends = stage(work, package, binaries, version, packages)
    deb = out / f"CodexDetective-{version}-Linux-amd64.deb"
    c.run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", package, deb)
    for field, value in (("Package", "codex-detective"), ("Version", version),
                         ("Architecture", "amd64"), ("Depends", depends)):
        if c.output("dpkg-deb", "--field", deb, field) != value:
            raise ValueError(f"DEB 中的 {field} 不匹配")
    root = work / "unpacked"
    c.run("dpkg-deb", "--extract", deb, root)
    c.run("desktop-file-validate", root / ENTRY)
    if (root / LINK).resolve(strict=True) != root / APP / "codex-detective":
        raise ValueError("桌面启动入口不匹配")
    for name in ("codex-detective", "codex-relaunch"):
        exe = root / APP / name
        if not os.access(exe, os.X_OK) or c.sha(exe) != c.sha(binaries / name):
            raise ValueError("DEB 可执行文件不匹配")
    c.verify_binary(root / LINK, version)
    return c.checksums(out, [deb.name])
