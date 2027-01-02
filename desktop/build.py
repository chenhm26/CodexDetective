"""Prepare the shared React entry or build the Rust desktop packages for this host."""
from pathlib import Path
import argparse
import json
import os
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.pack import common as c
from desktop.pack import debian, mac, notices, windows


def prepare():
    npm = "npm.cmd" if os.name == "nt" else "npm"
    c.run(npm, "--prefix", "preview", "run", "offline")
    # The Sites packaging tests inspect the freshly generated dist/ tree.
    c.run(npm, "--prefix", "preview", "test")
    notices.prepare()
    c.write(c.RECEIPT, json.dumps(c.inputs(), indent=2, sort_keys=True) + "\n")
    c.verify_ui()
    print("React", c.sha(c.PAGE))


def compile_client(host, dev):
    info = json.loads(c.output("cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", host))
    version = c.project(info)["version"]
    target = Path(info["target_directory"])
    args = ["cargo", "build", "--locked", "--bins"]
    if dev:
        c.run(*args)
        if host.endswith("windows-gnu"):
            windows.loader(target / "debug")
            windows.loader(target / "debug/deps")
    else:
        c.run(*args, "--release")
    return target, version, info["packages"]


def package(host, output):
    start = c.source_id()
    print("构建输入", start, flush=True)
    target, version, packages = compile_client(host, False)
    base = c.ROOT / "release" / version
    folder = {"win32": base, "linux": base / "linux", "darwin": base / "macOS"}[sys.platform]
    destination = (output or folder).resolve()
    c.CACHE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="desktop-", dir=c.CACHE) as temp:
        work = Path(temp)
        build = work / "out"
        build.mkdir()
        args = (work, build, target / "release", version, packages)
        if sys.platform == "win32":
            names = windows.build(*args, host)
        elif sys.platform == "darwin":
            names = mac.build(*args)
        else:
            names = debian.build(*args)
        c.verify_ui()
        if start != c.source_id():
            raise ValueError("构建过程中源文件已更改，请重新构建。")
        c.deliver(build, destination, names)
    print("通过", host, version, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare", action="store_true", help="测试界面，写入三端共用的离线页面和依赖许可")
    group.add_argument("--dev", action="store_true", help="编译本机调试程序，不制作安装包")
    group.add_argument("--setup", action="store_true", help="同时生成 Windows 安装版和免安装版")
    parser.add_argument("--output", type=Path, help="仅用于成品，默认放在 release/版本号 下")
    args = parser.parse_args()
    if args.output and (args.dev or args.prepare):
        parser.error("--output 仅用于成品")
    if args.prepare:
        prepare()
        return
    host = c.host()
    c.verify_ui()
    if args.dev:
        compile_client(host, True)
        return
    if args.setup != (sys.platform == "win32"):
        parser.error("Windows 打包必须加 --setup。其他平台无需此参数。")
    package(host, args.output)


if __name__ == "__main__":
    main()
