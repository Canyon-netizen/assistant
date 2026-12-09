#!/usr/bin/env python3
"""量「把一个中文术语桥到某个英文写法，端到端到底有没有收益」—— 账本 `docs/knowledge/ledger.md` 的债 **D37**。

## 为什么要有这个（2026-10-23 一手代码证据）

⚖⚠ 判据 `tests/e1/test_zh_en_terms_gap.py` 的 `DELIBERATELY_ABSENT` 里，
**六条**结论引用了**端到端 P/u 的实测数**（都是「无桥接 vs +候选」逐档对比）：

| 词 | 判据里写的结论（2026-10-06 实测） |
|---|---|
| `世界模型` | 三个候选在 k=4 上与不桥接**逐位相同** ⇒ 端到端零收益 |
| `奖励模型` | k=4 净赚（0.75→1.00）· k=20 反而掉（u20→u17） |
| `正则化` / `泛化` | k=4 逐位相同 · k=20 全部更差 |
| `梯度` / `推理速度` | k=4 P0.50→0.25 · P0.00→0.25（端到端变差） |

⚠⚠ **那些数的量测脚本不在仓里** —— 判据原文点名的
`probe_world_model.py` / `probe_reward_model_recheck.py` **两个都不存在**
⇒ ⇒ 「桥接零收益」这个结论**当时只能用一次** ⇒ ⇒ 下一个会话无法复核
⇒ ⇒ 账本把它记成了债 **D37**（账本 §2.0 那条规矩：
「探针不在 git 里 ⇒ **配方必须留在仓里**」）。

⇒ ⇒ **本脚本就是那个配方**：任何人拿到仓就能重跑一遍，
把「2026-10-06 那天的数」和「今天的数」放在一起看。
⚖⚠ **别把它当成「当年那个数是对的」的证据** —— 它只回答
「**今天**重新量是多少」⇒ ⇒ 差值本身就是结论的一部分。

## 口径纪律（照本仓既有的规矩）

⚖ **量的是产品路径**，不是裸检索器 ⇒ ⇒ 复用
`benchmarks/baselines/paper_retrieval_eval.py` 的 `retrieve_ids`
（它走 `app.backend.chat.retrieve_sources_detailed` ⇒ 带去重 ⇒ 用户真正看到的那条路）。
⚖ **金标也复用那一份的 `build_gold`**（按 `chunks` 建，不按标题摘要）
⇒ ⇒ **同一把尺子不许分家** —— 本脚本**不自己抄**金标构造
⇒ ⇒ 守卫 `tests/e1/test_bridge_probe_recipe.py` 会查**函数身份**
（`probe.build_gold is harness.build_gold`）⇒ ⇒ 抄一份当场判红。
⚖ **A/B 两臂只差一件事**：中英词表里**那一条**映射在不在、映成什么
⇒ ⇒ 其余（库、查询、去重、k）逐位相同。
⚖ **量不到就写 `null`，不写 0**（「0 篇命中」与「没量出来」长得一样，处置却相反）。

## 怎么切那一臂（为什么不改产品代码）

`indexer/search.py::_zh_en_terms()` **每次调用都惰性 import**
`skills.research.arxiv_search._ZH_EN_TERMS`（**没有缓存**）⇒ ⇒ 换那张表的**副本**
就等于切臂 ⇒ ⇒ **产品代码一个字节都不用改** ⇒ ⇒ 探针是纯只读的。

⚖ 「无桥接」那一臂 = **把这个词从词表里摘掉**
⇒ ⇒ 因为今天这个词**已经在表里**（上游 `ff2700b0` 于 2026-10-22 收进去的）
⇒ ⇒ 「摘掉」才是 2026-10-06 那个问题的同一口径 ⇒ ⇒ **两臂都可复现**。

## 只读

⚖ 本脚本**只查库、不写库**（唯一的写是 `retrieve()` 自己的只读查询）。

## 用法

```bash
# ① 重跑「世界模型」那一次（真库 · 只读）
.venv/bin/python scripts/probes/probe_bridge_term.py \
    --term 世界模型 --gold-regex 'world model' \
    --candidates 'world model' 'world models' 'world modelling'

# ② 重跑「奖励模型」那一次
.venv/bin/python scripts/probes/probe_bridge_term.py \
    --term 奖励模型 --gold-regex 'reward model|\bRLHF\b|RL from human feedback' \
    --candidates 'reward model' 'reward models'

# ③ 自检（**不碰真库** ⇒ CI 可跑）：验「切臂真的切了」+「算术对不对」
.venv/bin/python scripts/probes/probe_bridge_term.py --self-check
```
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: 评测 harness 的位置 —— **同一把尺子不许分家**（金标与检索都从它那里来）。
HARNESS_REL = "benchmarks/baselines/paper_retrieval_eval.py"


def _load_harness():
    path = ROOT / HARNESS_REL
    spec = importlib.util.spec_from_file_location("_paper_retrieval_eval", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HARNESS = _load_harness()

#: ⚖ **刻意暴露成模块级名字** —— 守卫查的就是这两个的**身份**
#: （`probe.build_gold is harness.build_gold`）⇒ ⇒ 抄一份当场判红。
build_gold = HARNESS.build_gold
retrieve_ids = HARNESS.retrieve_ids


# ── 切臂 ────────────────────────────────────────────────────────────

def _base_terms() -> Dict[str, str]:
    """产品当前那张中英词表（**副本**）。"""
    from skills.research.arxiv_search import _ZH_EN_TERMS
    return dict(_ZH_EN_TERMS)


def arm_terms(base: Dict[str, str], zh: str, en: Optional[str]) -> Dict[str, str]:
    """某一臂该用的词表副本。

    ⇒ `en is None` ⇒ **无桥接**（把这个词摘掉）
    ⇒ `en` 是字符串 ⇒ **桥成那个候选**
    """
    out = dict(base)
    if en is None:
        out.pop(zh, None)
    else:
        out[zh] = en
    return out


@contextlib.contextmanager
def with_terms(terms: Dict[str, str]):
    """临时把 `skills.research.arxiv_search._ZH_EN_TERMS` 换成给定的副本（**用完还原**）。"""
    import skills.research.arxiv_search as sa
    old = getattr(sa, "_ZH_EN_TERMS", None)
    sa._ZH_EN_TERMS = terms
    try:
        yield
    finally:
        sa._ZH_EN_TERMS = old


# ── 算术 ────────────────────────────────────────────────────────────

def stats(gold: Sequence[str], ids: Sequence[str]) -> Dict[str, object]:
    """P（精度）· U（不同论文数）· 命中数。

    ⚖ **口径与 harness 一致**：P = 命中的金标篇数 ÷ 取回的条数（不是 ÷k）。
    ⚖⚠ **量不到就写 `None`，不写 0**。
    """
    if not ids:
        return {"p": None, "u": 0, "n": 0, "hit": 0}
    g = set(gold)
    s = set(ids)
    return {
        "p": round(len(g & s) / len(ids), 4),
        "u": len(s),
        "n": len(ids),
        "hit": len(g & s),
    }


def measure(
    gold: Sequence[str],
    zh: str,
    candidates: Sequence[str],
    ks: Sequence[int],
    retrieve,
    base: Dict[str, str],
    status_fn=None,
) -> List[Dict[str, object]]:
    """跑完所有臂 × 所有 k ⇒ 一张表。

    ⚖ `status_fn`（可选）用来**如实报告「哪条腿真的跑了」** ——
    向量腿要嵌入后端可达；**不可达时检索会静默退化成纯 FTS**
    ⇒ ⇒ 那正是本仓的一例假绿灯（「向量造出来了 ≠ 有人用它」）
    ⇒ ⇒ 这个探针**必须**把这件事说出来，否则那些百分比会被读成「全库的情况」。
    """
    rows: List[Dict[str, object]] = []
    arms: List[Tuple[str, Optional[str]]] = [("无桥接", None)]
    arms += [("+%s" % c, c) for c in candidates]
    for label, en in arms:
        with with_terms(arm_terms(base, zh, en)):
            leg = None
            for k in ks:
                ids = retrieve(zh, k)
                st = stats(gold, ids)
                if leg is None and status_fn is not None:
                    leg = _leg_report(status_fn(zh, k))
                rows.append({"arm": label, "k": k, **st, "leg": leg})
    return rows


def _leg_report(status: Dict[str, object]) -> Dict[str, object]:
    """从检索状态里摘出「哪条腿跑了」那几项。"""
    sem = status.get("semantic")
    sem_state = sem.get("state") if isinstance(sem, dict) else None
    return {
        # ⚖⚠ **量不到就写 None，不写 0**
        "semantic": sem_state,          # None = 状态里没写（不是「没有向量腿」）
        "zh_bridge": status.get("zh_bridge"),
        "dropped_refs": status.get("dropped_refs"),
        "dropped_cites": status.get("dropped_cites"),
        "dropped_fragments": status.get("dropped_fragments"),
        "candidate_chunks": status.get("candidate_chunks"),
        "candidate_papers": status.get("candidate_papers"),
        "merged_chunks": status.get("merged_chunks"),
    }


# ── 自检（**不碰真库** ⇒ CI 可跑）────────────────────────────────────

def self_check() -> int:
    """验三件事：① 切臂真的切了 ② 金标尺子接得上 ③ 算术对。"""
    out: Dict[str, object] = {}

    # ① 切臂：`_scan_bridge` 发出的英文短语真的随臂变
    from indexer.search import _scan_bridge
    base = _base_terms()
    zh = "自检专用词"          # ⚠ 用合成词 ⇒ 不受词表内容影响 ⇒ 结果确定
    with with_terms(arm_terms(base, zh, None)):
        无 = list(_scan_bridge(zh)[0])
    with with_terms(arm_terms(base, zh, "self check phrase")):
        有 = list(_scan_bridge(zh)[0])
    assert 无 == [], "「无桥接」那一臂仍然发出了短语：%r" % (无,)
    assert 有 == ['"self check phrase"'], "「+候选」那一臂没发出候选：%r" % (有,)
    out["arm_switch"] = {"无桥接": 无, "+候选": 有}

    # ② 金标尺子：harness 的 `build_gold` 接得上（用**内存库**，不碰真库）
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE chunks (paper_id TEXT, text TEXT)")
        conn.executemany(
            "INSERT INTO chunks (paper_id, text) VALUES (?, ?)",
            [("p1", "a world model paper"), ("p2", "another world model"),
             ("p3", "nothing relevant here")])
        gold = build_gold(conn, r"world model")
    finally:
        conn.close()
    assert gold == ["p1", "p2"], "金标尺子给出的不是预期的两篇：%r" % (gold,)
    out["gold"] = gold

    # ③ 算术：给一组已知的 gold/ids ⇒ P/u 必须逐位对上
    st = stats(["p1", "p2"], ["p1", "p9", "p9"])
    assert st["p"] == round(1 / 3, 4), st
    assert st["u"] == 2 and st["n"] == 3 and st["hit"] == 1, st
    empty = stats(["p1"], [])
    assert empty["p"] is None and empty["u"] == 0, empty
    out["stats"] = st
    out["stats_empty"] = empty

    # ④ 整条表跑一遍（用假检索器）⇒ 行数与臂数必须对上
    rows = measure(["p1", "p2"], zh, ["self check phrase"], [4],
                    lambda q, k: ["p1", "p9"], base)
    assert len(rows) == 2, rows
    assert rows[0]["arm"] == "无桥接" and rows[1]["arm"] == "+self check phrase", rows
    out["rows"] = rows

    print(json.dumps({"self_check": "ok", **out}, ensure_ascii=False, indent=2))
    return 0


# ── 真库量测 ────────────────────────────────────────────────────────

def run_measure(args) -> int:
    # ⚖⚠ **一个库、一把尺子** ⇒ 金标与检索**必须**用同一个库
    # ⇒ harness 的 `retrieve_ids` 用它自己的 `DB` 常量
    # ⇒ ⇒ 这里**跟着它走**（而不是自己再写一个路径）
    # ⇒ ⇒ 否则「金标」与「检索」可能分家 ⇒ ⇒ 而两臂的差值就是在那两半之间算出来的
    # ⇒ ⇒ ⇒ 差值会**静默失真**。
    db = Path(HARNESS.DB)
    if not db.exists():
        print("❌ 库不存在：%s" % db, file=sys.stderr)
        return 2
    # ⚠ **只读**打开 —— 本脚本绝不写库
    # ⇒ 用 harness **自己那个**只读开法（同一把尺子 ⇒ 连开库方式都一样）
    conn = HARNESS._ro()
    try:
        gold = build_gold(conn, args.gold_regex)
    finally:
        conn.close()
    base = _base_terms()
    in_table = args.term in base

    print("术语：%s ｜ 词表里%s（%s）"
          % (args.term, "**在**" if in_table else "**不在**",
             base.get(args.term, "—")))
    print("金标：%d 篇（按 `%s` 从 chunks 建）" % (len(gold), args.gold_regex))
    if len(gold) < 5:
        print("⚠⚠ 金标不足 5 篇 ⇒ 比率退化 ⇒ **不要引用这个数**", file=sys.stderr)

    def _retrieve(query: str, k: int) -> List[str]:
        # ⚖ 检索那半**走 harness 自己的路**（它自己管库路径 ⇒ 不会分家）
        return retrieve_ids(query, k)

    def _status(query: str, k: int) -> Dict[str, object]:
        """产品路径的**状态**（用来报告「哪条腿真的跑了」）。

        ⚖ 这一条**额外**调一次同一个查询（只为拿状态）⇒ ⇒ 成本可忽略。
        ⚖ **不写库**（只读查询）。
        ⚖ 库路径与 `retrieve_ids` **同一个**（harness 的 `ROOT` 下那个）
        ⇒ ⇒ 两半不会分家。
        """
        import os

        from app.backend.chat import retrieve_sources_detailed
        old = os.environ.get("ASSISTANT_DATA_DIR")
        os.environ["ASSISTANT_DATA_DIR"] = str(Path(HARNESS.DB).parent)
        try:
            _src, status = retrieve_sources_detailed(query, k)
        finally:
            if old is None:
                os.environ.pop("ASSISTANT_DATA_DIR", None)
            else:
                os.environ["ASSISTANT_DATA_DIR"] = old
        return status if isinstance(status, dict) else {}

    rows = measure(gold, args.term, args.candidates, args.ks, _retrieve, base,
                   status_fn=_status)

    print()
    print("%-28s %-4s %-8s %-6s %-6s %-6s"
          % ("臂", "k", "P", "篇数", "命中", "取回"))
    for r in rows:
        print("%-28s %-4s %-8s %-6s %-6s %-6s"
              % (r["arm"], r["k"], r["p"], r["u"], r["hit"], r["n"]))

    # ⚖⚠ **如实报告「哪条腿真的跑了」** —— 向量腿不可达时检索会静默退化成纯 FTS
    # ⇒ ⇒ 那些百分比**不是**「全库的情况」⇒ ⇒ 不说清楚就会被读错方向。
    腿 = {}
    for r in rows:
        腿.setdefault(r["arm"], r.get("leg"))
    print()
    for 臂, l in 腿.items():
        if not isinstance(l, dict):
            print("  %-28s ⚠ 状态没取到 ⇒ **不许**把这个数当「全库的情况」" % 臂)
            continue
        sem = l.get("semantic")
        说明 = "向量腿**没跑**（纯 FTS / 关键词）" if sem == "unavailable" else (
            "向量腿：%s" % sem)
        print("  %-28s %s ｜ 桥接命中：%s ｜ 候选块 %s → 去重后 %s"
              % (臂, 说明, l.get("zh_bridge"),
                 l.get("candidate_chunks"), l.get("merged_chunks")))
        print("  %-28s 丢掉：参考段 %s · 引文 %s · 残骸 %s"
              % ("", l.get("dropped_refs"), l.get("dropped_cites"),
                 l.get("dropped_fragments")))

    out = {
        "term": args.term,
        "gold_regex": args.gold_regex,
        "gold": len(gold),
        "term_in_table": in_table,
        "table_value": base.get(args.term),
        "ks": list(args.ks),
        "candidates": list(args.candidates),
        "rows": rows,
        "db": str(db),
    }
    print()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写 %s" % args.json_out)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--self-check", action="store_true",
                   help="不碰真库的自检（CI 可跑）")
    p.add_argument("--term", help="中文术语（例：世界模型）")
    p.add_argument("--gold-regex", help="金标正则（按 chunks 正文匹配）")
    p.add_argument("--candidates", nargs="*", default=[],
                   help="候选英文写法（逐个量）")
    p.add_argument("--ks", nargs="*", type=int, default=[4, 20],
                   help="取回条数（默认 4 20）")
    p.add_argument("--json-out", help="把结果写成 JSON")
    args = p.parse_args(argv)

    if args.self_check:
        return self_check()
    if not args.term or not args.gold_regex:
        p.error("要量测就必须给 --term 与 --gold-regex（或用 --self-check）")
    return run_measure(args)


if __name__ == "__main__":
    sys.exit(main())
