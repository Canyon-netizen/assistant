# -*- coding: utf-8 -*-
"""阶段2 必须真的打**配置里那个端点**，不是 `--ollama` 的默认值（2026-10-11）。

## 这是等待期里靠 dry-run 逮到的真 bug（会直接挡住阶段2）

    $ python3 scripts/papers/backfill_embeddings.py --backup ... --receipt ...
    [embed] 端点：http://10.130.138.46:11434（配置 llm.embed_url 或已有环境变量）
    装置自证：装置不通过：连不上 http://127.0.0.1:11434：[Errno 61] Connection refused

⚠⚠ **配置桥读对了、打印了，脚本从头到尾没用它。**
`main()` 里 `probe_ollama(args.ollama, …)` / `probe_long_chunk_capacity(args.ollama, …)`
/ `_detect(args.ollama)` / `embed_batch(args.ollama, …)` —— **全部**用
`args.ollama`，而它的 `default=DEFAULT_URL` 写死 `http://127.0.0.1:11434`。

`apply_embed_url_env()` 只做了两件事：把值落成环境变量 + **打印**。
⇒ zju-46 一恢复，阶段2 会立刻「装置不通过」**拒绝启动**，
而日志里恰恰写着那个本该用的地址 —— 看日志的人只会更困惑。

## 为什么「读到了又丢掉」特别坏

这与 `df37471` 是**同一个病的另一半**：
那次修的是**端点形状**（`_path = _be.endpoint`，别从 `oai` 反推），
可 `_be` 自己也是拿 `args.ollama` 去探的 ⇒ **主机部分照样是丢的**。
⇒ 只修了「打哪个 API」，没修「打哪台机器」。

⚠ 与 `doctor_papers.py` 那次同一个根因的第三次现身：
**「我修过的那条路有 ⇒ 我以为所有路都有」。**

## 修法

`--ollama` 的 default 改成 `None`（**否则分不清「用户传的」与「默认值」**），
再按 `indexer/search.py::resolve_embed_url` 的同一条优先级链解析：

    显式 --ollama  >  环境变量 PAPER_EMBED_URL  >  默认 11434

解析出来的 `base` **一处**用到底。
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"
DIM = 8


class _FakeOllama(BaseHTTPRequestHandler):
    """只实现这个脚本装置自证要打的那两个端点。"""

    def log_message(self, *a):        # 别刷屏
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):                                       # noqa: N802
        if self.path == "/api/tags":
            self._json({"models": [{"name": "bge-m3"}]})
        elif self.path == "/props":
            self._json({"default_generation_settings": {}})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):                                      # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            payload = {}
        items = payload.get("input") or payload.get("prompt") or []
        if isinstance(items, str):
            items = [items]
        self._json({"embeddings": [[0.1] * DIM for _ in items]})


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _serve():
    port = _free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), _FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % port


def _db(path: Path) -> None:
    from db import connect
    c = connect(str(path))
    c.execute("INSERT INTO papers (id,title,source) VALUES ('x:y','T','official')")
    c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('x:y',0,'正文')")
    c.commit()
    c.close()


def _run(db_path: Path, env_url: str, extra=()):
    srv, url = _serve()
    env = dict(os.environ)
    env["PAPER_EMBED_URL"] = env_url or url
    if not env_url:
        env["PAPER_EMBED_URL"] = url
    try:
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(db_path),
             "--backup", str(db_path) + ".bak", "--receipt", str(db_path) + ".rcpt",
             "--timeout", "10", *extra],
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=180)
        return r, url
    finally:
        srv.shutdown()


def test_不传_ollama_时必须用配置里的端点(tmp_path):
    """核心：没显式传 `--ollama` ⇒ 该打 `PAPER_EMBED_URL` 那台。"""
    p = tmp_path / "t.db"
    _db(p)

    r, url = _run(p, env_url="")

    out = r.stdout + r.stderr
    assert "装置不通过" not in out, (
        "没传 --ollama 却仍去探默认 11434 —— 配置里的端点没被用上\n%s" % out[-900:])
    assert url in out, (
        "装置自证探的不是配置端点 %s\n%s" % (url, out[-900:]))


def test_显式_ollama_压过配置(tmp_path):
    """优先级链：显式参数 > 环境变量（与 `resolve_embed_url` 一致）。"""
    p = tmp_path / "t.db"
    _db(p)

    srv_a, url_a = _serve()
    env = dict(os.environ)
    env["PAPER_EMBED_URL"] = "http://127.0.0.1:%d" % _free_port()   # 故意是死端口
    try:
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(p),
             "--backup", str(p) + ".bak", "--receipt", str(p) + ".rcpt",
             "--ollama", url_a, "--timeout", "10"],
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=180)
    finally:
        srv_a.shutdown()

    out = r.stdout + r.stderr
    assert "装置不通过" not in out, (
        "显式 --ollama 输给了环境变量 —— 优先级反了\n%s" % out[-900:])
    assert url_a in out, out[-900:]


def test_ollama_的默认值必须是_None():
    """结构性：默认写成 `DEFAULT_URL` 就**分不清「用户传的」与「默认值」**，
    于是上面那条优先级链根本没法实现。"""
    src = SCRIPT.read_text(encoding="utf-8")
    import ast
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
            if "--ollama" in ast.dump(node):
                has_default = any(k.arg == "default" for k in node.keywords)
                dflt = next((k.value for k in node.keywords if k.arg == "default"), None)
                assert not has_default or (isinstance(dflt, ast.Constant)
                                           and dflt.value is None), (
                    "--ollama 的 default 仍是非 None ⇒ 分不清用户有没有显式传")
                return
    pytest_fail("脚本里找不到 --ollama 参数定义")


def pytest_fail(msg: str):
    raise AssertionError(msg)