#!/usr/bin/env python3
"""量「聊天腿的展示面里到底有多少**不可读**的块」—— 账本 `docs/knowledge/ledger.md` 的债 D13。

## 为什么要有这个（2026-10-21 一手代码证据）

⚖⚠ 目标里明写：「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
**不是**小节标题碎片、参考文献或公式区标记」。

⚖ 但现状是**那道闸只有面板腿有**：

| 腿 | 谁在把关 | 剔什么 |
|---|---|---|
| **面板腿**（`GET /api/papers?q=`） | `app/backend/library.py:1631/1792` 用 `core/chunk_quality.py::is_readable` | 空块 / 引文（**小节名 + 正文内容**两档）/ 短块 / 公式区标记 |
| **聊天腿**（`retrieve()` → 引用） | `indexer/search.py:30` **只 import 了** `looks_like_pure_citation` | **只剔纯引文块** |

⇒ 所以「短块 / 标题碎片 / 公式区标记」在聊天腿的展示面上**仍会出现**。
⚠⚠ **这个数至今没有量过** —— 本脚本就是量它的。

## 它量两件事（两件都要，因为它们会差很多）

① **块级**：返回的块按 `classify_chunk` 分四类（正文 / 引文 / 短块 / 公式）
   ⇒ 污染率。
② **展示面**：**用户真正看到的那几段**
   （聊天那条路的口径：每篇留分数最高的块、按第一次出现排序、截 `top_k`）
   ⇒ ⚠ 块级污染高 ≠ 用户看得到 ⇒ **两处都要报**。

## ⚠⚠ 它会诚实报告「哪条腿真的跑了」

向量腿要嵌入后端可达；**不可达时 `retrieve()` 会静默退化成纯 FTS**
⇒ 那正是本仓的一例假绿灯（「向量造出来了 ≠ 有人用它」）
⇒ ⇒ 本脚本**必须**把这件事说出来，否则那个百分比会被读成「全库的情况」。

## ⚠⚠⚠ 2026-10-21：**尺子换了一把**（D14 的实测更正）

⚖ 旧口径问的是「这个块**是不是公式区**」（`is_readable` ≡ `classify_chunk` == body）。
⚖⚠ **D14 实测证明那个问题问错了**（真库 1,091,555 块）：
  全库含 C0 控制字符的块 **87,049（7.97%）**；以 `\x00` 开头的 **407** 块里
  **401 块（98.5%）剥掉标记后是正常散文**（闭标记在**同一块**里）
  ⇒ 「这个块含公式区」**不等于**「用户看到的东西读不下去」。
⚖ 而产品现在**展示层已经剥了标记**（`app/backend/chat.py` 造来源载荷时剥）
  ⇒ ⇒ **尺子必须跟产品对齐**，否则探针报「math 5」而用户看到 5 段干净正文
  ⇒ ⇒ **这个数会被读错方向**（读成「还有 5 段不可读」，真相是「5 段公式区，
  但读得下去」）。
⚖⇒ 现在判据是：**用户看到的那段**（剥掉标记后）能不能被引用
  （`core.chunk_quality.py::is_unquotable`）——
  ⚖ 而 `classify_chunk` 的分布**仍然照报**（它是**事实**，不是判决）。

## ⚠⚠⚠ 2026-10-23（第四十三轮）：**量具自己修了三处**

⚖ 这一轮要把账本 **D34** 结清（「§6.11 那些数是**旧闸门**下测的 ⇒ 已作废 ⇒ 必须重测」）
⇒ ⇒ 本脚本是产出那份收据的探针 ⇒ ⇒ **量具坏了 ⇒ 收据就是假的**。

① **查询集收成唯一一份** ⇒ `scripts/probes/probe_queries.py`
   （⚠ 原来这里自带**另一套 6 条** ⇒ ⇒ 和 `probe_leg_quality` 那 15 条
   ⇒ ⇒ 三个探针的数字**分别**对应三批查询 ⇒ ⇒ 却都被当成一件事写进账本）
② **`semantic_status` 从「只记最后一条」改成累计**
   （⚠ 原来循环里每条查询**覆盖**上一次 ⇒ ⇒ 收据里那个
   `dropped_unreadable: 2` **只是最后一条**的数
   ⇒ ⇒ 读的人会当成 15 条的合计 ⇒ ⇒ 那是一条**口径撒谎**）
③ **收据必须记口径**（`queries` / `db` / `top_k`）
   ⇒ ⇒ 收据离开源码也要能被别人复算

⇒ ⚖ **判决永远排在分类前面**（第四十三轮在 `probe_leg_quality.py` 上踩过：
   探针**算了两把尺子却只汇总了其中一把** ⇒ ⇒ 汇总里只剩「能直接读 81.3%」
   ⇒ ⇒ **看着像向量腿又被污染了** ⇒ ⇒ 而真相是「不可引 = 0」）。

## 只读

⚖ 本脚本**只查库、不写库**（唯一的写是 `retrieve()` 自己的只读查询）。

## 用法

```bash
.venv/bin/python scripts/probes/probe_readable_exposure.py
.venv/bin/python scripts/probes/probe_readable_exposure.py --top-k 48 --queries 3
```

⚖ 成本参考：真库 6.5 GB，单条查询的检索整程 **5~30 s**（见
`docs/knowledge/retrieval.md`）⇒ 默认 **15 条** ⇒ **几分钟**。
⚖ **探针必须能自曝**：本脚本每条查询后立刻打印一行进度（stdout flush），
⛔ 别把它改成「跑完才输出」——那会让卡住和跑完长得一样。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ⚖⚠ **第四十三轮：查询集收成唯一一份**（`scripts/probes/probe_queries.py`）
#   ⇒ ⇒ 本探针**只许 import**，不许自带抄本
#   ⇒ ⇒ 守卫：`tests/scripts/test_probe_queries_single_source.py`
from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: E402

#: ⚖ 唯一那一份（保留这个名字 ⇒ 外部调用方不用改）
DEFAULT_QUERIES = PROBE_QUERIES


#: 展示面口径：聊天那条路是「每篇留分数最高的块、按第一次出现排序、截 top_k」
#: ⇒ `retrieve()` 返回的列表已经按分数排好 ⇒ **每篇第一次出现的那块就是它最好的块**
def _display_surface(results: List[Dict[str, Any]], top_k: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen = set()
    for r in results:
        pid = r.get("paper_id")
        if pid in seen:
            continue
        seen.add(pid)
        out.append(r)
        if len(out) >= top_k:
            break
    return out


def _paper_key_present(results: List[Dict[str, Any]]) -> bool:
    """结果里到底有没有 `paper_id`（⇒ 展示面口径能不能算）。

    ⚠⚠ **没有它就别硬算**：那时「每篇留一块」退化成「只留第一块」
    ⇒ 展示面会变成**一个数都不可信**的漂亮百分比 ⇒ 必须说出来。
    """
    for r in results:
        if r.get("paper_id"):
            return True
    return False


def _chunk_ids(results: List[Dict[str, Any]]) -> List[int]:
    """取出块 id（**不依赖返回字典的形状**：两种键名都认，都没有就跳过）。"""
    out = []
    for r in results:
        cid = r.get("chunk_id")
        if cid is None:
            cid = r.get("id")
        try:
            out.append(int(cid))
        except (TypeError, ValueError):
            continue
    return out


def aggregate_semantic_status(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把**每条查询**的 `semantic_status` **累计**成一份汇总。

    ⚖⚠⚠ **为什么要累计（2026-10-23 实测抓到的量具缺陷）**：

    原来的写法是在循环里 `legs_seen = {...}` ⇒ ⇒ 每条查询**覆盖**上一次
    ⇒ ⇒ 收据里写着 `"dropped_unreadable": 2`
    ⇒ ⇒ 而那个 2 **只是最后一条**查询的数
    ⇒ ⇒ 读的人会当成 15 条的合计 ⇒ ⇒ 那是一条**口径撒谎**
    ⇒ ⇒ （三档收据里那个 2 **一模一样** ⇒ 那就是它没在累加的证据）

    ⚖ 这个数**很要紧**：它说明那道闸门**真的在剔东西**
    （`dropped_unreadable > 0` ⇒ 闸门有牙齿 ⇒ 那个「不可引 = 0」不是
    「闸门没开所以没剔」的空话）。

    ⚖⚠ **量不到就写 None**：一条都没量到 ⇒ 候选数是 `None` 而不是 0
    （「候选 0 条」与「没量到」处置相反）。
    """
    states: Counter = Counter()
    dropped_total = 0
    relaxed_queries: List[str] = []
    candidates: List[int] = []
    for rec in records:
        states[str(rec.get("state"))] += 1
        try:
            dropped_total += int(rec.get("dropped_unreadable") or 0)
        except (TypeError, ValueError):
            pass
        if rec.get("gate_relaxed"):
            relaxed_queries.append(str(rec.get("query", "")))
        c = rec.get("candidate_chunks")
        if isinstance(c, int) and not isinstance(c, bool):
            candidates.append(c)
    return {
        "queries": len(records),
        "states": dict(states),
        "dropped_unreadable_total": dropped_total,
        "gate_relaxed": bool(relaxed_queries),
        "gate_relaxed_queries": relaxed_queries,
        "candidate_chunks_min": min(candidates) if candidates else None,
        "candidate_chunks_max": max(candidates) if candidates else None,
        "per_query": list(records),
    }


def build_payload(*, db: str, top_k: int, paper_scope: str,
                   legs: Dict[str, Any], block_kinds: Counter,
                   display_kinds: Counter, unreadable_blocks: int,
                   unreadable_display: int, surface_measurable: bool,
                   per_query: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把这一趟量到的东西收成**一份收据**（纯函数 ⇒ 判据能直接调它）。

    ⚖⚠ **判决排在前面**（第四十三轮）：`block_unreadable` /
    `display_unreadable` ⇒ ⇒ 读收据的人**第一眼**看到的是产品的判决
    ⇒ ⇒ 而不是「能直接读 81.3%」那个分类口径。

    ⚖⚠ **口径必须随收据走**（`db` / `top_k` / `queries`）
    ⇒ ⇒ 收据离开源码也能被别人复算 ⇒ ⇒ 账本 §2.0 的「可复核」才成立。

    ⚖⚠ **量不到写 `null` 不写 0**（「0 段不可读」与「没量出来」长得一样，
    处置却相反：前者不用改，后者必须回去查）。
    """
    n_blocks = sum(block_kinds.values()) or 1
    n_disp = sum(display_kinds.values()) or 1
    return {
        "db": db,
        "top_k": top_k,
        "paper_scope": paper_scope or "",
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "legs": legs,
        # ⚖⚠ 判决在前
        "block_unreadable": unreadable_blocks,
        "display_unreadable": (unreadable_display if surface_measurable
                               else None),
        "block_unreadable_pct": round(
            100.0 * unreadable_blocks / n_blocks, 2),
        "display_unreadable_pct": (round(
            100.0 * unreadable_display / n_disp, 2)
            if surface_measurable else None),
        "display_surface_measurable": surface_measurable,
        # ⚖ 分类（事实）照报，但排在判决后面
        "block_kinds": dict(block_kinds),
        "display_kinds": dict(display_kinds),
        # ⚖ 口径随收据走
        "queries": [q.get("query") for q in per_query],
        "per_query": per_query,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="", help="论文库路径（默认 <data_root>/papers.db）")
    ap.add_argument("--top-k", type=int, default=48,
                    help="候选池大小（⚠ 48 = 生产的 fetch_n；默认用生产形状）")
    ap.add_argument("--queries", type=int, default=len(DEFAULT_QUERIES),
                    help="用前 N 条默认查询（⚠ 默认 = 唯一那一份的全部）")
    ap.add_argument("--paper-scope", default="",
                    help="只在一篇论文里检索（单篇作用域；空 = 全库）")
    ap.add_argument("--json-out", default="", help="把结果 JSON 写到这个路径")
    args = ap.parse_args()

    # ⚠ 尺子住在产品之外？**不**：这里**故意用产品的判据**
    #   （`classify_chunk`）⇒ 因为问的是「产品**现在**认为哪些块可读」。
    #   ⚠ 所以**它量的是产品口径**，不是「真相」——
    #   ⇒ 结论要这么读：「按产品自己的判据，N 块不可读」。
    #   ⚠ 反过来，若要量「真相」，尺子得另写（那就成了另一个问题）。
    from core.chunk_quality import (classify_chunk, is_unquotable,
                                    strip_extraction_marks)
    from core.paths import data_path
    from indexer.search import PaperRetriever

    db_path = str(Path(args.db).expanduser()) if args.db else str(data_path("papers.db"))
    if not os.path.isfile(db_path):
        print("⛔ 找不到论文库：%s" % db_path, file=sys.stderr)
        return 2

    import sqlite3
    conn = sqlite3.connect(db_path)
    try:
        r = PaperRetriever(db_path=db_path)
        queries = DEFAULT_QUERIES[:max(1, args.queries)]
        per_query: List[Dict[str, Any]] = []
        block_kinds: Counter = Counter()
        display_kinds: Counter = Counter()
        total_unreadable_blocks = 0
        total_unreadable_display = 0
        surface_measurable = True
        sem_records: List[Dict[str, Any]] = []
        vec_errors: List[str] = []
        fts_errors: List[str] = []

        for i, q in enumerate(queries, 1):
            t0 = time.perf_counter()
            res = r.retrieve(q, top_k=args.top_k, paper_scope=args.paper_scope)
            dt = time.perf_counter() - t0
            ids = _chunk_ids(res)
            texts = {}
            if ids:
                marks = ",".join("?" * len(ids))
                for cid, text, section in conn.execute(
                        "SELECT id, text, section FROM chunks WHERE id IN (%s)" % marks,
                        ids):
                    texts[int(cid)] = (text or "", section or "")

            surface = _display_surface(res, args.top_k)
            surface_ok = _paper_key_present(res)
            if not surface_ok:
                print("⚠⚠ 这条查询的结果里**没有 paper_id** ⇒ 展示面口径算不出来"
                      "（会退化成「只留第一块」）⇒ 展示面的数**不报**",
                      flush=True)
            bk = Counter()
            dk = Counter()
            unreadable_blocks = 0
            unreadable_display = 0
            for rec in res:
                cid = rec.get("chunk_id")
                if cid is None:
                    cid = rec.get("id")
                try:
                    cid = int(cid)
                except (TypeError, ValueError):
                    continue
                text, section = texts.get(cid, ("", ""))
                bk[classify_chunk(text, section)] += 1
                # ⚖ 同一口径（见下面展示面那档的注释）：按**用户看到的那段**判
                shown = strip_extraction_marks(text)
                if is_unquotable(shown, section):
                    unreadable_blocks += 1
            for rec in surface:
                cid = rec.get("chunk_id")
                if cid is None:
                    cid = rec.get("id")
                try:
                    cid = int(cid)
                except (TypeError, ValueError):
                    continue
                text, section = texts.get(cid, ("", ""))
                dk[classify_chunk(text, section)] += 1
                # ⚖⚠ **2026-10-21 改**：展示面这一档改用**用户真正看到的文本**判。
                #   ⚖ 旧口径用 `is_readable`（≡ `classify_chunk` == body）
                #     ⇒ 它问的是「这个块**是不是公式区**」
                #     ⇒ D14 实测证明那个问题**问错了**：那批块 401/407（98.5%）
                #       **剥掉抽取标记后是正常散文**
                #     ⇒ 而产品现在**展示层已经剥了标记**
                #       （`app/backend/chat.py` 造来源载荷时剥）
                #   ⚖⇒ 这里改成：`is_unquotable(剥掉标记后的文本)`
                #     —— 那才是**用户看到的那段**能不能被引用。
                #   ⚖ `classify_chunk` 的分布**仍然保留**（它是**事实**，
                #     不是「能不能引用」的判决）。
                shown = strip_extraction_marks(text)
                if is_unquotable(shown, section):
                    unreadable_display += 1

            block_kinds.update(bk)
            display_kinds.update(dk)
            total_unreadable_blocks += unreadable_blocks
            total_unreadable_display += unreadable_display
            surface_measurable = surface_measurable and surface_ok

            # ⚖⚠⚠ **第四十三轮**：`semantic_status` **逐条**记下来（不再互相覆盖）
            sem = dict(getattr(r, "semantic_status", {}) or {})
            sem_rec = {
                "query": q,
                "state": sem.get("state"),
                "dropped_unreadable": int(sem.get("dropped_unreadable") or 0),
                "gate_relaxed": bool(sem.get("gate_relaxed", False)),
                "candidate_chunks": sem.get("candidate_chunks"),
            }
            sem_records.append(sem_rec)
            vec_errors.append(str(getattr(r, "_vector_error", "") or ""))
            fts_errors.append(str(getattr(r, "_fts_error", "") or ""))

            per_query.append({
                "query": q,
                "blocks": len(res),
                "display_blocks": len(surface),
                "block_kinds": dict(bk),
                "display_kinds": dict(dk),
                "unreadable_blocks": unreadable_blocks,
                "unreadable_display": (unreadable_display if surface_ok
                                       else None),
                "elapsed_s": round(dt, 2),
                "semantic_status": sem_rec,
            })
            # ⚠ 分步 flush 打印：探针必须能自曝（卡住与跑完长得一样 ⇒ 不许只跑完才输出）
            print("[%d/%d] %-52s 块 %3d · 展示 %2d · 不可引 %d/%d · %.1fs"
                  % (i, len(queries), q[:52], len(res), len(surface),
                     unreadable_display, len(surface), dt),
                  flush=True)

        legs = {
            # ⚖ 两腿各自的报错：**累计**（任一条查询报过错就不能说「ok」）
            "vector": ("ok" if not any(vec_errors)
                       else "; ".join(dict.fromkeys([e for e in vec_errors if e]))),
            "fts": ("ok" if not any(fts_errors)
                    else "; ".join(dict.fromkeys([e for e in fts_errors if e]))),
            # ⚖⚠ **第四十三轮**：semantic_status 改成**累计**（原来只留最后一条）
            "semantic_status": aggregate_semantic_status(sem_records),
        }
        out = build_payload(
            db=db_path, top_k=args.top_k, paper_scope=args.paper_scope,
            legs=legs, block_kinds=block_kinds, display_kinds=display_kinds,
            unreadable_blocks=total_unreadable_blocks,
            unreadable_display=total_unreadable_display,
            surface_measurable=surface_measurable, per_query=per_query)

        # ⚖⚠ **判决先说**（第四十三轮）：分类是事实，判决才是答案
        n_blocks = sum(block_kinds.values()) or 1
        n_disp = sum(display_kinds.values()) or 1
        print("\n⚖⚖ **产品的判决**（`is_unquotable` —— 目标那句问的就是这个）：")
        print("  块级   不可引 %d / %d 块 = %.2f%%"
              % (out["block_unreadable"], n_blocks,
                 out["block_unreadable_pct"]))
        if surface_measurable:
            print("  展示面 不可引 %d / %d 段 = %.2f%%"
                  % (out["display_unreadable"], n_disp,
                     out["display_unreadable_pct"]))
        else:
            print("  展示面 **量不到**（结果里没有 paper_id）⇒ 不报数")
        sem = legs["semantic_status"]
        print("  闸门：剔掉不可读候选 **%d** 个（%d 条查询合计）· "
              "候选池 %s~%s · 被放宽过：%s"
              % (sem["dropped_unreadable_total"], sem["queries"],
                 sem["candidate_chunks_min"], sem["candidate_chunks_max"],
                 "是" if sem["gate_relaxed"] else "否"))
        print("  ⚖⚠ 「不可引 = 0」要配上「剔掉 %d 个」一起读"
              " ⇒ ⇒ 前者说明**剩下的**都能引，后者说明闸门**真的在剔**"
              % sem["dropped_unreadable_total"])
        print("\n分类（事实，不是判决）：块级 %r ｜ 展示面 %r"
              % (out["block_kinds"], out["display_kinds"]))
        print("怎么读：")
        print("  · 「分类」≠「能不能被引用」⇒ ⇒ **回答目标那句的是上面那行判决**")
        print("  · 「math / debris」**不等于垃圾**（账本实测：公式区标记剥掉后"
              "是正常散文）⇒ ⇒ 别拿分类数当污染率")
        print("  · 向量腿不可达时 `retrieve()` 会**静默退化成纯 FTS**"
              " ⇒ ⇒ 看上面 `legs.vector` 那行")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if args.json_out:
            Path(args.json_out).write_text(
                json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            print("已写 %s" % args.json_out)
        return 0
    finally:
        try:
            conn.close()
        except (sqlite3.Error, OSError):
            pass


if __name__ == "__main__":
    sys.exit(main())
