"""入库侧 embedding 的地址与端点形状必须与检索侧同源（2026-10-07）。

## 为什么要有这三条

`indexer/pipeline.py::_embed` 原先把后端**整个硬编码**成一行：

    url = "http://localhost:11434/api/embeddings"

而检索侧早在 2026-10-06 就有 `resolve_embed_url()`（认 `PAPER_EMBED_URL`）
+ `detect_backend()`（认端点形状）。**两侧分家**。

分家的后果不是"风格不一致"，是**每晚一次静默降级**：

| | 检索侧 | 入库侧（修之前） |
|---|---|---|
| 地址 | `PAPER_EMBED_URL` > 11434 | 写死 11434 |
| 端点形状 | `detect_backend()` 认 | 写死 ollama `/api/embeddings` |

本机 `11434` 是官方 Ollama.app，Metal 设备拿不到（连 4 KB 都分不出来，
**不是**显存不足）；能用的是手动起的 llama-server（`--device none`）
在 `11450`。于是入库侧每次都打空 —— 而 `indexer/pipeline.py:238` 的
`except Exception` 把它接住，打一行 `⚠️ embedding 不可用` 就**继续走完
入库**：论文照进库、块照建、FTS 照建，**只是没有向量**，界面上一个字
的提示都没有。

这是「**兜底路径救了场，判据就永远绿**」的实例：降级本身是对的
（FTS 检索不需要向量），但**不该由一个够不着的硬编码地址触发**，
而"有没有降级"这件事从产物上完全看不出来。

## 每条判据的「什么样的坏数据能让它变红」

| 判据 | 变异 |
|---|---|
| T1 认 `PAPER_EMBED_URL` | 还原成写死 11434 ⇒ 红 |
| T2 端点形状由 `detect_backend()` 给 | 写死 `/api/embeddings` + `oai=False` ⇒ 红 |
| T3 后端不可用时如实抛，且说清是哪个 base | 吞掉 / 报含糊错误 ⇒ 红 |
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.embed_limits import Backend  # noqa: E402
import indexer.pipeline as P  # noqa: E402


@pytest.fixture()
def probe(monkeypatch):
    """把 `detect_backend` / `embed_one` 换成探针，记录 pipeline 实际怎么调。

    ⚠ `_embed` 是在**函数体内** `from core.embed_limits import ...` 的，
    所以这里替换模块属性即可命中 —— 若哪天它改成 import 期绑定，
    本文件会**静默失去作用**（探针收不到调用但不报错）。
    ⇒ T2 断言 `calls` 非空，正是为了守住这一点。
    """
    calls = {"detect": [], "embed": []}

    def fake_detect(base, timeout=8):
        calls["detect"].append(base)
        return Backend("llama-server", "/v1/embeddings", True,
                       ["/models/bge-m3.gguf"], "paths")

    # ⚠⚠ 2026-10-07：`base` 是新加的关键字参数，且**必须显式接受**。
    #
    # 起因：`embed_one` 原来靠 `url.rsplit("/", 1)[0]` 反推 base，
    # 而反推值一旦与 `detect_backend` 用的真 base 漂移，失败记忆就会
    # **记到另一个 key 上**，短路对真端点不生效。所以改成调用方直接传。
    #
    # ⚠ 这一版签名写死了参数名，结果我加了 `base` 之后**整份文件 5 条全红**
    #   （TypeError: unexpected keyword argument 'base'）——
    #   而新判据全绿、台架 12/12 转红。**又一次「替身与实现漂移」**，
    #   与 CLAUDE.md 记的「判据按自己想象的格式读数据」同一族。
    #
    # ⇒ 故用 `**kw` 收下：后端再加参数时，这份判据**不会**整体失效。
    #   这不是偷懒 —— 判据关心的是「url/形状/model」三件事，
    #   `base` 传没传对它无所谓，不该因为多一个无关参数就整体报废。
    def fake_embed_one(url, model, text, timeout=120, ladder=None, oai=False,
                       **kw):
        calls["embed"].append({"url": url, "model": model, "oai": oai,
                               "text": text, "base": kw.get("base")})
        return [0.1] * 1024, 0, ""

    import core.embed_limits as EL
    monkeypatch.setattr(EL, "detect_backend", fake_detect)
    monkeypatch.setattr(EL, "embed_one", fake_embed_one)
    return calls


# ── T1：认 PAPER_EMBED_URL ───────────────────────────────────────
def test_T1_honors_env_var(probe, monkeypatch):
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:11450")
    P._embed(["hello"])
    assert probe["detect"], "detect_backend 一次没被调用 ⇒ 探针已失效"
    assert probe["detect"][0] == "http://127.0.0.1:11450", \
        f"没认 PAPER_EMBED_URL，打的是 {probe['detect'][0]}"


def test_T1b_env_change_visible_to_same_process(probe, monkeypatch):
    """改 env 后**不重新导入**也必须立刻生效（不许绑成 import 期常量）。"""
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:11450")
    P._embed(["a"])
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:11499")
    P._embed(["b"])
    assert probe["detect"][-1] == "http://127.0.0.1:11499", \
        f"env 改了但仍打 {probe['detect']}"


# ── T2：端点形状由 detect_backend() 给，不是写死 ollama ──────────
def test_T2_endpoint_shape_from_detected_backend(probe):
    """探针报告 llama-server ⇒ 必须用 `/v1/embeddings` + oai=True。"""
    P._embed(["hello"])
    assert probe["embed"], "embed_one 一次没被调用 ⇒ 探针已失效"
    got = probe["embed"][0]
    assert got["url"].endswith("/v1/embeddings"), \
        f"端点写死成 ollama 形状了：{got['url']}"
    assert got["oai"] is True, \
        f"载荷形状没跟着后端变（llama-server 要 oai=True）：{got}"


def test_T2b_ollama_backend_still_uses_native_shape(probe, monkeypatch):
    """反向：探针报告 ollama ⇒ 必须回到 `/api/embeddings` + oai=False。"""
    import core.embed_limits as EL
    monkeypatch.setattr(EL, "detect_backend",
                        lambda base, timeout=8: Backend(
                            "ollama", "/api/embeddings", False,
                            ["bge-m3:latest"], "names"))
    P._embed(["hello"])
    got = probe["embed"][0]
    assert got["url"].endswith("/api/embeddings"), got["url"]
    assert got["oai"] is False, f"ollama 形状不该带 oai=True：{got}"


# ── T3：后端不可用时如实抛，且说清是哪一道不过 ──────────────────
def test_T3_unavailable_backend_raises_with_base(probe, monkeypatch):
    import core.embed_limits as EL
    monkeypatch.setattr(EL, "detect_backend",
                        lambda base, timeout=8: Backend(
                            "unavailable",
                            error="连不上 %s：Connection refused" % base))
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:11434")
    with pytest.raises(RuntimeError) as e:
        P._embed(["hello"])
    msg = str(e.value)
    assert "11434" in msg, f"没说是哪个地址不可用：{msg}"
    assert "Connection refused" in msg, f"丢了后端给的真因：{msg}"
    assert not probe["embed"], \
        "后端认不出来还照样发请求 ⇒ 拿到的报错会指向别的方向"


def test_T3b_per_item_failure_names_endpoint(probe, monkeypatch):
    """单条 embed 失败时，报错要带 base + 端点，而不是只说「失败」。"""
    import core.embed_limits as EL
    monkeypatch.setattr(EL, "embed_one",
                        lambda url, model, text, **kw: (None, 0, "HTTP 500"))
    with pytest.raises(RuntimeError) as e:
        P._embed(["hello"])
    msg = str(e.value)
    assert "/v1/embeddings" in msg, f"报错没说是哪个端点：{msg}"
    assert "HTTP 500" in msg, f"丢了真因：{msg}"


def test_T3c_success_path_returns_all_vectors(probe):
    """守 happy path 没被上面几条带坏（降级/形状改写很容易顺手改坏返回）。"""
    vecs = P._embed(["a", "b", "c"])
    assert len(vecs) == 3 and all(len(v) == 1024 for v in vecs), vecs