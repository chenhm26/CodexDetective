import tempfile
import unittest
import zipfile
from pathlib import Path


class PackageTests(unittest.TestCase):
    def test_default_build_always_replaces_a_previous_custom_channel(self):
        from windows.build import write_channel
        from updates import GITHUB_LATEST
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = "https://releases.example.invalid/latest.json"
            self.assertEqual(write_channel(root, old).read_text("utf-8"), old)
            self.assertEqual(write_channel(root, "").read_text("utf-8"), GITHUB_LATEST)
            with self.assertRaises(ValueError):
                write_channel(root, "http://example.invalid/latest.json")

    def test_checksums_list_only_fresh_public_packages(self):
        from windows.build import write_checksums
        from updates import INSTALLER, PORTABLE
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in (INSTALLER, PORTABLE, "local-debug.exe"):
                (folder/name).write_bytes(name.encode())
            for setup in (True, False):
                write_checksums(folder, setup)
                expected = [INSTALLER, PORTABLE] if setup else [PORTABLE]
                lines = (folder/"SHA256SUMS.txt").read_text("ascii").splitlines()
                self.assertEqual(lines, [hashlib.sha256(n.encode()).hexdigest()+"  "+n for n in expected])

    def test_desktop_compressed_module_is_served_only_for_packaged_pages(self):
        import gzip
        import os
        from contextlib import closing
        from http.client import HTTPConnection
        from unittest.mock import patch
        from tokki import desktop_server
        from windows.build import desktop_files
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,LOCALAPPDATA=folder):
            root = Path(folder)
            script = b"export const label='paired';"*20000
            page = root/"original.html"
            page.write_bytes(b'<script type="module">'+script+b'</script><div id="root"></div>')
            entry,module = desktop_files(page,root/"package")
            self.assertLess(entry.stat().st_size+module.stat().st_size,500_000)
            self.assertEqual(gzip.decompress(module.read_bytes()),script)
            for source in (entry,page):
                with desktop_server(root,source) as server:
                    for encoding in ("gzip","identity"):
                        with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=3)) as conn:
                            conn.request("GET","/desktop.js",headers={"Accept-Encoding":encoding})
                            response=conn.getresponse()
                            if source==page:
                                self.assertEqual(response.status,404)
                                continue
                            self.assertEqual(response.status,200)
                            self.assertIn("javascript",response.getheader("Content-Type"))
                            self.assertEqual(response.getheader("Content-Encoding","identity"),encoding)
                            content=response.read()
                            self.assertEqual(gzip.decompress(content) if encoding=="gzip" else content,script)

    def test_missing_price_catalog_stops_verification_before_launch(self):
        from unittest.mock import patch
        from windows.verify import verify
        with tempfile.TemporaryDirectory() as folder, patch("windows.verify.subprocess.run") as launch:
            preview = Path(folder) / "_internal" / "preview"
            (preview / "exports").mkdir(parents=True)
            (preview / "public").mkdir()
            artwork = ("monitor.png", "dragon.png", "detective.png")
            (preview / "exports/desktop.html").write_text(" ".join(artwork), encoding="utf-8")
            for name in artwork:
                (preview / "public" / name).touch()
            with self.assertRaisesRegex(FileNotFoundError, r"rates\.json"):
                verify(Path(folder))
            launch.assert_not_called()

    def test_runtime_tls_companion_file_is_collected_only_when_present(self):
        from windows.build import tls_files
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"ssl.py"
            self.assertEqual(tls_files(path),[])
            pem=path.with_name("codex-rejected-cas.pem")
            pem.write_text("test bundle",encoding="ascii")
            self.assertEqual(tls_files(path),[(pem,".")])

    def test_desktop_package_has_lightweight_entry_and_png_assets(self):
        root = Path(__file__).resolve().parent
        for name in ("windows/build.py","windows/verify.py"):
            data=(root/name).read_text("utf-8")
            for asset in ("desktop.html","monitor.png","dragon.png","detective.png"):
                self.assertIn(asset,data,name)
            self.assertNotIn("白发龙娘-调速预览.html",data)

    def test_release_version_and_read_only_collector_assets_match(self):
        from updates import VERSION
        root = Path(__file__).resolve().parent
        version = (root/"windows/version.txt").read_text("utf-8")
        numbers = VERSION.replace(".", ", ") + ", 0"
        for key in ("filevers", "prodvers"):
            self.assertIn(f"{key}=({numbers})", version)
        for key in ("FileVersion", "ProductVersion"):
            self.assertIn(f"StringStruct('{key}', '{VERSION}')", version)
        for name in ("preview/src/App.jsx","preview/src/Toolbox.jsx"):
            self.assertIn(VERSION,(root/name).read_text("utf-8"))
        installer = (root/"windows/Tokki.iss").read_text("utf-8")
        self.assertNotIn(r"{app}\sync",installer)
        self.assertIn("usage_stream.py",(root/"windows/build.py").read_text("utf-8"))
        self.assertIn("usage_stream.py",(root/"windows/verify.py").read_text("utf-8"))
        self.assertNotIn(r"{app}\_internal\preview\usage_stream.py",installer.split("[InstallDelete]")[1])

    def test_detective_icon_and_brand_are_present_across_installation_surfaces(self):
        import struct
        root=Path(__file__).resolve().parent
        for name in ["windows/version.txt","windows/Tokki.iss","preview/index.html","tokki.py"]:
            self.assertIn("Codex 侦探姬",(root/name).read_text("utf-8"))
        ico=(root/"assets/detective.ico").read_bytes()
        sizes={ico[6+16*n] or 256 for n in range(struct.unpack_from("<H",ico,4)[0])}
        self.assertTrue({16,24,32,48,128,256}<=sizes)

    def test_packaging_does_not_create_include_or_delete_legacy_sync(self):
        from windows.build import package
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)/"build/CodexDetective"
            (app/"_internal").mkdir(parents=True)
            (app/"_internal/resource").write_bytes(b"asset")
            (app/"CodexDetective.exe").write_bytes(b"app")
            (app/"sync").mkdir()
            (app/"sync/test.jsonl").write_bytes(b"private")
            out = Path(tmp)/"release"
            package(app,out)
            sync = out/"CodexDetective/sync"
            self.assertFalse(sync.exists())
            sync.mkdir()
            (sync/"user.jsonl").write_bytes(b"existing")
            package(app,out)
            self.assertEqual((sync/"user.jsonl").read_bytes(),b"existing")
            with zipfile.ZipFile(out/"CodexDetective-Windows-x64.zip") as bundle:
                self.assertEqual(set(bundle.namelist()),{
                    "CodexDetective/CodexDetective.exe","CodexDetective/_internal/resource"})
                self.assertNotIn("CodexDetective/sync/",bundle.namelist())
                self.assertEqual(bundle.read("CodexDetective/_internal/resource"),b"asset")
