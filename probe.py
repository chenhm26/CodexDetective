"""Optional, explicitly initiated Codex CLI test. Never attaches to a user's chat."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from model_audit import MODEL, SSE_PREFIX, server_notice, response_fields


HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TRACE = "off,codex_api::sse::responses=trace,codex_core::session=info"


def desktop_package():
    """Get the CLI and package identity from the same Windows registration."""
    powershell = Path(os.environ["SystemRoot"]) / r"System32\WindowsPowerShell\v1.0\powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
         "$app = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1; "
         "$app.InstallLocation; $app.PackageFamilyName"],
        capture_output=True, timeout=12, creationflags=HIDDEN,
    )
    fields = result.stdout.decode("utf-8-sig").strip().splitlines()
    if result.returncode or len(fields) != 2:
        raise FileNotFoundError("找不到 Codex 桌面版的 Windows 应用包")
    root, family = fields
    binary = Path(root) / "app" / "resources" / "codex.exe"
    if not binary.is_absolute() or not binary.is_file():
        raise FileNotFoundError("找不到 Codex 桌面版的命令行程序")
    return binary, family


def desktop_cli():
    if sys.platform == "linux":
        binary = shutil.which("codex")
        if not binary or not Path(binary).is_absolute():
            raise FileNotFoundError("未在 PATH 中找到 Codex CLI")
        return Path(binary)
    if sys.platform == "darwin":
        from macos.codex import package
        return package()[0]
    return desktop_package()[0]


def build_command(binary, model, workspace):
    if not MODEL.fullmatch(model):
        raise ValueError("无法识别所选模型名")
    # An independent provider with the CLI's default OpenAI endpoints and login.
    # Use HTTP/SSE so the CLI can report the model from the response object.
    flags = [
        'model_provider="speed_probe"',
        'model_providers.speed_probe.name="OpenAI"',
        'model_providers.speed_probe.wire_api="responses"',
        "model_providers.speed_probe.requires_openai_auth=true",
        "model_providers.speed_probe.supports_websockets=false",
        "model_providers.speed_probe.request_max_retries=0",
        "model_providers.speed_probe.stream_max_retries=0",
        "project_doc_max_bytes=0", "analytics.enabled=false",
        'web_search="disabled"', "features.shell_tool=false",
        "features.memories=false", "features.apps=false",
        "sqlite_home=" + json.dumps(workspace.as_posix(), ensure_ascii=False),
        "log_dir=" + json.dumps(workspace.as_posix(), ensure_ascii=False),
    ]
    command = [str(binary), "exec", "--skip-git-repo-check", "--ignore-user-config",
               "--ephemeral", "--no-subagents", "--sandbox", "read-only", "--color", "never",
               "--json", "--model", model]
    for flag in flags:
        command.extend(["-c", flag])
    command.append("Reply with only OK. Do not call any tools.")
    return command


def parse_probe(requested, trace, exit_code):
    headers = set()
    created = {}
    completed = {}
    for line in trace.splitlines():
        prefix, marker, raw = line.partition(SSE_PREFIX)
        if marker and "codex_api::sse::responses:" in prefix:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
                continue
            response = data["response"].get("id")
            if not isinstance(response, str) or not response:
                continue
            fields = {(key, model) for _, key, model in response_fields(data)}
            if data.get("type") == "response.created":
                created[response] = fields
            elif data.get("type") == "response.completed":
                completed[response] = fields | created.get(response, set())
        elif "codex_core::session: server reported model " in line:
            model = server_notice(line)
            if model:
                headers.add(model)
    lines = [f"独立请求    {requested}"]
    names = set(headers)
    for response, fields in completed.items():
        for key, model in sorted(fields):
            names.add(model)
            lines.append(f"{key}    {model}")
        lines.append(f"响应 ID    {response[:100]}")
    if headers:
        lines.append("服务端响应头    " + " / ".join(sorted(headers)))
    if exit_code:
        lines.append("请求未正常完成，请检查 Codex 登录、网络和模型权限。")
    elif not names:
        lines.append("未知，未捕获服务端模型字段。")
    elif len({name.casefold() for name in names}) > 1:
        lines.append("回报有差异，请核对响应头和正文。")
    elif next(iter(names)).casefold() == requested.casefold():
        lines.append("模型同名。")
    else:
        lines.append("模型名称不同，可能涉及别名、快照或路由。")
    return "\n".join(lines)


def run_probe(model):
    binary = desktop_cli()
    with tempfile.TemporaryDirectory(prefix="codex-model-") as folder:
        workspace = Path(folder)
        env = os.environ.copy()
        env["RUST_LOG"] = TRACE
        result = subprocess.run(
            build_command(binary, model, workspace), env=env, cwd=workspace,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=65, creationflags=HIDDEN,
        )
        return parse_probe(model, result.stderr.decode("utf-8", errors="replace"), result.returncode)
