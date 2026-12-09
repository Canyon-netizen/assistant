# -*- coding: utf-8 -*-
"""截断报告的「受影响块分界线」必须等于**实际生效的 clip 上限**。

## 这组判据在防什么（2026-10-12 实测事故）

`scripts/papers/backfill_embeddings.py::_truncation_report` 曾用
`_rejected_rung(clipped_at)` 返回「被后端拒收的更长档」当分界线。
实测本轮 `clipped_at=8000`（**不降级**）时它返回 `None`，
于是报告打出：

    ⇒ 阶梯最外档 8000 都没被拒 ⇒ **没有任何块会因它被截断**。

⚠⚠ 而 `embed_one` 的循环是 `for limit in ladder: clip(text,limit); 发出去`
⇒ 实际上限**就是** `clipped_at` 本身，截断**明明发生了**
（探针 14880 字符 → 只吃到 8000）。
真库实测 `LENGTH(text)>8000` 有 **53** 个块，且**全都已带向量**（全是半截向量）。

⚠⚠ 更糟的是同一个文件的 docstring 里写着「真正受影响的 `len>8000` 只有 54 个」
⇒ 那句话**当场否掉了这条报告**。

⇒ 这是本项目「假绿灯」的一例：**探针测出了坏信号，结论字段把它翻译成了好消息。**

## 分界线为什么是 `clipped_at` 而不是「被拒档」

| clipped_at | 旧代码报的 | 真实上限 | 受影响块数 |
|---|---|---|---|
| 8000（不降级） | `None` → 「谁都不受影响」 | **8000** | 53 |
| 2000（降级过）   | 8000 | **2000** | 3290 |

⚠ 旧代码在**两个场景下都不是**真实上限：降级时**少报 63 倍**，
不降级时**报 0**（比多报更危险 —— 假绿灯）。
"""
from __future__ import annotations

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from scripts.papers.backfill_embeddings import _truncation_report  # noqa: E402


# ─────────────────────────── fixture：独立小库，绝不碰真库 ───────────────
@pytest.fixture
def fixture_conn(tmp_path):
    """造一个 6 块的库：长度刻意跨过 800 / 2000 / 8000 三条线。

    ⚠⚠ 刻意**不**用真库：① 向量腿可能正在写它 ② 判据要能离线跑
      ③ 真库块数一直在涨，硬编码数字会变成一堆要跟着改的魔法数。
    """
    path = tmp_path / "fix.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, vector BLOB)")
    # id, 长度, 是否已有向量
    # ⚠⚠ id=7 **长度恰好 2000**：没有它就测不出「严格大于 vs 大于等于」
    #   （`len>2000` 与 `len>2001` 在本 fixture 上会恒等 ⇒ 判据形同虚设）。
    #   这就是「边界值必须在 fixture 里真实存在」，否则测的是不存在的东西。
    rows = [
        (1, 500, True),     # <= 800   不受影响
        (2, 1500, True),    # <= 2000  不受影响
        (3, 2500, True),    # > 2000   受影响
        (4, 3000, False),   # > 2000   受影响，无向量
        (5, 9000, True),    # > 8000   受影响
        (6, 12000, False),  # > 8000   受影响，无向量
        (7, 2000, True),    # **恰好 == 2000** ⇒ 原样通过，不算受影响
    ]
    for cid, n, has_vec in rows:
        conn.execute("INSERT INTO chunks (id, text) VALUES (?, ?)",
                     (cid, "x" * n))
        if has_vec:
            conn.execute("INSERT INTO embeddings (chunk_id, vector) VALUES (?, ?)",
                         (cid, b"\x00" * 8))
    conn.commit()
    yield conn
    conn.close()


def _report(conn, clipped_at, probe_len=14880):
    return "\n".join(_truncation_report(conn, probe_len, clipped_at))


def _blocks_over(conn, limit):
    return conn.execute("SELECT count(*) FROM chunks WHERE LENGTH(text) > ?",
                        (limit,)).fetchone()[0]


def _blocks_over_with_vec(conn, limit):
    return conn.execute(
        "SELECT count(*) FROM chunks ch WHERE LENGTH(ch.text) > ? "
        "AND EXISTS(SELECT 1 FROM embeddings e WHERE e.chunk_id=ch.id)",
        (limit,)).fetchone()[0]


# ───────────────────────────────── 负闸门 ────────────────────────────────
class TestNeverClaimsHarmless:
    """**最要紧的一条**：报告绝不能说「没有块会被截断」。

    ⚠ 这是负闸门，且**必须有阳性对照**（下一节）——否则那句词压根不出现时
      它恒绿，一样没用。
    """

    def test_t1_不得说没有任何块会被截断(self, fixture_conn):
        txt = _report(fixture_conn, 8000)
        assert "没有任何块会因它被截断" not in txt
        assert "谁都不受影响" not in txt

    def test_t2_不降级场景也必须报出受影响块数(self, fixture_conn):
        """clipped_at=8000 且阶梯最外档就是它 ⇒ 旧代码在此返回 None。"""
        txt = _report(fixture_conn, 8000)
        assert "LENGTH(text) > 8000" in txt
        # fixture 里 >8000 的块是 id 5、6 ⇒ 2 个
        assert "**2 个**" in txt, txt

    def test_t3_不得给出可执行的重算指令(self, fixture_conn):
        """重算走同一条阶梯、结果逐位相同 ⇒ 「照这条去重算」是**无效操作**。

        ⚠⚠ 判据只查 `--min-chars`（那才是「可执行的修复指令」），
          **不能**写成「不得出现 `--reembed`」—— 报告里那句
          「`--reembed` 走的是同一条阶梯」就含这个词。
          ⚠ 实踩：第一版写得太宽，**把解释「为什么没用」的文字判成了违规**。
          ⇒ 负判据必须精确到「给出指令」，而不是「提到工具名」。
        """
        txt = _report(fixture_conn, 8000)
        assert "min-chars" not in txt, txt
        assert "重算救不了" in txt, txt


# ─────────────────────────────── 数值口径 ────────────────────────────────
class TestBoundaryEqualsClippedAt:
    """分界线必须**跟着 clipped_at 走**，且数值与直接查库一致。"""

    @pytest.mark.parametrize("clipped_at", [500, 800, 2000, 8000])
    def test_b1_分界线数字就是clipped_at(self, fixture_conn, clipped_at):
        txt = _report(fixture_conn, clipped_at)
        assert "LENGTH(text) > %d" % clipped_at in txt, txt

    @pytest.mark.parametrize("clipped_at", [500, 800, 2000, 8000])
    def test_b2_受影响块数等于直接查库(self, fixture_conn, clipped_at):
        """⚠ 判据**复算**一遍而不是硬编码 —— 口径漂了会当场红。"""
        txt = _report(fixture_conn, clipped_at)
        assert "**%d 个**" % _blocks_over(fixture_conn, clipped_at) in txt, txt

    def test_b3_降级场景用2000而不是8000(self, fixture_conn):
        """降级那一档（2000）才是实际上限 ⇒ 受影响的是 `>2000` 不是 `>8000`。"""
        txt = _report(fixture_conn, 2000)
        assert "LENGTH(text) > 2000" in txt
        assert "LENGTH(text) > 8000" not in txt
        assert "**%d 个**" % _blocks_over(fixture_conn, 2000) in txt, txt

    def test_b4_边界是严格大于(self, fixture_conn):
        """`len == clipped_at` 的块**原样通过**，不该被算成受影响。

        ⚠⚠ 靠 fixture 里 id=7（长度恰好 2000）才测得出来：
          没有它，`len>2000` 与 `len>2001` 在本 fixture 上恒等（4 == 4），
          这条判据会**绿得毫无意义**。
        """
        exact = _blocks_over(fixture_conn, 1999) - _blocks_over(fixture_conn, 2000)
        assert exact == 1, "fixture 里恰好 2000 的块应当只有 1 个，否则测不出边界"
        txt = _report(fixture_conn, 2000)
        # > 1999 会把 2000 那块算进去（5 个），> 2000 不会（4 个）
        assert "**4 个**" in txt, txt
        assert "**5 个**" not in txt, txt


# ──────────────────────── 半截向量：必须**如实报数** ─────────────────────
class TestPartialVectorCounting:
    def test_p1_报出已有向量的受影响块数(self, fixture_conn):
        txt = _report(fixture_conn, 8000)
        assert "半截向量" in txt, txt
        assert "**%d 个已经带向量**" % _blocks_over_with_vec(fixture_conn, 8000) \
            in txt, txt

    def test_p2_降级场景半截数随分界变大(self, fixture_conn):
        """分界从 8000 放宽到 2000 ⇒ 被截的块变多 ⇒ 半截向量数也要跟着变。"""
        hi = _report(fixture_conn, 8000)
        lo = _report(fixture_conn, 2000)
        assert "**%d 个已经带向量**" % _blocks_over_with_vec(fixture_conn, 2000) in lo
        assert _blocks_over_with_vec(fixture_conn, 2000) \
            > _blocks_over_with_vec(fixture_conn, 8000)


# ─────────────────────────── 阳性对照 ───────────────────────────────────
class TestPositiveControl:
    """⚠⚠ 负闸门必须配阳性对照，否则「那句话压根不出现」时它恒绿。

    这一节证明：`_truncation_report` **真的能**打出「没有块会被截断」这类结论 ——
    只要分界线真的落在 0 个块上（即 `conn` 为空、统计不到）。
    """

    def test_x1_conn为None时明说统计不到(self):
        """`conn=None` ⇒ 拿不到统计 ⇒ 必须说「别据此决定任何事」。"""
        lines = _truncation_report(None, 14880, 8000)
        txt = "\n".join(lines)
        assert "统计不到" in txt, txt
        assert "别据此决定任何事" in txt, txt

    def test_x2_零个受影响块仍会明说(self, fixture_conn):
        """分界取 99999 ⇒ fixture 里一个都没有 ⇒ 报告要说「一个都没有」。

        ⚠ 这条**保证** `test_t1` 的负闸门不是恒绿：同一段代码路径
        在真的零个受影响时**确实会**打出这类结论，区别只在于
        **该不该**在有 53 个的时候也这么说。
        """
        txt = _report(fixture_conn, 99999)
        assert "实际上一个都没有" in txt, txt