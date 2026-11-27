"""②「搜到了什么」的**真库**守卫 —— 把目标里最硬的那条要求变成可量的判据。

## 为什么要有这条

⚠ 目标的原话：「检索返回的必须是**能直接读下去、能直接引用的正文段落**，
而不是小节标题碎片、参考文献或公式区标记」。

⚠⚠ 而**已有的判据都看不见真库**：

| 判据 | 跑在什么上 | 能看见真库的问题吗 |
|---|---|---|
| `tests/app/backend/test_papers_hit_blocks.py` | **合成库**（`tmp_path`） | ⛔ 看不见（造什么它都对） |
| `app/frontend/tests/papers_hit_e2e.test.mjs` | **冻结快照**（`fixtures/papers_hit_real*.json`） | ⛔ 后端改了它照样绿 |
| **本文件** | **真库**（`memory_store/papers.db`） | ✅ |

⚖ 历史依据：2026-10-19 实测「面板检索的最佳命中块里 **22.1% 是参考文献条目**」
⇒ 那是**在真库上**才发现的 ⇒ 修完之后**没有**留下真库守卫
⇒ 同样的回归可以再发生一次。本文件就是那道闸。

## 口径（全部**不依赖被测对象自己**）

⚖ **「参考段」用产品自己的规范判据**：`core/sections.py::is_reference_section`
（注册成 UDF `assistant_ref_section` 进 SQL）⇒ 与过滤逻辑**同一把尺子**。
⚖ **「类别」用 `core/chunk_quality.py::classify_chunk`**（`KIND_*`），
其中 `READABLE_KINDS = {KIND_BODY}` ⇒ 「能读能引」的定义**只认正文段**。

## ⚠⚠ 三条纪律（2026-10-20 当天栽了三次，记在这里）

⚖⚖ **量一个比例之前，先问「这条判据是不是从被测对象自己派生的」**：
那天连着三个「实测」都被自己的尺子骗了 ——
① 用「section 出现在正文里」判「出处被截断」⇒ 把**正常**的「首行标题 + 次行段落」
   也算成截断（55.9% 是假的）；
② 用「section 是正文首行的前缀」判「出处可用」⇒ 没剥 markdown 前缀（`# `）⇒ 62.3% 是假的；
③ 用「小节名在自己正文里找不到」判「出处对不上」⇒ 块本就是**小节中段的段落**，
   小节名从标题树带下来、**语义上是对的** ⇒ 57.0% 是假的。
⇒ 三次的**根因都是同一个**：尺子从被测对象本身派生 ⇒ 测的是「自洽」不是「正确」。
⇒ 所以本文件里的判据要么用**产品之外的尺子**（`is_reference_section` / `classify_chunk`
   都住在 `core/`），要么用**计数关系**（占比、缺失率），⛔ 不用「字符串出现在哪里」。

## 本守卫会碰真库吗

⚠ 会**留下 WAL 旁文件**（`papers.db-wal` 0 B + `papers.db-shm` 32 KB）——
因为产品用的就是**普通连接**（`app/backend/library.py::_connect` 的注释解释了
为什么不能用 `mode=ro`：WAL 库要求同目录的 `-shm` 可写）。
⚖ **库数据不变**（只读查询，零 DELETE）⇒ 与应用每次打开库时的行为一致。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import library  # noqa: E402
from core.chunk_quality import KIND_BODY, KIND_EMPTY, KIND_REFERENCE  # noqa: E402

#: ⚠⚠ **本文件自己的尺子**（不是产品的）—— 判「这个块是不是引文条目」。
#:
#: 口径：`大写词, 空格 大写字母.` 出现 **≥2** 处（`Zhang, Q.` / `Nachum, S.`）。
#: ⚖ 比产品的判据**更宽**（产品还要求逗号前面是名字）⇒ 本判据是产品的**超集**
#:    ⇒ 它比产品更严 ⇒ 产品实现被改弱时，本条会先红。
#: ⚖ 实测（真库 60 条命中）：宽松版与严格版**判定完全一致**（7/7），
#:    且**零**误伤正文 ⇒ 可以当红绿信号用。
#:
#: ⚠⚠ **为什么必须自带尺子**：2026-10-20 实测，「命中里没有参考段」这条
#:   上一笔提交是**绿的**，可真库里 60 条命中有 **7 条（11.7%）** 正文就是
#:   文献条目 ⇒ 因为它用产品的 `classify_chunk` 当尺子，而产品当时也只认
#:   **小节名** ⇒ **尺子自证 ⇒ 测的是自洽不是正确**。
_CITATION_SHAPE = re.compile(r", [A-Z]\.")

#: 三条稳定查询（都有足够命中量）。实测耗时：2.6 / 1.0 / 1.1 s。
QUERIES = ["reinforcement learning", "attention mechanism", "graph neural network"]

#: 每条查询取多少篇
TOP = 20


def _plain(resp) -> dict:
    """`list_papers` 返回 JSONResponse ⇒ 取它的 body。"""
    if hasattr(resp, "body"):
        return json.loads(resp.body)
    if isinstance(resp, (dict, list)):
        return resp
    return {}


@pytest.fixture(scope="module")
def real_env(real_library_db: Path):
    """把 `library` 指到**真库**上。

    ⚖ module 级 ⇒ 三条真实查询**只跑一次**（实测 4.5 s），
      而不是每个用例重跑一遍（那要 27 s）。
    """
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    mp = pytest.MonkeyPatch()
    mp.setenv("PAPERS_DB", str(real_library_db))
    yield real_library_db
    mp.undo()


@pytest.fixture(scope="module")
def hits(real_env):
    """跑三条查询，把命中的块与每次查询的 `hit_summary` 收在一起。"""
    metas = []
    rows = []
    for q in QUERIES:
        data = _plain(library.list_papers(q=q, limit=TOP, sort="relevance"))
        metas.append((q, data.get("hit_summary") or {}))
        for p in (data.get("papers") or []):
            h = p.get("hit")
            if h:
                rows.append((q, p.get("id"), h))
    return {"metas": metas, "rows": rows}


def test_装置自证_跑的是真库(real_env: Path) -> None:
    """⚠ 装置不对 = 后面全白测：打到了沙箱/空库，上面那些断言会**空过**。"""
    import sqlite3

    con = sqlite3.connect("file:%s?mode=ro" % real_env, uri=True)
    try:
        n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        con.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "论文数不像真库（%d）" % n_papers


def test_正文过滤真的开着(hits) -> None:
    """⚠ `body_filter` 报的不是 'on' ⇒ 这次检索**没做**参考段过滤
    ⇒ 下面的断言就都不作数了 ⇒ 必须先确认过滤开着。"""
    for q, hs in hits["metas"]:
        assert hs.get("body_filter") == "on", (
            "查询 %r 的 body_filter=%r（不是 'on'）⇒ 参考段过滤没开着" % (q, hs.get("body_filter")))


def test_命中里没有参考段(hits) -> None:
    """★ 目标的核心要求：返回的必须是正文段落，不是参考文献条目。

    ⚠ 历史：2026-10-19 实测真库面板 FTS 腿「每篇的最佳命中块」里
      **22.1% 是参考文献条目**（每 5 篇就有 1 篇给用户看一条文献清单）。

    ⚠⚠ 2026-10-20 **这条判据自己被查出有盲区**（它绿着，但真库有 11.7% 漏网）：
      它用产品的 `classify_chunk` 当尺子，而 `classify_chunk` 当时**只认小节名**
      ⇒ 参考文献只要挂在一个**不叫 References 的小节**下面就溜过去了
      （实测两种漏法：小节名 `'7 Discussion'` / 小节名是被引论文的标题）。
      ⇒ 这条判据**只管小节名那一种漏法**；
      ⇒ **内容侧那一种由下面 `test_命中里没有引文条目` 管**（自带尺子）。
    """
    for q, _pid, h in hits["rows"]:
        assert h.get("kind") != KIND_REFERENCE, (
            "查询 %r 命中了一条**参考文献条目**（kind=%r）⇒ 用户看到的是文献清单，不是正文"
            % (q, h.get("kind")))


def test_命中里没有引文条目(hits) -> None:
    """★ **用本文件自己的尺子**判「正文是不是引文条目」。

    ⚖ 为什么这条不能省：产品的「只留正文」过滤**只按小节名**判
    （`app/backend/library.py::_FTS_BODY_GUARD`）⇒ 参考文献挂在别的小节下就漏。
    ⚖ 实测基线（2026-10-20 真库，本守卫自己的 3 查询 × 20 篇 = 60 条命中）：
      修复前 **7 条（11.7%）** 的正文是引文条目；
      修复后 **0 条** ⇒ 门槛取 0（**一条都不许有**）。
    ⚖ 尺子在本文件里（`_CITATION_SHAPE`），⛔ 不调用产品函数 ⇒ 尺子不自证。
    """
    bad = []
    for q, pid, h in hits["rows"]:
        text = str(h.get("text") or "")
        if len(_CITATION_SHAPE.findall(text)) >= 2:
            bad.append((q, pid, h.get("section"), text[:90]))
    assert not bad, (
        "命中里有 %d 条**引文条目**（正文形如「作者, 姓, 标题, 会议, 年份」）"
        "⇒ 用户读到的是文献清单，不是能引用的正文段落：%s"
        % (len(bad), bad[:3]))


def test_命中里没有空块(hits) -> None:
    for q, _pid, h in hits["rows"]:
        assert h.get("kind") != KIND_EMPTY, "查询 %r 命中了一个**空块**" % q


def test_命中块的字段齐全(hits) -> None:
    """⚠ 缺一个键，界面就会少显示一样东西（出处 / 分数 / 为什么）⇒ 这里钉住。"""
    for q, pid, h in hits["rows"]:
        for key in ("kind", "text", "section", "seq", "rank", "terms", "n_hits"):
            assert key in h, "命中块缺字段 %r（查询 %r / %s）" % (key, q, pid)
        assert h.get("text"), "命中块没有正文（查询 %r / %s）" % (q, pid)
        assert isinstance(h.get("rank"), (int, float)), "rank 必须是数字"
        assert isinstance(h.get("n_hits"), int) and h["n_hits"] >= 1, (
            "n_hits 至少是 1（查询 %r / %s）" % (q, pid))
        assert isinstance(h.get("terms"), list), "terms 必须是数组"


def test_正文块占多数(hits) -> None:
    """★ 「能直接读下去、能直接引用的**正文段**」⇒ 正文块必须占多数。

    ⚖ `READABLE_KINDS = {KIND_BODY}`（`core/chunk_quality.py`）⇒ 只有正文算数。
    ⚖ 公式区（math）与短块（short）**允许出现**（界面会标出来 + 给就近正文），
      但**不能**是多数。
    ⚖ 实测基线（2026-10-20 真库，**本守卫自己的** 3 查询 × 20 篇 = 60 条命中）：
      正文 **90.0%**（54/60）、公式区 4、短块 2、**参考段 0**。
      ⇒ 门槛取 80%，比基线低 ⇒ 退化了会红，真变好了不会红。
    """
    rows = hits["rows"]
    n = len(rows)
    assert n >= 30, "命中的条数太少（%d）⇒ 样本不足以判比例" % n
    body = sum(1 for _q, _p, h in rows if h.get("kind") == KIND_BODY)
    share = body / float(n)
    assert share >= 0.80, (
        "正文块只占 %.1f%%（%d/%d）⇒ 目标要求「返回能直接读、能直接引的正文段落」"
        % (100 * share, body, n))


def test_大多数命中块够长(hits) -> None:
    """⚖ 「能读下去」的最弱口径：正文不能短到读不了。

    ⚖ 已知：真库里有 **1.29% 的真残骸**（`#Degree` / `> !"#$` 之类）
      ⇒ 断言写成「**大多数**够长」而不是「全部够长」——
      把 1.29% 判红会让守卫天天假红。
    ⚖ 实测基线（2026-10-20 真库，**本守卫自己的** 60 条命中）：
      最短 **65** 字符、中位 850、最长 1200；≥100 字符的占 **95.0%**
      ⇒ 门槛取 100 字符 / 90%（余量 5 个百分点）。
    """
    rows = hits["rows"]
    n = len(rows)
    longs = sum(1 for _q, _p, h in rows if len(str(h.get("text") or "")) >= 100)
    share = longs / float(n)
    assert share >= 0.90, (
        "只有 %.1f%% 的命中块正文 ≥ 100 字符（%d/%d）⇒ 「能读下去」这条在退步"
        % (100 * share, longs, n))
