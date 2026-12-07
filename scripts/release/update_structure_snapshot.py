#!/usr/bin/env python3
"""把「**库的结构**」那一组数（fts 形状 / page_size / user_version / rowid 对齐率）记成**现状记录**。

## 为什么要有这个

⚖ 账本 §1.2.1 第 ③ 组曾经是**唯一没有守卫**的现状 ⇒ 它**会悄悄漂**
⇒ 而它恰好是「**真库有没有被迁过**」的**唯一证据**。

⚠⚠⚠ 实测（2026-10-21）：**同一个项目里有两份不同的库**
（真库在 926 GiB 那台机器上、**未迁**；服务器副本在共享 NFS 上、**已迁**）
⇒ ⇒ **把其中一份的数钉成「全局真相」会让另一台机器上的守卫永远红**
⇒ ⇒ 所以现状记录**按库分桶**（见 `scripts/release/structure_snapshot.py` 的模块说明）。

## 怎么做到不靠人记得

⚖ ① `CLAUDE.md` 里那一行是**权威**（`<!-- structure-snapshot: {...} -->`），
   账本 `docs/knowledge/ledger.md` 里那一行是**镜像**（逐字相同）。
⚖ ② 本脚本**幂等**：数没变就不动文件。
⚖ ③ `tests/app/backend/test_papers_library_structure_real_library.py`
   拿**它脚下那一份库**的实时值逐项核对 ⇒ 库被迁过 / 被重建过 ⇒ 守卫变红
   ⇒ **刷新用本脚本**。
⚖ ④ `tests/repo_hygiene/test_ledger_snapshot.py` 逐字比对镜像与权威
   ⇒ 账本那一行不许自己另立真相。

## 口径（与守卫**同一份**）

⚖ **同一个量只能有一个测量点** ⇒ 本脚本与守卫读的是**同一个**模块里的
**同一批函数**（`scripts/release/structure_snapshot.py`）⇒ 不会各算一份而分叉。
⚖ 那份模块里的判定**不调产品代码**（`db/fts_shape.py`）⇒ 尺子住在产品之外。

## 用法

.venv/bin/python scripts/release/update_structure_snapshot.py             # 刷新 CLAUDE.md + 账本镜像
.venv/bin/python scripts/release/update_structure_snapshot.py --print      # 只打印，不写
.venv/bin/python scripts/release/update_structure_snapshot.py --db <路径>   # 指定库（默认 memory_store/papers.db）
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.release.structure_snapshot import (  # noqa: E402
    FIELDS,
    SNAP_TAG,
    libraries,
    measure,
    read_snapshot,
    render_line,
    snapshot_key,
    snap_re,
)

CLAUDE = ROOT / "CLAUDE.md"
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"


def _default_db() -> Path:
    """真库路径（与守卫**同源**：走 `resource_root()`，⛔ 不是 `data_root()`）。

    ⚠ `data_root()` 读的是 `ASSISTANT_DATA_DIR`，而 conftest 把它指向了沙箱
    ⇒ 用它会量到**沙箱**里的空库。
    """
    from core.paths import resource_root
    return resource_root() / "memory_store" / "papers.db"


def _replace_line(text: str, line: str) -> str:
    new_text, n = snap_re().subn(lambda _m: line, text, count=1)
    if n != 1:
        raise SystemExit("⛔ 替换了 %d 行（要求恰好 1 行）⇒ 先把标记放好" % n)
    return new_text


def main() -> int:
    db = Path(sys.argv[sys.argv.index("--db") + 1]) if "--db" in sys.argv else _default_db()
    if not db.exists():
        print("⛔ 量不到真库（%s 不存在）" % db)
        return 1
    m = measure(db)
    key = snapshot_key(db)
    entry = {f: m[f] for f in FIELDS}

    if "--print" in sys.argv:
        print(render_line({key: entry}))
        print()
        for f in FIELDS:
            print("   %-16s %s" % (f, m[f]))
        print("   %-16s %s" % ("_key", key))
        return 0

    text = CLAUDE.read_text(encoding="utf-8")
    libs = libraries(read_snapshot(text))
    old = libs.get(key)
    if old == entry:
        # ⚖⚠⚠ **只比「这一个库的条目」不够**（2026-10-22 修的真 bug）：
        #   这一行是 **CLAUDE.md 与账本共用**的 ⇒ 两个文件**整行**可能不一样
        #   （实测：账本里只有服务器副本那一条，CLAUDE.md 里两条都有）
        #   ⇒ 而原实现只看「本库这条在不在」⇒ **发现不了** ⇒ 两个文件一直分叉
        #   ⇒ ⇒ 守卫 `test_D1b_账本镜像与权威逐字相同` 变红，而刷新器说「已是最新」。
        # ⇒ 所以这里**额外**要求：两个文件的那一行**逐字相同**。
        行 = {}
        for path in (CLAUDE, LEDGER):
            body = path.read_text(encoding="utf-8")
            hit = snap_re().search(body)
            行[path] = hit.group(1) if hit else None
        if len(set(行.values())) == 1 and 行[CLAUDE] is not None:
            print("✅ 这一份库的现状记录**已是最新**，且两个文件那一行**逐字相同** ⇒ 未动")
            return 0
        print("⚠ 这一份库的条目没变，但**两个文件那一行不一样** ⇒ 仍然重写（对齐）")

    libs[key] = entry
    line = render_line(libs)
    for path in (CLAUDE, LEDGER):
        body = path.read_text(encoding="utf-8")
        if not snap_re().search(body):
            raise SystemExit("⛔ %s 里找不到 `<!-- %s: {...} -->` 那一行"
                             % (path, SNAP_TAG))
        path.write_text(_replace_line(body, line), encoding="utf-8")
        print("✅ 已刷新 %s" % path.relative_to(ROOT))
    print("⚖ 记的是这一份库：%s" % key)
    for f in FIELDS:
        print("   %-16s %s" % (f, m[f]))
    print("   %-16s %s" % ("测于", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
