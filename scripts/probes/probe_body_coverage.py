# -*- coding: utf-8 -*-
"""「正文残缺」这一维的真实缺口 —— 一次运行、一份 JSON、谁都能复算。

## 为什么要有这个探针

⚖⚠⚖ **「正文残缺」是目标点名要看得见的那一格**
（"这库里还有什么问题（引用未核实、正文残缺、向量缺口、空间占用）"），
⚖⚠⚖ 但**这个数此前没有一份权威收据** ⇒ ⇒ 散落在**好几处**、互相矛盾：

| 出现在哪 | 写的数 | 什么时候量的 |
|---|---|---|
| `core/research_rank.py::BODY_FULLTEXT_MIN_CHUNKS` 的注释 | 1~3 块共 **2,999** 篇 | 2026-10-21 |
| `app/backend/library.py::_body_grade_counts` 的注释 | 读了正文 **15,963** / 只有摘要 **2,999** | 2026-10-21 |
| 账本 §1.2 | 「≤1 块的论文」**12.0%**（**副本**，不是真库） | 2026-10-22 |

⚖⚠ **而真库现在的数是另一个** —— 正文回填一直在跑
（块数从 1,091,555 涨到 **1,188,047**）⇒ ⇒ 那几处**已经过期**
⇒ ⇒ 「同一个口径几个数」⇒ ⇒ 用户看到哪一个取决于他翻到哪一页。

⇒ ⇒ 本探针把这件事变成**一次运行、一份 JSON** ⇒ ⇒
谁想引用这个数，跑一遍就有 ⇒ ⇒ 不用互相抄。

⚖ **2026-10-23 真库实测**（本探针 · `immutable=1` 快照）：
**读了正文 17,575 · 只有摘要 1,387 · 一块没有 0**
⇒ 其中 **arxiv 900 篇** · cvf 279 · pmlr 126 · acl 80
⇒ 且「只有摘要」的 1,387 篇里**只有 2 篇**本地已有全文文件
⇒ ⇒ **1,385 篇的正文得先下载**（那是「工作量」与「缺口」的分界）。

## ⚖⚖⚖ 两格欠账的**交叉**（产品只报各自总量，**这一格没人报**）

| 正文档 × 向量档 | ok | partial | none |
|---|---:|---:|---:|
| **读了正文**（≥4 块） | 5,379 | 10,586 | **1,610** |
| **只有摘要**（1~3 块） | **1,387** | 0 | 0 |

⇒⇒ **「欠账」的真身是互不重叠的两批**：
· **1,387 篇**：只有摘要，**向量齐全**（摘要卡有向量）⇒ ⇒ **缺的是正文**
· **1,610 篇**：正文齐全，**一条向量都没有** ⇒ ⇒ **完全召不回** ⇒ ⇒ **缺的是向量**

⚖⚠⚠⚠ **这两批加起来，就是目标那句**
「每篇入库的论文都要有完整正文、有可检索的向量」**现在的缺口**
⇒ ⇒ 而**毛缺口 206,736 块 / 12,196 篇**是个**更大的数**，但它里面
**125,368 块落在参考文献小节、按策略永不补** ⇒ ⇒ **那不是欠账**
⇒ ⇒ ⇒ **引用「还缺向量」时必须说清是哪个数**（绝对 / 毛 / 策略 / 真欠账）。

⚖⚠⚠⚠ **顺序依赖**（这一条决定「先做哪件事」）：
`1,610` 篇「无向量」的论文，其块的 `chunks.id` 全部落在
**向量回填的截止点之后** ⇒ ⇒ **它们是正文回填新造出来的块**
⇒ ⇒ **正文回填每补一批，向量缺口就扩大一批**
⇒ ⇒ ⇒ **先补正文、再补向量**（反了就是白跑一轮）。
⚖⚠⚠⚠ **这个依赖此前没有写下来** —— 它不在任何一份账里。

⚠⚠ **这些数会随回填漂** ⇒ ⇒ **引用前重跑本探针**，⛔ 别抄任何一行里的数。

## 口径（⛔ 不许自己定）

⚖ 档位判定走 `core.research_rank.body_grade_of`（**唯一一份**），
阈值 `BODY_FULLTEXT_MIN_CHUNKS` 也从那里拿 ⇒ ⇒
探针**不复制**任何阈值 ⇒ ⇒ 阈值改了探针自动跟着变
（判据 `tests/scripts/test_probe_body_coverage.py` 里有
「探针真的在调那一份」的自证用例：monkeypatch 掉那个函数，
探针的输出必须跟着变）。

⚖ **证据档**（`meta_json.chunk_basis`）是**另一个口径** ——
它记的是**入库那一刻的抽取来源** ⇒ ⇒
本探针把两者**并排**给出，⛔ **不合并** ⇒ ⇒
「只有摘要」这件事有两种互不替代的说法，混起来就是假话。

⚖⚠ 「未标档」也**不等于**「缺正文」—— 实测 768 篇未标档里
**只有 2 篇**是摘要级 ⇒ ⇒ 其余 766 篇**是有正文的**（老数据没记证据档）
⇒ ⇒ 把「未标档」当成「待补」会把 766 篇正文齐全的论文算成欠账。

## 用法

    .venv/bin/python scripts/probes/probe_body_coverage.py --db memory_store/papers.db \
        --json-out .runtime/body_coverage_20261023.json

⚖ `--local-dir` 指向本地全文目录（`memory_store/papers`）时，
多报一格「**摘要级的论文里，本地已有全文文件的几篇**」——
用来回答「这批论文的正文是不是其实已经在硬盘上了」。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# ⚖⚖ **唯一一份**档位判定与阈值（不许在这里重写）
from core.research_rank import (  # noqa: E402
    BODY_FULLTEXT_MIN_CHUNKS,
    body_grade_of,
)

# ⚖⚖⚖ **向量档位也是唯一一份** —— `app/backend/library.py::_vector_state_of`
#   （卡片徽章与欠账面板共用同一判定）⇒ ⇒ 探针**不许**自己写第二份。
#   ⚖⚠ 它是**纯函数**（`n_chunks`, `n_vec` ⇒ 状态），import 代价 0.21 s ⇒ 可接受。
from app.backend.library import _vector_state_of  # noqa: E402

#: 证据档的取值（`meta_json.chunk_basis`）；`unmarked` = 记不上 ⇒ 单列。
BASIS_FULLTEXT = "fulltext"
BASIS_API = "api"
BASIS_UNMARKED = "unmarked"

#: 本地全文目录里，**小于**这个字节数的文件按「残骸」算（照抄产品那把尺子）
_TXT_STUB_MIN_CHARS = 200


def _prefix_of(paper_id: str) -> str:
    """`acl:2026.acl-long.1` ⇒ `acl`；没有前缀的 ⇒ `(no-prefix)`。"""
    if ":" in paper_id:
        return paper_id.split(":", 1)[0]
    return "(no-prefix)"


def _basis_of(meta_json: Optional[str]) -> str:
    """证据档（`meta_json.chunk_basis`）—— 坏 JSON **不许**把整次量崩掉。

    ⚖ 真库里有 `meta_json` 不是合法 JSON 的行（`db/arxiv_pull.py` 那条
    腿的实测）⇒ ⇒ 裸 `json_extract` 会直接报错（不是返回 NULL）。
    """
    if not meta_json:
        return BASIS_UNMARKED
    try:
        d = json.loads(meta_json)
    except (ValueError, TypeError):
        return BASIS_UNMARKED
    if not isinstance(d, dict):
        return BASIS_UNMARKED
    b = d.get("chunk_basis")
    if b == BASIS_FULLTEXT:
        return BASIS_FULLTEXT
    if b == BASIS_API:
        return BASIS_API
    return BASIS_UNMARKED


def connect(db_path: str, immutable: bool = False) -> sqlite3.Connection:
    """**只读**连接。

    ⚖⚠ 本机实测：`mode=ro` 会报 `unable to open database file`
    （真库带着 WAL 痕迹）⇒ ⇒ `immutable=1` 才连得上
    ⇒ ⇒ 代价是读到的是**静止快照**（回填在跑时可能差几篇）
    ⇒ ⇒ **收据里必须记 `immutable` 这个 flag** ⇒ ⇒ 引用的人知道口径。
    """
    if immutable:
        uri = "file:%s?mode=ro&immutable=1" % os.path.abspath(db_path)
    else:
        uri = "file:%s?mode=ro" % os.path.abspath(db_path)
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def collect(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """把「每篇论文」摊平成一行行（id · 证据档 · 块数）。"""
    # ⚖⚠ `source` 列**可能不存在**（老库的 schema 早于它）⇒ ⇒ 先探一次
    #   ⇒ 缺列时记 "(no-column)"，⛔ 不让整次量崩掉。
    have_source = any(
        r[1] == "source" for r in conn.execute("PRAGMA table_info(papers)")
    )
    sql = ("SELECT p.id AS id, p.meta_json AS meta_json, "
           "       (SELECT COUNT(*) FROM chunks c WHERE c.paper_id = p.id) AS n_chunks"
           + (", p.source AS source" if have_source else "")
           + " FROM papers p ORDER BY p.id")
    # ⚖⚠ `embeddings` 表**可能不存在**（老库）⇒ ⇒ 量不到 ⇒ 记 None
    #   ⇒ ⛔ **不许**折成 0（「量不到」≠「没有向量」，同一把尺子也是这么说的）。
    have_emb = any(
        r[0] == "embeddings" for r in
        conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    )
    if have_emb:
        # ⚖⚖ **与 `debts()` 那条 SQL 同形**（产品那把尺子）⇒ ⇒ 不另立真相
        sql = ("SELECT p.id AS id, p.meta_json AS meta_json,"
               "       COALESCE(a.n_c, 0) AS n_chunks,"
               "       COALESCE(a.n_v, 0) AS n_vec"
               + (", p.source AS source" if have_source else "")
               + " FROM papers p LEFT JOIN ("
               "  SELECT c.paper_id, COUNT(*) AS n_c, COUNT(e.chunk_id) AS n_v"
               "  FROM chunks c LEFT JOIN embeddings e ON e.chunk_id = c.id"
               "  GROUP BY c.paper_id) a ON a.paper_id = p.id"
               " ORDER BY p.id")
    else:
        sql = ("SELECT p.id AS id, p.meta_json AS meta_json,"
               "       COALESCE(a.n_c, 0) AS n_chunks, NULL AS n_vec"
               + (", p.source AS source" if have_source else "")
               + " FROM papers p LEFT JOIN ("
               "  SELECT c.paper_id, COUNT(*) AS n_c FROM chunks c"
               "  GROUP BY c.paper_id) a ON a.paper_id = p.id"
               " ORDER BY p.id")
    rows = conn.execute(sql).fetchall()
    return [
        {
            "id": r["id"],
            "basis": _basis_of(r["meta_json"]),
            "n_chunks": int(r["n_chunks"] or 0),
            "n_vec": (int(r["n_vec"] or 0) if have_emb else None),
            "source": (r["source"] if have_source else "(no-column)"),
        }
        for r in rows
    ]


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把摊平的行汇总成收据。

    ⚖ 档位判定**只调** `body_grade_of`（唯一一份）⇒ 阈值不漂。
    """
    grades: Dict[str, int] = {}
    basis: Dict[str, int] = {}
    by_prefix: Dict[str, Dict[str, int]] = {}
    by_source: Dict[str, Dict[str, int]] = {}
    source_prefix: Dict[str, Dict[str, int]] = {}
    total_chunks = 0
    for r in rows:
        g = body_grade_of(r["n_chunks"])
        grades[g] = grades.get(g, 0) + 1
        b = r["basis"]
        basis[b] = basis.get(b, 0) + 1
        total_chunks += r["n_chunks"]
        pf = _prefix_of(r["id"])
        slot = by_prefix.setdefault(
            pf, {"papers": 0, "none": 0, "abstract_only": 0, "body": 0}
        )
        slot["papers"] += 1
        slot[g] = slot.get(g, 0) + 1
        # ⚖⚖ **另一条腿按 `source` 选篇**（`scripts/papers/backfill_fulltext.py`
        #   的 `_NEED_FULLTEXT` = `p.source='arxiv'` + `chunk_basis='api'`）
        #   ⇒ ⇒ 探针**必须**也按 `source` 出一份，否则「前缀」与「source」
        #   就是**同一个问题的两张脸**（本项目记过不止一次这种事故）。
        src = str(r.get("source") or "(null)")
        sslot = by_source.setdefault(
            src, {"papers": 0, "none": 0, "abstract_only": 0, "body": 0}
        )
        sslot["papers"] += 1
        sslot[g] = sslot.get(g, 0) + 1
        cross = source_prefix.setdefault(src, {})
        cross[pf] = cross.get(pf, 0) + 1

    # ⚖⚖⚖ **向量侧**（第二格欠账）—— 口径**复用产品那把尺子**
    #   （`app/backend/library.py::debts()` 的 `vector_gap`）
    #   ⇒ ⇒ `none` 档 = 「一条向量都没有」= 完全召不回
    #   ⇒ ⇒ `partial` 档 = 只召不回一部分
    #   ⇒ ⇒ 而**毛缺口**里有一大块落在参考文献小节、**按策略永不补**
    #   ⇒ ⇒ 那是**不是欠账** ⇒ ⇒ 本探针只报**毛缺口 + 分档**，
    #   ⚖⚠ 「按策略不补」那部分**不在这儿重算**（精判在 `core.sections`，
    #   而产品那把尺子已经把它分成 `fillable`/`unfillable` 两档 ⇒ ⇒
    #   ⇒ **别在这里另立一份**）
    vec_states: Optional[Dict[str, int]] = None
    vec_gap_blocks: Optional[int] = None
    vec_gap_papers: Optional[int] = None
    cross_grade_vec: Dict[str, Dict[str, int]] = {}
    if rows and rows[0].get("n_vec") is not None:
        vec_states = {}
        for r in rows:
            st = _vector_state_of(r["n_chunks"], r["n_vec"])
            vec_states[st] = vec_states.get(st, 0) + 1
            g = body_grade_of(r["n_chunks"])
            # ⚖ 形状**固定**：四个向量档恒在（没出现就是 0）⇒ ⇒
            #   输出好读、判据好写（不必判「键在不在」）
            slot = cross_grade_vec.setdefault(
                g, {"ok": 0, "partial": 0, "none": 0, "empty": 0})
            slot[st] = slot.get(st, 0) + 1
        vec_gap_blocks = sum(
            max(0, r["n_chunks"] - int(r["n_vec"] or 0)) for r in rows)
        vec_gap_papers = vec_states.get("partial", 0) + vec_states.get("none", 0)
    return {
        "totals": {"papers": len(rows), "chunks": total_chunks},
        "grades": grades,
        "basis": basis,
        "by_prefix": {k: by_prefix[k] for k in sorted(by_prefix)},
        "by_source": {k: by_source[k] for k in sorted(by_source)},
        "source_prefix": {k: source_prefix[k] for k in sorted(source_prefix)},
        "vector_states": vec_states,
        "vector_gap": (None if vec_states is None
                       else {"blocks": vec_gap_blocks, "papers": vec_gap_papers}),
        "cross_grade_vector": {k: cross_grade_vec[k] for k in sorted(cross_grade_vec)},
    }


def scan_local_dir(local_dir: Optional[str], rows: List[Dict[str, Any]],
                   stub_min_chars: int = _TXT_STUB_MIN_CHARS) -> Optional[Dict[str, Any]]:
    """本地全文目录：摘要级的论文里，有几篇**已经**有全文文件。

    ⚖ 这是「缺口」与「工作量」的分界：
    · 本地已有全文文件 ⇒ 补正文**不用下载** ⇒ 只需切块入库
    · 本地没有 ⇒ 得先下载 ⇒ ⇒ 那才是「网络 + 时间 + 写库」的成本
    """
    if not local_dir or not os.path.isdir(local_dir):
        return None
    abstract_ids = [
        r["id"] for r in rows if body_grade_of(r["n_chunks"]) == "abstract_only"
    ]
    have = 0
    stub = 0
    for pid in abstract_ids:
        p = os.path.join(local_dir, pid + ".txt")
        if not os.path.isfile(p):
            continue
        have += 1
        try:
            if os.path.getsize(p) < stub_min_chars:
                stub += 1
        except OSError:
            pass
    return {
        "dir": local_dir,
        "txt_files": sum(
            1 for f in os.listdir(local_dir) if f.endswith(".txt")
        ),
        "abstract_only": len(abstract_ids),
        "abstract_only_with_txt": have,
        "abstract_only_with_stub_txt": stub,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="量「正文残缺」这一维的真实缺口（只读）")
    ap.add_argument("--db", default=os.path.join(ROOT, "memory_store", "papers.db"),
                    help="论文库路径（默认本机真库）")
    ap.add_argument("--local-dir", default=os.path.join(ROOT, "memory_store", "papers"),
                    help="本地全文目录（空字符串 = 不扫）")
    ap.add_argument("--immutable", action="store_true",
                    help="只读快照模式（本机真库 mode=ro 连不上时用）")
    ap.add_argument("--json-out", default="",
                    help="把收据写成 JSON（.runtime/ 下不进 git）")
    args = ap.parse_args(argv)

    t0 = time.time()
    conn = connect(args.db, immutable=args.immutable)
    try:
        rows = collect(conn)
    finally:
        conn.close()
    out = summarize(rows)
    out["db"] = os.path.abspath(args.db)
    out["immutable"] = bool(args.immutable)
    out["body_grade_threshold"] = BODY_FULLTEXT_MIN_CHUNKS
    out["local_txt"] = scan_local_dir(args.local_dir or None, rows)
    out["elapsed_sec"] = round(time.time() - t0, 2)

    print("=== 正文覆盖（真库 · 只读实测） ===")
    print("库：%s%s" % (out["db"], "（immutable 快照）" if out["immutable"] else ""))
    print("论文 %d 篇 · 块 %d 个 · 档位阈值 ≥%d 块算读过正文"
          % (out["totals"]["papers"], out["totals"]["chunks"],
             out["body_grade_threshold"]))
    g = out["grades"]
    print("档位：读了正文 %d · 只有摘要 %d · 一块没有 %d"
          % (g.get("body", 0), g.get("abstract_only", 0), g.get("none", 0)))
    b = out["basis"]
    print("证据档：%s" % " · ".join(
        "%s %d" % (k, b[k]) for k in sorted(b)))
    print()
    print("%-14s%8s%10s%10s%8s%8s" % ("前缀", "篇数", "读过正文", "只有摘要", "api", "未标档"))
    for pf, s in out["by_prefix"].items():
        n_api = sum(1 for r in rows
                    if _prefix_of(r["id"]) == pf and r["basis"] == BASIS_API)
        n_un = sum(1 for r in rows
                   if _prefix_of(r["id"]) == pf and r["basis"] == BASIS_UNMARKED)
        print("%-14s%8d%10d%10d%8d%8d"
              % (pf, s["papers"], s["body"], s["abstract_only"], n_api, n_un))
    vs = out["vector_states"]
    print()
    if vs is None:
        print("向量侧：**量不到**（库里没有 embeddings 表）⇒ ⛔ 不是「没有向量」")
    else:
        print("向量档：ok %d · partial %d · none %d · empty %d"
              % (vs.get("ok", 0), vs.get("partial", 0),
                 vs.get("none", 0), vs.get("empty", 0)))
        vg = out["vector_gap"]
        print("毛缺口：**%s 块 / %s 篇**（⚠ 含按策略永不补的参考文献段 ⇒ 不是全部都是欠账）"
              % ("{:,}".format(vg["blocks"]), "{:,}".format(vg["papers"])))
        print()
        print("正文档 × 向量档（**交叉**：产品只报各自总量，这一格没人报）")
        print("%-14s%s" % ("", "  ".join("%-9s" % k for k in ("ok", "partial", "none", "empty"))))
        for g in ("body", "abstract_only", "none"):
            row = out["cross_grade_vector"].get(g, {})
            if not row:
                continue
            print("%-14s%s" % (g, "  ".join("%-9s" % row.get(k, 0)
                                            for k in ("ok", "partial", "none", "empty"))))
    lt = out["local_txt"]
    if lt:
        print()
        print("本地全文目录 %s：%d 个 .txt；**只有摘要**的 %d 篇里，本地已有全文文件 %d 篇"
              % (lt["dir"], lt["txt_files"], lt["abstract_only"],
                 lt["abstract_only_with_txt"]))
    print("\n耗时 %.1f s" % out["elapsed_sec"])

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=2, sort_keys=True)
        print("收据 → %s" % args.json_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
