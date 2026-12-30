"""Validate the Debian package's control data independently of its filename."""

import hashlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def verify_deb(path, version):
    expected = {"Package": "codex-detective", "Version": version, "Architecture": "amd64"}
    for name, value in expected.items():
        actual = subprocess.check_output(["/usr/bin/dpkg-deb", "--field", path, name], text=True, timeout=15)
        if actual.strip() != value:
            raise ValueError("incorrect Debian package identity")


def install(stream, version, expected):
    # pkexec receives an open file, never a path to reopen from a writable directory.
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version):
        raise ValueError("invalid version")
    with tempfile.TemporaryDirectory() as folder:
        package = Path(folder) / "codex-detective.deb"
        digest = hashlib.sha256()
        with package.open("xb") as output:
            while chunk := stream.read(128 * 1024):
                if output.tell() + len(chunk) > 128 * 1024**2:
                    raise ValueError("oversized update")
                output.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("package changed before installation")
        verify_deb(package, version)
        subprocess.run(["/usr/bin/apt-get", "-y", "--no-remove", "--only-upgrade", "install", package],
                       stdin=subprocess.DEVNULL, check=True)
        installed = subprocess.check_output(["/usr/bin/dpkg-query", "-W", "-f=${Status} ${Version}",
                                             "codex-detective"], text=True)
        if installed != "install ok installed " + version:
            raise ValueError("update not installed")


if __name__ == "__main__":
    install(sys.stdin.buffer, *sys.argv[1:])
