"""`merged_chunks` 原先把两件不同的事混成了一个数，实测 8 个查询里 7 个偏大。

## 起因（2026-10-03 只读真库实测，837 篇 / 51958 块）

`app/backend/chat.py` 的 `retrieve_sources_detailed()` 按论文去重之后要报三个数。
原来 `merged_chunks` 写的是：

    status["merged_chunks"] = n_raw - status["unique_papers"]

而 `unique_papers` 是**截断之后**的论文数。于是这个式子同时算了两件事：

  ① 同一篇里被更高分块顶掉的块（真的被去重了）
  ② 候选论文数超过 `top_k`、**根本没进结果**的论文（压根没参与去重）

真库实测（`RAG_TOP_K=4`，`fetch_n=24`）：

| 查询 | 候选块 | 候选来自几篇 | 真实同篇顶掉 | 原式报的 `merged_chunks` |
|---|---|---|---|---|
| 强化学习 | 24 | **24** | **0** | **20** |
| 大语言模型 | 24 | 19 | 5 | 20 |
| protein structure | 24 | 16 | 8 | 20 |
| attention mechanism | 24 | 7 | 17 | 20 |

「强化学习」那一行最狠：24 个候选块来自 **24 篇不同论文**，
同篇顶掉的是 **0** 块，而原式报 `merged_chunks=20`。
照着这个数显示「20 段被同一篇的更优段落顶掉了」是**彻头彻尾的假话**。

## 为什么这个字段当时没人消费，也没暴雷

前端 `chat.js` / `papers.js` 里 `merged_chunks` / `raw_chunks` 零引用。
但**算错**和**没人读**是两回事：字段还在 API 响应里，
`/api/health` 之外的调试、SSE 抓包、任何新写的消费方都会先撞上这个错数。
本项目的原则是「一律显式标注，绝不显示假数据」—— 反过来同样成立：
**绝不下发假数据**。

## 判据形态

用 `monkeypatch` 换掉 `indexer.search.PaperRetriever`，喂**受控**的命中列表，
这样两个数能差到最大（老式子必错），且不依赖真库内容。
真库那条只做交叉验证，不断言具体数字（库会变）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as C  # noqa: E402
import indexer.search as S  # noqa: E402


def _hit(pid: str, score: float, seq: int = 0) -> dict:
    """造一条检索器命中的块（只带 `retrieve_sources_detailed` 真正读的键）。"""
    return {
        "chunk_id": f"{pid}-{seq}",
        "paper_id": pid,
        "title": f"Paper {pid}",
        "section": "Introduction",
        "text": f"body text of {pid} seq {seq}",
        "score": score,
    }


class _FakeRetriever:
    """只实现 `retrieve_sources_detailed` 会碰到的两个方法。"""

    def __init__(self, hits):
        self._hits = hits

    def retrieve(self, query, top_k=None, paper_scope="", section="",
                 exclude_chunks=None):
        # ⚠ `section` 是 2026-10-04 加的小节作用域参数。
        #   `chat.py` **无条件**转发它（没有值时传空串）——
        #   刻意不做「有值才传」的条件分支：那会变成两个调用形状，
        #   替身只需要实现一个，而测试也就只在**有值**那条路上覆盖了新参数。
        #   无条件转发 ⇒ 本文件这些既有用例也在跑「section 被转发」这条路。
        return list(self._hits)

    def index_status(self):
        return {"ok": True}


def _run(monkeypatch, hits, top_k=4, paper_id=""):
    # ⚠ 2026-10-04：签名跟着 `chat.py` 的接线一起扩。
    #   `chat.py` 现在建检索器时会传 `embed_model=`（读 `config.llm.embed_model`），
    #   替身只收 `db_path` ⇒ `TypeError: got an unexpected keyword argument
    #   'embed_model'`，于是 `hits` 变空、下面那条
    #   `KeyError: 'candidate_chunks'` 的报错完全指不到真正的原因。
    #   ⇒ 替身必须**接受**这个参数。这里只收不用（不测配置传导）。
    monkeypatch.setattr(S, "PaperRetriever",
                        lambda db_path="", embed_model="bge-m3":
                        _FakeRetriever(hits))
    return C.retrieve_sources_detailed("q", top_k=top_k, paper_id=paper_id)


# ── 1. 核心：两种"丢掉"必须能分开 ─────────────────────────────────

def test_候选全是不同论文时_同篇顶掉数必须是0(monkeypatch):
    """10 个候选块来自 10 篇**不同**论文，top_k=4。

    老式子 `n_raw - unique_papers` 会算出 `10 - 4 = 6`，
    而真实同篇顶掉的是 **0** —— 4 篇之外那 6 篇根本没参与去重。

    ⚠ 但这一条**分不出老式子**：下发前有闸门
        `if n_raw > n_papers_before:`，全不同论文时 `10 > 10` 为假 ⇒ 键压根不下发，
        老式子与新式子都"通过"。
      **能分开两种式子的是下面那两条**（同篇顶掉与论文超限同时发生）。
      变异脚本实测：B1 打红的是 `test_同篇顶掉的数必须只算同篇那部分`，
      打不红这一条 —— 记在这里，免得下次以为这条能守公式。
    """
    hits = [_hit(f"p{i}", 10.0 - i) for i in range(10)]
    _srcs, st = _run(monkeypatch, hits, top_k=4)

    assert st["unique_papers"] == 4, "最终确实只留下 4 篇"
    # 真实同篇顶掉 = candidate_chunks - candidate_papers = 10 - 10 = 0
    assert st["candidate_chunks"] == 10
    assert st["candidate_papers"] == 10
    # 0 时**不该有这个键**：调用方不必写 `if (st.get("merged_chunks"))` 的分支，
    # 而 `st.get("merged_chunks", 0)` 这种写法在 0 与"没算"之间是分不清的，
    # 所以这里坚持"没有就是没有"。
    assert "merged_chunks" not in st, (
        f"10 个候选块来自 10 篇不同论文，同篇顶掉的必须是 0，"
        f"不该下发 merged_chunks（实际 {st.get('merged_chunks')}）"
    )


def test_同篇顶掉的数必须只算同篇那部分(monkeypatch):
    """6 个候选块来自 4 篇（A、B 各 2 块），top_k=2。

    两种丢法同时发生：
      - 同篇顶掉：6 - 4 = **2** 块（A 丢 1、B 丢 1）
      - 论文超限：4 - 2 = **2** 篇（C、D 压根没参与去重）
    老式子 `n_raw - unique_papers` = `6 - 2` = 4 ❌（把两者加起来了）
    正确：      `n_raw - candidate_papers` = `6 - 4` = 2 ✔

    ⚠ 第一版这里把 top_k 写成 4 —— 那样 4 篇全都留得住，
      老式子恰好蒙对（6-4=2），**判据打不红**。
      这就是「两种丢法没有同时发生」时判据会假绿。
    """
    hits = [
        _hit("A", 9.0, seq=1), _hit("A", 5.0, seq=2),   # A 顶掉 1 块
        _hit("B", 8.0, seq=1), _hit("B", 4.0, seq=2),   # B 顶掉 1 块
        _hit("C", 7.0), _hit("D", 6.0),
    ]
    _srcs, st = _run(monkeypatch, hits, top_k=2)

    assert st["candidate_chunks"] == 6
    assert st["candidate_papers"] == 4
    assert st["unique_papers"] == 2, "top_k=2 ⇒ 只留 A、B 两篇"
    assert st["merged_chunks"] == 2, (
        f"同篇顶掉的是 A、B 各 1 块共 2 块，实际报 {st.get('merged_chunks')}"
    )


def test_两种丢法同时发生时也必须分得开(monkeypatch):
    """同时有「同篇顶掉」和「论文超 top_k」两种丢法。

    8 个候选块来自 5 篇（A×3、B×2、C、D、E），top_k=3：
      - 同篇顶掉：8 - 5 = 3
      - 论文超限：5 - 3 = 2
    老式子会把两者加起来报 `8 - 3 = 5`。
    """
    hits = [
        _hit("A", 9.0, seq=1), _hit("A", 6.0, seq=2), _hit("A", 3.0, seq=3),
        _hit("B", 8.0, seq=1), _hit("B", 5.0, seq=2),
        _hit("C", 7.0), _hit("D", 4.0), _hit("E", 2.0),
    ]
    _srcs, st = _run(monkeypatch, hits, top_k=3)

    assert st["candidate_chunks"] == 8
    assert st["candidate_papers"] == 5
    assert st["unique_papers"] == 3
    assert st["merged_chunks"] == 3, (
        f"同篇顶掉 3 块（A 多 2 + B 多 1），实际报 {st.get('merged_chunks')}"
    )


# ── 2. 作用域分支：去重让路，语义必须换一套 ──────────────────────

def test_作用域下不去重_同篇数是1_但不能因此说顶掉了(monkeypatch):
    """作用域里所有命中都来自同一篇，且这一支**跳过**按论文去重。

    此时 `merged_chunks` 的含义变了：它等于 `candidate_chunks - 1`，
    表示"这一篇里只挑了 top_k 段"，**不是**"被顶掉了"。
    读这个数的调用方必须先看 `status["scoped"]` —— 所以 scoped 标记必须同时在。

    ⚠ 函数名里**不能**直接放中文引号（U+201C/U+201D 属 Pi 类，
      不是 XID_Continue）—— 那是 `SyntaxError: expected '('`，
      报在括号那一列，看起来像参数列表写错了。
    """
    hits = [_hit("ONLY", 9.0 - i, seq=i) for i in range(6)]
    srcs, st = _run(monkeypatch, hits, top_k=4, paper_id="ONLY")

    assert len(srcs) == 4, "作用域下 top_k 的语义是『几个段落』，不该被压成 1 段"
    assert st["unique_papers"] == 1
    assert st["candidate_papers"] == 1
    assert st["scoped"] is True, "scoped 标记必须同时在下发，否则调用方无法解释这个数"


# ── 3. 旧键不许复活（名字本身会骗人）─────────────────────────────

def test_旧键_raw_chunks_已不存在(monkeypatch):
    """`raw_chunks` 这个名字极易被读成「召回到 N 段」。

    真库一共 51958 块，检索器每次只先取 24~40 个候选 ——
    报 24 出来，用户会以为库里只有 24 段相关内容。改名 `candidate_chunks`
    并在源码里写死「它不是召回量」。
    """
    hits = [_hit("A", 9.0, seq=1), _hit("A", 5.0, seq=2), _hit("B", 7.0)]
    _srcs, st = _run(monkeypatch, hits, top_k=4)

    assert "raw_chunks" not in st, "raw_chunks 已改名为 candidate_chunks，不该复活"
    assert st["candidate_chunks"] == 3


def test_候选数无条件下发_调用方不必写分支(monkeypatch):
    hits = [_hit(f"p{i}", 9.0 - i) for i in range(3)]
    _srcs, st = _run(monkeypatch, hits, top_k=4)
    assert st["candidate_chunks"] == 3
    assert st["candidate_papers"] == 3
    # 0 个同篇顶掉 ⇒ merged_chunks 缺席，但两个候选数**必须**在
    assert "merged_chunks" not in st


# ── 4. 真库交叉验证（不断言具体数字，只断言恒等式）───────────────

def test_真库上恒等式成立(monkeypatch, tmp_path):
    """真库只验恒等式 `merged == candidate_chunks - candidate_papers`。

    不断言具体数字：库会随用户导入而变，钉死数字的判据必然有一天假红。
    """
    import os
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(ROOT / "memory_store"))
    real_db = ROOT / "memory_store" / "papers.db"
    if not real_db.exists():
        pytest.skip("真库不存在")

    # 把 monkeypatch 过的 PaperRetriever 撤掉，走真的
    monkeypatch.undo()
    for q in ("强化学习", "大语言模型", "attention mechanism", "知识图谱"):
        _srcs, st = C.retrieve_sources_detailed(q, top_k=C.RAG_TOP_K)
        if "candidate_chunks" not in st:
            continue
        assert st["merged_chunks"] == (
            st["candidate_chunks"] - st["candidate_papers"]
        ), f"{q!r}: merged_chunks 与候选数不自洽"
        assert st["unique_papers"] <= st["candidate_papers"], (
            f"{q!r}: 最终论文数不可能超过候选论文数"
        )
