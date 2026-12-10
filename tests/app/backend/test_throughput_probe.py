"""生成吞吐体检（/api/llm/throughput）判据。

本文件存在的理由：旧的 `benchmark_model` 报的 `tokens_per_s` 把
**模型加载时间**算进了分母，而字段名叫 tok/s。
⇒ 核心判据 N1 直接钉「加载时间占比再大也不能影响 decode tok/s」。

全部用假 ollama（真 HTTP、真 socket）跑真代码路径，
不在测试里重写一遍逻辑 —— 副本测不出真代码的回归。
"""
from __future__ import annotations

import json
import http.server
import socketserver
import threading

import pytest

from app.backend.installer import (
    _MIN_EVAL_TOKENS,
    _model_context_length,
    _ns,
    _time_split,
    _throughput_advice,
    probe_throughput,
    register_throughput_routes,
)


# ── 假 ollama ──────────────────────────────────────────────────────

class _FakeOllama(http.server.BaseHTTPRequestHandler):
    """按 ``server.mode`` 返回不同的 Metrics —— 覆盖全部分支。"""

    def log_message(self, *a):        # noqa: D401 —— 静音
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send(200, {"models": [
                {"name": "qwen3:8b", "size": 5_200_000_000},
                {"name": "bge-m3:latest", "size": 1_157_671_200},
            ]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        mode = self.server.mode
        if self.path == "/api/show":
            self._send(200, {
                "details": {"quantization_level": "Q4_K_M",
                            "parameter_size": "8.0B"},
                "model_info": {"llama.context_length": 32768},
            })
            return
        if self.path != "/api/chat":
            self._send(404, {"error": "nf"})
            return

        msgs = body.get("messages")
        if msgs == []:                # 官方定义的「只加载不生成」= 预热
            self._send(200, {"message": {"content": ""}, "done": True,
                             "done_reason": "load"})
            return
        if mode == "upstream_error":
            status, error = self.server.upstream_error
            self._send(status, {"error": error})
            return
        if mode == "not_chat":
            self._send(400, {"error": "does not support chat"})
            return
        if mode == "load_failed":
            # 预热已经过了，正式生成才失败 —— 真机上也常见（内存吃紧被 OOM 掉）
            self._send(500, {"error": "inference: insufficient system memory"})
            return
        if mode == "no_metrics":
            self._send(200, {"message": {"content": "1"}, "done": True})
            return
        if mode == "zero_duration":
            self._send(200, {"message": {"content": "ok"}, "done": True,
                             "eval_count": 100, "eval_duration": 0,
                             "total_duration": 1e9})
            return
        if mode == "tiny":
            self._send(200, {"message": {"content": "1"}, "done": True,
                             "eval_count": 3, "eval_duration": 2e9,
                             "prompt_eval_count": 20, "prompt_eval_duration": 1e9,
                             "load_duration": 1e9, "total_duration": 4.1e9})
            return
        # 正常：eval_duration 10.7s / 128 token；load 故意给很大（30s）
        self._send(200, {
            "message": {"content": "1\n2\n3"}, "done": True,
            "eval_count": 128, "eval_duration": 10.7e9,
            "prompt_eval_count": 24, "prompt_eval_duration": 0.4e9,
            "load_duration": 30e9, "total_duration": 41.2e9,
        })


@pytest.fixture
def ollama():
    srv = socketserver.TCPServer(("127.0.0.1", 0), _FakeOllama)
    srv.mode = "ok"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


def _run(srv, model="qwen3:8b", **kw):
    srv.mode = kw.pop("mode", "ok")
    return probe_throughput(kw.pop("base"), model,
                            num_predict=kw.pop("num_predict", 128),
                            timeout=kw.pop("timeout", 20))


# ── N1 核心不变量：tok/s 里不含加载时间 ───────────────────────────

def test_n1_tps_excludes_load_time(ollama):
    """★ 本文件最要紧的一条。

    旧实现 `out_tokens / (含 load 的总耗时)` 在这里会得到 ~3.1；
    官方公式 eval_count/eval_duration 必须给 ~11.96。
    """
    srv, base = ollama
    r = _run(srv, base=base)
    assert r["state"] == "ok"
    # load 花了 30s，是 decode 的近 3 倍 —— 分母必须不受它影响
    assert r["measured"]["load_duration_s"] == 30.0
    assert r["measured"]["decode_tps"] == pytest.approx(128 / 10.7, rel=1e-3)
    # 反证：若误用 total_duration（把 30s 加载算进去），会得到 ~3.1
    assert r["measured"]["decode_tps"] > 128 / r["measured"]["total_duration_s"] * 3


def test_n1b_prefill_tps_is_separate_from_decode(ollama):
    """prefill 与 decode 必须**分两个字段**，不能混成一个 tok/s。"""
    srv, base = ollama
    m = _run(srv, base=base)["measured"]
    assert m["prefill_tps"] == pytest.approx(24 / 0.4, rel=1e-3)
    assert m["prefill_tps"] != m["decode_tps"]
    split = m["time_split_pct"]
    assert split["decode"] == pytest.approx(10.7 / 41.2 * 100, rel=1e-2)
    assert split["load"] == pytest.approx(30 / 41.2 * 100, rel=1e-2)


# ── N2 状态机：每态都要能对上用户能照做的下一步 ───────────────────

def test_state_ok(ollama):
    srv, base = ollama
    r = _run(srv, base=base)
    assert r["state"] == "ok" and r["measured"]["warm"] is True
    assert r["measured"]["quantization_level"] == "Q4_K_M"
    assert r["measured"]["declared_context_length"] == 32768
    assert r["measured"]["model_file_size_gb"] == 5.2


def test_state_not_chat_model_for_embedding_model(ollama):
    """bge-m3 能 embed 不能 chat —— 两种失败必须分开报。"""
    srv, base = ollama
    r = _run(srv, "bge-m3", base=base, mode="not_chat")
    assert r["state"] == "not_chat_model"
    assert "嵌入模型" in r["fix"]
    assert r["measured"]["decode_tps"] is None


def test_state_insufficient_sample(ollama):
    """样本太少：数字算得出来，但**必须说不可信**。"""
    srv, base = ollama
    r = _run(srv, base=base, mode="tiny")
    assert r["state"] == "insufficient_sample"
    assert r["measured"]["eval_count"] == 3 < _MIN_EVAL_TOKENS
    assert "不可信" not in r["fix"]        # 修法指向重测
    assert str(_MIN_EVAL_TOKENS) in r["error"]


def test_state_no_metrics_when_duration_missing(ollama):
    srv, base = ollama
    r = _run(srv, base=base, mode="no_metrics")
    assert r["state"] == "no_metrics"
    assert r["measured"]["decode_tps"] is None     # 不是 0，也不是 inf


def test_state_no_metrics_when_duration_zero(ollama):
    """⚠ 分母为 0：绝不能算出 Infinity 当答案。"""
    srv, base = ollama
    r = _run(srv, base=base, mode="zero_duration")
    assert r["state"] == "no_metrics"
    assert r["measured"]["decode_tps"] is None
    assert r["measured"]["eval_count"] == 100       # 计数仍在，只是不给速度


def test_state_unknown_model(ollama):
    srv, base = ollama
    r = _run(srv, "not-installed:1b", base=base)
    assert r["state"] == "unknown_model"
    assert "ollama pull not-installed:1b" in r["fix"]


def test_state_unavailable_when_port_dead():
    r = probe_throughput("http://127.0.0.1:1", "qwen3:8b", timeout=5)
    assert r["state"] == "unavailable"
    assert r["measured"] == {}


def test_state_load_failed(ollama):
    """预热过了、正式生成才失败 ⇒ 必须归到 load_failed 而不是 no_metrics。"""
    srv, base = ollama
    r = _run(srv, base=base, mode="load_failed")
    assert r["state"] == "load_failed"
    assert r["error"] == "Ollama 报告可用系统内存不足"
    assert "释放系统内存" in r["fix"]
    assert r["measured"]["decode_tps"] is None
    assert r["measured"]["warm"] is True


def test_load_failure_is_not_confused_with_embedding_model(ollama):
    """⚠ 两者的处方相反：一个是换模型，一个不是 —— 不能混成一句。"""
    srv, base = ollama
    a = _run(srv, base=base, mode="load_failed")
    b = _run(srv, "bge-m3", base=base, mode="not_chat")
    assert a["state"] != b["state"]
    assert "嵌入模型" not in (a.get("fix") or "")
    assert "嵌入模型" in b["fix"]


# ── N3 「读不到」必须与「读到」严格分开 ───────────────────────────

def test_unknown_block_is_always_present_and_flagged(ollama):
    """serve 启动时才定的项，API 一个都不返回 ⇒ 必须显式列出。"""
    srv, base = ollama
    for mode in ("ok", "no_metrics", "tiny"):
        r = _run(srv, base=base, mode=mode)
        assert r["unknown"], f"{mode} 态丢了 unknown 块"
        labels = {u["label"] for u in r["unknown"]}
        assert {"KV cache 量化", "Flash Attention",
                "默认上下文长度", "并行槽位数"} <= labels
        for u in r["unknown"]:
            assert u["env"].startswith("OLLAMA_")
            assert u["why"], "每项都要说清为什么读不到"


def test_measured_and_unknown_are_not_mixed(ollama):
    """unknown 里不许塞实测值 —— 「读不到」不能被渲染成「已生效」。"""
    srv, base = ollama
    r = _run(srv, base=base)
    unknown_keys = {u["key"] for u in r["unknown"]}
    assert unknown_keys.isdisjoint(set(r["measured"]))
    for u in r["unknown"]:
        assert "value" not in u and "enabled" not in u


# ── N4 建议必须能回答「凭什么」 ─────────────────────────────────────

def test_advice_requires_f16_to_trigger(ollama):
    """Q4_K_M 不该被建议再换量化 —— 那是无据的建议。"""
    srv, base = ollama
    advice = _run(srv, base=base)["measured"]["advice"]
    assert not [a for a in advice if "Q4_K_M" in a["title"]]


def test_advice_f16_points_at_quantization():
    m = {"decode_tps": 5.0, "quantization_level": "F16",
         "time_split_pct": {"load": 10.0, "prefill": 5.0, "decode": 80.0}}
    advice = _throughput_advice(m, "discrete")
    assert advice and "Q4_K_M" in advice[0]["title"]
    assert advice[0]["why"], "建议必须带理由，否则是空口"


def test_advice_low_tps_only_on_unified_memory():
    """⚠ 低 tok/s 的处方在独立显卡上是错的（不是没卸载）⇒ 只在统一内存上给。"""
    m = {"decode_tps": 4.0, "quantization_level": "Q4_K_M",
         "time_split_pct": {"load": 5.0, "prefill": 5.0, "decode": 88.0}}
    assert not [a for a in _throughput_advice(m, "discrete") if "统一内存" in a["title"]]
    assert [a for a in _throughput_advice(m, "unified") if "统一内存" in a["title"]]


def test_advice_low_load_share_says_keep_alive():
    m = {"decode_tps": 30.0, "quantization_level": "Q4_K_M",
         "time_split_pct": {"load": 70.0, "prefill": 2.0, "decode": 25.0}}
    advice = _throughput_advice(m, "unified")
    assert any("常驻" in a["how"] for a in advice)


# ── N5 纯函数边界 ──────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [None, 0, -1, "", "abc", [], {}])
def test_ns_never_returns_zero_or_junk(bad):
    """⚠ 缺失/非数必须 None —— 0 会被下游当分母，算出天文数字。"""
    assert _ns(bad) is None


def test_ns_converts_nanoseconds():
    assert _ns(1_500_000_000) == pytest.approx(1.5)


def test_time_split_partial_degrades_per_field():
    """⚠ 局部降级要做全：load 读不到不能让整个 breakdown 消失。"""
    s = _time_split(10.0, None, 1.0, 5.0)
    assert s["load"] is None
    assert s["prefill"] == pytest.approx(10.0)
    assert s["decode"] == pytest.approx(50.0)


def test_time_split_all_missing():
    assert _time_split(None, None, None, None) == {
        "load": None, "prefill": None, "decode": None, "overhead": None}


def test_model_context_length_reads_suffix_key():
    assert _model_context_length({"llama.context_length": 8192}) == 8192
    assert _model_context_length({"qwen3.context_length": 40960}) == 40960
    assert _model_context_length({"general.architecture": "llama"}) is None
    assert _model_context_length({}) is None
    assert _model_context_length(None) is None


# ── N6 路由真的挂上了 ──────────────────────────────────────────────

@pytest.mark.parametrize(("status", "upstream", "state", "error"), [
    (500, "inference: insufficient system memory", "load_failed", "Ollama 报告可用系统内存不足"),
    (500, "model requires more system memory (9 GiB) than is available (8 GiB)",
     "load_failed", "Ollama 报告可用系统内存不足"),
    (400, "model does not support generate", "not_chat_model", "该模型不支持对话生成"),
    (500, "unexpected inference failure", "load_failed", "请求处理失败，请稍后重试"),
])
def test_route_diagnostics_do_not_expose_upstream_error(ollama, status, upstream, state, error):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    register_throughput_routes(app)
    srv, base = ollama
    srv.mode = "upstream_error"
    private_detail = "/private/ollama/model"
    srv.upstream_error = status, f"{upstream}: {private_detail}"
    response = TestClient(app).get("/api/llm/throughput",
                                   params={"base": base, "model": "qwen3:8b"})
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == state
    assert body["error"] == error
    assert body["measured"]["decode_tps"] is None
    assert private_detail not in response.text


def test_route_registered(ollama):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    register_throughput_routes(app)
    srv, base = ollama
    r = TestClient(app).get("/api/llm/throughput",
                            params={"base": base, "model": "qwen3:8b"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["state"] == "ok"
    assert body["measured"]["decode_tps"] == pytest.approx(128 / 10.7, rel=1e-3)