"""Verify a complete local release without running a downloaded program."""
from pathlib import Path
import argparse
import re
import sys
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.pack import common as c
from desktop.pack import windows


def check_zip(path):
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        names = {entry.filename for entry in files}
        valid = [{"CodexDetective/" + file for file in listing} for listing in
                 (windows.REQUIRED, windows.REQUIRED | windows.LOADER)]
        if (names not in valid or len(files) != len(names)
                or sum(entry.file_size for entry in files) > c.LIMIT * 4
                or any(entry.file_size == 0 or entry.flag_bits & 1 for entry in files)
                or archive.testzip()):
            raise ValueError("Windows ZIP 内容不符")


def verify(folder, version):
    if not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", version, re.ASCII):
        raise ValueError("需要三段数字版本号")
    groups = [(folder, [c.INSTALLER, c.PORTABLE]),
              (folder / "macOS", [f"CodexDetective-{version}-macOS-arm64.dmg"]),
              (folder / "linux", [f"CodexDetective-{version}-Linux-amd64.deb"])]
    checked = []
    for base, names in groups:
        sidecar = base / ("SHA256SUMS.txt" if len(names) == 2 else names[0] + ".sha256")
        if base.is_symlink() or sidecar.is_symlink() or not sidecar.is_file() or sidecar.stat().st_size > 1024:
            raise ValueError(f"缺少完整校验文件 {sidecar.name}")
        expected = sidecar.read_text("ascii").splitlines()
        if len(expected) != len(names):
            raise ValueError(f"校验条目不完整 {sidecar.name}")
        for name in names:
            file = base / name
            if (file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= c.LIMIT
                    or f"{c.sha(file)}  {name}" not in expected):
                raise ValueError(f"缺少成品或摘要不符 {name}")
            checked.append(file)
        checked.append(sidecar)
    check_zip(folder / c.PORTABLE)
    return checked


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="release/版本号")
    args = parser.parse_args()
    for path in verify(args.folder, args.folder.name):
        print("通过", path.name)
