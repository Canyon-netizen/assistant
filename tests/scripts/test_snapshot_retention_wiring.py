# -*- coding: utf-8 -*-
"""迁移脚本的**快照保留策略**接线（2026-10-23 加）。

## 为什么要有这条

⚠⚠ 目标原话：「**空间上要能在同样磁盘里装下更多论文**」。

⚖ 而 2026-10-23 真库实测（本机 `memory_store/`）：

    活库 papers.db                4.29 GiB
    同目录历史快照 11 份          26.00 GiB   ← **是活库的 6.1 倍**
    目录总占用                    30.29 GiB

⇒ **磁盘是被「攒」没的**，不是被库本身撑满的。
⇒ ⚖ 病根：**造快照的脚本一个都不会回收旧的**（仓里有 10 个脚本各自整拷一份库，
   命名约定各不相同）⇒ ⇒ 每跑一次迁移就多一份 4~10 GB。

⚗⇒ 治本有两步，本条判据盯**第二步**：
  ① **看得见**（`core/snapshots.py` + 欠账面板）：那 26 GiB 得报出来
     —— 由 `tests/core/test_snapshots.py` 与
     `tests/app/backend/test_papers_debts_real_library.py` 盯着；
  ② **不再攒**（迁移成功后按保留策略清旧的）：**本文件**盯着。

## 三条不许

1. ⛔ **只在迁移成功后清** —— 失败时那份新快照是**唯一**的回退网。
2. ⛔ **至少留一份** —— 回退网不许被清空。
3. ⛔ **清不掉不算迁移失败** —— 空间是次要的，数据迁移已经成功了。

## 为什么用「真执行」而不是「搜源码字符串」

⚠⚠ 本仓栽过：**「函数定义了但没导出」/「接线写了但没生效」**
⇒ 源码里搜到 `prune_snapshots` **不等于**它会被调用。
⚗⇒ 本文件**直接调用** `scripts/papers/align_fts_rowids.py::_apply_retention`
⇒ ⇒ 它真跑、真删、真留。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.papers.align_fts_rowids import _apply_retention  # noqa: E402
from scripts.papers.rebuild_meta_fts import _apply_retention as _apply_retention_meta  # noqa: E402


def _mk(root: Path, name: str, size: int = 4096, age_days: float = 0.0) -> Path:
    p = root / name
    p.write_bytes(b"x" * size)
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
    return p


def test_成功后旧的快照被清掉_新的留着(tmp_path: Path) -> None:
    db = _mk(tmp_path, "papers.db", 100)
    old = _mk(tmp_path, "papers.db.pre-align-20260101-000000", 4096, age_days=3)
    mid = _mk(tmp_path, "papers.db.pre-align-20260102-000000", 4096, age_days=2)
    new = _mk(tmp_path, "papers.db.pre-align-20260103-000000", 4096, age_days=1)

    rep = _apply_retention(tmp_path / "papers.db", keep=2, enabled=True)

    assert not old.exists(), "最老那份没被清掉 ⇒ 磁盘还是在被攒"
    assert mid.exists(), "保留策略把第 2 新那份也清了 ⇒ 留得太少"
    assert new.exists(), "刚造的那份被清了 ⇒ 回退网没了"
    assert db.exists(), "主库被清了"
    assert rep["deleted"], rep


def test_边车跟着一起清_不留孤儿(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 100)
    _mk(tmp_path, "papers.db.pre-align-20260101-000000", 4096, age_days=3)
    wal = _mk(tmp_path, "papers.db.pre-align-20260101-000000-wal", 64, age_days=3)
    _mk(tmp_path, "papers.db.pre-align-20260102-000000", 4096, age_days=1)

    _apply_retention(tmp_path / "papers.db", keep=1, enabled=True)
    assert not wal.exists(), "边车成了孤儿 ⇒ 删快照必须连边车一起删"


def test_关掉的时候一份都不删(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 100)
    old = _mk(tmp_path, "papers.db.pre-align-20260101-000000", 4096, age_days=3)
    _mk(tmp_path, "papers.db.pre-align-20260102-000000", 4096, age_days=1)

    rep = _apply_retention(tmp_path / "papers.db", keep=1, enabled=False)
    assert rep.get("skipped") is True, rep
    assert old.exists(), "关了还不许删，却删了"


def test_清不掉不算迁移失败(tmp_path: Path) -> None:
    """⚖ 保留策略自己出错 ⇒ 迁移**照样算成功**（数据已经迁完了）。"""
    _mk(tmp_path, "papers.db", 100)
    _mk(tmp_path, "papers.db.pre-align-20260101-000000", 4096, age_days=3)
    _mk(tmp_path, "papers.db.pre-align-20260102-000000", 4096, age_days=1)

    # ⚖ keep=0 ⇒ `core.snapshots` 会抛 ValueError（回退网不许被清空）
    rep = _apply_retention(tmp_path / "papers.db", keep=0, enabled=True)
    assert "error" in rep, rep
    # ⇒ 库还在、快照还在（**什么都没删**）
    assert (tmp_path / "papers.db").exists()
    assert (tmp_path / "papers.db.pre-align-20260101-000000").exists()


def test_没有快照时也跑得过去(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 100)
    rep = _apply_retention(tmp_path / "papers.db", keep=2, enabled=True)
    assert rep.get("deleted") == [], rep


def test_两个脚本用的是同一份实现(tmp_path: Path) -> None:
    """⚖ 两处**必须**指向 `core/snapshots.py::apply_retention`（唯一一份）。

    ⚖ 抄一份必然漂 —— 本仓记过不止一次「同一个概念散在两处」的真实事故。
    ⚖ `rebuild_meta_fts` 的备份落在**库同目录**（`.bak-<时间戳>-<库名>`）
    ⇒ 它造的那份**同样是**快照 ⇒ 同样要被保留策略管。
    """
    import inspect
    from core.snapshots import apply_retention as core_impl
    for fn in (_apply_retention, _apply_retention_meta):
        src = inspect.getsource(fn)
        assert "core.snapshots import apply_retention" in src, src[:400]


def test_rebuild_meta_fts那份也按策略清(tmp_path: Path) -> None:
    """⚖ 另一个造快照的脚本，行为必须**一样**。"""
    _mk(tmp_path, "papers.db", 100)
    old = _mk(tmp_path, ".bak-20260101-000000-papers.db", 4096, age_days=3)
    _mk(tmp_path, ".bak-20260102-000000-papers.db", 4096, age_days=1)

    rep = _apply_retention_meta(tmp_path / "papers.db", keep=1, enabled=True)
    assert not old.exists(), "另一个脚本造的那份没被清 ⇒ 两处行为分家了"
    assert rep["deleted"], rep
