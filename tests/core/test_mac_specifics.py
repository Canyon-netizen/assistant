"""这台 Mac 的两件特性 —— 2026-10-06 新增，判据此前为零。

## ① 检索侧必须自己认后端（不是只有探针认）

实测本机（M4 Pro / 48GB）的真实形状：**同一个端口 `11434` 上可能跑着
两种后端**，而它们的端点与载荷形状不同：

| | ollama | llama-server |
|---|---|---|
| `/api/embeddings` | 200 | **404** |
| `/v1/embeddings` | 404 | 200 |
| 载荷 | `{"prompt": 文本}` | `{"input": [文本]}` |

`PaperRetriever._embed_query` 原来硬编码 `/api/embeddings` ⇒
用户跑 llama-server（`--device none` 纯 CPU）时，它回 404 ⇒
**静默退化成纯 FTS** ⇒ 语义检索无声地没了，界面上一个字的解释都没有。

⇒ 同一个软件、同一个端口，**装法不同 ⇒ 语义检索静默消失**。

## ② Apple Silicon 的「装得下」不是同一个承诺

实测本机：**48 GB 统一内存**（GPU 与 CPU 共享同一块，不是显存 + 内存两块）。
于是「装不下」的失败模式也变了：

- 分立显存 GPU：装不下 ⇒ **报错很干脆**
- 统一内存（Apple Silicon）：装不下 ⇒ 照样跑起来，但开始 **swap**，
  tok/s 掉到个位数，**界面上没有任何地方会告诉用户**

所以「✓ 装得下」在 Mac 上若不补充说明，就是一句不完整的实话。
"""
import ast
import importlib.util
import pathlib
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="module")
def srch():
    spec = importlib.util.spec_from_file_location("_srch_mac", ROOT / "indexer" / "search.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["_srch_mac"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def inst():
    spec = importlib.util.spec_from_file_location(
        "_inst_mac", ROOT / "app" / "backend" / "installer.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["_inst_mac"] = m
    spec.loader.exec_module(m)
    return m


# ══════════════════════════════════════════════════════════
# ① 检索侧认后端
# ══════════════════════════════════════════════════════════

def test_retriever_does_not_hardcode_ollama_endpoint(srch):
    """⚠⚠ 硬编码 `/api/embeddings` ⇒ llama-server 那条 CPU 路完全用不上。

    ⚠ 第一版判据是 `assert '"/api/embeddings"' not in body`，当场判红 ——
    因为代码里**保留了一处兜底**：`detect_backend` 自己抛异常时
    （`be is None`）退回 ollama 默认。那处兜底是对的，
    删掉它反而会让探测失败变成「一次都不试」。

    ⇒ 收窄成「**主路径必须用探测到的端点**」，而兜底允许存在。
    """
    src = (ROOT / "indexer" / "search.py").read_text()
    tree = ast.parse(src)
    rt = [n for n in ast.walk(tree)
          if isinstance(n, ast.ClassDef) and n.name == "PaperRetriever"][0]
    q = [n for n in ast.walk(rt) if isinstance(n, ast.FunctionDef)
         and n.name == "_embed_query"][0]
    body = ast.get_source_segment(src, q) or ""

    assert "self._backend(" in body or "detect_backend" in body, \
        "_embed_query 没有先认后端"
    assert "be.endpoint" in body, \
        "主路径没有用探测到的端点 —— 认出 llama-server 也白认"
    assert "be.oai" in body, \
        "主路径没有用探测到的载荷形状 —— oai 的 input 数组发不出去"
    # 请求 URL 必须由变量拼，而不是写死一个字面量
    assert "self.ollama_url + endpoint" in body, \
        "请求 URL 仍然写死端点，探测结果没被用上"


def test_backend_detection_is_cached_but_not_forever(srch, monkeypatch, tmp_path):
    """⚠ 检索是**每条消息一次**的。每条多两个 HTTP 往返不可接受；
    但缓存永不过期又会在后端中途被换掉时一直对着死端口说话。

    ⚠ 变异台把 `max_age` 从 60 改成 `1e18` 时**判据没红** ——
    因为原来那条只 assert `"max_age" in body`，验的是「参数名在不在」
    而不是「它是不是个合理的值」。⇒ 改成**行为判据**：
    把缓存时间戳推到很久以前，看它到底会不会重新探测。
    """
    calls = []

    class _Be:
        kind = "ollama"; endpoint = "/api/embeddings"; oai = False

    import core.embed_limits as EL
    monkeypatch.setattr(EL, "detect_backend",
                        lambda base: (calls.append(1), _Be())[1])

    rt = srch.PaperRetriever(db_path=str(tmp_path / "x.db"))
    rt._backend(); rt._backend(); rt._backend()
    assert len(calls) == 1, f"缓存没生效，探测了 {len(calls)} 次 —— 每条消息多两个往返"

    # 把时间戳推到很久以前 ⇒ 必须重新探测
    rt._backend_at = rt._backend_at - 10 ** 7
    rt._backend()
    assert len(calls) == 2, \
        "缓存过了很久也不重新探测 —— 后端被换掉后会一直对着死端口说话"

    # 未过期时仍然不该重探
    rt._backend()
    assert len(calls) == 2, "没过期却重新探测了"


def test_retriever_uses_detected_endpoint_and_shape(srch, monkeypatch, tmp_path):
    """⚠ 真行为：认出 llama-server 就必须打 `/v1/embeddings` + oai=True。"""
    calls = []

    class _FakeBackend:
        kind = "llama-server"
        endpoint = "/v1/embeddings"
        oai = True

    rt = srch.PaperRetriever(db_path=str(tmp_path / "x.db"))
    monkeypatch.setattr(rt, "_backend", lambda *a, **k: _FakeBackend())

    import core.embed_limits as EL
    monkeypatch.setattr(EL, "embed_one",
                        lambda url, model, text, timeout=120, oai=False, **k:
                        (calls.append((url, oai)) or ([0.1] * 1024, 0, "")))
    v = rt._embed_query("怎么复现这个结果")
    assert v is not None and len(v) == 1024
    assert calls[0][0].endswith("/v1/embeddings"), \
        f"认出 llama-server 却打了 {calls[0][0]}"
    assert calls[0][1] is True, "载荷形状必须是 OpenAI 的 input 数组"


def test_retriever_degrades_when_backend_unavailable(srch, monkeypatch, tmp_path):
    """⚠ 后端不可用 ⇒ 诚实地退化成纯 FTS，**不崩**、也不假装有向量。"""
    class _Dead:
        kind = "unavailable"

    rt = srch.PaperRetriever(db_path=str(tmp_path / "x.db"))
    monkeypatch.setattr(rt, "_backend", lambda *a, **k: _Dead())
    assert rt._embed_query("随便问问") is None, \
        "后端不可达时还返回了向量 —— 那是要么读了缓存，要么编的"


# ══════════════════════════════════════════════════════════
# ② Apple Silicon 统一内存
# ══════════════════════════════════════════════════════════

def test_memory_model_reports_unified_on_this_mac(inst, monkeypatch):
    """⚠ 实测本机 = Apple Silicon 统一内存（M4 Pro / 48GB）。"""
    import platform as _p
    monkeypatch.setattr(_p, "system", lambda: "Darwin")
    monkeypatch.setattr(_p, "machine", lambda: "arm64")
    assert inst.memory_model() == "unified"


def test_memory_model_never_guesses(inst, monkeypatch):
    """⚠ 读不到就说 `unknown` —— **不猜**。

    「不知道内存是统一还是分立」与「是分立的」在界面上必须长得不一样：
    前者要说的是「给不出判断」，后者才是「放心装」。
    """
    import platform as _p
    monkeypatch.setattr(_p, "system", lambda: "Linux")
    assert inst.memory_model() == "discrete"

    monkeypatch.setattr(_p, "system", lambda: "Darwin")
    monkeypatch.setattr(_p, "machine", lambda: "i386")
    monkeypatch.setattr(inst.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("沙箱")))
    assert inst.memory_model() == "unknown", \
        "读不到却报了确定值 —— 那是在猜"


def test_suggestions_expose_memory_model(inst):
    """⚠ 前端要据此决定那句提醒显不显示，缺字段它就不显示。"""
    app = FastAPI()
    inst.register_installer_routes(app)
    with TestClient(app) as c:
        d = c.get("/api/llm/pull/suggestions").json()
    assert "memory_model" in d, "端点没给 memory_model —— 前端无法决定"
    assert "memory_model_note" in d
    assert d["memory_model"] in ("unified", "discrete", "unknown")


def test_unified_machine_gets_the_swap_warning(inst, monkeypatch):
    """⚠⚠ 统一内存机器上「✓ 装得下」必须补一句 swap 的后果。

    分立显存上装不下会**报错**；统一内存上装不下是**变慢**，
    而变慢没有任何地方会告诉用户 —— 他只会觉得「这机器怎么这么慢」。
    """
    import platform as _p
    monkeypatch.setattr(_p, "system", lambda: "Darwin")
    monkeypatch.setattr(_p, "machine", lambda: "arm64")
    app = FastAPI()
    inst.register_installer_routes(app)
    with TestClient(app) as c:
        d = c.get("/api/llm/pull/suggestions").json()
    assert d["memory_model"] == "unified"
    assert d["memory_model_note"], "统一内存机器没给提醒"
    fit = [m for m in d["models"] if m.get("fits") is True]
    assert fit, "这台机器应该有装得下的模型"
    for m in fit:
        assert m.get("why"), \
            f"{m['tag']} 标着装得下却没有提醒 —— 统一内存上「装得下」≠「独占得到」"


def test_discrete_machine_does_not_get_unified_wording(inst, monkeypatch):
    """⚠ 否定控制：分立显存机器上**不该**出现统一内存那套说法。
    反过来也说（把统一内存的话发给一台有独立显存的机器）是错的。"""
    import platform as _p
    monkeypatch.setattr(_p, "system", lambda: "Linux")
    app = FastAPI()
    inst.register_installer_routes(app)
    with TestClient(app) as c:
        d = c.get("/api/llm/pull/suggestions").json()
    assert d["memory_model"] == "discrete"
    assert d["memory_model_note"] is None


def test_frontend_shows_unified_note_only_when_backend_says_so():
    """⚠ 载荷算对了还得投出去。前端必须**真的**用 memory_model_note。"""
    src = (ROOT / "app" / "frontend" / "js" / "model-manager.js").read_text()
    assert "memory_model_note" in src, \
        "前端没读 memory_model_note —— 后端算好了的那句提醒没人看"
    assert "memory_model === 'unified'" in src or \
           'memory_model === "unified"' in src, \
        "前端没有按 memory_model 分支 —— 会在分立显存机器上乱说统一内存"