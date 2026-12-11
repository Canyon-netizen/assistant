# -*- coding: utf-8 -*-
"""守卫：「这份拉取记录说的是**哪个库**」只有**一把尺子**（`core/pull_state.py`）。

## 为什么要有这一条（2026-10-21 实测，第十七轮）

⚖ 拉取状态文件 `arxiv_pull_state.json` 是**共享**的：夜间任务、面板、试跑都写它
⇒ ⇒ 「这份记录说的是不是当前这个库」这句话，**有三个消费方**：

| 消费方 | 位置 | 判据写在哪儿 |
|---|---|---|
| **调度**（该不该跑） | `scripts/papers/arxiv_pull.py::_due_verdict` | `core/pull_state.same_db` |
| **面板 ③**（上次拉取） | `app/backend/arxiv_pull_api.py::_last_run_view` | `core/pull_state.matches_db` |
| **体检**（日更跑没跑） | `scripts/papers/doctor_papers.py::_pull_state` | `core/pull_state.matches_db` |

⇒ 三处各写一份 ⇒ 各自漂 ⇒ 面板说的与体检说的能对不上
⇒ ⇒ 收成**一份**（`core/pull_state.py`），本文件钉住它。

## 本文件钉的**四件**事

1. **「同一个库」按 `realpath` 判** —— 软链接与目标是同一个库
   （⚠ 服务器上 `~/fts_r8/papers.db` 就是 `/data/zju-130/…` 的软链接，
   raw 字符串比较会把同一个库判成两个 ⇒ 调度会**每次都重跑**）
2. **「不知道是哪个库」≠「是另一个库」** —— ⚠⚠ 这是本轮实测踩出来的：
   状态里**没有** `db` 键 ⇒ 那是**不知道**（`None`），
   而**不是**「另一个库」（`False`）。
   ⇒ 把两者混起来 ⇒ 体检会把「从来没成功过」说成「说的是另一个库」
   ⇒ ⇒ 本文件 B3 组钉住这个区别
3. **全文/摘要的拆分有两个来源** —— 面板自己那轮写 `last_body_split`（最准），
   夜间任务写 `last_fulltext`（downloaded/cached/failed）
   ⇒ ⇒ 面板回落读夜间任务那份时**说不出「有全文几篇」**
   ⇒ ⇒ 而「有全文 / 只有摘要」正是界面四件事第 ① 件要的那一档
4. **「哪个库是当前库」只有一份规则** —— 面板（`app/backend/library.py::db_path`）
   与体检（`scripts/papers/doctor_papers.py`）原先**各推一份**
   ⇒ ⇒ **面板看的库与体检看的库可能不是同一个** ⇒ ⇒ 现在两边都走 `core/pull_state`

## 跑法
    .venv/bin/python -m pytest tests/core/test_pull_state.py -q
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import pull_state  # noqa: E402


# ══════════════════════════════════════════════════════════
# A 组 · 判据本身（`core/pull_state.py`）
# ══════════════════════════════════════════════════════════

def test_软链接与目标是同一个库(tmp_path: Path) -> None:
    """⚖⚖ **同一个库**按 `realpath` 判，不按字符串判。

    ⚖ 实测背景：服务器上 `~/fts_r8/papers.db` 的真身是
    `/data/zju-130/zhourui/fts_r8/papers.db`（`realpath` 实测如此）
    ⇒ raw 字符串比较 ⇒ **同一个库被判成两个** ⇒ 调度每次都重跑。
    """
    real = tmp_path / "papers.db"
    real.write_text("x", encoding="utf-8")
    link = tmp_path / "link.db"
    link.symlink_to(real)

    assert pull_state.same_db(str(link), str(real)) is True, \
        "软链接与目标应当是同一个库"
    assert pull_state.same_db(str(real), str(link)) is True, \
        "反方向也应当是同一个库"


def test_不同路径不是同一个库(tmp_path: Path) -> None:
    a = tmp_path / "a.db"
    b = tmp_path / "b.db"
    a.write_text("x", encoding="utf-8")
    b.write_text("x", encoding="utf-8")
    assert pull_state.same_db(str(a), str(b)) is False


def test_空路径不算同一个库() -> None:
    """⚖⚠ **「不知道」与「是同一个」是两件事**（2026-10-07 踩死过）。

    ⚖ 那一回：`_due_verdict` 把「状态里没记 db」当成「同一个库」
    ⇒ 真夜间任务被**静默跳过 20 小时**。
    ⇒ ⇒ 空 ⇒ 一律**不算同一个**。
    """
    assert pull_state.same_db("", "/x/papers.db") is False
    assert pull_state.same_db("/x/papers.db", "") is False
    assert pull_state.same_db("", "") is False


def test_matches_db有三态_未知不是另一个库() -> None:
    """⚖⚖⚖ **本轮的核心修正**：三态，不是布尔。

    | 状态里的 `db` | 含义 | 应当报 |
    |---|---|---|
    | 缺 / 空 | **不知道**那次是哪个库 | `None` |
    | 与当前库同一个 | 同一个库 | `True` |
    | 与当前库不同 | **另一个库** | `False` |

    ⚠⚠ 把「不知道」报成 `False` ⇒ 体检会把「从来没成功过」
    说成「说的是另一个库」⇒ **既有判据
    `tests/scripts/test_parse_coverage_report.py::test_从没成功过必须说从没成功过`
    当场变红**（2026-10-21 实测：本轮改坏的就是这一处）。
    """
    assert pull_state.matches_db({}, "/x/papers.db") is None, \
        "状态里没有 db ⇒ 是**不知道**，不是「另一个库」"
    assert pull_state.matches_db({"db": ""}, "/x/papers.db") is None
    assert pull_state.matches_db({"db": "/x/papers.db"}, "/x/papers.db") is True
    assert pull_state.matches_db({"db": "/other/papers.db"}, "/x/papers.db") is False


def test_body_split优先用面板自己写的那份() -> None:
    """⚖ `last_body_split`（面板自己那轮写的）**最准** ⇒ 优先。"""
    st = {
        "last_body_split": {"with_fulltext": 7, "abstract_only": 3},
        "last_fulltext": {"attempted": 10, "downloaded": 1, "cached": 0, "failed": 9},
        "last_new": 10,
    }
    assert pull_state.body_split(st) == (7, 3)


def test_body_split回落读夜间任务的全文腿() -> None:
    """⚖ 夜间任务写的是 `last_fulltext`（attempted/downloaded/cached/failed）
    ⇒ ⇒ 面板回落读那份时也必须说得出「有全文几篇」。

    ⚖ 口径：`有全文 = downloaded + cached`（新下的 + 命中本地缓存的）；
    `只有摘要 = 入库篇数 − 有全文`。
    """
    st = {"last_new": 59,
          "last_fulltext": {"attempted": 59, "downloaded": 12, "cached": 3,
                            "failed": 44}}
    assert pull_state.body_split(st) == (15, 44), \
        "有全文应是 downloaded+cached=15，只有摘要 59−15=44"


def test_body_split两个来源都没有时不给数() -> None:
    """⚖⚠ 没有 ⇒ **不给**（`None`）⇒ ⛔ **不许折成 0**。

    ⚖「没跑过」与「跑了但一篇都没拉到」是两件事，折成 0 就把前者说成后者。
    """
    assert pull_state.body_split({}) is None
    assert pull_state.body_split({"last_new": 5}) is None
    # ⚠ `last_fulltext` 是**空 dict** ⇒ 那条腿压根没跑 ⇒ 同样不给
    assert pull_state.body_split({"last_new": 5, "last_fulltext": {}}) is None


def test_body_split缺入库篇数时不给拆分() -> None:
    """⚖⚖ 「只有摘要」这一腿**需要分母**（入库篇数）。

    ⚖ 分母都没有 ⇒ 报「只有摘要 0 篇」是**编数** ⇒ ⇒ 不给拆分。
    """
    assert pull_state.body_split(
        {"last_fulltext": {"attempted": 3, "downloaded": 3, "cached": 0,
                           "failed": 0}}) is None, \
        "没有 last_new ⇒ 分母未知 ⇒ 不许给拆分"


# ══════════════════════════════════════════════════════════
# B 组 · 三个消费方（都走同一把尺子）
# ══════════════════════════════════════════════════════════

def test_调度_状态记的是另一个库时该跑() -> None:
    """⚖⚠ 2026-10-07 踩死过的那条：拿副本库跑一次却把状态写进真库
    ⇒ `--if-due` 让真库整整 20 小时不拉任何东西
    ⇒ ⇒ 状态记的库与当前库**不同** ⇒ 一律**该跑**。
    """
    from scripts.papers import arxiv_pull as ap

    st = {"db": "/other/papers.db", "last_ok": time.time(), "last_result": "ok"}
    due, _age, kind, _reason = ap._due_verdict(st, "/x/papers.db", 20.0)
    assert due is True and kind == "other_db", (due, kind)


def test_调度_软链接算同一个库(tmp_path: Path) -> None:
    """⚖ 同一个库经软链接指过去 ⇒ **不该**每次都重跑。

    ⚖ 这一条是 raw 字符串比较**抓不到**的 ⇒ ⇒ 钉住 `realpath` 口径。

    ⚠⚠ 2026-10-23 更正：原来把两个文件**写死在 `/tmp`** ⇒ ⇒ 在本机
      （沙箱里 `/tmp` **不可写**）第一步 `real.write_text(...)` 就抛
      `PermissionError: [Errno 1] Operation not permitted` ⇒ ⇒ 这条判据
      **从来没测到它要测的东西**（`realpath` 口径），它测的是「这台机器能不能写 /tmp」。
      ⇒ 而在一台 `/tmp` 可写的机器上（CI 就是）它会**变绿**
      ⇒ ⇒ 也就是说这条红是**环境决定的**，不是产品缺陷
      ⇒ ⇒ 现在改用 pytest 的 `tmp_path` 装置（沙箱里也可写）⇒ 口径统一。
      ⚖ 改完实测：**直接绿了** ⇒ 说明 `realpath` 那段逻辑本来就是对的，
        之前红着是因为**根本没跑到**。
    """
    from scripts.papers import arxiv_pull as ap

    real = tmp_path / ("_pull_state_real_%d.db" % os.getpid())
    link = tmp_path / ("_pull_state_link_%d.db" % os.getpid())
    try:
        real.write_text("x", encoding="utf-8")
        try:
            link.symlink_to(real)
        except OSError:                                   # pragma: no cover - 无软链接权限
            pytest.skip("这台机器建不了软链接")
        st = {"db": str(link), "last_ok": time.time(), "last_result": "ok"}
        due, _age, kind, _reason = ap._due_verdict(st, str(real), 20.0)
        assert due is False and kind == "aged", (due, kind)
    finally:
        for p in (link, real):
            try:
                p.unlink()
            except OSError:
                pass


def test_面板_这份记录说的是不是当前这个库() -> None:
    """⚖⚖ 面板必须**照实说**，而不是把别的库的运行说成这个库的。

    ⚖ 三态与 `core/pull_state` 一致（⛔ 不许前端自己猜）。
    """
    from app.backend import arxiv_pull_api as api

    st = {"last_result": "ok", "last_new": 3, "last_run": 1000.0,
          "db": "/other/papers.db"}
    out = api._last_run_view(st, "/x/papers.db")
    assert out["db_matches"] is False, out
    assert out["db"] == "/other/papers.db", out

    st2 = dict(st, db="/x/papers.db")
    assert api._last_run_view(st2, "/x/papers.db")["db_matches"] is True

    st3 = {"last_result": "ok", "last_new": 3, "last_run": 1000.0}
    assert api._last_run_view(st3, "/x/papers.db")["db_matches"] is None, \
        "状态没记 db ⇒ 不知道 ⇒ 不是「另一个库」"


def test_面板_回落时也要说得出有全文几篇() -> None:
    """⚖ 夜间任务写的那份状态**没有** `last_body_split`
    ⇒ ⇒ 面板回落读它时，**仍要**给出「有全文 / 只有摘要」
    ⇒ ⇒ 而「有全文 / 只有摘要」正是界面第 ① 件要的那一档。
    """
    from app.backend import arxiv_pull_api as api

    st = {"last_result": "ok", "last_new": 59, "last_run": 1000.0,
          "db": "/x/papers.db",
          "last_fulltext": {"attempted": 59, "downloaded": 0, "cached": 0,
                            "failed": 59}}
    out = api._last_run_view(st, "/x/papers.db")
    assert out["with_fulltext"] == 0, out
    assert out["abstract_only"] == 59, out


def test_体检_另一个库时明说且不判漏跑(tmp_path: Path, monkeypatch) -> None:
    """⚖⚖ 体检只对**当前这个库**的日更负责
    ⇒ ⇒ 状态记的是另一个库 ⇒ **明说**。

    ⚠⚠⚠ 2026-10-21 **改了半条**：原来这里还要求 `stale is None`
    （「不据此判漏跑」）⇒ **实测与既有判据冲突**，已改成
    **「明说 + 时钟照判」**：

      · 冲突方：`tests/scripts/test_arxiv_pull_rotation_state.py::
        test_T7_端到端_失败运行不能把漏跑检测变绿`（**已跟踪**，2026-10-14）
        —— 它的夹具里状态记的库**也不是**当前这个库
        ⇒ 取消时钟 ⇒ 它当场变红。
      · 为什么「时钟照判」更对：那个时钟说的是「**上一次成功的拉取**是什么时候」
        ⇒ 它是**调度健康度**；而状态文件是**共享**的
        （对着别的库跑一次会把状态覆盖掉 ⇒ 当前库的拉取被**藏起来**）
        ⇒ ⇒ 这时更该报警，不是更该安静。

    ⇒ 现在的契约：**绑定不对 ⇒ 照常报漏跑，并额外说清「这条记录说的不是当前这个库」**。
    """
    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))

    state = tmp_path / "arxiv_pull_state.json"
    state.write_text(json.dumps({
        "last_result": "ok", "last_new": 5,
        "last_ok_at": "2026-10-21 10:00:00",
        "db": str(tmp_path / "other.db"),
    }), encoding="utf-8")

    info = dp._pull_state(state_path=str(state))
    assert info["db_matches"] is False, info
    assert "另一个库" in (info["reason"] or ""), info
    assert info["hours_since"] is not None, \
        "绑定问题不该取消时钟判断（见 docstring）：%r" % info
    assert info["stale"] is not None, \
        "绑定问题不该取消时钟判断（见 docstring）：%r" % info


def test_体检_状态没记库时不能说是另一个库(tmp_path: Path, monkeypatch) -> None:
    """⚖⚖⚖ **本轮实测踩出来的修正**（这是既有判据要求的行为）。

    ⚖ 状态里**没有** `db` 键 ⇒ 那是**不知道**是哪个库
    ⇒ ⇒ 体检必须照常判「从来没成功过」，
    ⛔ 不许说成「说的是另一个库」（那是**编造**了一个事实）。
    """
    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))

    state = tmp_path / "arxiv_pull_state.json"
    state.write_text(json.dumps({"last_result": "", "last_new": 0}),
                     encoding="utf-8")

    info = dp._pull_state(state_path=str(state))
    assert "从来没成功过" in (info["reason"] or ""), \
        "没记 db ⇒ 不知道 ⇒ 应当照常说「从来没成功过」，实测 reason=%r" % info["reason"]
    assert info["db_matches"] is None, info


def test_体检_同一个库时照常判漏跑(tmp_path: Path, monkeypatch) -> None:
    """⚖ 同一个库 ⇒ 体检照常算「距上次成功多少小时」。"""
    import datetime as _dt

    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))

    when = _dt.datetime.now() - _dt.timedelta(hours=30)
    state = tmp_path / "arxiv_pull_state.json"
    state.write_text(json.dumps({
        "last_result": "ok", "last_new": 5,
        "last_ok_at": when.strftime("%Y-%m-%d %H:%M:%S"),
        "db": str(cur),
    }), encoding="utf-8")

    info = dp._pull_state(state_path=str(state))
    assert info["db_matches"] is True, info
    assert info["stale"] is True, \
        "30 小时前成功过（阈值 20 小时）⇒ 该判漏跑：%r" % info


def test_当前库这条规则全仓只有一份(tmp_path: Path, monkeypatch) -> None:
    """⚖⚖⚖ **同一个量只能有一个测量点**。

    ⚖ 面板的 `app/backend/library.py::db_path()` 与体检推的库
    原先**各一份** ⇒ ⇒ **面板看的库与体检看的库可能不是同一个**
    ⇒ ⇒ 现在两边都走 `core/pull_state.current_db_path()`。

    ⚖ 判据的两端来自**不同来源**：
      · 规格端 = `PAPERS_DB` 环境变量 > 数据根下的 `papers.db`（产品约定）
      · 实现端 = `core/pull_state.current_db_path()`（唯一一份实现）
    """
    import app.backend.library as lib

    lib_path = tmp_path / "env.db"
    lib_path.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(lib_path))

    assert pull_state.current_db_path() == str(lib_path), \
        "环境变量应当优先"
    assert str(lib.db_path()) == pull_state.current_db_path(), \
        "面板与体检必须看同一个库（现在各推一份 ⇒ 可能不是同一个）"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def test_body_split_rejects_unavailable_or_inconsistent_current_counts():
    download = {"attempted": 4, "downloaded": 4, "cached": 0, "failed": 0}
    assert pull_state.body_split({"last_new": 1, "last_fulltext": download}) is None
    assert pull_state.body_split({
        "last_new": 4, "last_fulltext": download, "last_body_split": None,
    }) is None
    assert pull_state.body_split({
        "last_new": 2, "last_body_split": {"with_fulltext": 3, "abstract_only": 0},
    }) is None
