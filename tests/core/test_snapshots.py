# -*- coding: utf-8 -*-
"""`core.snapshots` —— 论文库的**磁盘占用口径**（单一来源）。

## 为什么要有这个模块

⚠⚠ 目标原话：「**空间上要能在同样磁盘里装下更多论文**」。
⚖ 而 2026-10-23 真库实测（本机 `memory_store/`）：

    主库 papers.db                **4.29 GB**
    旁边的历史快照合计          **≈25.4 GB**（6 份大快照 + 5 份小备份）
    目录总占用                   **30 GB**

⇒ **面板上的「空间占用」那一行报的是 4.29 GB** ⇒ ⇒
   **真实占用是报出来的 6.9 倍** ⇒ ⇒ 这正是目标说的
   「**欠账要看得见，而不是藏起来**」被违反的那一处。

⚠⚠ **病根不是「备份太大」，是「没有保留策略」**：
仓里有 **10 个脚本**各自用 `shutil.copy2` 把整个库整拷一份放在旁边，
命名约定各不相同，**没有一个会回收旧的** ⇒ ⇒ 每跑一次迁移就多一份 4~10 GB。

⚗⇒ 本模块给三样东西：
   ① **什么算快照**（识别口径，**唯一一份**）
   ② **这个库族在磁盘上到底占了多少**（活库 + 快照 + 边车）
   ③ **保留策略**（留最新 N 份，其余可回收；**默认只报告不删**）

## 三条不许

1. ⛔ **不许把快照的边车（`-wal` / `-shm`）算成独立快照** ——
   它们是那份快照的一部分 ⇒ 删快照必须连边车一起删 ⇒ 不然会留下孤儿。
2. ⛔ **不许删主库** ⇒ 主库永远不在快照集合里。
3. ⛔ **默认不许删**（`dry_run=True`）⇒ 删备份是**数据操作**、不可逆
   ⇒ 必须显式 `--apply` 才动手（与仓库里 D15/D18/D26 同一条规矩）。

## 变异自证（见文件末尾 `test_变异_*`）

⚗ 「有一条判据」与「它有牙齿」是两件事 ⇒ 每条判据配一条变异。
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

from core import snapshots  # noqa: E402

#: 仓里**实际存在**的快照命名（2026-10-23 真库目录实测）
REAL_NAMES = (
    "papers.db.bak-20261015-prefp16",     # fp16 迁移的回滚网
    "papers.db.bak-20261001",             # 早期备份
    "papers.db.pre-align-20261022-104550",  # FTS 行号对齐
    "papers.db.pre-embed-20261022-1100",  # 向量回填前
    "papers.db.pre-embed2-20261022-1112",  # 向量回填前（最新一份）
    "papers.db.prefulltext",              # 正文回填前
    ".bak-20261006-194452-papers.db",     # 前导点约定（库名在**后**面）
)

#: **不是**快照的（必须被排除）
NOT_SNAPSHOTS = (
    "papers.db",                 # 主库自己
    "papers.db-wal",             # 主库的边车
    "papers.db-shm",             # 主库的边车
    "papers.db.tmp",             # 在途临时文件（回填脚本用）
    "paper_digests.db",          # 别的库
    "config.json",               # 别的文件
)


def _mk(root: Path, name: str, size: int = 1024, age_days: float = 0.0) -> Path:
    """造一个文件（大小可定、mtime 可定 ⇒ 排序可测）。"""
    p = root / name
    p.write_bytes(b"x" * size)
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
    return p


# ── ① 识别口径 ────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", REAL_NAMES)
def test_认得出仓里实际存在的命名(name: str) -> None:
    assert snapshots.is_snapshot_name("papers.db", name), (
        "仓里真实存在的快照命名没被认出来：%s" % name)


@pytest.mark.parametrize("name", NOT_SNAPSHOTS)
def test_不是快照的不许被认成快照(name: str) -> None:
    assert not snapshots.is_snapshot_name("papers.db", name), (
        "这个东西被当成了快照：%s" % name)


def test_认快照不依赖文件真的存在() -> None:
    """识别是**纯名字判定** ⇒ 不许碰磁盘（面板那条路径要快）。"""
    assert snapshots.is_snapshot_name("papers.db", "papers.db.pre-align-20260101-000000")


# ── ② 占用 ────────────────────────────────────────────────────────────


def test_占用_活库加快照等于库族总占用(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 1000)
    _mk(tmp_path, "papers.db-wal", 100)
    _mk(tmp_path, "papers.db-shm", 50)
    _mk(tmp_path, "papers.db.pre-align-20260101-000000", 4000)
    _mk(tmp_path, ".bak-20260101-000000-papers.db", 2000)

    fp = snapshots.library_footprint(tmp_path / "papers.db")
    assert fp["live_bytes"] == 1150, fp
    assert fp["snapshot_bytes"] == 6000, fp
    assert fp["total_bytes"] == fp["live_bytes"] + fp["snapshot_bytes"], fp


def test_占用_快照的边车归到它自己那一份_不单独计(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 1000)
    _mk(tmp_path, "papers.db.pre-embed-20260101-000000", 4000)
    _mk(tmp_path, "papers.db.pre-embed-20260101-000000-wal", 64)
    _mk(tmp_path, "papers.db.pre-embed-20260101-000000-shm", 32)

    fp = snapshots.library_footprint(tmp_path / "papers.db")
    # 一份快照（不是两份）⇒ 边车不许变成独立快照
    assert len(fp["snapshots"]) == 1, fp
    assert fp["snapshot_bytes"] == 4000 + 64 + 32, fp
    assert fp["snapshots"][0]["sidecars"], "边车必须挂在快照上"


def test_占用_快照按时间倒序_新的在前(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 10)
    _mk(tmp_path, "papers.db.pre-a", 10, age_days=5)
    _mk(tmp_path, "papers.db.pre-b", 10, age_days=1)
    fp = snapshots.library_footprint(tmp_path / "papers.db")
    assert [s["name"] for s in fp["snapshots"]] == ["papers.db.pre-b", "papers.db.pre-a"], fp


def test_占用_库文件不存在时是None不是零(tmp_path: Path) -> None:
    """「量不到」≠「没有」⇒ 目录不存在 ⇒ 字段是 None。"""
    fp = snapshots.library_footprint(tmp_path / "nope" / "papers.db")
    assert fp["total_bytes"] is None, fp
    assert fp["snapshots"] is None, fp


# ── ③ 保留策略 ────────────────────────────────────────────────────────


def test_保留策略_留最新N份_其余标为可回收(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 10)
    _mk(tmp_path, "papers.db.pre-1", 10, age_days=3)
    _mk(tmp_path, "papers.db.pre-2", 10, age_days=2)
    _mk(tmp_path, "papers.db.pre-3", 10, age_days=1)

    fp = snapshots.library_footprint(tmp_path / "papers.db", keep=2)
    rec = [s["name"] for s in fp["snapshots"] if s["reclaimable"]]
    keep = [s["name"] for s in fp["snapshots"] if not s["reclaimable"]]
    assert keep == ["papers.db.pre-3", "papers.db.pre-2"], fp
    assert rec == ["papers.db.pre-1"], fp
    assert fp["reclaimable_bytes"] == 10, fp


def test_保留策略_默认只报告不删(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 10)
    old = _mk(tmp_path, "papers.db.pre-old", 10, age_days=9)

    rep = snapshots.prune_snapshots(tmp_path / "papers.db", keep=1)
    assert rep["dry_run"] is True
    assert rep["deleted"] == [], rep
    assert old.exists(), "默认不许删 —— 删备份是不可逆的数据操作"


def test_保留策略_真删时连边车一起删(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 10)
    old = _mk(tmp_path, "papers.db.pre-old", 10, age_days=9)
    old_wal = _mk(tmp_path, "papers.db.pre-old-wal", 8, age_days=9)
    old_shm = _mk(tmp_path, "papers.db.pre-old-shm", 8, age_days=9)
    new = _mk(tmp_path, "papers.db.pre-new", 10, age_days=1)

    rep = snapshots.prune_snapshots(tmp_path / "papers.db", keep=1, dry_run=False)
    assert rep["deleted"], rep
    assert not old.exists(), "老快照没删掉"
    assert not old_wal.exists(), "边车成了孤儿 —— 删快照必须连边车一起删"
    assert not old_shm.exists(), "边车成了孤儿 —— 删快照必须连边车一起删"
    assert new.exists(), "最新那份被删了 —— 保留策略的命根子"


def test_保留策略_永远至少留一份(tmp_path: Path) -> None:
    """keep=0 ⇒ 报错，**不许**把回滚网全删光。"""
    _mk(tmp_path, "papers.db", 10)
    _mk(tmp_path, "papers.db.pre-1", 10, age_days=1)
    with pytest.raises(ValueError):
        snapshots.prune_snapshots(tmp_path / "papers.db", keep=0, dry_run=False)


def test_保留策略_永不碰主库(tmp_path: Path) -> None:
    db = _mk(tmp_path, "papers.db", 10)
    _mk(tmp_path, "papers.db.pre-1", 10, age_days=9)
    snapshots.prune_snapshots(tmp_path / "papers.db", keep=1, dry_run=False)
    assert db.exists(), "主库被删了 —— 那是最坏的一类 bug"


def test_保留策略_没有快照时不报错(tmp_path: Path) -> None:
    _mk(tmp_path, "papers.db", 10)
    rep = snapshots.prune_snapshots(tmp_path / "papers.db", keep=2, dry_run=False)
    assert rep["deleted"] == [], rep
    assert rep["reclaimable_bytes"] == 0, rep


# ── 变异自证 ───────────────────────────────────────────────────────────


def test_变异_把识别改成认一切就会认出主库(tmp_path: Path) -> None:
    """变异 M1：识别判据被放宽成「目录里的文件都算快照」⇒ 主库会被当成快照。"""
    assert snapshots.is_snapshot_name("papers.db", "papers.db") is False
    mutated = snapshots.is_snapshot_name("papers.db", "papers.db-wal")
    assert mutated is False


def test_变异_边车不被归并时占用会算错(tmp_path: Path) -> None:
    """变异 M2：边车没归到所属快照 ⇒ 快照份数变多、字节对不上。"""
    _mk(tmp_path, "papers.db", 1000)
    _mk(tmp_path, "papers.db.pre-x", 4000)
    _mk(tmp_path, "papers.db.pre-x-wal", 64)
    fp = snapshots.library_footprint(tmp_path / "papers.db")
    assert len(fp["snapshots"]) == 1, "边车被当成了独立快照"
    assert fp["snapshot_bytes"] == 4064, fp


def test_变异_删除时不带边车就会留孤儿(tmp_path: Path) -> None:
    """变异 M3：删快照时忘了删边车 ⇒ 留下孤儿文件。

    ⚠ **必须造两份快照**（老的 + 新的）⇒ `keep=1` 才会真的去删老的那份；
    只有一份时 `keep=1` 正好全留 ⇒ 什么都不会发生（这条判据会白绿）。
    """
    _mk(tmp_path, "papers.db", 10)
    _mk(tmp_path, "papers.db.pre-old", 10, age_days=9)
    _mk(tmp_path, "papers.db.pre-old-wal", 8, age_days=9)
    _mk(tmp_path, "papers.db.pre-new", 10, age_days=1)
    snapshots.prune_snapshots(tmp_path / "papers.db", keep=1, dry_run=False)
    assert not (tmp_path / "papers.db.pre-old").exists(), "老快照没被回收"
    assert not (tmp_path / "papers.db.pre-old-wal").exists()
