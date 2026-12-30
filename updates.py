"""Read public release metadata and verify desktop updates."""

import hashlib
import json
import logging
import re
import sys
import tempfile
import time
import zlib
from pathlib import Path
from threading import Event
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

VERSION = "0.2.35"
REPOSITORY = "chenhm26/CodexDetective"
GITHUB_LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
INSTALLER = "CodexDetective-Setup-x64.exe"
PORTABLE = "CodexDetective-Windows-x64.zip"
MAX_PACKAGE = 128 * 1024 * 1024


class NoPackage(ValueError):
    """A newer release exists, but it has no file for this platform."""


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("update redirects are not supported")


class AssetRedirect(HTTPRedirectHandler):
    """Only GitHub release assets may redirect to the download CDN."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in {
            "release-assets.githubusercontent.com", "objects.githubusercontent.com",
            "github-releases.githubusercontent.com",
        }:
            raise ValueError("unexpected release download host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def decode_gzip(data, limit):
    stream = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    try:
        decoded = stream.decompress(data, limit + 1)
    except zlib.error as exc:
        raise ValueError("invalid gzip response") from exc
    if len(decoded) > limit or not stream.eof or stream.unused_data:
        raise ValueError("invalid or oversized gzip response")
    return decoded


def fetch(url, limit):
    with build_opener(DirectOnly).open(url, timeout=12) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("update payload too large")
        # Only decode explicitly negotiated compression. Package downloads stay byte-exact.
        if isinstance(url, Request) and url.get_header("Accept-encoding") == "gzip":
            encoding = response.headers.get("Content-Encoding", "identity").lower()
            if encoding == "gzip":
                return decode_gzip(data, limit)
            if encoding not in ("", "identity"):
                raise ValueError("unexpected response encoding")
        return data


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", value):
        raise ValueError("unexpected release version")
    return tuple(map(int, value.split(".")))


def linux_package(tag):
    return f"CodexDetective-{tag}-Linux-amd64.deb"


def github_assets(info, tag, platform):
    names = {
        "win32": {"update.save": INSTALLER, "update.zip": PORTABLE},
        "darwin": {"update.dmg": f"CodexDetective-{tag}-macOS-arm64.dmg"},
        "linux": {"update.deb": linux_package(tag)},
    }.get(platform, {})
    if not isinstance(info.get("assets"), list):
        raise ValueError("missing release assets")
    assets = {}
    for action, name in names.items():
        matches = [a for a in info["assets"] if isinstance(a, dict) and a.get("name") == name]
        if not matches:
            continue
        asset = matches[0]
        url = f"https://github.com/{REPOSITORY}/releases/download/v{tag}/{name}"
        digest, size = asset.get("digest"), asset.get("size")
        if (len(matches) != 1 or asset.get("state") != "uploaded" or asset.get("browser_download_url") != url
                or type(size) is not int or not 0 < size <= MAX_PACKAGE
                or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise ValueError("invalid release asset")
        assets[action] = dict(url=url, size=size, sha256=digest[7:])
    if not assets:
        raise NoPackage("missing release for this platform")
    return assets


class UpdateChannel:
    def __init__(self, feed, platform=None):
        url = urlsplit(feed)
        if feed and feed != GITHUB_LATEST and (
                url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment or not url.path.endswith("/latest.json")):
            raise ValueError("expected https release feed ending in /latest.json")
        self.feed = feed
        self.platform = platform or sys.platform
        self.release = None
        self.assets = {}
        self.cancel = Event()
        self.progress = 0

    def check(self):
        self.release = None
        self.assets = {}
        if not self.feed:
            return None
        github = self.feed == GITHUB_LATEST
        info = json.loads(fetch(self.feed, 512 * 1024 if github else 16384))
        if not isinstance(info, dict):
            raise ValueError("unexpected release manifest")
        if github:
            label = info.get("tag_name")
            if (info.get("draft") is not False or info.get("prerelease") is not False
                    or not isinstance(label, str) or not label.startswith("v")):
                raise ValueError("expected a stable release")
            tag = label[1:]
        else:
            tag = info.get("version")
            if not re.fullmatch("[0-9a-f]{64}", str(info.get("sha256"))):
                raise ValueError("unexpected release manifest")
        if version(tag) <= version(VERSION):
            return None
        if github:
            self.assets = github_assets(info, tag, self.platform)
        elif self.platform != "win32":
            raise NoPackage("legacy feeds only support Windows")
        else:
            self.assets = {"update.save": dict(url=urljoin(self.feed, tag + "/" + INSTALLER),
                                               sha256=info["sha256"])}
        self.release = tag
        return tag

    def download(self, asset, output):
        if self.cancel.is_set():
            raise InterruptedError("update cancelled")
        digest = hashlib.sha256()
        if self.feed == GITHUB_LATEST:
            expected = asset["size"]
            received = 0
            deadline = time.monotonic() + 300
            with build_opener(AssetRedirect).open(asset["url"], timeout=20) as response:
                while chunk := response.read(128 * 1024):
                    if self.cancel.is_set():
                        raise InterruptedError("update cancelled")
                    if time.monotonic() > deadline:
                        raise TimeoutError("update download timed out")
                    received += len(chunk)
                    if received > expected:
                        raise ValueError("unexpected package size")
                    output.write(chunk)
                    digest.update(chunk)
                    self.progress = min(99, received * 100 // expected)
            if received != expected:
                raise ValueError("incomplete package")
        else:
            data = fetch(asset["url"], MAX_PACKAGE)
            output.write(data)
            digest.update(data)
        if self.cancel.is_set():
            raise InterruptedError("update cancelled")
        if digest.hexdigest() != asset["sha256"]:
            raise ValueError("package verification failed")

    def save(self, destination, action="update.save"):
        asset = self.assets.get(action)
        if not self.release or not asset or destination.suffix.lower() != Path(asset["url"]).suffix:
            raise ValueError("no matching package selected")
        self.progress = 0
        temp = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
        temporary = Path(temp.name)
        try:
            with temp:
                self.download(asset, temp)
            temporary.replace(destination)
            self.progress = 100
        finally:
            temporary.unlink(missing_ok=True)
        return self.release


def packaged_channel():
    path = Path(__file__).with_name("update-channel.txt")
    if sys.platform == "win32" and path.is_file():
        try:
            return UpdateChannel(path.read_text("utf-8").strip())
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Cannot read the configured desktop update channel")
            return UpdateChannel("")
    return UpdateChannel(GITHUB_LATEST)
