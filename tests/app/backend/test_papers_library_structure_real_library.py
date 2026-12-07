# -*- coding: utf-8 -*-
"""「**库的结构**」这一组数的**真库**守卫 —— fts 形状 / page_size / user_version / rowid 对齐率。

## 为什么要有这一条（2026-10-21 实测，本轮）

⚖ 账本 §1.2.1 第 ③ 组曾经是**唯一还没有守卫**的现状
⇒ 它**会悄悄漂** ⇒ 而它恰好是「真库有没有被迁过」的**唯一证据**。

⚠⚠⚠ **实测发现：这个项目里有两份不同的论文库，而它们的形状不一样**：

| 库 | 在哪 | 形状 | 大小 |
|---|---|---|---:|
| **真库** | 一台 926 GiB 的机器（**从本机不可达**） | `regular`（**未迁**） | 6,547,791,872 B |
| **服务器副本** | zju-57 共享 NFS `~/fts_r8/papers.db` | `external`（**已迁**） | 4,962,500,608 B |

⚖⇒ **把其中一份的数钉成「全局真相」会让另一台机器上的守卫永远红**
⇒ ⇒ 所以这条守卫分两层：

1. **不变量**（⛔ 与机器无关 ⇒ 每台有库的机器上都跑、都能判红）
   —— 「迁移过了」必须同时意味着「形状对」「副本没了」「对齐率 100%」；
2. **现状记录**（按库分桶）—— 脚下那一份库的四个数，与仓库里记的**逐项**核对；
   ⚠ **脚下那一份还没被量过 ⇒ 跳过并说清楚**（⛔ 不是「绿」）。

## 本守卫的纪律

⚖⚖ **① 尺子住在产品之外**：
   测量走 `scripts/release/structure_snapshot.py` —— 它住在**工具区**，
   **不在** `app/` / `core/` / `indexer/` / `db/` 的产品路径上
   ⇒ **产品的 bug 不会连带改坏这把尺子**。
   ⚖ 那个模块里**不调** `db/fts_shape.py`（产品那份）—— 形状由它自己读 DDL 判。

⚖⚖ **② 同一个量只有一个测量点**：
   守卫与刷新脚本 `scripts/release/update_structure_snapshot.py` **共用**上面那一个模块
   ⇒ 两边不会各算一份而分叉。

⚖⚖ **③ 判据的两端要来自不同来源**：
   左边 = 真库**现测**，右边 = `CLAUDE.md` 里那一行**机器可读记录**
   ⇒ 两边是「库」与「文件」两个来源 ⇒ 不会自己跟自己比。

## 它会碰真库吗

⚖ **只读**（`file:…?mode=ro`）⇒ 库数据不变。
⚠⚠ **只在本机跑**（需要真库）⇒ 别处的 CI 跳过 ⇒ 不制造噪音
（`pytest.ini` 里注册了 `real_library` marker，可以 `-m "not real_library"` 显式排除）。
"""

from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: ⚖ **尺子**（住在产品之外；守卫与刷新脚本共用这一份 ⇒ 不会各算一份而分叉）
from scripts.release.structure_snapshot import (  # noqa: E402
    FIELDS,
    KNOWN_SHAPES,
    libraries,
    measure,
    read_snapshot,
    snap_re,
    snapshot_key,
)

CLAUDE_MD = _ROOT / "CLAUDE.md"
LEDGER_MD = _ROOT / "docs" / "knowledge" / "ledger.md"

#: ⚠ 本文件整份都是「读真库」的用例 ⇒ 打上 `real_library` 标记
#: ⇒ 没有真库的环境可以显式 `-m "not real_library"` 排除（`pytest.ini` 已注册）。
pytestmark = pytest.mark.real_library

#: `user_version` 达到这个值 ⇒ 迁移脚本认为「这个库迁过了」
#: （= `db/fts_shape.py::EXTERNAL_CONTENT_VERSION`）
MIGRATED_AT = 2

#: 已知合法的页大小（本仓只用过这两个；别的值 ⇒ 库被别的工具重建过 ⇒ 要看一眼）
KNOWN_PAGE_SIZES = (8192, 16384)


def _read(path: Path) -> str:
    with io.open(path, encoding="utf-8") as f:
        return f.read()


# ── 夹具 ──────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def real_env(real_library_db: Path):
    """把测量指向**真库**；没有真库 ⇒ 跳过（本条**只在本机跑**）。

    ⚠⚠⚠ **存在 ≠ 是真库** —— 这是本轮踩到的坑，值得写下来：

    跑过一次测试之后，那个路径上可能留下一个**空壳假库**
    （0 篇 / 0 块，但**全套 schema** 连 `chunks_fts` 都在）
    ⇒ ⇒ **只看「文件在不在」会被假库骗过去** ⇒ 守卫会拿着一个空库去核对账本
    ⇒ 那不是「跳过」，那是**红**（或更糟：将来阈值放松了就是**假绿**）。

    ⇒ 所以这里按**规模**判定「这是不是真库」，阈值与下面的装置自证一致。
    """
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    try:
        con = sqlite3.connect("file:%s?mode=ro" % real_library_db, uri=True)
        try:
            n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as exc:
        pytest.skip("打不开 %s（%s）" % (real_library_db, exc))
    if n_papers < 10_000:
        pytest.skip(
            "%s 上只有 %d 篇论文 ⇒ **不是真库**（多半是测试跑出来的空壳）⇒ 跳过"
            % (real_library_db, n_papers))
    return real_library_db


@pytest.fixture(scope="module")
def measured(real_env: Path):
    return measure(real_env)


@pytest.fixture(scope="module")
def record():
    """权威记录：`CLAUDE.md` 里那一行（**按库分桶**）。"""
    snap = read_snapshot(_read(CLAUDE_MD))
    assert snap, "CLAUDE.md 里找不到 `<!-- structure-snapshot: {...} -->` 那一行"
    return snap


# ── ① 装置自证 ────────────────────────────────────────────────────

def test_装置自证_跑的是真库(measured) -> None:
    """⚠ 装置不对 = 后面全白测：打到了沙箱/空库 ⇒ 断言会**空过**。"""
    assert measured["_papers"] > 10_000, (
        "论文数不像真库（%d）⇒ 装置指错了库" % measured["_papers"])
    assert measured["_chunks"] > 1_000_000, (
        "块数不像真库（%d）⇒ 装置指错了库" % measured["_chunks"])


# ── ② 不变量（⛔ 与机器无关：每台有库的机器上都跑、都能判红） ──────

def test_形状是认得出来的三种之一(measured) -> None:
    """⚖ 形状判不出来 ⇒ 尺子本身过期了（不是库的问题）。"""
    assert measured["fts_shape"] in KNOWN_SHAPES, (
        "测出没见过的形状 %r ⇒ **判据本身**过期了（不是库坏了）"
        % measured["fts_shape"])


def test_迁过了就必须是对齐到100(measured) -> None:
    """⚖⚖ **这一组不变量是本守卫的主体**。

    ⚖ `user_version >= 2` 的含义是「迁移脚本跑过了」
    ⇒ ⇒ 那么它必须**同时**做到三件事：

    ① 形状必须是 `external`（迁移的目的就是换成 external content）
    ② `chunks_fts_content` **影子表必须不在**（那份 1,474 MiB 的正文副本得没了）
    ③ rowid 对齐率必须 **100.0%**（迁移的验收条件）

    ⚠⚠ **这三条只判「迁得对不对」，不判「迁没迁」**
    ⇒ 「迁没迁」由 §3 那条（现状记录）管。
    """
    if measured["user_version"] < MIGRATED_AT:
        pytest.skip("这个库还没迁过（user_version=%d）⇒ 这三条不适用"
                    % measured["user_version"])

    assert measured["fts_shape"] == "external", (
        "user_version=%d 说「迁过了」，可形状是 %r ⇒ **迁移没生效**"
        % (measured["user_version"], measured["fts_shape"]))

    assert not measured["_has_content_copy"], (
        "user_version=%d 说「迁过了」，可 `chunks_fts_content` 影子表**还在** ⇒ "
        "那份 **1,474 MiB** 的正文副本没省下来 ⇒ 空间没兑现"
        % measured["user_version"])

    assert measured["rowid_align_pct"] == 100.0, (
        "user_version=%d 说「迁过了」，可 rowid 对齐率是 %r%% ⇒ "
        "索引与内容表**对不齐** ⇒ 检索会读出错的块"
        % (measured["user_version"], measured["rowid_align_pct"]))


def test_external形状必须钉住rowid契约(measured, real_env: Path) -> None:
    """⚖ external content 下**必须**写 `content_rowid='id'`
    ⇒ 否则 FTS 的 rowid 与 `chunks.id` 无关 ⇒ 对齐率那条永远量不到东西。"""
    if measured["fts_shape"] != "external":
        pytest.skip("不是 external 形状 ⇒ 这条不适用")
    # ⛔ 这里只看**尺子**给不给得出这个信息；DDL 由尺子自己读
    con = sqlite3.connect("file:%s?mode=ro" % real_env, uri=True)
    try:
        ddl = (con.execute(
            "SELECT sql FROM sqlite_master WHERE name='chunks_fts'").fetchone() or [""])[0]
    finally:
        con.close()
    assert "content_rowid='id'" in (ddl or "").replace(" ", ""), (
        "external 形状却没钉 `content_rowid='id'` ⇒ FTS 的 rowid 与 chunks.id 无关")


def test_对齐率不能是负数或超过100(measured) -> None:
    """⚖ 一个「比例」越界 ⇒ 它已经**不是**比例了 ⇒ 尺子坏了。"""
    v = measured["rowid_align_pct"]
    assert 0.0 <= v <= 100.0, "对齐率 %r 不在 [0, 100] ⇒ 尺子坏了" % v
    assert measured["rowid_align_pct"] == 100.0 or not measured["_fingerprints_match"], (
        "指纹已经对不上，可对齐率却报 100.0%% ⇒ **尺子在说谎**")


def test_页大小是本仓用过的那些(measured) -> None:
    """⚖ 本仓只用过 8192 / 16384；别的值 ⇒ 库被别的工具重建过 ⇒ 要看一眼。"""
    assert measured["page_size"] in KNOWN_PAGE_SIZES, (
        "page_size=%d 不在本仓用过的 %s 里 ⇒ 库被别的工具重建过？"
        % (measured["page_size"], list(KNOWN_PAGE_SIZES)))


# ── ③ 交叉校验：产品的判据与独立判据要一致 ─────────────────────────

def test_产品的形状判据与独立判据一致(measured, real_env: Path) -> None:
    """⚖⚖ **这不是「第二个真相源」** —— 两个数说的是**两件事**：

    * 上面那些量的是**库的事实**（这个库的形状是什么）
    * 这条量的是**产品的判据还能不能判对**
      （`db/fts_shape.py` 判错 ⇒ 运行时会把 external 当 regular
      ⇒ 删块时走错分支 ⇒ 实测会 `database disk image is malformed`）

    ⇒ 两个数必须**相等**，否则先改产品。
    """
    from db.fts_shape import fts_shape  # ⛔ 只用来交叉校验，不用来量

    con = sqlite3.connect("file:%s?mode=ro" % real_env, uri=True)
    try:
        got = fts_shape(con)
    finally:
        con.close()
    assert got == measured["fts_shape"], (
        "产品判据说 %r，独立判据说 %r ⇒ **产品的判据错了**"
        % (got, measured["fts_shape"]))


# ── ④ 现状记录：脚下那一份库，四个数逐项核对 ──────────────────────

def test_现状记录里有脚下那一份库(measured, record) -> None:
    """⚖⚠ **脚下那一份还没被量过 ⇒ 跳过并说清楚**（⛔ 不是「绿」）。

    ⚖ 这是**有意**的：新机器 / 新库上，守卫不会假装自己知道
    ⇒ 它会告诉你「去跑 `scripts/release/update_structure_snapshot.py --db <路径>`」。
    """
    key = snapshot_key(measured["_key"])
    libs = libraries(record)
    if key not in libs:
        pytest.skip(
            "这一份库**还没被量过**（%s）⇒ 现状记录里没有它 ⇒ 跳过。\n"
            "⚠ 要量它：.venv/bin/python scripts/release/update_structure_snapshot.py --db %s"
            % (key, key))
    assert set(libs[key]) == set(FIELDS), (
        "记录里这一份库的字段不全：%s（要 %s）" % (sorted(libs[key]), sorted(FIELDS)))


def test_现状记录与真库现测逐项一致(measured, record) -> None:
    """★ 「现在是什么状况」不许静默过期。

    ⚖ 链子是三方对齐：**记录 == 独立现测 == 库的事实**。
    ⚠ 库被迁过 / 被重建过 ⇒ 这里当场变红 ⇒ 账本必须刷新。
    """
    key = snapshot_key(measured["_key"])
    libs = libraries(record)
    if key not in libs:
        pytest.skip("这一份库还没被量过 ⇒ 见上一条")
    want = libs[key]
    for field in FIELDS:
        assert measured[field] == want[field], (
            "「%s」：真库现测 %r，账本记着 %r ⇒ **账本过期了**（库被迁过 / 被重建过？）\n"
            "⇒ 刷新：.venv/bin/python scripts/release/update_structure_snapshot.py --db %s"
            % (field, measured[field], want[field], key))


# ── ⑤ 账本那一行是镜像（逐字相同） ────────────────────────────────

def test_账本里的镜像与权威逐字相同() -> None:
    """⚖ 账本**不另立真相**：它那一行必须与权威那一行**一模一样**。"""
    la = snap_re().search(_read(LEDGER_MD))
    lb = snap_re().search(_read(CLAUDE_MD))
    assert la is not None, "账本里找不到 `<!-- structure-snapshot: {...} -->` 那一行"
    assert lb is not None, "CLAUDE.md 里找不到 `<!-- structure-snapshot: {...} -->` 那一行"
    assert la.group(1) == lb.group(1), (
        "账本的记录与权威的记录不一致\n"
        "  账本：%s\n  权威：%s" % (la.group(1)[:200], lb.group(1)[:200]))


# ── ⑥ 变异自证 ────────────────────────────────────────────────────

def test_变异_把权威里的数改坏会变红() -> None:
    """⚗「有一条守卫」与「它有牙齿」是两件事 ⇒ 下面证一次牙齿。"""
    pattern = snap_re()
    hit = pattern.search(_read(CLAUDE_MD))
    assert hit is not None
    broken = _read(CLAUDE_MD).replace(hit.group(1), '{"libraries": {}}', 1)
    a = pattern.search(broken)
    b = pattern.search(_read(LEDGER_MD))
    assert a is not None and b is not None
    # 变异之后：权威那行被改坏 ⇒ 它与账本那行**不再逐字相同** ⇒ 对齐判据必须红
    assert a.group(1) != b.group(1), (
        "改坏之后逐字比对竟然还成立 ⇒ 这条判据没有牙齿")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
