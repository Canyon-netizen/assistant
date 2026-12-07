"""联网搜索的失败信息必须说清是「源坏了」还是「源没事但没结果」。

背景（2026-10-02 实测）
----------------------
只配了 arxiv 一个源（另外 4 个凭据源默认全空），用一条中文 query 检索，
改前返回的是：

    所有搜索 provider 均失败 → arxiv: arxiv 没有匹配到论文

事实是**源是好的，只是这条没搜到**。说成「全部失败」会把排查方向
直接带偏 —— 用户会去查网络、查 API key、查服务挂了，而问题在查询词本身。

两层成因，都得堵住：
  1. `skills/network/web_search.py` 的 arxiv provider 把「零结果」**抛成异常**，
     于是被上层的 `except Exception` 当成 provider 失败收走。
  2. `app/backend/chat.py` 又在已经准确的说明前面套了一句
     「搜索源全部失败 → 」，把刚纠正过来的信息又推翻了 ——
     实测输出曾长这样：
        搜索源全部失败 → 搜索源可用，但没有匹配到结果 → arxiv: empty

⚠ 本文件不许真联网。provider 用桩替身，只验**信息怎么被分类和拼装**，
不验任何源的检索能力。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import skills.network.web_search as ws  # noqa: E402
import app.backend.chat as chat  # noqa: E402


@pytest.fixture
def only_arxiv(monkeypatch):
    """把 provider 集合压到只剩 arxiv，并替掉它的实现。"""
    monkeypatch.setattr(ws, "PROVIDERS", {"arxiv": lambda **kw: []})
    monkeypatch.setattr(ws, "resolve_order", lambda p=None: ["arxiv"])
    return ws


def _run(ws_mod, monkeypatch, impl, **kw):
    """替掉 arxiv provider 的实现再跑一遍。

    ⚠ monkeypatch 必须走 pytest 的 fixture 参数，不能现场 new 一个 ——
    现场 new 的实例没人负责还原，patch 会泄漏到后续用例
    （本文件第一版就是这么写的，能过但脏）。
    """
    monkeypatch.setattr(ws_mod, "PROVIDERS", {"arxiv": impl})
    return ws_mod.run(ws.WebSearchInput(query="注意力机制", max_results=3, **kw))


def test_零结果不算源失败(only_arxiv, monkeypatch):
    """provider 返回空列表 ⇒ 说的是「没匹配到」，不是「源出错」。"""
    out = _run(only_arxiv, monkeypatch, lambda **kw: [])
    assert out.ok is False, "零结果当然不算成功"
    assert "没有匹配到结果" in out.error
    assert "出错" not in out.error, f"零结果被说成了源出错：{out.error}"
    assert out.errors == ["arxiv: empty"]


def test_真出错要说源出错(only_arxiv, monkeypatch):
    """provider 抛异常 ⇒ 明确说「搜索源出错」。

    这是上一条的对照：两条都过，才说明分类真的在起作用。
    """

    def boom(**kw):
        raise RuntimeError("HTTP Error 503")

    out = _run(only_arxiv, monkeypatch, boom)
    assert "搜索源出错" in out.error, out.error
    assert "没有匹配到结果" not in out.error


def test_零结果不是异常_不污染errors为异常串(only_arxiv, monkeypatch):
    """「arxiv 没有匹配到论文」不该再出现在信息里 —— 它已被空列表取代。"""

    def no_match(**kw):
        return []

    out = _run(only_arxiv, monkeypatch, no_match)
    joined = " | ".join(out.errors)
    assert "没有匹配到论文" not in joined
    assert "empty" in joined


def test_未尝试不算没结果(only_arxiv, monkeypatch):
    """预算耗尽/未知源是**第三种**：压根没轮到它，不该说成「没匹配到」。"""
    monkeypatch.setattr(ws, "resolve_order", lambda p=None: ["arxiv", "bocha"])
    monkeypatch.setattr(ws, "PROVIDERS", {"arxiv": lambda **kw: []})
    out = ws.run(ws.WebSearchInput(query="x", max_results=1, deadline_ms=1))
    # 预算 1ms ⇒ arxiv 大概率也没轮到；至少不能出现「搜索源出错」
    assert "搜索源出错" not in out.error, out.error


def test_chat层不再套一层全部失败(monkeypatch):
    """chat.py 不能在准确说明前面再糊一句「搜索源全部失败」。

    ⚠ 这条要打的是**产出这个字符串的函数**，不是文件文本 ——
    文件里必然还留着「全部失败」这四个字（测试自己的 docstring 也有），
    全文搜索会永远命中。
    """

    class _Out:
        def __init__(self):
            self.results = [{ws.ERROR_KEY: "搜索源可用，但没有匹配到结果 → arxiv: empty"}]
            self.provider_used = ""
            self.total_ms = 1
            self.ok = False
            self.error = "搜索源可用，但没有匹配到结果 → arxiv: empty"
            self.errors = ["arxiv: empty"]

    monkeypatch.setattr(ws, "WebSearchOutput", _Out)
    monkeypatch.setattr(ws, "from_dict", lambda d: _Out())
    monkeypatch.setattr(ws, "to_dict", lambda o: {"error": o.error})
    monkeypatch.setattr(ws, "run", lambda inp: _Out())

    r = chat.search_web("注意力机制", max_results=2)
    assert "全部失败" not in (r.get("error") or ""), (
        f"chat 层又套回了误导性前缀：{r.get('error')}"
    )
    assert "没有匹配到结果" in (r.get("error") or "")


# ──────────────────────────────────────────────────────────────────
# ⚠ 上面几条用桩替掉了整个 arxiv provider，于是**我改的那段真实代码
# 一次都没被执行** —— M1 变异（把 `return []` 改回 raise）就是这么活下来的。
# 教训：替身会把整条链变成没人验。下面这组直接调真的 _arxiv()。
# ──────────────────────────────────────────────────────────────────


def test_真arxiv_provider零结果返回空列表而不是抛异常(monkeypatch):
    """真 _arxiv() 遇到零结果 ⇒ 返回 []，**不抛**。

    抛了就会被上层 `except Exception` 当成 provider 失败，
    信息又变回「源出错」—— 那正是这次要修的东西。
    """
    import skills.research.arxiv_search as ax

    monkeypatch.setattr(ax, "run", lambda **kw: [])      # 零匹配
    monkeypatch.setattr(ws, "_ARXIV_CACHE", {})          # 绕开结果缓存
    # 相关性闸门：query 用英文词元，避免撞上「no_terms」那条**故意**的 raise
    out = ws._arxiv("attention mechanism", 3)
    assert out == [], f"零结果应当返回空列表，实际 {out!r}"


def test_真arxiv_provider零结果不会走到except分支(monkeypatch):
    """同一个零结果，跑完整 run()，errors 里不该出现异常串。"""
    import skills.research.arxiv_search as ax

    monkeypatch.setattr(ax, "run", lambda **kw: [])
    monkeypatch.setattr(ws, "_ARXIV_CACHE", {})
    monkeypatch.setattr(ws, "PROVIDERS", {"arxiv": ws._arxiv})   # 用真的那个
    monkeypatch.setattr(ws, "resolve_order", lambda p=None: ["arxiv"])

    out = ws.run(ws.WebSearchInput(query="attention mechanism", max_results=3))
    joined = " | ".join(out.errors)
    assert "没有匹配到论文" not in joined, f"又变回异常了：{joined}"
    assert out.errors == ["arxiv: empty"], out.errors
    assert "搜索源出错" not in out.error
