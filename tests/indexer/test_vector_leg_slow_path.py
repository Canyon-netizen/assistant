#!/usr/bin/env python3
"""tests/indexer/test_vector_leg_slow_path.py —— 「这条腿跑在慢路上」必须**说得出来**

## 为什么要有这条判据（2026-10-22 实测）

`numpy` 在**打包产物**里本来就有（PyInstaller 静态扫到 `import numpy`，
2.4.6），但**源码安装路径没有声明它** ⇒ 缺 numpy 时 `_vector_search`
**静默**退回逐条 Python 余弦。

真库实测（96 万向量 × 1024 维）：

    路径                    每次向量检索
    源码安装（缺 numpy）    **约 94 秒**
    装上 numpy              约 7 秒 → 修完分块后约 2.5 秒

⇒ **慢 38 倍**，而**界面上一个字都看不到**：面板那一行报的是
「库里有没有向量」（`rows` / `covered_pct`），**不报这条腿跑在慢路上**。

这正是本项目反复治的那族假绿灯：**后端知道，界面不说**。
所以判据钉的是「`index_status()` 必须带上 `mode`」——
不是「快路有多快」，那是**性能**，会漂；
「这条腿有没有在慢路上」是**状态**，必须一直在。

## 判据不测「快路有多快」

计时判据的噪声地板太高（本机实测冷启动 2.31~2.67 s、热路径 2.81~3.18 s
⇒ 波动 15%），当门会把机器差异也变成红灯。
这里只测**状态对不对**：有 numpy 说 fast、没 numpy 说 slow。
"""
from __future__ import annotations

import builtins
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import indexer.search as S  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

MODEL = "bge-m3"
DIM = 32


def _make_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    conn.executemany(
        "INSERT INTO embeddings VALUES (?,?,?,?)",
        [(i, DIM, struct.pack("<%df" % DIM, *([0.1] * DIM)), MODEL)
         for i in range(1, 6)])
    conn.commit()
    conn.close()
    return str(path)


def _no_numpy(monkeypatch):
    """让 `import numpy` 抛 ImportError —— 模拟源码安装路径上没装 numpy。"""
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("模拟没有 numpy")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)


# ───────────────── ① 状态必须说得出来 ─────────────────


def test_有numpy时报fast且带说明():
    mode = PaperRetriever(db_path=":memory:").vector_leg_mode()
    assert mode["mode"] == "fast", mode
    assert "numpy" in mode["detail"], mode
    # ⚠ detail 不许空：单看 mode="slow" 没人知道慢在哪、更不知道慢多少。
    assert mode["detail"].strip(), mode


def test_没numpy时报slow且带说明(monkeypatch):
    monkeypatch.setattr(S, "_numpy_present", lambda: False)
    mode = PaperRetriever(db_path=":memory:").vector_leg_mode()
    assert mode["mode"] == "slow", mode
    assert "numpy" in mode["detail"], mode
    assert "秒" in mode["detail"], "detail 要带量级，不能只说「慢」：%r" % mode["detail"]


def test_index_status必须带上这条腿的快慢(tmp_path, monkeypatch):
    """`index_status()` 是 `/health` 与技能那条路读的口径 ⇒ 状态必须在这儿。

    ⚠ 放在 `out` 的**初始值**里 ⇒ 空库 / 无表 / 读不出来等**每条返回路径**
      都带上它（这是 `index_status` 里既有的做法：「每条返回路径都要带上它」）。
    """
    db = _make_db(tmp_path / "t.db")
    r = PaperRetriever(db_path=db, embed_model=MODEL)
    v = r.index_status()["vector"]
    assert "mode" in v, "index_status().vector 里没有 mode：%r" % (v,)
    assert v["mode"] in ("fast", "slow"), v
    assert v.get("detail"), v

    monkeypatch.setattr(S, "_numpy_present", lambda: False)
    v2 = PaperRetriever(db_path=db, embed_model=MODEL).index_status()["vector"]
    assert v2["mode"] == "slow", v2


def test_向量检索真的走了慢路时状态要变成slow(tmp_path, monkeypatch, capsys):
    """跑一次 `_vector_search` 之后，状态必须**跟着实际情况**走。

    ⚠ 为什么这条不能省：`__init__` 里那次判定是**启动时**的快照。
      而 numpy 可能在两次检索之间消失（依赖被卸载、环境被换掉）。
      ⇒ 「启动时是 fast」与「现在在 slow」必须能分开。
    """
    db = _make_db(tmp_path / "t.db")
    r = PaperRetriever(db_path=db, embed_model=MODEL)
    assert r.vector_leg_mode()["mode"] == "fast"

    _no_numpy(monkeypatch)
    got = r._vector_search([0.1] * DIM, limit=3)
    assert got, "慢路也必须召回结果（它只是慢，不是坏）"
    assert r._vector_mode == "slow", (
        "跑了一次慢路检索，状态还写着 %r" % (r._vector_mode,))
    out = capsys.readouterr().out
    assert "numpy" in out, "慢路必须**出声**：\n%s" % out


def test_慢路的警告一个进程只喊一次(tmp_path, monkeypatch, capsys):
    """免得每次查询刷屏 —— 喊一次就够。"""
    db = _make_db(tmp_path / "t.db")
    r = PaperRetriever(db_path=db, embed_model=MODEL)
    _no_numpy(monkeypatch)
    r._vector_search([0.1] * DIM, limit=3)
    first = capsys.readouterr().out
    r._vector_search([0.1] * DIM, limit=3)
    second = capsys.readouterr().out
    assert "numpy" in first
    assert "numpy" not in second, "第二次又喊了一遍：\n%s" % second


# ───────────────── ② 变异台：这条判据有牙齿吗 ─────────────────


def test_变异_状态不跟着实际情况更新时判据必须能分辨(tmp_path, monkeypatch, capsys):
    """**变异体**：`_numpy_or_none` 只返回 numpy，**不更新 `_vector_mode`**。

    这是「状态与实际脱节」这一族的最小复现 ——
    而它恰恰是本条判据要治的病（启动时是 fast，之后变 slow 却还报 fast）。

    ⇒ 变异体下 `r._vector_mode` 停在 `__init__` 的值（"fast"），
      与产品行为（"slow"）**不同** ⇒ 判据有牙齿。
    """
    db = _make_db(tmp_path / "t.db")

    real = PaperRetriever._numpy_or_none

    def mutant(self):
        """变异体：拿 numpy，但**不记模式**。"""
        try:
            import numpy as _np
        except Exception:      # noqa: BLE001
            _np = None
        return _np

    monkeypatch.setattr(PaperRetriever, "_numpy_or_none", mutant)
    r = PaperRetriever(db_path=db, embed_model=MODEL)
    _no_numpy(monkeypatch)
    r._vector_search([0.1] * DIM, limit=3)
    assert r._vector_mode != "slow", (
        "变异体与产品行为相同 ⇒ 这条判据分辨不出「状态不更新」")
    # 对照：产品行为下必须是 slow
    monkeypatch.setattr(PaperRetriever, "_numpy_or_none", real)
    r2 = PaperRetriever(db_path=db, embed_model=MODEL)
    _no_numpy(monkeypatch)
    r2._vector_search([0.1] * DIM, limit=3)
    assert r2._vector_mode == "slow"
