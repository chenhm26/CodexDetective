"""Collect notices for the actual Cargo target and the locked React entry, not build-machine paths."""
import json
from .common import ROOT, PREVIEW, WEB_NOTICES, write


def client_notices(root):
    directory = root / "publishing/public"
    if not directory.is_dir():
        directory = root
    return {"Codex Detective": directory / "LICENSE", "Artwork": directory / "ARTWORK.md"}


def web_licenses(root):
    files = client_notices(root)
    for name in ("react", "react-dom", "lucide-react", "scheduler", "number-flow", "@number-flow/react",
                 "esm-env", "fflate", "framework7", "framework7-react", "dom7", "htm", "path-to-regexp",
                 "ssr-window", "swiper"):
        files[name] = next((root / "preview/node_modules" / name).glob("LICENSE*"))
    return files


def prepare():
    sections = []
    for key, file in web_licenses(ROOT).items():
        if file.is_relative_to(PREVIEW):
            package = json.loads((file.parent / "package.json").read_bytes())
            key += " " + package["version"]
        sections.append(key + "\n" + file.read_text("utf-8-sig").strip())
    write(WEB_NOTICES, "\n\n".join(sections) + "\n")


def collect(packages, extra=()):
    from pathlib import Path
    # These upstream workspaces put the license at the repository root, outside their .crate.
    missing = {"https://github.com/madsmtm/objc2": "objc2.txt",
               "https://github.com/wravery/webview2-rs": "webview2-rs.txt",
               "https://github.com/OpenByteDev/dlopen2": "dlopen2.txt"}
    owners = {}
    dependencies = []
    for package in sorted(packages, key=lambda p: (p["name"], p["version"])):
        if not package["source"]:
            continue
        folder = Path(package["manifest_path"]).parent
        name = f"{package['name']} {package['version']}"
        dependencies.append(f"{name}    {package['license']}")
        files = [p for p in sorted(folder.iterdir()) if p.is_file()
                 and p.name.upper().startswith(("LICEN", "NOTICE", "COPYING", "THIRD_PARTY_NOTICES"))]
        if not files:
            fallback = missing.get(package["repository"])
            if not fallback:
                raise ValueError(f"缺少第三方许可 {name}")
            files = [ROOT / "desktop/licenses" / fallback]
        for file in files:
            body = file.read_text("utf-8-sig").strip()
            if not body:
                raise ValueError(f"许可为空 {name}")
            owners.setdefault(body, []).append(name + " / " + file.name)
    sections = [WEB_NOTICES.read_text("utf8").strip(), "Rust dependencies\n" + "\n".join(dependencies)]
    for body, names in owners.items():
        sections.append("\n".join(names) + "\n\n" + body)
    return "\n\n".join([*sections, *extra]) + "\n"
