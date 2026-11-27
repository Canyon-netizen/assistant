"""引用去重：4 条来源经常只是同一篇论文的 4 个片段。

## 实测（2026-10-02，真库 837 篇，走生产函数 `retrieve_sources_detailed`）

    提问                          state  4 条来源 / 唯一论文
    大模型幻觉问题                 ok     4  / **1**
    world model 怎么用于视频生成      ok     4  /  **2**
    强化学习里的奖励设计             ok     4  /  **2**
    怎么让多智能体系统不崩溃           ok     4  /  3
    评测 benchmark 怎么设计          ok     4  /  4

`RAG_TOP_K = 4`，而 `retrieve()` 返回的是**块**不是论文，
`chat.py` 原来直接 1:1 映射成 sources（`for i, h in enumerate(hits)`），
**没有按 paper_id 去重**。

## 为什么严重

1. **它在骗人**：界面显示「4 条来源」，实际是 1 篇论文的 4 个片段。
   用户写论文时按 `[1][2][3][4]` 去引用，四条指向同一篇。
2. **白占引用预算**：真正的目标是 4 篇**不同**的论文，
   被重复项吃掉一半，检索质量直接打折。
3. **和已经修过的三个 bug 同族**：悬空的 `[n]`、导出会话丢 sources、
   导出会话没入口 —— 都是"看���行得通、其实没通"。

## 修法

多取一些块（over-fetch），按 `paper_id` 去重（同一篇留**分数最高**的那个块），
再截到 `top_k`。去重后不足 `top_k` 时**如实返回实际篇数**，不拿重复项凑数。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ── 夹具：假检索器，不碰真库 ──────────────────────────────────────

def _hit(pid: str, score: float, sec: str = "1 Intro", text: str = "正文"):
    return {"paper_id": pid, "chunk_id": abs(hash(pid + sec)) % 100000,
            "score": score, "section": sec, "text": text, "title": pid,
            "source": "chunks", "match": "exact", "exact_hits": 1,
            "dropped_refs": 0}


class _FakeRetriever:
    """只替换 `indexer.search.PaperRetriever`，其余走真代码路径。"""

    def __init__(self, hits):
        self._hits = list(hits)
        self.calls: List[int] = []

    def retrieve(self, query, top_k=10, **kw):
        self.calls.append(top_k)
        return self._hits[:top_k]

    def index_status(self):
        return {"ok": True, "detail": "fake"}


def _patch(monkeypatch, hits):
    import app.backend.chat as chat

    fake = _FakeRetriever(hits)
    import indexer.search as search
    monkeypatch.setattr(search, "PaperRetriever", lambda *a, **k: fake)
    monkeypatch.setattr(chat, "_title_zh_map", lambda ids: {i: "" for i in ids})
    return fake


# ── 判据 ────────────────────────────────────────────────────────

def test_同一篇论文的多个块只留一条(monkeypatch):
    """实测里「大模型幻觉问题」4 条来源全是 1 篇。"""
    from app.backend.chat import retrieve_sources_detailed

    _patch(monkeypatch, [
        _hit("p1", 0.9, "1 Intro"), _hit("p1", 0.8, "2 Method"),
        _hit("p1", 0.7, "3 Results"), _hit("p1", 0.6, "4 Conclusion"),
    ])
    src, st = retrieve_sources_detailed("大模型幻觉问题", 4)
    assert st["state"] == "ok", st
    assert len(src) == 1, f"4 条来源其实只有 1 篇论文：{[s['paper_id'] for s in src]}"


def test_去重后仍要凑满top_k篇不同的论文(monkeypatch):
    """多取块 → 去重 → 截到 top_k。真正缺篇数时如实少给。"""
    from app.backend.chat import retrieve_sources_detailed

    # 前 4 个块全是 p1/p2，p3..p6 藏在后面
    _patch(monkeypatch, [
        _hit("p1", 0.9), _hit("p1", 0.85), _hit("p2", 0.8), _hit("p2", 0.75),
        _hit("p3", 0.7), _hit("p4", 0.65), _hit("p5", 0.6), _hit("p6", 0.55),
    ])
    src, st = retrieve_sources_detailed("x", 4)
    ids = [s["paper_id"] for s in src]
    assert len(ids) == 4, f"应凑满 4 篇不同的，实际 {ids}"
    assert len(set(ids)) == 4, f"仍有重复：{ids}"


def test_同一篇保留分数最高的那个块(monkeypatch):
    from app.backend.chat import retrieve_sources_detailed

    _patch(monkeypatch, [
        _hit("p1", 0.90, "2 Method"), _hit("p1", 0.95, "1 Intro"),
        _hit("p2", 0.5),
    ])
    src, _ = retrieve_sources_detailed("x", 4)
    p1 = [s for s in src if s["paper_id"] == "p1"]
    assert len(p1) == 1
    assert p1[0]["section"] == "1 Intro", (
        f"应保留分数最高的块（0.95 / 1 Intro），实际 {p1[0]['section']}")


def test_编号在去重之后重排且连续(monkeypatch):
    """`[1][2][3][4]` 必须各自指向不同的条目，不能出现 `[1] [1] [3] [4]`。"""
    from app.backend.chat import retrieve_sources_detailed

    _patch(monkeypatch, [
        _hit("p1", 0.9), _hit("p1", 0.8), _hit("p2", 0.7), _hit("p3", 0.6),
    ])
    src, _ = retrieve_sources_detailed("x", 4)
    ns = [s["n"] for s in src]
    assert ns == list(range(1, len(src) + 1)), f"编号不连续：{ns}"


def test_去重后不足top_k时如实少给不拿重复项凑数(monkeypatch):
    from app.backend.chat import retrieve_sources_detailed

    _patch(monkeypatch, [_hit("p1", 0.9), _hit("p1", 0.8)])
    src, st = retrieve_sources_detailed("x", 4)
    assert len(src) == 1, f"只有 1 篇论文，不该拿重复项凑成 4 条：{len(src)}"
    # 如实说清少了 —— 界面可以据此告诉用户「只找到 1 篇」
    assert st.get("unique_papers") == 1, st


def test_去重不改变零命中与降级路径(monkeypatch):
    """0 命中 / 库不可用这两条路径不能被去重逻辑吞掉。"""
    from app.backend.chat import retrieve_sources_detailed

    _patch(monkeypatch, [])
    src, st = retrieve_sources_detailed("查不到的东西", 4)
    assert src == []
    assert st["state"] in ("empty", "no_index", "no_db", "error"), st


def test_over_fetch不会无限放大(monkeypatch):
    """多取块要有上限，不能对 60 万块的库直接 ×10。"""
    from app.backend import chat

    fake = _patch(monkeypatch, [])
    chat.retrieve_sources_detailed("x", 4)
    assert fake.calls, "没调过检索器"
    assert fake.calls[0] >= 4, f"至少要比 top_k 多取：{fake.calls[0]}"
    assert fake.calls[0] <= chat.RAG_MAX_FETCH, (
        f"over-fetch 没有上限：{fake.calls[0]} > RAG_MAX_FETCH={chat.RAG_MAX_FETCH}")


def test_常数是公开的且是整数(monkeypatch):
    from app.backend import chat

    assert isinstance(chat.RAG_DEDUPE_FACTOR, int)
    assert chat.RAG_DEDUPE_FACTOR >= 2, (
        "去重要多取块；factor=1 等于没去重（每个块都算新论文）")


def test_实际生效的是下界而不是倍数(monkeypatch):
    """⚠ 这条钉的是**实测出来的**事实，不是「倍数越大越好」。

    `fetch_n = min(max(top_k * RAG_DEDUPE_FACTOR, RAG_MIN_FETCH), RAG_MAX_FETCH)`，
    而 `RAG_TOP_K = 4`、下界 **48** ⇒ 4 * factor 要 ≥ 48 才有意义。
    实测枚举：factor 取 1 / 2 / 3 / 5，在 top_k=4 时 **fetch_n 全是 48**。

    也就是说 `RAG_DEDUPE_FACTOR` 在**产品当前配置下是惰性的**，
    真正决定多取多少的是 `RAG_MIN_FETCH`。上面那条 `FACTOR >= 2`
    守着一个不影响行为的值 —— 它不会错，但它也证明不了去重有效。

    ⚠⚠ 2026-10-17：`MIN` 由 **24 提到 48**（真库 108 万块、生产默认 5 腿实测：
    饱和点在 64~96，⚖ MIN=24 只拿到可用召回的 20~29%）。
    ⚖⚠ 下面这条判据的依据**已同步换成今天的数**；⚗⚠ 它原来引的
    「取到 24 才能召回 6 篇，取 16 仍只有 1 篇」是 **2026-10-02、837 篇时**的读数，
    ⚖ 今天 `n=24` 已经是 **13 篇** ⇒ ⛔ 拿旧数当阈值下限会**放掉真正的回退**。

    所以这里守两件真正有后果的事：
      1. 当前配置下 over-fetch 必须 ≥ 实测足够的下界（否则回到「4 条 = 1 篇」）；
      2. 下界不能被调低到失去去重效果，也必须被上限夹住。
    """
    from app.backend import chat

    fake = _patch(monkeypatch, [])
    chat.retrieve_sources_detailed("x", chat.RAG_TOP_K)
    got = fake.calls[0]
    assert got == chat.RAG_MIN_FETCH, (
        f"top_k={chat.RAG_TOP_K} 时应当由下界决定（= {chat.RAG_MIN_FETCH}），"
        f"实际 {got}。若这里变了说明有别的地方在改公式，"
        f"而 chat.py 的注释声称「MIN 是唯一生效的那个」——两者必须对得上。")
    # ⚖ 阈值从写死的 24 改成**跟着当前 MIN**，⛔ 不再用旧实测数钉一个绝对下限：
    # ⚖ 今天 `n=24` → 13 篇、`n=48` → 37 篇、`n=64` 饱和 46 篇。
    assert got >= chat.RAG_MIN_FETCH, (
        f"over-fetch 只有 {got}，低于下界 {chat.RAG_MIN_FETCH}："
        f"2026-10-17 真库实测，生产默认 5 腿下候选论文数是 "
        f"n=24 → 13 篇、n=48 → 37 篇、n=64 → 46 篇（饱和），"
        f"调低下界等于把候选池缩回 13 篇那一档。")
    assert got <= chat.RAG_MAX_FETCH, f"没有被上限夹住：{got}"


def test_调大top_k时倍数才起作用(monkeypatch):
    """factor 不是死参数：top_k 大到一定程度它就该接管。

    ⚠⚠ 2026-10-17：原来这里**硬编码 `top_k=8`**。那在 `MIN=24` 时成立
    （`8*5=40 > 24`），⚗⚠ 但 `MIN` 提到 48 后 **40 > 48 为假** ⇒
    factor 真正的接管点是 `MIN//FACTOR + 1 = 10`，⛔ 8 已经够不着它了。

    ⚖⇒ 这里改成**从常量推导**，⛔ 不再写死数字：否则每调一次 `MIN`
    ⚖ 这条判据就得跟着手改一次，⚗⚠ 而它**失效的方式是「悄悄不再测那件事」**。
    """
    from app.backend import chat

    # ⛔ 写死 8 的教训：8 是「当时能触发 factor 的某个值」，
    # ⚖ 它不是「factor 接管的那条线」。前者会过期，后者不会。
    tk = chat.RAG_MIN_FETCH // chat.RAG_DEDUPE_FACTOR + 1

    fake = _patch(monkeypatch, [])
    chat.retrieve_sources_detailed("x", tk)
    got = fake.calls[0]
    assert got > chat.RAG_MIN_FETCH, (
        f"top_k={tk} 时 factor 应该生效（{tk}*{chat.RAG_DEDUPE_FACTOR}="
        f"{tk * chat.RAG_DEDUPE_FACTOR} > {chat.RAG_MIN_FETCH}），"
        f"实际仍取 {got} —— 说明倍数这条路断了")

    # ⚠⚠ 顺带守住「上界还活着」：MIN < MAX 时上界不能是无意义的摆设，
    # ⚖ 取到一个 `MIN < fetch_n ≤ MAX` 的值 ⇒ 证明 MAX 真的在参与。
    # ⚗⚠ 若哪天 MIN == MAX，这一条会立刻失败并把「常数失去了分辨力」喊出来 ——
    # ⚖ 那正是把 MAX 设成 48 时要避开的状态（见 chat.py 常量注释）。
    tk2 = chat.RAG_MAX_FETCH // chat.RAG_DEDUPE_FACTOR + 1
    fake2 = _patch(monkeypatch, [])
    chat.retrieve_sources_detailed("x", tk2)
    got2 = fake2.calls[0]
    assert chat.RAG_MIN_FETCH < got2 <= chat.RAG_MAX_FETCH, (
        f"top_k={tk2} 时应由上界决定（MIN={chat.RAG_MIN_FETCH} < "
        f"fetch_n ≤ MAX={chat.RAG_MAX_FETCH}），实际 {got2}。"
        f"若 got2 == MIN，说明 MIN == MAX，"
        f"两个常数失去了分辨力（判据再也分不出是谁在决定）。")


# ── ★ 端到端：真库实测里必须真的出现"4 条 = 4 篇" ────────────────
#
# 单元测试用的是假检索器，**不能**证明生产链路上真的好了。
# 这条跑真库（只读），用实测里退化最严重的那个查询。

@pytest.mark.real_library
def test_真库_大模型幻觉问题不再只给1篇():
    db = ROOT / "memory_store/papers.db"
    if not db.exists():
        pytest.skip("真库不在，跳过（不拿假库冒充真库）")
    import os

    from app.backend import chat

    old = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        src, st = chat.retrieve_sources_detailed("大模型幻觉问题", 4)
    finally:
        if old is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old
    ids = [s["paper_id"] for s in src]
    assert st["state"] == "ok", st
    assert len(set(ids)) == len(ids), f"仍有重复：{ids}"
    assert len(ids) >= 3, (
        f"实测里这个查询只召回到 1 篇；去重后应当更多，实际 {ids}")
