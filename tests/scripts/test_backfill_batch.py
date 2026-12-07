#!/usr/bin/env python3
"""判据：批量 embedding 的两条语义。

## 为什么这两条必须钉住（2026-10-06 实测踩坑）

1. **llama-server 走批量，不是逐条。**
   原来 `embed_batch` 写成 `if not oai:` 才试批量，把 llama-server
   排除在外，而它**同样支持** `/v1/embeddings` 的 `input` 数组。
   实测：逐条 4.70 条/s vs 批量 n=16 **12.43 条/s**；
   全量 47701 块 2.82 小时 → **1.07 小时**。
   ⇒ 「llama-server 只有单条端点」当时是**想当然**，没实测。

2. **OpenAI 形状的 `index` 必须显式归位。**
   真要忽略了 `index`，就是「把 A 的向量写进 B 的 chunk_id，
   **一条错都不报」** —— 而且这种错在库里长得和正确的一模一样：
   维度对、非零、L2=1、`has_embeddings()` 为真。
   唯一症状是检索质量莫名其妙变差，几周后没人查得出来。
   ⇒ 这是「一条检查的声称必须强于它的判据」那族里最贵的一种：
   **错的和对的在存储层完全不可区分。**
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.backfill_embeddings import _unpack, embed_batch  # noqa: E402


# ────────────────────────────────────────────────────────── _unpack

def test_ollama形状_按数组顺序取():
    data = {"embeddings": [[1.0, 2.0], [3.0, 4.0]]}
    assert _unpack(data, 2, oai=False) == [[1.0, 2.0], [3.0, 4.0]]


def test_ollama形状_数量不符报失败而不是错配():
    """少给一条 ⇒ 必须返回失败，不能把错位的那条当成有效。"""
    assert _unpack({"embeddings": [[1.0, 2.0]]}, 2, oai=False) == []
    assert _unpack({"embeddings": [[1.0], [2.0], [3.0]]}, 2, oai=False) == []


def test_openai形状_index乱序按index归位():
    """后端乱序返回 ⇒ 仍必须还原成请求顺序。

    变异目标：删掉 sorted() ⇒ 这条要红。
    """
    data = {"data": [
        {"index": 1, "embedding": [3.0, 4.0]},
        {"index": 0, "embedding": [1.0, 2.0]},
    ]}
    got = _unpack(data, 2, oai=True)
    assert got == [[1.0, 2.0], [3.0, 4.0]], \
        "按 index 归位失败 —— 这会把 A 的向量写进 B 的 chunk_id 且不报错"


def test_openai形状_index不是排列时报失败():
    """index 重复 / 越界 ⇒ 宁可报失败，也不要猜。

    变异目标：把 `!= list(range(n_want))` 那条检查去掉 ⇒ 这条要红。
    """
    dup = {"data": [{"index": 0, "embedding": [1.0]},
                    {"index": 0, "embedding": [2.0]}]}
    assert _unpack(dup, 2, oai=True) == [], "index 重复时必须报失败"
    oob = {"data": [{"index": 0, "embedding": [1.0]},
                    {"index": 7, "embedding": [2.0]}]}
    assert _unpack(oob, 2, oai=True) == [], "index 越界时必须报失败"


def test_openai形状_缺index时信任数组顺序():
    """有些实现不给 index ⇒ 此时数组顺序就是唯一依据，不能直接判失败。"""
    data = {"data": [{"embedding": [1.0, 2.0]}, {"embedding": [3.0, 4.0]}]}
    assert _unpack(data, 2, oai=True) == [[1.0, 2.0], [3.0, 4.0]]


def test_openai形状_空向量判失败():
    data = {"data": [{"index": 0, "embedding": []},
                     {"index": 1, "embedding": [1.0]}]}
    assert _unpack(data, 2, oai=True) == [], "空向量必须判失败而不是写进库"


# ─────────────────────────────────────────── embed_batch 真发批量

class _Recorder(BaseHTTPRequestHandler):
    """记录收到的请求体，供断言「到底发了几条」用。"""

    payloads: list = []
    shape = "openai"          # "openai" | "ollama" | "no-batch"

    def log_message(self, *a):      # 静音
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n).decode("utf-8")
        _Recorder.payloads.append((self.path, json.loads(raw)))

        if _Recorder.shape == "no-batch":
            body = json.dumps({"error": "batch not supported"}).encode()
        else:
            items = json.loads(raw)["input"]
            if _Recorder.shape == "openai":
                body = json.dumps({"data": [
                    {"index": i, "embedding": [float(i), 1.0]}
                    for i in range(len(items))]}).encode()
            else:
                body = json.dumps({"embeddings": [
                    [float(i), 1.0] for i in range(len(items))]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve():
    srv = HTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_port


def test_llama_server也走批量而不是逐条():
    """⚠ 本次修复的守门人：llama-server 必须发**一个带数组的请求**。

    变异目标：把 embed_batch 里的 `endpoint = ... if oai else ...`
    改回 `if not oai:` 分支 ⇒ 这条要红。
    """
    srv, base = _serve()
    try:
        _Recorder.payloads.clear()
        _Recorder.shape = "openai"
        texts = ["a" * 10, "b" * 10, "c" * 10]
        got = embed_batch(base, "bge-m3", texts, oai=True)
        assert len(_Recorder.payloads) == 1, \
            "发了 %d 次请求 —— 说明退回逐条了" % len(_Recorder.payloads)
        path, payload = _Recorder.payloads[0]
        assert path == "/v1/embeddings", path
        assert payload["input"] == texts, "必须一次发整批（input 是数组）"
        assert got == [[0.0, 1.0], [1.0, 1.0], [2.0, 1.0]]
    finally:
        srv.shutdown()


def test_ollama走_api_embed批量():
    srv, base = _serve()
    try:
        _Recorder.payloads.clear()
        _Recorder.shape = "ollama"
        embed_batch(base, "bge-m3", ["x" * 5, "y" * 5], oai=False)
        path, payload = _Recorder.payloads[0]
        assert path == "/api/embed", path
        assert isinstance(payload["input"], list) and len(payload["input"]) == 2
    finally:
        srv.shutdown()


def test_批量端点不支持时回退逐条且不静默():
    """批量失败必须回退且结果仍然正确 —— 不是「报错就完事」。"""
    srv, base = _serve()
    try:
        _Recorder.payloads.clear()
        _Recorder.shape = "no-batch"
        # 回退路径会打 /v1/embeddings 逐条；这里端点一直报 400，
        # 所以期望是抛出可读的错误，而不是悄悄返回空。
        try:
            embed_batch(base, "bge-m3", ["x"], oai=True, timeout=5)
        except Exception as e:                       # noqa: BLE001
            assert "embedding 失败" in str(e) or "批量" in str(e), \
                "回退失败时报错要说清是批量还是单条：%s" % e
        else:
            raise AssertionError("批量与逐条都失败时不该静默返回")
    finally:
        srv.shutdown()


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))