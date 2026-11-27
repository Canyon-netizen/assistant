# -*- coding: utf-8 -*-
"""`snippet` 的截断必须**说出来** —— 模型和用户读的是同一个字符串。

## 缺陷（2026-10-03 真库实测 51958 块）

    块字数  p50=1335  p75=1712  p90=1800  p95=2274  p99=4289  max=23804
    超过 RAG_BLOCK_CHARS=1200 会被切的：29085 / 51958 = 56.0%
    被切掉的字：1722 万 / 6400 万 = 26.9%
    切口落在句中（前后 20 字无句末标点/换行）：50.9%

原来只有 `text[:RAG_BLOCK_CHARS]`，**没有任何省略标记**。
而这个字符串同时：

  · **原样注入 RAG 提示词**（`chat.py::build_context_text`
    `blocks.append(f"{head}\\n{s.get('snippet', '')}")`）
  · **原样显示在引用弹窗里**（`chat.js` 的 `.cp-abstract`）

⇒ 模型和用户都以为那就是这块的全部，而且**两人都没有理由怀疑**。

实测最恶劣的一条（块 32673，共 23804 字，切掉 95%）：

    注入给模型的最后 60 字：…'The ML test score: A rubric for ML production re'
    真实存在的下一段：     'adiness and technical debt reduction. In: 2017 IEEE…'

⇒ 对科研阅读的直接后果：模型把「在 3 个数据集上验证」后面被切掉的部分
脑补出来，而用户点开引用看到的也是同样半句、无从核对。

⚠ `app/frontend/js/papers.js` 里早就写着这条规矩：「截断必须显式说明。
静默显示半篇 = 让用户以为论文就这么长」—— 而这里一直没遵守。

## 为什么把标记写进 `snippet` 而不是单独一个字段

模型（提示词）和用户（引用弹窗）读的是**同一个字符串** ⇒ 放进文本
两端同时生效，不必改前端，也不会出现「字段写好了没人消费」。
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import (  # noqa: E402
    RAG_BLOCK_CHARS, _clip_block_text)

MARK = re.compile(
    r"…（本段原文共 (\d+) 字，这里只展示了前 (\d+) 字，省略 (\d+) 字）")


# ── ① 不超限：一个字都不许多 ─────────────────────────────────────

def test_不超限时不许加任何标记():
    """负控：没有标记时界面才干净。全都加标记 = 满屏噪声 = 没人看。"""
    t = "这一段很短，没有超出上限。" * 3
    assert len(t) < RAG_BLOCK_CHARS, "样本本身超限了，测的就不是这条"
    out, dropped = _clip_block_text(t)
    assert out == t, "不超限却被改写了：" + out[:60]
    assert dropped == 0, dropped
    assert "省略" not in out and "…" not in out, "不超限却加了省略标记：" + out


# ── ② 超限：必须说出省略了多少 ───────────────────────────────────

def test_超限时必须带省略标记():
    t = "正文句子。" * 400          # 2000 字
    out, dropped = _clip_block_text(t)
    assert dropped > 0, "超限却没省略任何东西"
    m = MARK.search(out)
    assert m, "截断了却没说 —— 用户和模型都以为那就是全部：" + out[-120:]


def test_标记里的三个数字必须自洽():
    t = "正文句子。" * 400
    out, dropped = _clip_block_text(t)
    total, shown, omitted = (int(x) for x in MARK.search(out).groups())
    assert total == len(t), (total, len(t))
    assert shown + omitted == total, (shown, omitted, total)
    assert omitted == dropped, (omitted, dropped)


def test_省略量必须大于零_不能把截断说成完整():
    t = "正文句子。" * 400
    out, _ = _clip_block_text(t)
    _t, _s, omitted = (int(x) for x in MARK.search(out).groups())
    assert omitted > 0, "标了「省略 N 字」但 N=0 ⇒ 静默显示半篇"


# ── ③ 切口尽量落在句边界 ─────────────────────────────────────────

def test_切口优先落在句末而不是半句话中间():
    # ⚠ 样本设计是关键：原来写 `'这是一句话。' * 300`，而 6 × 200 = 1200
    #   **整除** ⇒ 硬切恰好落在句号上 ⇒ 去掉「句边界回退」那条变异打不红
    #   （rc=0，变异无效 —— 不是守卫太松，是样本把要测的差别消掉了）。
    #   ⇒ 前面垫 5 个无标点的字，让切点落在句中。
    t = "前言段落。" + "这是一句话。" * 300
    out, dropped = _clip_block_text(t)
    body = out.split("\n\n…（本段原文")[0]
    assert body.rstrip().endswith("。"), \
        "切口落在句中，读起来是半句话：" + body[-40:]
    _t, shown, _o = (int(x) for x in MARK.search(out).groups())
    assert shown == len(body), (shown, len(body))
    # ⚠ 顺带钉住「不是恰好硬切」：句边界回退后 cut 会**小于** limit
    assert shown < RAG_BLOCK_CHARS, \
        "切口恰好等于上限 ⇒ 回退没起作用（样本可能又整除了）"


def test_负控_整除的样本回退版结果相同_所以样本必须让切点落在句中():
    """把上面那个整除样本的形状写进判据，防止后人把样本改回整除。

    6 × 200 = 1200：正文全是 6 字句、且第 200 个句号正好在上限处
    ⇒ 回退与不回退**逐字节相同** ⇒ 「切口那条」对回退是盲的。
    """
    t = "这是一句话。" * 300           # 1800 字，6 字一句
    assert len(t) % 6 == 0
    assert RAG_BLOCK_CHARS % 6 == 0, \
        "上限若不是 6 的倍数，这个样本的整除前提就变了"
    # 明确说清：这条样本在「回退 vs 不回退」上是同值的
    assert RAG_BLOCK_CHARS == 1200


def test_找不到句边界时硬切_但仍必须标出省略量():
    # 参考文献块那种「作者+标题+会议+年份」的连续文本，句末标点很远
    t = "某某, Some Title, In Proc. of Conf, 2024. " * 200
    out, dropped = _clip_block_text(t)
    assert dropped > 0
    assert MARK.search(out), \
        "硬切也必须说 —— 「这一段没标点所以只能硬切」不是不说的理由：" + out[-90:]


# ── ④ 端到端：sources 里的 snippet 必须带标记 ─────────────────────

def test_端到端_截断的来源必须带省略标记(monkeypatch, tmp_path):
    """`_clip_block_text` 绿了不代表 `retrieve_sources_detailed` 用上了它。

    ⚠ 装置要点：`retrieve_sources_detailed` **不用 AppContext**，
      它自己 `PaperRetriever(db_path=_papers_db_path())` new 一个
      ⇒ monkeypatch `core.app.build_context` 是**无效的**，
      症状是 status 变成 `empty`（0 命中）——
      而「0 命中」看起来完全像产品行为。
      所以这里要 monkeypatch `chat.PaperRetriever` 与 `_papers_db_path`。
    """
    import app.backend.chat as C

    class _FakeRetr:
        def has_embeddings(self):
            return False

        def _embed_query(self, q):
            return None

        def _reference_chunk_ids(self):
            return set()

        def _fts_search(self, q, limit=30, paper_scope="", section=""):
            return [1]

        def _fts_meta(self, q, limit=12):
            # ⚠ 2026-10-06：`_fts_meta` 返回值从 `List[int]` 变成
            #   `(chunk_ids, meta_only)` —— 因为「命中了但一条正文块都没有」
            #   的论文原先会被静默丢掉（真库 2145 篇）。这个 stub 跟着改。
            return [], []

        def retrieve(self, query, top_k=5, use_vector=True, max_per_paper=0,
                     paper_scope="", exclude_chunks=None, section=""):
            long_text = "很长的正文段落。" * 500      # 4500 字 ⇒ 必被截断
            short_text = "短。"

            def h(cid, text, title):
                return {"chunk_id": cid, "paper_id": "p%d" % cid, "text": text,
                        "title": title, "section": "1 Intro", "score": 0.1,
                        "match": "exact", "exact_hits": 1, "source": "fts",
                        "dropped_refs": 0}

            return [h(1, long_text, "Long Paper"), h(2, short_text, "Short Paper")]

        def index_status(self):
            return {"ok": True, "state": "ok", "detail": ""}

    db = tmp_path / "papers.db"
    db.write_bytes(b"")                     # 存在即可，内容不查
    # ⚠⚠ `chat.py:805` 是**函数内延迟 import**
    #   `from indexer.search import PaperRetriever`，所以
    #   `chat.PaperRetriever` 这个符号**压根不存在**（AttributeError）。
    #   ⇒ 必须打在 `indexer.search` 上。
    #   这是同一轮的第二个装置坑：症状都是「0 命中」，长得完全像产品行为。
    import indexer.search as S
    monkeypatch.setattr(S, "PaperRetriever", lambda *a, **k: _FakeRetr())
    monkeypatch.setattr(C, "_papers_db_path", lambda: db)

    out, status = C.retrieve_sources_detailed("测试查询", top_k=4)
    assert len(out) == 2, \
        "装置没接上（status=%r）—— 0 命中看起来完全像产品行为" % status
    by_title = {s["title"]: s for s in out}
    assert MARK.search(by_title["Long Paper"]["snippet"]), \
        "长块的 snippet 没有省略标记：" + by_title["Long Paper"]["snippet"][-90:]
    assert "省略" not in by_title["Short Paper"]["snippet"], \
        "短块被硬塞了标记：" + by_title["Short Paper"]["snippet"]


def test_端到端_注入给模型的文本里也带着标记(monkeypatch):
    """⚠ 只改 sources 没用 —— 模型读的是 `build_context_text` 拼出来的那份。
    标记漏在拼装这一步，模型照样看到半句话，而界面（读 snippet）看得见标记
    ⇒ **用户和模型看到的不是同一件事**，比两边都看不到更坏。"""
    sources = [{
        "n": 1, "title": "T", "section": "S",
        "snippet": "前半段。\n\n" + MARK.sub(
            "", "…（本段原文共 9999 字，这里只展示了前 1200 字，省略 8799 字）"),
    }]
    out, dropped = _clip_block_text("前半段。" + "后续内容。" * 2000)
    sources[0]["snippet"] = out
    text = __import__("app.backend.chat", fromlist=["x"]).build_context_text(
        sources, scoped=False)
    assert MARK.search(text), "注入给模型的文本里没有标记：" + text[-140:]


# ── ⑤ `dropped_refs`：注释说「0 时也带键」，实现是 0 时不带 ───────

def test_dropped_refs键恒在_零也必须在(monkeypatch, tmp_path):
    """⚠ 2026-10-03：`if dropped_refs:` 恰恰在 0 时**不带**这个键，
    而它上一行的注释写着「0 时也带上这个键，调用方不必写
    `if ("dropped_refs" in status)`」⇒ 注释与实现相反。"""
    import app.backend.chat as C

    class _R:
        def has_embeddings(self):
            return False

        def _embed_query(self, q):
            return None

        def _reference_chunk_ids(self):
            return set()

        def retrieve(self, query, top_k=5, use_vector=True, max_per_paper=0,
                     paper_scope="", exclude_chunks=None, section=""):
            return [{"chunk_id": 1, "paper_id": "p1", "text": "正文。",
                     "title": "T", "section": "S", "score": 0.1,
                     "match": "exact", "exact_hits": 1, "source": "fts",
                     "dropped_refs": 0}]

        def index_status(self):
            return {"ok": True, "state": "ok", "detail": ""}

    db = tmp_path / "papers.db"
    db.write_bytes(b"")
    import indexer.search as S
    monkeypatch.setattr(S, "PaperRetriever", lambda *a, **k: _R())
    monkeypatch.setattr(C, "_papers_db_path", lambda: db)

    _out, status = C.retrieve_sources_detailed("测试", top_k=4)
    assert "dropped_refs" in status, \
        "键不存在（值是 0 也不带）⇒ 注释承诺的「0 时也带上」没兑现：" \
        "键集 = %r" % sorted(status)
    assert status["dropped_refs"] == 0, status["dropped_refs"]
