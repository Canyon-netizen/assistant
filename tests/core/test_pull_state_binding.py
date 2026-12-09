#!/usr/bin/env python3
# tests/core/test_pull_state_binding.py
#
# 被测对象：`core/pull_state.py` 的**绑定判决**（`binding`）与其三个消费方。
#
# ## 这一份钉的是「面板 ③ 说不说真话」
#
# ⚖⚠ 2026-10-21 实测：**生产状态文件记着一个已经不在的库**。
#
#   状态文件 `memory_store/arxiv_pull_state.json` 记着：
#       last_new: 59 · db: /Users/zr/assistant/memory_store/papers.db
#       last_run: 2026-10-21 17:30:37 · last_result: ok
#       last_fulltext: {attempted: 59, downloaded: 0, cached: 0, failed: 59}
#
#   而那 59 篇（`2610.28628v1` …）的 `added_at` **全部是 17:30:37**
#   （与状态写的同一刻）⇒ 它们现在在 `.cache/fake-db-bak/papers.db`（59 篇 / 77 块），
#   而**状态记的那个路径现在根本不存在**（`memory_store/` 里只剩状态文件 + 空目录）。
#
#   ⇒ ⇒ **面板当时说「上次拉取：入库 59 篇」，而那 59 篇现在不在任何库里。**
#
# ## ⚠⚠ 为什么「比路径」抓不到这一次（这是本文件存在的理由）
#
#   `state.db` 与 `current_db_path()` **逐字相同** ⇒ 只比路径 ⇒ **判绿**。
#   ⇒ ⇒ 必须再加一维：**那个库现在还在不在** ⇒ 判决才有四档。
#
# ## 本文件钉的
#
# A 组 · 判决本身（四档：`ok` / `other_db` / `missing_db` / `unknown_db`）
# B 组 · 三个消费方（调度 / 体检 / 面板）都走**同一把尺子**
# C 组 · 变异台（`test_pull_state_binding_mutants.py`）证明 A/B 组**有牙齿**
#
# ## 跑法
#     .venv/bin/python -m pytest tests/core/test_pull_state_binding.py -q
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚠⚠ **只用模块属性访问**（`pull_state.binding(...)`），⛔ 不要 `from ... import binding`
#   —— 变异台靠**替换模块属性**来制造变异体，函数名直接引进来的话替换不到。
from core import pull_state  # noqa: E402


# ══════════════════════════════════════════════════════════
# A 组 · 判决本身
# ══════════════════════════════════════════════════════════

def test_同一个库且还在_判ok(tmp_path: Path) -> None:
    """⚖ 正常情形：状态记的就是当前这个库，且那个文件**还在** ⇒ `ok`。"""
    db = tmp_path / "papers.db"
    db.write_text("x", encoding="utf-8")
    b = pull_state.binding({"db": str(db)}, str(db))
    assert b["verdict"] == pull_state.BINDING_OK, b
    assert b["same"] is True and b["exists"] is True, b


def test_记的是另一个库_判other_db(tmp_path: Path) -> None:
    """⚖ **另一个库**：路径明确不是当前这个 ⇒ `other_db`。"""
    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    other = tmp_path / "other.db"
    other.write_text("x", encoding="utf-8")
    b = pull_state.binding({"db": str(other)}, str(cur))
    assert b["verdict"] == pull_state.BINDING_OTHER, b
    assert b["same"] is False, b
    assert "另一个库" in b["reason"], b


def test_同一个库但那个库已经不在_判missing_db(tmp_path: Path) -> None:
    """⚖⚠⚠ **本文件的核心那条**（2026-10-21 实测）。

    ⚖ 状态记的路径与当前路径**逐字相同** ⇒ 只比路径会**判绿**
      ⇒ 但那个库**已经被搬走** ⇒ 「入库 59 篇」说的东西现在不在库里。

    ⚖ 这一档就是为它设的 ⇒ ⇒ 判决必须是 `missing_db`。
    """
    db = tmp_path / "papers.db"          # ⚠ **故意不创建** ⇒ 那个路径现在不存在
    b = pull_state.binding({"db": str(db)}, str(db))
    assert b["verdict"] == pull_state.BINDING_MISSING, b
    assert b["same"] is True, "路径确实是同一个库（所以只比路径抓不到）"
    assert b["exists"] is False, b
    assert "不存在" in b["reason"], b


def test_没记是哪个库_判unknown_db_不许说成另一个库(tmp_path: Path) -> None:
    """⚖⚠ 「不知道」⛔ **不许**说成「另一个库」。

    ⚖「另一个库」是一个**关于事实的断言** ⇒ 报它就是**编造**。
      既有判据 `tests/scripts/test_parse_coverage_report.py::
      test_从没成功过必须说从没成功过` 就因此变过一次红。
    """
    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    for st in ({}, {"db": ""}):
        b = pull_state.binding(st, str(cur))
        assert b["verdict"] == pull_state.BINDING_UNKNOWN, b
        assert b["same"] is None, "「不知道」不许折成 False"
        assert b["verdict"] != pull_state.BINDING_OTHER, b
        # ⚠ 三态入口也要一致
        assert pull_state.matches_db(st, str(cur)) is None, st


def test_软链接算同一个库(tmp_path: Path) -> None:
    """⚖ `realpath` 口径：服务器上 `~/fts_r8/papers.db` 是软链接
    ⇒ raw 字符串比较会把同一个库判成两个。"""
    real = tmp_path / "papers.db"
    real.write_text("x", encoding="utf-8")
    link = tmp_path / "link.db"
    link.symlink_to(real)
    b = pull_state.binding({"db": str(link)}, str(real))
    assert b["verdict"] == pull_state.BINDING_OK, b
    assert b["same"] is True, b


def test_空路径不算同一个库() -> None:
    """⚖⚠ 2026-10-07 踩死过：把「不知道」当成「同一个」
    ⇒ 真夜间任务被静默跳过 20 小时。"""
    assert pull_state.same_db("", "/x/papers.db") is False
    assert pull_state.same_db("/x/papers.db", "") is False
    assert pull_state.same_db("", "") is False


# ══════════════════════════════════════════════════════════
# B 组 · 三个消费方都走同一把尺子
# ══════════════════════════════════════════════════════════

def test_调度_那个库不在了也不改时钟_那是面板与体检的事(tmp_path: Path) -> None:
    """⚖⚠ **刻意钉住一条边界**（2026-10-21 加过又撤掉的那道闸）。

    ⚖ 调度问的是「上次成功**够不够新鲜**」（`last_ok` + `--min-hours`），
      **不是**「那条记录说的东西**还在不在**」
      ⇒ ⇒ 「那个库不见了」**不该**改调度时钟
      ⇒ 否则 `install_arxiv_pull.py status` 那句「还早 15 小时」就说不出来了
      （实测打破了既有判据
      `tests/scripts/test_install_arxiv_pull.py::test_D3_才过5小时_status必须说还早`
      与 `tests/scripts/test_arxiv_pull_identity.py::test_S5_ifdue认同一个库的成功时间`）。

    ⚖ 「那个库不见了」**照实说**的地方是**面板 ③ 与体检**（见下面两条判据）。
    ⚖⚠ 把「该由谁说」钉住 ⇒ 免得下一个会话又把它塞回调度层。
    """
    from scripts.papers import arxiv_pull as ap

    gone = tmp_path / "papers.db"           # ⚠ **故意不创建**
    st = {"db": str(gone), "last_ok": time.time(), "last_result": "ok"}
    due, _age, kind, _reason = ap._due_verdict(st, str(gone), 20.0)
    assert due is False, "调度时钟不该被「库不见了」改写：%r" % (kind,)
    assert kind == "aged", kind


def test_调度_另一个库时该跑(tmp_path: Path) -> None:
    """⚖ 2026-10-07 踩死过的那条必须还在。"""
    from scripts.papers import arxiv_pull as ap

    st = {"db": "/other/papers.db", "last_ok": time.time(), "last_result": "ok"}
    due, _age, kind, _reason = ap._due_verdict(st, "/x/papers.db", 20.0)
    assert due is True and kind == "other_db", (due, kind)


def test_体检_另一个库时明说且照常判漏跑(tmp_path: Path, monkeypatch) -> None:
    """⚖⚠ **另一个库**：**明说**，但**时钟照常判**。

    ⚖⚠ 为什么绑定不对**不取消**漏跑判断（2026-10-21 定）：
      那个时钟说的是「**上一次成功的拉取**是什么时候」⇒ 它是**调度健康度**
      ⇒ 状态文件又是**共享**的（对着别的库跑一次会把状态覆盖掉）
      ⇒ ⇒ 当前库的拉取会被**藏起来** ⇒ 这时更该报警，不是更该安静。
      ⇒ 既有判据 `tests/scripts/test_arxiv_pull_rotation_state.py::
        test_T7_端到端_失败运行不能把漏跑检测变绿`（它的夹具里状态记的库
        也**不是**当前这个库）要求 `stale is True`。
    """
    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    other = tmp_path / "other.db"
    other.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))

    st = tmp_path / "arxiv_pull_state.json"
    st.write_text(json.dumps({
        "last_result": "ok", "last_new": 5, "db": str(other),
        "last_ok_at": "2026-10-21 10:00:00",
    }), encoding="utf-8")
    info = dp._pull_state(state_path=str(st))
    assert info["db_matches"] is False, info
    assert "另一个库" in (info["reason"] or ""), info
    assert info["hours_since"] is not None, "时钟不该被绑定问题取消：%r" % info
    assert info["stale"] is not None, info


def test_体检_没记是哪个库时照常判漏跑(tmp_path: Path, monkeypatch) -> None:
    """⚖ 「不知道」≠「是别的库」⇒ **不许**取消漏跑判断。

    ⚖ 既有判据 `tests/scripts/test_parse_coverage_report.py::
      test_state过期边界按20小时判` 要求：状态里没有 `db` 时
      照样给 `hours_since` / `stale`。
    """
    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))

    st = tmp_path / "arxiv_pull_state.json"
    st.write_text(json.dumps({
        "last_result": "ok", "last_new": 1,
        "last_ok_at": "2026-10-21 10:00:00",
    }), encoding="utf-8")
    info = dp._pull_state(state_path=str(st))
    assert info["hours_since"] is not None, info
    assert info["stale"] is not None, info
    assert "没记" in (info["reason"] or ""), "「不知道」必须说出来：%r" % info


def test_体检_记的库不在了必须说且照常判漏跑(tmp_path: Path, monkeypatch) -> None:
    """⚖⚠ 实测那一次在体检层的表现：**说清楚**，但**不取消漏跑判断**。

    ⚖⚠ 为什么「那个库不在了」**不取消**漏跑判断（与「另一个库」不同）：
      · `other_db` = **可证**：这份记录说的不是当前这个库
        ⇒ 当前库的漏跑**无从判断** ⇒ `stale` 不给
      · `missing_db` = 路径**就是这个**库，只是那个文件现在不在
        ⇒ 漏跑的**时钟**照样有意义
        （既有判据 `tests/scripts/test_arxiv_pull_rotation_state.py::
          test_T7_端到端_失败运行不能把漏跑检测变绿` 要求 `stale is True`）
      · 而「那个库不见了」这件事，由**内容核对**（篇数）说得更准
        ⇒ 存在性只是**附加子句**，不推翻别人的判断。
    """
    import scripts.papers.doctor_papers as dp

    gone = tmp_path / "papers.db"            # ⚠ **故意不创建**
    monkeypatch.setenv("PAPERS_DB", str(gone))
    st = tmp_path / "arxiv_pull_state.json"
    st.write_text(json.dumps({
        "last_result": "ok", "last_new": 59, "db": str(gone),
        "last_ok_at": "2026-10-21 10:00:00",
    }), encoding="utf-8")
    info = dp._pull_state(state_path=str(st))
    assert "不存在" in (info["reason"] or ""), info
    assert info["hours_since"] is not None, "时钟不该被存在性取消：%r" % info
    assert info["stale"] is not None, info


def test_面板_把四档判决交到前端(tmp_path: Path) -> None:
    """⚖ 面板必须把判决**原样**交给前端 ⇒ 前端只负责「说出来」，不自己猜。"""
    from app.backend import arxiv_pull_api as api

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    other = tmp_path / "other.db"
    other.write_text("x", encoding="utf-8")

    ok = api._last_run_view({"last_result": "ok", "last_new": 3,
                             "db": str(cur)}, str(cur))
    assert ok["db_binding"]["verdict"] == pull_state.BINDING_OK, ok
    assert ok["db_matches"] is True, ok

    other_view = api._last_run_view({"last_result": "ok", "last_new": 3,
                                     "db": str(other)}, str(cur))
    assert other_view["db_binding"]["verdict"] == pull_state.BINDING_OTHER, other_view
    assert other_view["db_matches"] is False, other_view

    gone = tmp_path / "gone.db"
    missing_view = api._last_run_view({"last_result": "ok", "last_new": 59,
                                       "db": str(gone)}, str(gone))
    assert missing_view["db_binding"]["verdict"] == pull_state.BINDING_MISSING, missing_view

    unknown_view = api._last_run_view({"last_result": "ok", "last_new": 3}, str(cur))
    assert unknown_view["db_binding"]["verdict"] == pull_state.BINDING_UNKNOWN, unknown_view
    assert unknown_view["db_matches"] is None, unknown_view


def test_面板_全文篇数从夜间任务那份状态也说得出来() -> None:
    """⚖ 面板回落读夜间任务写的状态时，**必须**说得出「有全文几篇」。

    ⚖ 实测那份状态：`last_fulltext = {attempted: 59, downloaded: 0,
      cached: 0, failed: 59}` ⇒ 有全文 0 篇、仅摘要 59 篇
      ⇒ 而界面四件事第 ① 件要的正是这一档。
    """
    from app.backend import arxiv_pull_api as api

    st = {"last_result": "ok", "last_new": 59,
          "last_fulltext": {"attempted": 59, "downloaded": 0,
                            "cached": 0, "failed": 59}}
    out = api._last_run_view(st, "")
    assert out["with_fulltext"] == 0, out
    assert out["abstract_only"] == 59, out


def test_全文腿没跑不许折成零() -> None:
    """⚖⚠ 「没跑过」与「跑了但一篇都没成」是两件事 ⇒ 折成 0 就是把前者说成后者。"""
    assert pull_state.fulltext_leg({}) is None
    assert pull_state.fulltext_leg({"last_fulltext": {}}) is None
    assert pull_state.body_split({}) is None
    assert pull_state.body_split({"last_new": 5}) is None
    assert pull_state.body_split({"last_new": 5, "last_fulltext": {}}) is None


def test_缺分母不给拆分() -> None:
    """⚖「只有摘要」这一腿需要分母（入库篇数）⇒ 分母未知 ⇒ **不给**拆分。"""
    assert pull_state.body_split(
        {"last_fulltext": {"attempted": 3, "downloaded": 3, "cached": 0,
                           "failed": 0}}) is None


# ══════════════════════════════════════════════════════════
# A′ 组 · 内容核对（存在性**不够**，实测撞出来的）
# ══════════════════════════════════════════════════════════

def test_内容核对_说入库59篇而库里0篇_判矛盾() -> None:
    """⚖⚠⚠ **本轮实测那一次的正面判据**。

    ⚖ 状态说「入库 59 篇」，而当前这个库里**一篇都没有**
      ⇒ ⇒ 那次入库的论文**不在这个库里** ⇒ 必须判出来。

    ⚖⚠ **为什么不能用「那个库在不在」代替**：
      体检自己会 `sqlite3.connect(path)` ⇒ 对不存在的路径**新建一个空库**
      ⇒ 体检跑一次 ⇒ 路径就「存在」了 ⇒ 存在性被**自己的副作用洗白**。
      ⇒ ⇒ 必须问一个**不会被副作用改掉**的问题：库里到底有几篇。
    """
    st = {"last_new": 59}
    c = pull_state.content_check(st, 0)
    assert c is not None, "必须给结论"
    assert c["verdict"] == pull_state.CONTENT_CONTRADICTION, c
    assert c["claimed"] == 59 and c["actual"] == 0, c
    assert "不在这个库里" in c["reason"], c


def test_内容核对_篇数够_判一致() -> None:
    st = {"last_new": 59}
    c = pull_state.content_check(st, 18962)
    assert c is not None and c["verdict"] == pull_state.CONTENT_CONSISTENT, c


def test_内容核对_给不出结论的情形一律None() -> None:
    """⚖⚠ **不许过度断言**，也**不许把「不知道」折成 0**。

    | 状态说的 | 库里实际 | 结论 |
    |---|---|---|
    | N > 0 | 0 < 篇数 < N | `None`（那个库可能是重建过的） |
    | N = 0 | 任意 | `None` |
    | 读不出篇数 | — | `None`（「不知道」⛔ 不许折成 0） |
    """
    assert pull_state.content_check({"last_new": 59}, 3) is None, \
        "篇数少于状态说的 ⇒ 可能重建过 ⇒ 不许断言"
    assert pull_state.content_check({"last_new": 0}, 10) is None
    assert pull_state.content_check({"last_new": 59}, None) is None, \
        "读不出篇数 ⇒ 「不知道」，⛔ 不许当成 0 篇"
    assert pull_state.content_check({}, 0) is None


def test_体检_说入库59篇而库里0篇_必须报出来(tmp_path: Path, monkeypatch) -> None:
    """⚖⚠ 体检层：**不许**再印「✓ 日更正常」。"""
    import scripts.papers.doctor_papers as dp

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PAPERS_DB", str(cur))
    st = tmp_path / "arxiv_pull_state.json"
    st.write_text(json.dumps({
        "last_result": "ok", "last_new": 59, "db": str(cur),
        "last_ok_at": "2026-10-21 10:00:00",
    }), encoding="utf-8")
    info = dp._pull_state(state_path=str(st), paper_count=0)
    assert info["content_check"], info
    assert info["content_check"]["verdict"] == pull_state.CONTENT_CONTRADICTION, info
    assert "不在这个库里" in (info["reason"] or ""), info


def test_面板_把内容核对也交到前端(tmp_path: Path) -> None:
    """⚖ 面板必须把内容核对**原样**交给前端。"""
    from app.backend import arxiv_pull_api as api

    cur = tmp_path / "papers.db"
    cur.write_text("x", encoding="utf-8")
    st = {"last_result": "ok", "last_new": 59, "db": str(cur)}
    out = api._last_run_view(st, str(cur), paper_count=0)
    assert out["content_check"], out
    assert out["content_check"]["verdict"] == pull_state.CONTENT_CONTRADICTION, out

    ok_out = api._last_run_view(st, str(cur), paper_count=18962)
    assert ok_out["content_check"]["verdict"] == pull_state.CONTENT_CONSISTENT, ok_out

    # ⚠ 读不出篇数 ⇒ 不给结论（⛔ 不许折成「0 篇」）
    unknown_out = api._last_run_view(st, str(cur), paper_count=None)
    assert unknown_out["content_check"] is None, unknown_out
