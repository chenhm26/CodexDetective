"""Run the packaged capture helper against a temporary CLI. No Codex login or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

# This program only echoes stdin to stdout and sends its test file to stderr.
CLI = r'''
use std::io::{self,Write};
use std::{env,fs};
fn main(){
    for name in ["CODEX_CLI_PATH","CODEX_SPEED_STORE","CODEX_SPEED_CLI"]{
        assert!(env::var_os(name).is_none());
    }
    assert!(env::var_os("CODEX_APP_RUNTIME_CLI_PATH").is_some());
    if env::args().nth(1).as_deref()==Some("app-server"){
        assert_eq!(env::var("LOG_FORMAT").as_deref(),Ok("json"));
        io::stderr().write_all(&fs::read("synthetic.log").unwrap()).unwrap();
    }else{
        assert!(env::var_os("LOG_FORMAT").is_none());
    }
    println!("ready");
    io::stdout().flush().unwrap();
    io::copy(&mut io::stdin(),&mut io::stdout()).unwrap();
}
'''


def run(helper):
    with TemporaryDirectory(prefix="detective-模拟-") as root:
        workspace = Path(root)
        source = workspace/"mock.rs"
        cli = workspace/("codex.exe" if os.name == "nt" else "codex")
        source.write_text(CLI, encoding="utf8")
        subprocess.run(["rustc", "--edition", "2024", source, "-o", cli], cwd=root, check=True, timeout=60)
        response = dict(type="response.completed", response=dict(id="test-only", model="example/model",
                        headers={"OpenAI-Model": ["example/model"]}, output=[dict(text="PRIVATE BODY")]))
        messages = [dict(level="TRACE", target=target, fields=dict(message=prefix+json.dumps(response)))
                    for target, prefix in [("codex_api::sse::responses", "SSE event: "),
                                           ("tungstenite::protocol", "Received message "),
                                           ("tool", "Received message ")]]
        (workspace/"synthetic.log").write_text("".join(json.dumps(v)+"\n" for v in messages), encoding="utf8")
        env = dict(os.environ, CODEX_SPEED_CLI=str(cli), CODEX_CLI_PATH=str(helper), CODEX_SPEED_STORE=root)
        env.pop("LOG_FORMAT", None)
        stdin = b'{"command":"no changes"}\n'
        for action in ("exec-server", "app-server"):
            with subprocess.Popen([helper, action], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.PIPE) as child, ThreadPoolExecutor(max_workers=1) as pool:
                try:
                    assert pool.submit(child.stdout.readline).result(timeout=10).strip() == b"ready"
                    if action == "app-server":
                        deadline = time.monotonic()+3
                        while time.monotonic() < deadline and not list(workspace.glob("*.active")):
                            time.sleep(.02)
                        assert len(list(workspace.glob("*.active"))) == 1
                    out, err = child.communicate(stdin, timeout=10)
                    assert child.returncode == 0 and out == stdin and err == b""
                    assert not list(workspace.glob("*.active"))
                    files = list(workspace.glob("*.jsonl"))
                    if action != "app-server":
                        assert not files
                    else:
                        assert len(files) == 1
                        rows = files[0].read_text("utf8").splitlines()
                        assert list(map(json.loads, rows)) == [
                            dict(sha256=hashlib.sha256(b"test-only").hexdigest(), model="example/model",
                                 header="example/model", protocol=protocol) for protocol in ("SSE", "WS")]
                finally:
                    if child.poll() is None:
                        child.stdin.close()
                        child.kill()
    print("采集助手验收通过，原始输入输出一致，非桌面命令无采集，退出后已移除活动标志。")


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True))
