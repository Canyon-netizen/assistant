"""④「这库里还有什么问题」的**真库**守卫 —— 把「欠账的数字能不能被复核」变成判据。

## 为什么要有这一层

⚠⚠ 目标要求：「这库里还有什么问题（引用未核实、正文残缺、向量缺口、空间占用
这些欠账要看得见，而不是藏起来）」，而且「所有这些结论都不能是「看起来对」，
**必须是量出来的**」。

⚖ 而 `tests/app/backend/test_papers_debts.py` 的 8 条判据**全跑在夹具库上**
⇒ 它们验的是**逻辑**（少报一笔账就红），⛔ **验不出真库上的数字对不对**。

⚠⚠ 实测（2026-10-20）：账本里引的四个数是 **2026-10-20 01:51 的快照**
（18,959 篇 / 1,091,452 块 / 缺 129,253 块），而真库**已经长到**
18,962 篇 / 1,091,555 块 / 缺 **129,356** 块
⇒ **没有任何东西会告诉你账本烂了**。

## 本守卫的三条纪律

⚖⚖ **① 尺子必须住在产品之外**：
   这里的每个数都用**产品自己的实现之外**的路子重算一遍 ——
   引用未核实 ⇒ **Python 侧**逐行 `json.loads`（产品走 SQL 的 `json_extract`）；
   向量缺口 ⇒ **另一条 SQL 形状**（`NOT IN` vs 产品的 `LEFT JOIN`）+ Python 侧数篇数；
   空间占用 ⇒ **`os.path.getsize`**（产品用 `path.stat().st_size`）。
   ⛔ 一条都不调用产品的函数。

⚖⚖ **② 不变量不许随库长大而失效**：
   分母一致、碎块与空块互斥、缺口 + 有向量 = 总块数、每笔 ≤ 分母、
   空间分组不许丢账（`sum(groups) == sum(parts)`）——
   这些**永远**成立 ⇒ 库长大不会让判据变红。

⚖⚖ **③ `basis` 依赖的 SQLite 语义要钉住**：
   端点在 `basis` 里写着「⚠ SQLite 的 `length()` 遇 NUL 即停，所以公式区的整块
   不会被误算成短块」⇒ 那条语义是**口径的一部分** ⇒ 用一条**不依赖库**的判据钉住它
   （若哪天 SQLite 改了，`basis` 就成了假话）。

⚠ **本守卫会碰真库吗**：只读（`mode=ro`）⇒ 库数据不变。
⚖ 端点自己用的是**普通连接**（`app/backend/library.py::_connect` 的注释解释了
为什么不能用 `mode=ro`：WAL 库要求同目录的 `-shm` 可写）⇒ 它会留下
`papers.db-wal` / `papers.db-shm` 旁文件 ⇒ 与应用每次打开库时的行为一致。

⚖ **成本**：全量盘点真库实测约 **2.7 s**（端点自己那遍）+ 本守卫的 Python 侧重算
约 **4 s** ⇒ module 级夹具 ⇒ 只算一次。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import library  # noqa: E402

#: 欠账的四笔账（端点 `debts` 里的键）
DEBT_KEYS = ("citations_unverified", "body_incomplete", "vector_gap", "space")


def _plain(resp):
    """端点返回 dict（降级时也是 dict）⇒ 直接用。"""
    if hasattr(resp, "body"):
        return json.loads(resp.body)
    if isinstance(resp, dict):
        return resp
    return {}


def _sqlite_len(text) -> int:
    """SQLite 的 ``length()``：**遇 NUL 即停**（SQLite 文档原话）。

    ⚖ 这里**如实模拟**它 ⇒ 独立重算出来的碎块数才可能与端点相等。
    """
    if text is None:
        return 0
    return len(text.split("\x00", 1)[0])


def _sqlite_trim(text) -> str:
    """SQLite 的 ``trim()``：默认**只去空格**（不是所有空白）。"""
    if text is None:
        return ""
    return text.strip(" ")


@pytest.fixture(scope="module")
def real_env(real_library_snapshot: Path):
    """测量真实语料副本及其所在目录的文件，隔离证据源和产品连接。"""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PAPERS_DB", str(real_library_snapshot))
        library._reset_debt_cache()
        try:
            yield real_library_snapshot
        finally:
            library._reset_debt_cache()


@pytest.fixture(scope="module")
def payload(real_env):
    """端点报的那一份欠账。"""
    return _plain(library.debts())


@pytest.fixture(scope="module")
def recount(real_env):
    """**独立重算**：用产品之外的实现把四个数算一遍。"""
    con = sqlite3.connect(real_env.as_uri() + "?mode=ro", uri=True)
    try:
        n_papers = 0
        n_unver = 0
        for (raw,) in con.execute("SELECT meta_json FROM papers"):
            n_papers += 1
            try:
                meta = json.loads(raw) if raw else {}
            except (ValueError, TypeError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            doi = str(meta.get("doi") or "").strip()
            url = str(meta.get("url_official") or "").strip()
            if not doi and not url:
                n_unver += 1

        n_blocks = 0
        short_blocks = 0
        empty_blocks = 0
        no_section_blocks = 0
        for text, section in con.execute("SELECT text, section FROM chunks"):
            n_blocks += 1
            if section is None or str(section).strip() == "":
                no_section_blocks += 1
            if _sqlite_trim(text) == "":
                empty_blocks += 1
            if 0 < _sqlite_len(text) < 40 and _sqlite_trim(text) != "":
                short_blocks += 1

        # ⚖ 另一条 SQL 形状（产品用 LEFT JOIN ⇒ 这里用 NOT IN）
        miss_blocks = con.execute(
            "SELECT COUNT(*) FROM chunks WHERE id NOT IN "
            "(SELECT chunk_id FROM embeddings)").fetchone()[0]
        miss_papers = len({
            r[0] for r in con.execute(
                "SELECT DISTINCT c.paper_id FROM chunks c LEFT JOIN embeddings e "
                "ON e.chunk_id = c.id WHERE e.chunk_id IS NULL")})
        n_emb = con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]

        # ⚖⚠ **D31：缺口两档的独立重算**（⚠ 口径与产品**分开写**：
        #   产品用 `LEFT JOIN embeddings`，这里用 `NOT IN` ⇒ 两边形状不同
        #   ⇒ 一边写错不会两边一起错 ⇒ 这才是「独立」）。
        from core.sections import is_reference_section
        gap_rows = con.execute(
            "SELECT c.paper_id, c.section, COUNT(*) FROM chunks c "
            "WHERE c.id NOT IN (SELECT chunk_id FROM embeddings) "
            "GROUP BY c.paper_id, c.section").fetchall()
        ref_secs = {sec for _pid, sec, _n in gap_rows
                    if is_reference_section(sec)}
        fillable_blocks = sum(n for _pid, sec, n in gap_rows if sec not in ref_secs)
        unfillable_blocks = sum(n for _pid, sec, n in gap_rows if sec in ref_secs)
        fillable_papers = len({pid for pid, sec, n in gap_rows if sec not in ref_secs})
        unfillable_papers = len({pid for pid, sec, n in gap_rows if sec in ref_secs})
    finally:
        con.close()
    return {
        "papers": n_papers,
        "citations_unverified": n_unver,
        "blocks": n_blocks,
        "short_blocks": short_blocks,
        "empty_blocks": empty_blocks,
        "no_section_blocks": no_section_blocks,
        "miss_blocks": miss_blocks,
        "miss_papers": miss_papers,
        "fillable_blocks": fillable_blocks,
        "fillable_papers": fillable_papers,
        "unfillable_blocks": unfillable_blocks,
        "unfillable_papers": unfillable_papers,
        "vectors": n_emb,
        "size_bytes": os.path.getsize(str(real_env)),
    }


# ── ① 装置自证 ────────────────────────────────────────────────────

@pytest.mark.real_library
def test_装置自证_跑的是真库(real_env: Path) -> None:
    """⚠ 装置不对 = 后面全白测：打到了沙箱/空库 ⇒ 断言会**空过**。"""
    con = sqlite3.connect(real_env.as_uri() + "?mode=ro", uri=True)
    try:
        n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        con.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "论文数不像真库（%d）" % n_papers


# ── ② 端点本身 ────────────────────────────────────────────────────

@pytest.mark.real_library
def test_端点没降级_欠账不是空的(payload) -> None:
    """⚠ 「量不到」不是「没有欠账」⇒ 真库上必须**真的量到**。"""
    assert payload.get("status") == "ok"
    assert not payload.get("degraded"), "端点报降级：%s" % payload.get("degraded_reason")
    assert payload.get("debts") is not None, "欠账是 None ⇒ 真库上不该量不到"
    assert payload.get("measured_at"), "缺 measured_at ⇒ 界面说不清这数算于何时"


@pytest.mark.real_library
def test_四笔账都在且都是量到了(payload) -> None:
    """⚠ 少一笔账 = 把那笔账藏起来（目标里明写「而不是藏起来」）。"""
    debts = payload["debts"]
    for key in DEBT_KEYS:
        assert key in debts, "缺一笔账：%s" % key
        assert debts[key].get("state") == "ok", (
            "「%s」在真库上 state=%r ⇒ 量不到却没说明" % (key, debts[key].get("state")))


@pytest.mark.real_library
def test_每笔账都带口径(payload) -> None:
    """⚖ 口径写在响应里 ⇒ 前端不许自己编一套说法。"""
    for key in DEBT_KEYS:
        d = payload["debts"][key]
        assert str(d.get("what") or "").strip(), "「%s」缺 what" % key
        assert str(d.get("basis") or "").strip(), "「%s」缺 basis" % key


# ── ③ 独立重算：每个数都要能被别人算出来 ──────────────────────────

@pytest.mark.real_library
def test_引用未核实_能被独立重算(payload, recount) -> None:
    """⚖ 尺子：Python 侧逐行 `json.loads`（产品走 SQL 的 `json_extract`）。"""
    got = payload["debts"]["citations_unverified"].get("papers")
    assert got == recount["citations_unverified"], (
        "引用未核实：端点 %s 篇，独立重算 %s 篇 ⇒ 这个数字**不能被复核**"
        % (got, recount["citations_unverified"]))


@pytest.mark.real_library
def test_碎块与空块_能被独立重算(payload, recount) -> None:
    """⚖ 尺子：Python 侧重算（**如实模拟** SQLite 的 `length()` 与 `trim()`）。"""
    body = payload["debts"]["body_incomplete"]
    assert body.get("short_blocks") == recount["short_blocks"], (
        "碎块：端点 %s，独立重算 %s" % (body.get("short_blocks"), recount["short_blocks"]))
    assert body.get("empty_blocks") == recount["empty_blocks"], (
        "空块：端点 %s，独立重算 %s" % (body.get("empty_blocks"), recount["empty_blocks"]))


@pytest.mark.real_library
def test_无小节名块_能被独立重算(payload, recount) -> None:
    body = payload["debts"]["body_incomplete"]
    assert body.get("no_section_blocks") == recount["no_section_blocks"], (
        "无小节名块：端点 %s，独立重算 %s"
        % (body.get("no_section_blocks"), recount["no_section_blocks"]))


@pytest.mark.real_library
def test_向量缺口_能被独立重算(payload, recount) -> None:
    """⚖ 尺子：**另一条 SQL 形状**（`NOT IN` vs 产品的 `LEFT JOIN`）+ Python 侧数篇数。"""
    vec = payload["debts"]["vector_gap"]
    assert vec.get("blocks") == recount["miss_blocks"], (
        "向量缺口（块）：端点 %s，独立重算 %s" % (vec.get("blocks"), recount["miss_blocks"]))
    assert vec.get("papers") == recount["miss_papers"], (
        "向量缺口（篇）：端点 %s，独立重算 %s" % (vec.get("papers"), recount["miss_papers"]))


@pytest.mark.real_library
def test_向量缺口_两档_能被独立重算(payload, recount) -> None:
    """⚖⚠ **D31**：毛缺口必须能拆成「能还的」与「按策略不补的」。

    ⚠ 这一条钉的是**两档各自**的数 ⇒ 而不只是「加起来等于毛缺口」
    （那一条太松：只要瞎分也能加平）。
    """
    vec = payload["debts"]["vector_gap"]
    for key in ("fillable_blocks", "fillable_papers",
                "unfillable_blocks", "unfillable_papers"):
        assert key in vec, "欠账面板缺 %s ⇒ 用户看不见「哪些欠账其实不会还」" % key
        assert vec.get(key) is not None, (
            "%s 是 None ⇒ 「量不到」被当成了「没有」" % key)
    assert vec.get("fillable_blocks") == recount["fillable_blocks"], (
        "能还的缺口（块）：端点 %s，独立重算 %s"
        % (vec.get("fillable_blocks"), recount["fillable_blocks"]))
    assert vec.get("fillable_papers") == recount["fillable_papers"], (
        "能还的缺口（篇）：端点 %s，独立重算 %s"
        % (vec.get("fillable_papers"), recount["fillable_papers"]))
    assert vec.get("unfillable_blocks") == recount["unfillable_blocks"], (
        "按策略不补的块：端点 %s，独立重算 %s"
        % (vec.get("unfillable_blocks"), recount["unfillable_blocks"]))
    assert vec.get("unfillable_papers") == recount["unfillable_papers"], (
        "按策略不补的篇：端点 %s，独立重算 %s"
        % (vec.get("unfillable_papers"), recount["unfillable_papers"]))


@pytest.mark.real_library
def test_向量缺口_两档加起来等于毛缺口(payload) -> None:
    """⚖ 口径自洽：两档之和必须等于毛缺口 ⇒ 不许有第三档漏在外面。"""
    vec = payload["debts"]["vector_gap"]
    total = vec.get("fillable_blocks") + vec.get("unfillable_blocks")
    assert total == vec.get("blocks"), (
        "两档之和 %s ≠ 毛缺口 %s ⇒ 有一块欠账没被说清楚"
        % (total, vec.get("blocks")))


@pytest.mark.real_library
def test_空间占用_等于文件实际大小(payload, recount) -> None:
    """⚖ 尺子：`os.path.getsize`（产品用 `path.stat().st_size`）。"""
    got = payload["debts"]["space"].get("total_bytes")
    assert got == recount["size_bytes"], (
        "空间占用：端点 %s 字节，文件实际 %s 字节" % (got, recount["size_bytes"]))


# ── ④b 库族实占（2026-10-23 加）─────────────────────────────────────
#
# ⚠⚠ 为什么真库守卫必须盯这一层：
#   端点原来只报 `total_bytes`（**主库文件**大小）
#   ⇒ 而同目录下的历史快照（本机真库实测 **26.00 GiB / 11 份**）一个字都没报
#   ⇒ ⇒ 真实占用被**少报 7.06 倍** ⇒ ⇒ 目标说的
#   「空间占用这些欠账要看得见，而不是藏起来」被违反的那一处。
#
# ⚖⚠ **尺子必须住在产品之外**：这里**不调用** `core.snapshots` 的任何函数
#   ⇒ 自己扫目录、自己认快照、自己加字节
#   ⇒ 两边认法不同 ⇒ 端点漏报/多报都会被抓出来。


def _independent_snapshots(db_path: Path):
    """**独立**认一遍快照（不 import 产品的识别函数）。

    ⚖ 认法（独立写一遍，不是抄产品那份）：
      · `<库名>.<后缀>` ⇒ 快照
      · `.bak-<时间戳>-<库名>` ⇒ 快照
      · `<库名>-wal` / `<库名>-shm` ⇒ 主库的边车（活库）
      · `<库名>.tmp*` ⇒ 在途临时文件 ⇒ 不算

    ⚖⚠ **边车归并**（规格的一部分，独立实现也要照做）：
      `X-wal` / `X-shm` 且 `X` 本身也是快照 ⇒ 它是 `X` 的边车，
      **不是**独立的一份快照 ⇒ 计入 `X` 的字节。
      ⚖ 第一版这里漏了这条 ⇒ 真库守卫当场报出
      `papers.db.pre-embed2-20261022-1112-shm` 是「多出来的一份」⇒
      ⇒ **守卫抓的是真差异**（不是产品的错，是这把尺子的实现漏了规格）。
    """
    db_name = db_path.name
    live = {db_name, db_name + "-wal", db_name + "-shm"}
    raw = {}
    for p in db_path.parent.iterdir():
        if not p.is_file():
            continue
        n = p.name
        if n in live or n.startswith(db_name + ".tmp"):
            continue
        if n.startswith(db_name + ".") or (n.startswith(".bak-") and n.endswith(db_name)):
            raw[n] = p.stat().st_size
    # ⚖ 边车归并：先把 `X-wal` / `X-shm` 摘出来挂到 `X` 上
    merged = dict(raw)
    for n in list(raw):
        for suffix in ("-wal", "-shm"):
            if n.endswith(suffix):
                base = n[:-len(suffix)]
                if base in raw:
                    merged[base] = merged.get(base, 0) + raw[n]
                    merged.pop(n, None)
                    break
    return merged


@pytest.mark.real_library
def test_库族实占_能被独立重算(payload, real_env) -> None:
    """⚖ 端点报的 `footprint_bytes` 必须等于「主库 + 边车 + 全部快照」。"""
    space = payload["debts"]["space"]
    snaps = _independent_snapshots(real_env)
    live = 0
    for suffix in ("", "-wal", "-shm"):
        p = real_env.with_name(real_env.name + suffix)
        if p.is_file():
            live += p.stat().st_size
    expect = live + sum(snaps.values())
    assert space.get("footprint_bytes") == expect, (
        "库族实占：端点 %s，独立重算 %s（活库 %s + 快照 %s）"
        % (space.get("footprint_bytes"), expect, live, sum(snaps.values())))


@pytest.mark.real_library
def test_实占必须大于主库文件(payload, real_env) -> None:
    """⚖ 不变量：有快照时**实占 > 主库文件**（快照在占磁盘这件事看得见）。

    ⚖ 这条是「那笔账有没有被藏起来」的直接判据 ⇒ 端点若退回只报主库，这条当场红。
    """
    space = payload["debts"]["space"]
    snaps = _independent_snapshots(real_env)
    assert space.get("footprint_bytes") > space.get("total_bytes") or not snaps, (
        "有 %d 份快照却报不出实占 ⇒ 那笔账被藏起来了" % len(snaps))


@pytest.mark.real_library
def test_快照清单与可回收量能被独立重算(payload, real_env) -> None:
    """⚖ 快照清单的份数/字节、以及「可回收」的量，都要能被别人重算出来。"""
    space = payload["debts"]["space"]
    snaps = space.get("snapshots")
    assert isinstance(snaps, list), "快照清单量不到（是 None）"
    indep = _independent_snapshots(real_env)
    got = {str(s["name"]): int(s["bytes"]) for s in snaps}
    # ⚖ 独立认出来的那几份，端点也得认出来（份数与名字都要对上）
    for name in indep:
        assert name in got, "端点漏报了快照 %s" % name
    # ⚖ 可回收的量 = 清单里标了可回收的那些之和
    expect_reclaim = sum(int(s["bytes"]) for s in snaps if s.get("reclaimable"))
    assert space.get("reclaimable_bytes") == expect_reclaim, (
        "可回收量：端点 %s，重算 %s"
        % (space.get("reclaimable_bytes"), expect_reclaim))
    # ⚖ 保留份数不许是 0（回退网不许被清空）
    assert int(space.get("keep_snapshots") or 0) >= 1, space.get("keep_snapshots")


# ── ④ 不变量（库长大也不会失效） ──────────────────────────────────

@pytest.mark.real_library
def test_分母与库规模一致(payload) -> None:
    """⚖ 口径不分家：`of_blocks` / `of_papers` 必须就是库的真实规模。"""
    lib = payload["library"]
    body = payload["debts"]["body_incomplete"]
    vec = payload["debts"]["vector_gap"]
    cit = payload["debts"]["citations_unverified"]
    assert body.get("of_blocks") == lib.get("blocks")
    assert vec.get("of_blocks") == lib.get("blocks")
    assert vec.get("of_papers") == lib.get("papers")
    assert cit.get("of_papers") == lib.get("papers")


@pytest.mark.real_library
def test_每笔账都不超过分母(payload) -> None:
    """⚖ 一笔账不可能比它衡量的东西还多。"""
    lib = payload["library"]
    d = payload["debts"]
    assert d["citations_unverified"]["papers"] <= lib["papers"]
    assert d["body_incomplete"]["short_blocks"] <= lib["blocks"]
    assert d["body_incomplete"]["empty_blocks"] <= lib["blocks"]
    assert d["body_incomplete"]["no_section_blocks"] <= lib["blocks"]
    assert d["vector_gap"]["blocks"] <= lib["blocks"]
    assert d["vector_gap"]["papers"] <= lib["papers"]


@pytest.mark.real_library
def test_碎块与空块互斥(payload) -> None:
    """⚖ 端点注释里写死过的一条：两块**不能同时**被算成「碎块」和「空块」
    ⇒ 界面上两个数才不会互相矛盾。"""
    body = payload["debts"]["body_incomplete"]
    assert body["short_blocks"] + body["empty_blocks"] <= body["of_blocks"]


@pytest.mark.real_library
def test_向量缺口加有向量等于总块数(payload, recount) -> None:
    """⚖ 缺 + 有 = 全部（今天相等靠 schema：`embeddings.chunk_id` 是主键）。"""
    vec = payload["debts"]["vector_gap"]
    assert vec["blocks"] + recount["vectors"] == payload["library"]["blocks"], (
        "缺口 %s + 有向量 %s ≠ 总块数 %s"
        % (vec["blocks"], recount["vectors"], payload["library"]["blocks"]))


@pytest.mark.real_library
def test_空间分组不许丢账(payload) -> None:
    """⚖ 端点注释里写死过的一条：「各类之和 ≠ 库大小」⇒ 界面自己跟自己打架。"""
    space = payload["debts"]["space"]
    parts = space.get("parts")
    groups = space.get("groups")
    assert parts is not None and groups is not None, "空间分组量不到（parts/groups 是 None）"
    assert sum(int(g["bytes"]) for g in groups) == sum(int(p["bytes"]) for p in parts), (
        "分组之和 ≠ 各对象之和 ⇒ 有对象被归类时弄丢了")
    assert sum(int(p["bytes"]) for p in parts) <= int(space["total_bytes"]), (
        "各对象之和 > 库文件大小 ⇒ dbstat 口径有问题")


# ── ⑤ 把 `basis` 依赖的 SQLite 语义钉住（不依赖库） ────────────────

def test_SQLite的长度语义仍是遇NUL即停() -> None:
    """★ 端点的 `basis` 明写「⚠ SQLite 的 `length()` 遇 NUL 即停」——
    那条语义是**口径的一部分** ⇒ 若哪天 SQLite 改了，`basis` 就成了假话。"""
    con = sqlite3.connect(":memory:")
    try:
        got = con.execute("SELECT length('ab' || char(0) || 'cdef')").fetchone()[0]
        assert got == 2, "SQLite 的 length() 不再遇 NUL 即停（得到 %r）⇒ basis 要改" % got
        # ⚠ `trim()` 默认**只去空格**，不去制表符/换行 ⇒ 口径里说的「trim 后为空」
        #   指的是「去掉首尾空格后为空」
        trimmed = con.execute("SELECT trim(char(9) || 'x' || char(9))").fetchone()[0]
        assert trimmed == "\tx\t", "SQLite 的 trim() 行为变了（得到 %r）⇒ basis 要改" % trimmed
    finally:
        con.close()


# ── ⑥ 账本里的「现在是什么状况」不许静默过期 ────────────────────────

#: 账本里那一行的字段（与 `scripts/release/update_debts_snapshot.py` 的 FIELDS 一致）
LEDGER_FIELDS = ("papers", "blocks", "citations_unverified", "short_blocks",
                 "empty_blocks", "no_section_blocks", "miss_blocks", "miss_papers")


def _read_ledger_snapshot() -> dict:
    """从 `CLAUDE.md` 里读出那一行机器可读的欠账快照。

    ⚠⚠ 正则**必须带行锚**（`^...$` + MULTILINE）：正文里也提到过
    `<!-- debts-snapshot: {...} -->` 这个格式（那是**说明**，不是快照）
    ⇒ 不加行锚会匹配到说明那一行 ⇒ JSON 解析报「Expecting property name」。
    """
    import re
    text = (_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    m = re.search(r"^<!--\s*debts-snapshot:\s*(\{.*\})\s*-->\s*$",
                  text, flags=re.M)
    assert m, (
        "CLAUDE.md 里找不到 `<!-- debts-snapshot: {...} -->` 那一行\n"
        "⇒ 账本不再写「现在是什么状况」了？⇒ ④ 的账就断了")
    return json.loads(m.group(1))


@pytest.mark.real_library
def test_账本里的现状快照_与真库一致(recount) -> None:
    """★ 「现在是什么状况」不许静默过期。

    ⚖⚠ 实测（2026-10-20）：账本里引的数是 **01:51 的快照**，而真库**已经长到**
    18,962 篇 / 缺 129,356 块 ⇒ **没有任何东西会告诉你账本烂了**。
    ⇒ 现在这条判据就是那个「有什么东西」：库一长大 ⇒ 变红 ⇒ 刷新账本。

    ⚖ 链子是三方对齐：**账本快照 == 独立重算 == 端点报的数**。

    ⚖⚠ 这条**只在本机跑**（需要真库）⇒ 别处的 CI 跳过 ⇒ 不制造噪音。
    """
    snap = _read_ledger_snapshot()
    for field in LEDGER_FIELDS:
        assert field in snap, "账本快照里缺字段 %r" % field
        assert snap[field] == recount[field], (
            "账本里的「%s」是 %s，真库现在是 %s ⇒ **账本过期了**\n"
            "⇒ 刷新：.venv/bin/python scripts/release/update_debts_snapshot.py"
            % (field, snap[field], recount[field]))
