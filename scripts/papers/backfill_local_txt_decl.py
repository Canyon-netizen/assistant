#!/usr/bin/env python3
"""给**已有本地全文但没声明**的论文补上 `meta_json.local_txt`。

## 为什么需要它（2026-10-07 实测）

真库现状：

    磁盘 929 个 .txt · 声明认领 786 · **孤儿 143**

doctor 把孤儿分成三类并明确说了「93 篇别删」：
它们**论文行在库里、已切块**，只是 `local_txt` 没指回来 ——
所以那 93 个 `.txt` 是各自论文**唯一在库的原文**，删了就再也复现不了。

根因写在 `db/arxiv_source.py:390` 的注释里（标注为「没做」）：
`ingest_arxiv` 从来不记 `local_txt`，因为 `fetch_fulltexts()` 只回**正文文本**
不回**路径**。于是抓取下到磁盘的全文，没有任何论文行认领它。

⚠ 这不是新 bug，是**已知未做**。而它现在的代价是：
`_source_health` 报「尚无本地源 17912」，比实际的 18698-15207 更难看；
孤儿检查每天报 93 篇「别删」，而其中大部分本可以靠一条声明消掉。

## 做了什么 / 没做什么

**做**：给能**唯一**对上的论文补 `local_txt`（只补，没有歧义就不碰）。
**不做**：
  · 不删任何文件（删哪些是另一件事，doctor 已经列清楚了）；
  · 不动已经有 `local_txt` 的论文（784 篇原样保留）；
  · 不猜命名规则 —— 只用「文件已存在 + 库里有同 base id 的论文行」这两个
    **可验证**的条件，不用 `_safe_local_name` 的逆运算
    （含斜杠的 id 会加 sha1 后缀，逆运算不可靠）。

用法::

    python3 scripts/papers/backfill_local_txt_decl.py --dry-run     # 只报告（默认）
    python3 scripts/papers/backfill_local_txt_decl.py --apply        # 真写（自动备份）
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.paths import data_path  # noqa: E402


def _base_id(pid: str) -> str:
    """去掉 arXiv 版本后缀：`2601.16399v6` → `2601.16399`。

    ⚠ 这**不是**反向命名规则，只是 id 的版本号。库里 arxiv 的 id
    3485/3485 全带 `vN`（实测），而磁盘文件名不带 ⇒ 不去后缀就永远对不上。
    """
    return re.sub(r"v\d+$", "", pid or "")


def scan(db: Path, papers_dir: Path) -> Dict[str, Any]:
    """找出「磁盘有全文、库里有论文行、但没声明」的论文。"""
    out: Dict[str, Any] = {"db": str(db), "candidates": [],
                           "skipped_ambiguous": [], "papers_total": 0,
                           "already_declared": 0, "no_file": 0}
    if not db.is_file():
        out["error"] = "库不存在：%s" % db
        return out

    files = {os.path.basename(f): os.path.join(str(papers_dir), f)
             for f in glob.glob(os.path.join(str(papers_dir), "*.txt"))}
    stems: Dict[str, List[str]] = {}
    for name in files:
        stems.setdefault(os.path.splitext(name)[0], []).append(name)
    # ⚠⚠ **版本冲突**：磁盘上可能同时躺着同一篇的多个版本
    #   （`2601.00322.txt` 与 `2601.00322v2.txt`），而它们是**不同的 stem**
    #   ⇒ 按 stem 分组**看不出**这是歧义。
    #
    #   实测（判据 B2 抓到的）：id `2601.00322v1` 因此被静默配到了 v1 的文件，
    #   而v2 那份在旁边没人提示。而这不是「分不清两个候选」那么轻：
    #   **拿旧版当新版原文**，之后「全文视图」给的就是错的内容，
    #   没有任何东西会说它错。
    #
    #   ⇒ 所以按**去版本后的 base** 再分组一次。base 相同但版本不同的
    #     文件有两个以上 ⇒ 记成歧义，**不猜**。
    by_base: Dict[str, List[str]] = {}
    for stem, names in stems.items():
        by_base.setdefault(_base_id(stem), []).extend(names)

    conn = sqlite3.connect(str(db))
    try:
        for pid, raw in conn.execute(
                "SELECT id, meta_json FROM papers WHERE source='arxiv'"):
            out["papers_total"] += 1
            try:
                meta = json.loads(raw or "{}")
            except (TypeError, ValueError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if meta.get("local_txt"):
                out["already_declared"] += 1
                continue

            base = _base_id(pid)
            # ⚠ 先看**同一篇论文**的所有版本（`by_base`），再看精确 stem。
            #   顺序不能反：只按 stem 看会漏掉版本冲突（判据 B2 的原 bug）。
            hit = by_base.get(base) or stems.get(base) or stems.get(pid) or []
            uniq = sorted(set(hit))
            if not uniq:
                out["no_file"] += 1
                continue
            if len(uniq) > 1:
                # ⚠ 同一篇有多个版本在磁盘上 ⇒ **不猜**，如实记下让人判断。
                #   猜错的后果是「拿旧版当新版原文」，且没有任何东西会报它。
                out["skipped_ambiguous"].append({"id": pid, "files": uniq})
                continue
            out["candidates"].append({"id": pid, "path": files[uniq[0]]})
    finally:
        conn.close()
    return out


def apply(db: Path, candidates: List[Dict[str, str]],
          backup: Path, _connect=None) -> Dict[str, Any]:
    """写声明。**先备份**，且只在文件真的存在时才写。

    ⚠ `_connect` 是一个**可注入的建连函数**，只为让「中途失败不留半写」
    可被测试。理由：`sqlite3.Connection.execute` 是**只读属性**，
    monkeypatch 打不上去（实测 `AttributeError: read-only`），
    而 `set_authorizer` 的事件又被 sqlite 按 `(action, arg2)` **去重合并**
    （实测整个 apply 只触发 1 个事件）⇒ 数不出「第 N 条语句」。
    ⇒ 既然打桩打不进去，就**把它变成参数**：比任何间接手法都可靠。
    """
    res = {"written": 0, "skipped_missing": 0, "errors": []}
    # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
    #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
    from db.backup import safe_backup
    if safe_backup(db, backup) is None:
        res["errors"].append("备份不可用 ⇒ 已中止（没有安全网就不许改库）")
        return res
    conn = (_connect or sqlite3.connect)(str(db))
    try:
        conn.execute("BEGIN")
        for c in candidates:
            if not os.path.isfile(c["path"]):
                res["skipped_missing"] += 1
                continue
            row = conn.execute("SELECT meta_json FROM papers WHERE id=?",
                               (c["id"],)).fetchone()
            if row is None:
                res["skipped_missing"] += 1
                continue
            try:
                meta = json.loads(row[0] or "{}")
            except (TypeError, ValueError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if meta.get("local_txt"):
                continue
            meta["local_txt"] = c["path"]
            meta["local_txt_backfilled"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                         (json.dumps(meta, ensure_ascii=False), c["id"]))
            res["written"] += 1
        conn.commit()
    except Exception as e:                    # noqa: BLE001
        conn.rollback()
        # ⚠⚠ 回滚之后**必须把计数归零**（判据 B6c 抓到的真 bug）。
        #
        # 否则会发生这一件最坏的事：**库是干净的，报告却在说谎** ——
        # 回滚意味着一条都没写进去，而 `written` 仍留着回滚前的计数，
        # 于是「已写 N 篇」。谁照着它去核对，都会以为写成功了。
        #
        # ⚠ 这与「入库成功 ≠ 能被检索到」同族：
        #   **报告说成功 ≠ 库真的变了**。计数与事实必须一起回滚。
        res["written"] = 0
        res["skipped_missing"] = 0
        res["errors"].append("%s: %s" % (type(e).__name__, e))
        res["rolled_back"] = True
    finally:
        conn.close()
    res["backup"] = str(backup)
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(data_path("papers.db")))
    ap.add_argument("--papers-dir", default=str(data_path("papers")))
    ap.add_argument("--apply", action="store_true", help="真写（默认只报告）")
    ap.add_argument("--dry-run", action="store_true",
                    help="显式声明只报告（默认行为，留着是为了让文档里的 "
                         "命令能照抄）")
    ap.add_argument("--backup", default=None)
    args = ap.parse_args()

    db, papers_dir = Path(args.db), Path(args.papers_dir)
    rep = scan(db, papers_dir)
    if "error" in rep:
        print("✗ %s" % rep["error"], file=sys.stderr)
        return 2

    print("库：%s" % db)
    print("  arxiv 论文 %d · 已声明 %d · 磁盘无对应文件 %d"
          % (rep["papers_total"], rep["already_declared"], rep["no_file"]))
    print("  可补声明 %d 篇 · 歧义跳过 %d 篇"
          % (len(rep["candidates"]), len(rep["skipped_ambiguous"])))

    for c in rep["candidates"][:10]:
        print("    %-18s → %s" % (c["id"], os.path.basename(c["path"])))
    if len(rep["candidates"]) > 10:
        print("    …还有 %d 篇" % (len(rep["candidates"]) - 10))

    if not args.apply:
        print("\n（这是 dry-run。加 --apply 真写。）")
        return 0

    backup = Path(args.backup) if args.backup else \
        Path(".runtime") / ("papers_before_localtxt_%s.db"
                            % time.strftime("%Y%m%d_%H%M%S"))
    backup.parent.mkdir(parents=True, exist_ok=True)
    res = apply(db, rep["candidates"], backup)
    if res.get("rolled_back"):
        # ⚠ 回滚时**必须**说清「一条都没进去」，不能只打「已写 0 篇」——
        #   那读起来像「本来就没有候选」，而事实是「尝试过、失败了、全撤了」。
        print("\n⚠⚠ 中途失败，已**整体回滚** —— 库里一条都没改"
              "（备份：%s）" % res["backup"])
    else:
        print("\n已写 %d 篇 · 跳过(文件不在/论文行不在) %d"
              % (res["written"], res["skipped_missing"]))
    print("备份：%s" % res["backup"])
    for e in res["errors"]:
        print("✗ %s" % e, file=sys.stderr)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())