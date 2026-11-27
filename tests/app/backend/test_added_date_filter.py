# tests/app/backend/test_added_date_filter.py
# 用途：论文库面板能按「**入库日期**」浏览 —— 用户一眼看清「**今天新来了什么**」。
#
# ⚠⚠ 为什么要有这条（2026-10-20 真库实测 + 账本复核）
#
#   ① 用户原话：界面四件事的第 ③ 件是「**今天新来了什么**」
#      （arXiv 每日推送捞到并落库了什么）⇒ 光给一个**数**（「入库 20 篇」）
#      答不了这题 ⇒ 必须能**筛到那批论文**。
#
#   ② ⚠⚠ **时区陷阱（本轮实测抓到的）**：
#      `papers.added_at` 存的是 **UTC**（schema 默认 `datetime('now')`，
#      实测本机 08:34 UTC = 16:34 本地，差 8 小时）⇒
#      **按 UTC 分日**会把「昨晚到今早入库的」算到前一天。
#      真库实测两种口径**实打实不同**：
#          10-19：UTC 73 篇  vs  本地 **89** 篇
#          10-15：UTC 13 篇  vs  本地 **76** 篇
#      ⇒ 这一维必须按**本地日**分组（用户说的「今天」是本地日）。
#      ⚖ 代价实测：本地日分组 0.0229 s vs UTC 0.0129 s（+10 ms）⇒ 放得下。
#
#   ③ ⚖ **事实源是库**（不是内存作业）：拉取作业的状态只活在进程内，
#      进程一重启就没了；`papers.added_at` 才是**重启后仍然答得出来**的那一份。
#
# ⚖ 判据的口径（**尺子住在判据自己这里**）
#   · 本地日 = 把 `added_at`（UTC 文本）转成**本机本地时区**后取日期部分
#     ⇒ 判据用 Python 自己转，⛔ 不抄产品的 SQL 表达式；
#   · 期望值由判据自己的 SQL / Python 算，⛔ 不 import 产品的常量。
"""入库日期这一维要能**筛**（界面上「今天新来了什么」的入口）。"""
import datetime as dt
import json
import pathlib
import re
import sqlite3

import pytest

from app.backend import library

ROOT = pathlib.Path(__file__).resolve().parents[3]
PAPERS_JS = ROOT / "app/frontend/js/papers.js"

#: 判据自己的入库时间样本（**UTC**，与 schema 默认 `datetime('now')` 同口径）
#: ⚖ `p_evening` 是**时区陷阱样本**：UTC 日 = 10-19，本地日（UTC+8）= 10-20
#:   ⇒ 按 UTC 分日会把它算错一天。
SAMPLES = (
    ("p_morning", "2026-10-20 01:05:49"),
    ("p_evening", "2026-10-19 20:00:00"),
    ("p_yesterday", "2026-10-18 12:00:00"),
    ("p_old", "2026-09-30 00:00:00"),
)


def _local_day(utc_text: str) -> str:
    """把 `added_at`（UTC 文本）转成**本地日**。

    ⚖ 判据自己转（⛔ 不抄产品的 SQL）⇒ 两边独立算、结果必须一致。
    ⚖ SQLite 的 `date(x,'localtime')` 与 Python 的 `astimezone()` 用的是
    **同一个系统时区** ⇒ 本机一致。
    """
    naive = dt.datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S")
    return naive.replace(tzinfo=dt.timezone.utc).astimezone().strftime("%Y-%m-%d")


def _utc_day(utc_text: str) -> str:
    return utc_text[:10]


@pytest.fixture
def dated_db(tmp_path, monkeypatch):
    from db import connect
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    for pid, added in SAMPLES:
        conn.execute("INSERT INTO papers(id,title,added_at) VALUES (?,?,?)",
                     (pid, "P " + pid, added))
        # ⚖ 每篇给 1 块 ⇒ 「正文档」这一维也能用（1 块 = 只有摘要）
        #   ⇒ 导出那条判据能同时验两个维度。
        conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (pid, 0, "body text of " + pid, "1 Sec", 4))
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


# ── ① 筛选：点了某个日期就只回那天入库的 ────────────────────────────


def test_按入库日期筛选只回那天入库的论文(dated_db):
    """⚠ 这是本轮的核心：**筛选真的生效**。

    ⚖ 期望值由本判据自己转本地日算出来（⛔ 不抄产品的 SQL）。
    """
    day = _local_day("2026-10-18 12:00:00")
    expect = sorted(pid for pid, added in SAMPLES if _local_day(added) == day)
    assert expect, "样本里应当至少有一天（判据自身的前提）"
    res = _plain(library.list_papers(added=day, limit=50))
    got = _ids(res)
    assert got == expect, (
        "按 %r 筛选应当只回 %s，实为 %s" % (day, expect, got))


def test_按本地日筛选时晚间入库的那篇必须被算进来(dated_db):
    """⚠⚠⚠ 本轮抓到的**时区陷阱**的守卫（**筛选侧**，facet 侧另有一条）。

    `p_evening` 的入库时间是 `2026-10-19 20:00:00`（UTC）
    ⇒ 本地日（UTC+8）是 **2026-10-20**、UTC 日是 2026-10-19。

    ⚖⚠ **为什么这条不能省**：若按 UTC 分日筛「2026-10-20」，
      `p_evening` 就**筛不到了** ⇒ 用户点「今天」却看不到昨晚到今早入库的论文
      ⇒ 「今天新来了什么」**答错**。
    ⚖ 期望值按样本算（本地日 = 2026-10-20 的有 2 篇），不写死。
    """
    utc_text = "2026-10-19 20:00:00"
    day = _local_day(utc_text)
    if day == _utc_day(utc_text):
        pytest.skip("本机时区就是 UTC ⇒ 本地日与 UTC 日相同，测不了这个陷阱")
    expect = sorted(pid for pid, added in SAMPLES if _local_day(added) == day)
    res = _plain(library.list_papers(added=day, limit=50))
    got = _ids(res)
    assert got == expect, (
        "按本地日 %r 筛选应当回 %s（含昨晚 20:00 UTC 入库的那篇），实为 %s"
        % (day, expect, got))


def test_不筛时所有日期都在(dated_db):
    """⚠ 负控：加了筛选维度**不许**把默认列表改窄。"""
    res = library.list_papers(limit=50)
    assert _ids(res) == sorted(pid for pid, _ in SAMPLES), \
        "默认列表变了：%s" % _ids(res)


def test_非法日期被拒而不是静默忽略(dated_db):
    """⚠⚠ 静默忽略 = 用户点了一个日期却拿到**全库**，
    而界面上还显示「已筛选」⇒ 那是骗人。"""
    for bad in ("not-a-date", "2026-13-40", "20261020", ""):
        res = _plain(library.list_papers(added=bad, limit=50))
        if bad == "":
            # ⚠ 空值 = **不筛**（与其它维度一致）⇒ 不该报错。
            assert res.get("status") != "error", "空值应当等于「不筛」"
            continue
        assert res.get("status") == "error", (
            "非法日期 %r 必须明确拒绝，实为 %r（若静默忽略，界面会显示「已筛选」"
            "而结果其实是全库）" % (bad, res))
        assert "入库日期" in str(res.get("error") or ""), \
            "报错要说清是「入库日期」这一维：%r" % (res.get("error"),)


def test_库里没有added_at列时如实报错(tmp_path, monkeypatch):
    """⚠⚠ 降级不许静默：没有入库时间 ⇒ 这一维**不存在** ⇒ 必须说清。

    ⛔ 若默默回全库 ⇒ 用户以为筛了「今天」，其实筛了个空。
    """
    path = tmp_path / "noadded.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO papers(id,title) VALUES ('p1','P one')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    res = _plain(library.list_papers(added="2026-10-20", limit=10))
    assert res.get("status") == "error", \
        "没有 added_at 列时应当明确报错（%r）" % (res,)
    assert "入库" in str(res.get("error") or ""), \
        "报错要说清缺的是入库时间：%r" % (res.get("error"),)


# ── ② facets：这一维要有可点的计数，且**不受自己筛选影响** ────────────


def test_facets里有入库日期这一组且按本地日计数(dated_db):
    res = _plain(library.list_papers(limit=50))
    facets = res.get("facets") or {}
    bucket = facets.get("added")
    assert isinstance(bucket, dict), \
        "facets 里没有 added 这一组（%r）⇒ 界面上没有可点的筛选器" % (
            sorted(facets),)
    want = {}
    for _pid, added in SAMPLES:
        want[_local_day(added)] = want.get(_local_day(added), 0) + 1
    for day, n in want.items():
        assert bucket.get(day) == n, (
            "facets.added[%r] 应当是 %d，实为 %r" % (day, n, bucket.get(day)))


def test_facets按本地日而不是UTC日(dated_db):
    """⚠⚠⚠ 本轮抓到的**时区陷阱**的守卫。

    `p_evening` 的入库时间是 `2026-10-19 20:00:00`（UTC）
    ⇒ 本地日（UTC+8）是 **2026-10-20**、UTC 日是 2026-10-19。
    ⇒ 按 UTC 分日就会把它算错一天 ⇒ 「今天新来了什么」答错。

    ⚖ 本机时区若恰好是 UTC，两个口径相同 ⇒ 这条退化成「两边一致」的弱断言
    （不制造假红），但在非 UTC 机器上它是**真的**在咬。
    """
    utc_text = "2026-10-19 20:00:00"
    if _local_day(utc_text) == _utc_day(utc_text):
        pytest.skip("本机时区就是 UTC ⇒ 本地日与 UTC 日相同，测不了这个陷阱")
    res = _plain(library.list_papers(limit=50))
    bucket = (res.get("facets") or {}).get("added") or {}
    # ⚖ 期望值**按样本算**，不写死：
    #   本地日 = 2026-10-20 的样本有 **2** 篇（`p_morning` 本身就在那天，
    #   加上 `p_evening` —— 它 UTC 日是 10-19、**本地日**是 10-20）。
    want = sum(1 for _pid, added in SAMPLES if _local_day(added) == _local_day(utc_text))
    assert bucket.get(_local_day(utc_text)) == want, (
        "晚间入库的论文应当算在**本地日** %r 下（该档共 %d 篇），实为 %r"
        % (_local_day(utc_text), want, bucket))
    assert _utc_day(utc_text) not in bucket, \
        ("库里不该再有 UTC 日 %r 这一档（本地日才是用户的「今天」）：%r"
         % (_utc_day(utc_text), bucket))


def test_facets计数不受自己这一维的筛选影响(dated_db):
    """⚖ 标准 faceted search 行为：算某一维时**跳过它自己**的过滤。

    ⇒ 选中某天后，侧栏里其它天的计数仍要是全量口径，
      否则用户点不动另一天（它显示 0 篇）。
    """
    day = _local_day("2026-10-18 12:00:00")
    res = _plain(library.list_papers(added=day, limit=50))
    bucket = (res.get("facets") or {}).get("added") or {}
    total = len(SAMPLES)
    assert sum(bucket.values()) == total, \
        "选中 %r 后 facets 仍应是全量口径（%d 篇），实为 %r" % (day, total, bucket)


# ── ③ 真库：这一维的计数必须与判据自己的算法一致 ────────────────────


@pytest.fixture
def real_dated(real_library_db, monkeypatch):
    """把产品与判据都指到**同一份真库**。

    ⚠⚠ 根 `conftest.py` 把 `ASSISTANT_DATA_DIR` **和** `PAPERS_DB` 都指向沙箱
    ⇒ pytest 里 `library.db_path()` 拿到的**不是真库**
    ⇒ 两边不是同一个数据集时，判据报的是**假红**（2026-10-20 实测踩过）。
    """
    if not real_library_db.exists():
        pytest.skip("需要真库")
    monkeypatch.setattr(library, "db_path", lambda: real_library_db)
    return real_library_db


def test_装置自证_跑的是真库(real_dated):
    conn = sqlite3.connect("file:%s?mode=ro" % real_dated, uri=True)
    try:
        n_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n_papers > 10_000, "篇数不像真库（%d）⇒ 装置指错了库" % n_papers


def test_真库里facets的按日计数与判据自己的算法一致(real_dated):
    """⚖ 尺子在本判据这边（自己转本地日），产品那边只给计数。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_dated, uri=True)
    try:
        want = {}
        for (added,) in conn.execute("SELECT added_at FROM papers"):
            if not added:
                continue
            d = _local_day(added)
            want[d] = want.get(d, 0) + 1
    finally:
        conn.close()
    assert want, "真库里应当有入库时间"

    res = _plain(library.list_papers(limit=1))
    bucket = (res.get("facets") or {}).get("added") or {}
    for d, n in want.items():
        assert bucket.get(d) == n, (
            "facets.added[%r] 应当是 %d，实为 %r" % (d, n, bucket.get(d)))


def test_真库里按某一天筛出来的篇数与判据口径一致(real_dated):
    """⚖ 端到端：**筛出来的篇数**也要与判据自己的算法一致。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_dated, uri=True)
    try:
        day, want = conn.execute(
            "SELECT substr(added_at,1,10), COUNT(*) FROM papers "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    # ⚖ 判据自己把那一天换算成本地日（UTC 日与本地日可能不是同一天）
    conn = sqlite3.connect("file:%s?mode=ro" % real_dated, uri=True)
    try:
        want_local = 0
        for (added,) in conn.execute(
                "SELECT added_at FROM papers WHERE substr(added_at,1,10)=?", (day,)):
            if _local_day(added) == _local_day(day + " 00:00:00"):
                want_local += 1
    finally:
        conn.close()
    res = _plain(library.list_papers(added=_local_day(day + " 00:00:00"), limit=1))
    assert res.get("total") == want_local, (
        "按 %r 筛应当是 %d 篇，实为 %r"
        % (_local_day(day + " 00:00:00"), want_local, res.get("total")))


# ── ④ 导出：必须与列表**同一套筛选** ────────────────────────────────


@pytest.mark.parametrize("kwargs,label", [
    ({"added": _local_day("2026-10-18 12:00:00")}, "入库日期"),
    ({"body_grade": "abstract_only"}, "正文档"),
])
def test_导出与列表对同一组筛选给出一致的篇数(dated_db, kwargs, label):
    """⚖⚠⚠ **导出必须与列表同一套筛选**（本轮修的缺口）。

    ⚖ 前端 `addFilterParams` 把**全部**维度写进 query 串（列表与导出共用）
    ⇒ 后端导出若不接这个维度，用户在界面上筛完、导出的 BibTeX 却是**全库**
    ⇒ 屏幕上是 3 篇、文件里是 18,962 篇 ⇒ **骗人**。
    ⚖ 这条也顺带钉住上一轮的 `body_grade`（它当时**没接**导出）。
    """
    lst = _plain(library.list_papers(limit=50, **kwargs))
    exp = _plain(library.export_papers_bibtex(cap=100, **kwargs))
    assert exp.get("status") == "ok", \
        "导出报错：%r" % (exp,)
    assert exp.get("total") == lst.get("total"), (
        "按「%s」筛选时，导出给 %r 篇、列表给 %r 篇 ⇒ 两者口径不一致"
        % (label, exp.get("total"), lst.get("total")))
    assert exp.get("count") == exp.get("total"), \
        "导出的条数与总数不一致（%r vs %r）" % (exp.get("count"), exp.get("total"))


def test_导出对非法取值也明确拒绝(dated_db):
    """⚖ 导出与列表**同一套校验** ⇒ 非法值不许在导出这条路上静默通过。"""
    exp = _plain(library.export_papers_bibtex(added="2026-13-40", cap=10))
    assert exp.get("status") == "error", \
        "导出对非法日期必须明确拒绝，实为 %r" % (exp,)


# ── ⑤ 消费层：前端真的能点这一维（本机没有 node ⇒ 源码级） ─────────────


def test_前端白名单含入库日期这一维():
    """⚠⚠ 白名单漏一个 = 卡片画得出来、点下去被**静默丢弃**（死按钮）。

    ⚖⚠⚠ **必须剥掉注释再取字面量**（2026-10-20 实测踩过）：
      原版判据是「数组文本里 grep 得出这个词」⇒ 变异把**数组元素**删掉、
      注释里那个词还在 ⇒ 判据照样绿 ⇒ **假绿**。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"var FILTER_DIMS\s*=\s*\[(.*?)\];", src, re.S)
    assert m, "前端里找不到 FILTER_DIMS 白名单"
    arr = re.sub(r"//[^\n]*", "", m.group(1))
    lits = re.findall(r"['\"]([^'\"]+)['\"]", arr)
    assert "added" in lits, (
        "FILTER_DIMS 的字面量里没有 added（实际：%s）⇒ "
        "点这一维会被静默丢弃（死按钮）" % lits)


def test_前端把入库日期这一组画出来():
    src = PAPERS_JS.read_text(encoding="utf-8")
    assert re.search(r"dim:\s*'added'", src), \
        "facet 维度表里没有 added ⇒ 侧栏不画这一组"
    assert "入库日期" in src, \
        "前端没有「入库日期」这个说法 ⇒ 用户看不懂这一组是什么"


def test_前端把这一组按日期新到旧排():
    """⚖⚠ 「今天新来了什么」⇒ **最新的那天必须排在最前**。

    ⚖ 现有的排序是「按篇数降序」（分类、来源都是）⇒ 若照抄，
      **本地 10-07 那个 17,908 篇的批量入库日**会排在 10-20 前面 ⇒
      用户第一眼看到的是三个月前的批量，而不是今天新来的。
    ⚖⚠ 口径：这一维按**本地日**分组 ⇒ 同一批论文在 **UTC** 口径下
      是「10-06、17,356 篇」⇒ 引用这个数必须带口径。
    ⇒ 这一维必须按**日期降序**。
    """
    src = PAPERS_JS.read_text(encoding="utf-8")
    m = re.search(r"var\s+dims\s*=\s*\[(.*?)\n\s*\];", src, re.S)
    assert m, "前端里找不到 facet 维度表（var dims）"
    entry = re.search(r"\{[^{}]*dim:\s*'added'[^{}]*\}", m.group(1))
    assert entry, "维度表里没有 added 这一项：%r" % m.group(1)
    assert "order: 'date'" in entry.group(0), (
        "added 这一维没有声明 order: 'date' ⇒ 它会按篇数排序，"
        "今天的论文会被批量入库日挤下去：%r" % entry.group(0))
    assert re.search(r"===\s*'date'", src), \
        "排序代码里没有处理 'date' 的分支 ⇒ 声明了 order: 'date' 也不生效"
    # ⚖⚠ **不钉变量名**：判据要钉**行为**（存在 date 分支），
    #   不是实现的写法（变量叫 order 还是 ord 都行）——
    #   钉名字会把「改个名就红」变成常态，判据也就没人敢动了。
    #   ⚖ 牙齿由变异台补：把 date 分支改坏 ⇒ 这条必须变红。
