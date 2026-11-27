# tests/app/backend/test_abstract_only_body_kind.py
# 用途：库里「只有摘要、没有正文」的论文，必须在**正文档**这一档上被标出来。
#
# ⚠⚠ 为什么要有这条（2026-10-20 真库实测）
#
#   全库 18,962 篇里 **2,999 篇（15.8%）** 的块数只有 1~3 块，
#   块内容**就是标题 + 摘要**（抽样逐条看过：`arxiv:2605.07821` 1 块 1,614 字、
#   `cvf:Han_TV2TV_…` 3 块 = 标题 72 字 + 摘要两段 1,800/416 字）。
#   而其余 15,939 篇（84.1%）块数 ≥ 20、正文完整。
#
#   ⇒ 产品原来的判据（`app/backend/library.py::_summary`）：
#       kind = "txt" if 有 .txt else "chunks" if 块数 > 0 else "none"
#     **只按「块数 > 0」判「有正文」** ⇒ 那 2,999 篇被算成「有正文」。
#   ⇒ 论文库卡片上的「有全文 / 仅片段 / 仅卡片」徽章对它们**不亮警示档**
#     ⇒ 界面上**看不出**这 15.8% 的论文其实只有摘要。
#   ⇒ 而用户的原话是「每张标明这篇是**读了正文**、**只有摘要**」——
#     这一档在产品里**根本不存在**。
#
# ⚖ 判据的口径（**尺子住在判据自己这里**）
#   · 「只有摘要」= 块数 ≤ 3（**不是**复用产品的阈值常量 ——
#     产品改了阈值，本判据要**变红**提醒重新量，而不是跟着一起漂）
#   · 阈值敏感度实测：按「块总字符 < 5,000」与 < 10,000 算都是 3,001 篇，
#     < 20,000 算 3,009 篇 ⇒ 最多差 8 篇（0.27%）⇒ 结论稳。
#   · 块数分布是**双峰**：1 块 2,278 · 2 块 367 · 3 块 354 · 4~19 块仅 24 篇
#     · ≥20 块 15,939 篇 ⇒ 谷底极清晰。
#
# ⚠⚠ 本文件的判据**不许用弱断言**（2026-10-20 两条实测教训）：
#   ① 「键存在」在默认值兜底下恒绿 ⇒ 断言**值**（夹具里该值非默认）。
#   ② 「文件里出现过这个词」不等于「用上了」⇒ 前端判据必须**限定到函数体**：
#     `仅摘要` 这三个字在**面板的拉取状态文案**里本来就有一处
#     （`仅摘要 N 篇`）⇒ 全文件 grep 它 ⇒ 徽章删了也照样绿。
#     ⇒ 本文件所有前端判据都**先切出 bodyGradeBadge 的函数体**再断言。
"""正文档：库里「只有摘要」的论文要能被标出来。"""
import json
import pathlib
import random
import re
import sqlite3

import pytest

from app.backend import library

#: 判据自己的口径（⛔ 不 import 产品的常量）
MAX_ABSTRACT_ONLY_CHUNKS = 3
ROOT = pathlib.Path(__file__).resolve().parents[3]
PAPERS_JS = ROOT / "app/frontend/js/papers.js"
PAPERS_CSS = ROOT / "app/frontend/css/papers.css"


def _make_paper(conn, pid, n_chunks, chars=200):
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (pid, "P " + pid))
    for i in range(n_chunks):
        conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (pid, i, ("x" * chars) + (" %d" % i), "1 Sec", chars // 4))


@pytest.fixture
def graded_db(tmp_path, monkeypatch):
    from db import connect
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    # ⚖ 夹具里**带上边界两侧**：3 块（摘要级上限）与 4 块（正文级下限）。
    #   少一个，off-by-one 就躲在夹具外。
    for pid, n in (("zero", 0), ("one", 1), ("two", 2), ("three", 3),
                   ("four", 4), ("five", 5)):
        _make_paper(conn, pid, n)
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def _grade_of(n_chunks):
    """判据自己的分档口径。"""
    if n_chunks <= 0:
        return "none"
    if n_chunks <= MAX_ABSTRACT_ONLY_CHUNKS:
        return "abstract_only"
    return "body"


def _payload(paper_id):
    res = library.get_paper(paper_id)
    if isinstance(res, dict):
        return res
    body = getattr(res, "body", None)
    if body is None:
        return {}
    try:
        return json.loads(bytes(body).decode("utf-8"))
    except Exception:                              # noqa: BLE001
        return {}


def _badge_body():
    """切出 `bodyGradeBadge` 的**函数体**。

    ⚠⚠ 为什么必须切函数体（不是全文件 grep）：
       `仅摘要` / `abstract_only` 这些字眼在**别处**也出现过
       （面板拉取状态文案里就有「仅摘要 N 篇」）⇒ 全文件断言恒绿。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"function\s+bodyGradeBadge\s*\([^)]*\)\s*\{(.*?)\n\s*\}",
                  src, re.S)
    assert m, ("前端里找不到 bodyGradeBadge 的函数体 —— " +
               "证据档那一档要么没实现，要么改了名字")
    return m.group(1)


# ── ① 分档：块数决定档位 ────────────────────────────────────────────


@pytest.mark.parametrize("pid,n_chunks", [
    ("zero", 0), ("one", 1), ("two", 2), ("three", 3), ("four", 4), ("five", 5),
])
def test_证据档按块数分档(graded_db, pid, n_chunks):
    d = _payload(pid)
    assert "body_grade" in d, \
        "详情里没有 body_grade —— 界面拿不到「读了正文 / 只有摘要」这一档"
    assert d["body_grade"] == _grade_of(n_chunks), \
        "%d 块应是 %r，实为 %r" % (n_chunks, _grade_of(n_chunks), d["body_grade"])


def test_摘要级与无正文是两个不同的档(graded_db):
    """⚠ 「没有正文块」≠「有块但只有摘要」——
    界面要能分开说（前者是「点进去什么都没有」，后者是「只有摘要可引」）。"""
    assert _payload("zero")["body_grade"] == "none"
    assert _payload("one")["body_grade"] == "abstract_only"
    assert _payload("five")["body_grade"] == "body"


def test_证据档与全文来源是并存的两件事(graded_db):
    """⛔ `body_grade` 不许顶替 `fulltext_kind` —— 两者说的是不同的事：

    · fulltext_kind = 全文**能从哪来**（txt / chunks / 什么都没有）
    · body_grade    = 库里**有没有正文**（读了正文 / 只有摘要 / 什么都没有）

    把两者合并 ⇒ 「这篇有正文块但全文要靠重建」这类信息就没了。
    """
    d = _payload("one")
    assert "fulltext_kind" in d and "body_grade" in d, \
        "证据档与全文来源必须并存，不能互相顶替"
    assert d["fulltext_kind"] == "chunks", \
        "fulltext_kind 被证据档顶替了（实为 %r）" % (d.get("fulltext_kind"),)
    assert d["body_grade"] == "abstract_only"


def test_列表载荷里也有证据档(graded_db):
    """⚠⚠ 卡片渲染用的是 **`list_papers` 的载荷**，不是 `get_paper` 的详情。

    只测详情 ⇒ 列表接口漏了这个字段时**判据照样绿**，
    而界面上那张卡片照样不显示证据档（本项目已踩过「投递端没验」的坑）。
    """
    res = library.list_papers(limit=20)
    papers = res.get("papers") if isinstance(res, dict) else []
    assert papers, "临时库里应该有论文 —— 夹具没建起来"
    by_id = {p.get("id"): p for p in papers}
    for pid, want in (("one", "abstract_only"), ("four", "body"), ("zero", "none")):
        assert pid in by_id, "列表里没有 %s ⇒ 夹具/列表口径不对" % pid
        assert by_id[pid].get("body_grade") == want, (
            "列表载荷里 %s 的 body_grade 应为 %r，实为 %r"
            % (pid, want, by_id[pid].get("body_grade")))


# ── ② 真库不变量：产品的档位必须与判据自己的 SQL 口径一致 ────────────
#
# ⚠⚠ **产品读的那份库必须与判据自己 SQL 读的那份库是同一个文件**
#   （2026-10-20 实测踩过）：
#   根 `conftest.py` 把 `ASSISTANT_DATA_DIR` **和** `PAPERS_DB` 都指向沙箱
#   ⇒ pytest 里 `library.db_path()` 拿到的是**沙箱库**，
#   而判据的 SQL 若直接写死 `memory_store/papers.db` 读的是**真库**
#   ⇒ 两边是**两个数据集** ⇒ 判据报的是「论文不存在」这种假红，
#   看起来像产品有 bug，其实是**尺子量错了对象**。
#   ⇒ 正确做法（与本仓 `tests/indexer/*` 既有范式同源）：
#     用 `real_library_db` 装置拿真库路径，**并把产品的 `db_path` 也指过去**。


@pytest.fixture
def real_grading(real_library_db, monkeypatch):
    """把产品与判据都指到**同一份真库**。"""
    if not real_library_db.exists():
        pytest.skip("需要真库")
    monkeypatch.setattr(library, "db_path", lambda: real_library_db)
    return real_library_db


def test_装置自证_跑的是真库(real_grading):
    """⚠ 装置不对 = 后面全白测：打到了沙箱/空库，上面那些断言会**空过**。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "篇数不像真库（%d）⇒ 装置指错了库" % n_papers


def test_真库抽样里产品档位与判据口径一致(real_grading):
    """⚖ **不钉绝对数**（库会长大 ⇒ 钉死必假红）⇒ 钉**一致性**。

    ⚖ 尺子在本判据这边（自己数块数），产品那边只提供档位。
    """
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        rows = conn.execute(
            "SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id"
        ).fetchall()
        counts = {r[0]: r[1] for r in rows}
        ids = list(counts)
        rnd = random.Random(20261020)
        sample = rnd.sample(ids, min(25, len(ids)))
    finally:
        conn.close()

    for pid in sample:
        d = _payload(pid)
        want = _grade_of(counts[pid])
        assert d.get("body_grade") == want, (
            "%s：%d 块应是 %r，产品给 %r" % (pid, counts[pid], want,
                                          d.get("body_grade")))


def test_真库里只有摘要的论文确实只占少数(real_grading):
    """⚖ 抽样里的「只有摘要」比例要接近全库比例（15.8%）——
    比例突变说明分档口径或库的性质变了。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        n_abs = conn.execute(
            "SELECT COUNT(*) FROM (SELECT paper_id, COUNT(*) n FROM chunks "
            "GROUP BY paper_id) WHERE n <= ?",
            (MAX_ABSTRACT_ONLY_CHUNKS,)).fetchone()[0]
    finally:
        conn.close()
    ratio = n_abs / max(1, total)
    assert 0.05 <= ratio <= 0.40, \
        "「只有摘要」的比例变成 %.1f%%（%d/%d）⇒ 分档口径或库的性质变了" % (
            ratio * 100, n_abs, total)


# ── ③ 消费层：前端真的读了它（源码级 —— 本机没有 node） ───────────────


def test_前端在徽章函数里读了body_grade():
    body = _badge_body()
    assert "body_grade" in body, \
        "徽章函数里没有读 body_grade ⇒ 后端给了档位，前端却不用"


def test_卡片渲染里真的调用了bodyGradeBadge():
    """⚠⚠ 「函数定义了」≠「卡片上调用了」。

    只断言函数存在 ⇒ 删掉卡片里的调用点，判据照样绿，
    而界面上那 2,999 篇论文看起来跟正文论文**一模一样**。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    calls = re.findall(r"(?<!function )\bbodyGradeBadge\s*\(", src)
    assert calls, \
        "bodyGradeBadge 只定义没调用 ⇒ 卡片渲染里没有证据档徽章"


def test_前端把只有摘要这一档渲染出来了():
    body = _badge_body()
    assert "abstract_only" in body, \
        "徽章函数里没有 abstract_only 这个分支 ⇒ 「只有摘要」这一档渲不出来"
    # ⚖ 2026-10-20 改：说法从「仅摘要」改成「**只有摘要**」——
    #   ① 用户原话就是「只有摘要」；
    #   ② 同一轮把「正文档」做成可筛维度 ⇒ 徽章与筛选必须**同一套词**，
    #      同一个概念两处漂 ⇒ 用户按界面上的词找不到对应的筛选项。
    #   ⛔ 面板**拉取批次**文案里的「仅摘要 N 篇」是同事的活儿（它的 node
    #      测试钉着那个词）⇒ 不在本次改动范围内，账本里写清这个差异。
    assert "只有摘要" in body, \
        "徽章函数里没有「只有摘要」这个说法 ⇒ 用户看不懂这一档是什么"
    assert re.search(r"!==\s*'abstract_only'", body), \
        "「只有摘要」没有独占判断 ⇒ 其它档位也会被误标成仅摘要"


def test_只有摘要的徽章用的是警示样式():
    """⚖ 证据档是**警示**：用户要点进去才发现只有摘要，就晚了。
    ⇒ 徽章必须走警示色，且那个 CSS 类必须**真的存在**
    （类名写错 = 徽章渲染出来没有样式，白标一个「仅摘要」）。
    """
    body = _badge_body()
    assert "papers-badge-warn" in body, \
        "「仅摘要」徽章没用警示样式 ⇒ 用户会当成普通标签划过去"
    css = PAPERS_CSS.read_text(encoding="utf-8")
    assert ".papers-badge-warn" in css, \
        "CSS 里没有 .papers-badge-warn ⇒ 徽章渲染出来没有样式"
