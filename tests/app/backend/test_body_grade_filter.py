# tests/app/backend/test_body_grade_filter.py
# 用途：论文库面板能按「**正文档**」浏览 —— 点了「只有摘要」就只看到那批论文。
#
# ⚠⚠ 为什么要有这条（2026-10-20 真库实测 + 账本复核）
#
#   ① 用户的原话是「库里有什么（**可按主题、venue、证据档浏览的论文卡片**）」
#      ⇒ 「正文档」必须是**能点的筛选维度**，不只是卡片上的一枚徽章。
#      上一轮把徽章做出来了，**筛选没接** ⇒ 徽章只能看、不能用。
#
#   ② ⚠⚠ **术语撞名**：仓库里「证据档」早就有明确含义 ——
#      `core/research_rank.py` 的 `chunk_basis`（fulltext/abstract/metadata/unknown），
#      是研究相关名次三轴之一（权重 0.15）。
#      ⇒ 本轮把「库里有没有正文」这一维改叫「**正文档**」，
#        与 `chunk_basis`（抽取来源档）**明确区分**，两个词各指一件事。
#
#   ③ 真库实测：两个口径**99.96% 一致**（18,962 篇里 9 篇错位，错位处
#      `body_grade` 全对、`chunk_basis` 全错）⇒ 但它们**说的不是同一件事**：
#      `chunk_basis` 记的是「**入库那一刻**的来源」，`body_grade` 说的是
#      「**库里现在有什么**」⇒ 筛选必须按**库里现在有什么**。
#
# ⚖ 判据的口径（**尺子住在判据自己这里**）
#   · 「只有摘要」= 块数 ≤ 3；「读了正文」= 块数 ≥ 4（**不 import 产品的常量**）
#   · 阈值敏感度实测：按「块总字符 < 5,000 / 10,000 / 20,000」算
#     = 3,001 / 3,001 / 3,009 篇 ⇒ 最多差 8 篇（0.27%）⇒ 结论稳
#   · 块数分布是**双峰**：1 块 2,278 · 2 块 367 · 3 块 354 · 4~19 块仅 24 篇
#     · ≥20 块 15,939 篇 ⇒ 谷底极清晰
"""正文档这一维要能**筛**（不只是卡片上的一枚徽章）。"""
import json
import pathlib
import re
import sqlite3

import pytest

from app.backend import library

#: 判据自己的口径（⛔ 不 import 产品的常量）
MAX_ABSTRACT_ONLY_CHUNKS = 3
MIN_BODY_CHUNKS = 4
ROOT = pathlib.Path(__file__).resolve().parents[3]
PAPERS_JS = ROOT / "app/frontend/js/papers.js"

#: 三档的取值（**与产品同一套词**，不引入第二套词表）
GRADES = ("body", "abstract_only", "none")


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
    # ⚖ 边界两侧都带：3 块（摘要级上限）与 4 块（正文级下限）
    for pid, n in (("zero", 0), ("one", 1), ("three", 3), ("four", 4)):
        _make_paper(conn, pid, n)
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def _plain(resp) -> dict:
    """`list_papers` 出错时返回 **JSONResponse** ⇒ 取它的 body。

    ⚖ 照仓库既有的 `tests/app/backend/test_papers_hit_real_library.py::_plain`
    （同一个端点的同一种形态 ⇒ 不另造一套）。
    """
    if hasattr(resp, "body"):
        try:
            return json.loads(resp.body)
        except Exception:                      # noqa: BLE001
            return {}
    if isinstance(resp, (dict, list)):
        return resp
    return {}


def _ids(payload):
    return sorted(p.get("id") for p in (payload.get("papers") or []))


# ── ① 筛选：点了「只有摘要」就只回那批 ──────────────────────────────


@pytest.mark.parametrize("grade,expect", [
    ("abstract_only", ["one", "three"]),
    ("body", ["four"]),
    ("none", ["zero"]),
])
def test_按正文档筛选只回该档的论文(graded_db, grade, expect):
    """⚠ 这是本轮的核心：**筛选真的生效**。

    ⚖ 期望值由本判据自己的块数口径算（`_grade_of`），⛔ 不 import 产品常量。
    """
    res = _plain(library.list_papers(body_grade=grade, limit=50))
    got = _ids(res)
    assert got == expect, (
        "按 %r 筛选应当只回 %s，实为 %s" % (grade, expect, got))


def test_不筛时三档都在(graded_db):
    """⚠ 负控：加了筛选维度**不许**把默认列表改窄。"""
    res = library.list_papers(limit=50)
    assert _ids(res) == ["four", "one", "three", "zero"], \
        "默认列表变了：%s" % _ids(res)


def test_非法档位被拒而不是静默忽略(graded_db):
    """⚠⚠ 静默忽略 = 用户点了「只有摘要」却拿到**全库**，
    而界面上还显示「已筛选」⇒ 那是骗人。"""
    res = _plain(library.list_papers(body_grade="not_a_grade", limit=50))
    # ⚠⚠ **必须拒绝**（不接受「静默忽略 + 回全库」那种写法）：
    #   静默忽略 = 用户点了「只有摘要」却拿到**全库**，而界面还显示
    #   「已筛选」⇒ 用户以为自己看的是摘要级论文 ⇒ 这是**骗人**。
    #   ⚖ 面板的取值只来自 facet（只给合法值）⇒ 非法值只可能来自手敲的 URL
    #   ⇒ 明确 400 + 说清合法取值，就是最老实的做法。
    assert res.get("status") == "error", (
        "非法档位必须明确拒绝，实为 %r（若静默忽略，界面会显示「已筛选」"
        "而结果其实是全库）" % (res,))
    assert "正文档" in str(res.get("error") or ""), \
        "报错要说清是「正文档」这一维：%r" % (res.get("error"),)


def test_库里没有chunks表时如实报错(tmp_path, monkeypatch):
    """⚠⚠ 降级不许静默：没有正文块 ⇒ 这一维**不存在** ⇒ 必须说清。

    ⛔ 若默默回全库 ⇒ 用户以为筛了「读了正文」，其实筛了个空。
    """
    path = tmp_path / "nochunks.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO papers(id,title) VALUES ('p1','P one')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    res = _plain(library.list_papers(body_grade="body", limit=10))
    assert res.get("status") == "error", \
        "没有 chunks 表时应当明确报错（%r）" % (res,)
    assert "正文块" in str(res.get("error") or ""), \
        "报错要说清缺的是正文块：%r" % (res.get("error"),)


# ── ② facets：这一维要有可点的计数，且**不受自己筛选影响** ────────────


def test_facets里有正文档这一组的三档计数(graded_db):
    res = _plain(library.list_papers(limit=50))
    facets = res.get("facets") or {}
    bucket = facets.get("body_grade")
    assert isinstance(bucket, dict), \
        "facets 里没有 body 这一组（%r）⇒ 界面上没有可点的筛选器" % (
            sorted(facets),)
    assert bucket.get("body") == 1, "读过正文应当 1 篇，实为 %r" % bucket.get("body")
    assert bucket.get("abstract_only") == 2, \
        "只有摘要应当 2 篇（1 块 + 3 块），实为 %r" % bucket.get("abstract_only")
    assert bucket.get("none") == 1, "无正文应当 1 篇，实为 %r" % bucket.get("none")


def test_facets计数不受自己这一维的筛选影响(graded_db):
    """⚖ 标准 faceted search 行为：算某一维时**跳过它自己**的过滤。

    ⇒ 选中「只有摘要」后，侧栏里「读了正文 N 篇」仍要是全量口径，
      否则用户点不动另一个档（它显示 0 篇）。
    """
    res = _plain(library.list_papers(body_grade="abstract_only", limit=50))
    bucket = (res.get("facets") or {}).get("body_grade") or {}
    assert bucket.get("body") == 1, \
        "选中「只有摘要」后 facets 仍应报「读了正文 1 篇」，实为 %r" % bucket
    assert bucket.get("abstract_only") == 2, \
        "facets 的「只有摘要」计数不该被自己筛掉，实为 %r" % bucket


# ── ③ 真库：这一维的计数必须与判据自己的 SQL 一致 ────────────────────


@pytest.fixture
def real_grading(real_library_db, monkeypatch):
    """把产品与判据都指到**同一份真库**。

    ⚠⚠ 根 `conftest.py` 把 `ASSISTANT_DATA_DIR` **和** `PAPERS_DB` 都指向沙箱
    ⇒ pytest 里 `library.db_path()` 拿到的**不是真库**
    ⇒ 两边不是同一个数据集时，判据报的是**假红**（2026-10-20 实测踩过）。
    """
    if not real_library_db.exists():
        pytest.skip("需要真库")
    monkeypatch.setattr(library, "db_path", lambda: real_library_db)
    return real_library_db


def test_装置自证_跑的是真库(real_grading):
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "篇数不像真库（%d）⇒ 装置指错了库" % n_papers


def test_真库里facets的三档计数与判据自己的SQL一致(real_grading):
    """⚖ 尺子在本判据这边（自己数块数），产品那边只给计数。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        want = {"body": 0, "abstract_only": 0, "none": 0}
        for (n,) in conn.execute(
                "SELECT COUNT(*) FROM chunks GROUP BY paper_id"):
            if n >= MIN_BODY_CHUNKS:
                want["body"] += 1
            elif n > 0:
                want["abstract_only"] += 1
        want["none"] = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] \
            - want["body"] - want["abstract_only"]
    finally:
        conn.close()

    res = _plain(library.list_papers(limit=1))
    bucket = (res.get("facets") or {}).get("body_grade") or {}
    for k, v in want.items():
        assert bucket.get(k) == v, (
            "facets.body[%r] 应当是 %d，实为 %r" % (k, v, bucket.get(k)))


def test_真库里按只有摘要筛出来的篇数与判据口径一致(real_grading):
    """⚖ 端到端：**筛出来的篇数**也要与判据自己的 SQL 一致。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        want = conn.execute(
            "SELECT COUNT(*) FROM (SELECT paper_id, COUNT(*) n FROM chunks "
            "GROUP BY paper_id) WHERE n > 0 AND n < ?",
            (MIN_BODY_CHUNKS,)).fetchone()[0]
    finally:
        conn.close()
    res = _plain(library.list_papers(body_grade="abstract_only", limit=1))
    assert res.get("total") == want, (
        "按「只有摘要」筛应当是 %d 篇，实为 %r" % (want, res.get("total")))


# ── ④ 消费层：前端真的能点这一维（本机没有 node ⇒ 源码级） ─────────────


def test_前端白名单含正文档这一维():
    """⚠⚠ 白名单漏一个 = 卡片画得出来、点下去被**静默丢弃**。

    ⚖ 本仓已踩过同款坑（注释里写着「后加的维度如果只改渲染不改这里，
    卡片会画出来但点击被 toggleFacet 静默丢弃 —— 正是『死按钮』那一类」）。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"var FILTER_DIMS\s*=\s*\[(.*?)\];", src, re.S)
    assert m, "前端里找不到 FILTER_DIMS 白名单"
    # ⚠⚠⚠ **必须剥掉注释再取字面量**（2026-10-20 实测踩过）：
    #   原版判据是「数组文本里 grep 得出 body_grade」⇒ 变异把**数组元素**删掉、
    #   注释里那个词还在 ⇒ 判据照样绿 ⇒ **假绿**。
    #   ⇒ 只认**去掉注释后**的字符串字面量。
    arr = re.sub(r"//[^\n]*", "", m.group(1))
    lits = re.findall(r"['\"]([^'\"]+)['\"]", arr)
    assert "body_grade" in lits, (
        "FILTER_DIMS 的字面量里没有 body_grade（实际：%s）⇒ "
        "点这一维会被静默丢弃（死按钮）" % lits)


def test_前端把正文档这一组画出来():
    src = PAPERS_JS.read_text(encoding="utf-8")
    assert re.search(r"dim:\s*'body_grade'", src), \
        "facet 维度表里没有 body_grade ⇒ 侧栏不画这一组"
    assert "正文档" in src, \
        "前端没有「正文档」这个说法 ⇒ 用户看不懂这一组是什么"


def test_徽章与筛选用同一套说法():
    """⚖⚠ 同一个概念在**两个界面上**不许两套词。

    ⚖ 上一轮的徽章写「仅摘要」、用户原话是「**只有摘要**」⇒ 两处漂了。
    ⇒ 判据钉住：徽章函数体里必须出现「只有摘要」这三个字。

    ⚖ 这条**不是**「文件里出现过这个词」那种弱断言 ——
    上一轮面板的拉取文案里本来就有一处「仅摘要 N 篇」⇒ 全文件 grep 恒绿。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"function\s+bodyGradeBadge\s*\([^)]*\)\s*\{(.*?)\n\s*\}",
                  src, re.S)
    assert m, "前端里找不到 bodyGradeBadge（徽章函数）"
    assert "只有摘要" in m.group(1), (
        "徽章的说法与筛选的说法不一致 ⇒ 同一个概念两套词。"
        "（用户原话是「只有摘要」）")


def test_前端把后端的档位枚举映射成中文():
    """⚖⚠ 断言**映射关系**，不是「文件里出现过这三个词」——
    三个词可能出现在别处（上一轮的「仅摘要」就出现在面板的拉取文案里）。"""
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"function\s+bodyGradeLabel\s*\([^)]*\)\s*\{(.*?)\n\s*\}", src, re.S)
    assert m, "前端里找不到 bodyGradeLabel（档位枚举 → 中文的映射）"
    body = m.group(1)
    for pair in (("body", "读了正文"), ("abstract_only", "只有摘要"),
                 ("none", "无正文")):
        assert pair[0] in body, "映射里没有 %r" % pair[0]
        assert pair[1] in body, "映射里 %r 没有对应说法「%s」" % pair
