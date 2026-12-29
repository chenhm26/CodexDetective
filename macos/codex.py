"""Locate the installed Codex through Launch Services without changing its settings."""

import os
import subprocess
from pathlib import Path


BUNDLE_ID = "com.openai.codex"
REQUIREMENT = (f'identifier "{BUNDLE_ID}" and anchor apple generic '
               'and certificate leaf[subject.OU] = "2DC432GLL2"')


def registered_app():
    import objc
    from AppKit import NSWorkspace

    with objc.autorelease_pool():
        url = NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(BUNDLE_ID)
        if not url or not url.isFileURL():
            raise FileNotFoundError("未找到 Codex 桌面版。")
        return Path(str(url.path())).resolve()


def package():
    app = registered_app()
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=" + REQUIREMENT, str(app)],
                   check=True, capture_output=True, timeout=15)
    resources = app / "Contents/Resources"
    for path in (resources / "codex-cli/CodexCLI.app/Contents/MacOS/codex", resources / "codex"):
        if path.is_file() and path.resolve().is_relative_to(app) and os.access(path, os.X_OK):
            return path, app
    raise FileNotFoundError("未找到 Codex 内置的命令行程序。")


def running():
    import objc
    from AppKit import NSRunningApplication

    with objc.autorelease_pool():
        return bool(NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID))


def launch(app, binary, helper, store):
    if running():
        raise OSError("Codex 已重新打开，请先退出再试。")
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Launch Services keeps the installed app's identity. Never force a second instance.
    subprocess.run(["/usr/bin/open", "--env", f"CODEX_CLI_PATH={helper}",
                    "--env", f"CODEX_SPEED_CLI={binary}", "--env", f"CODEX_SPEED_STORE={store}",
                    str(app)], check=True, capture_output=True, timeout=15)
