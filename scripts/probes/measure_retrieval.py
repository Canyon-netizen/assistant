#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""量一量论文库的检索能力 —— `docs/experiments/llm-exp-method.md` 里那些数字的来源。

## 为什么要有这个脚本

那份文档的每个数字最初都出自 `.cache/probe/` 下的一次性探针。
按项目纪律，**探针与变异台留本地、不入库** ⇒ 文档引用了一个别人
（包括下一个会话的我）**跑不起来**的脚本。
⇒ 把测量本身变成 `scripts/` 里的工具：可复现、可版本化、可被判据覆盖。

    python3 scripts/probes/measure_retrieval.py                  # 全量（人读）
    python3 scripts/probes/measure_retrieval.py --json           # 机读
    python3 scripts/probes/measure_retrieval.py --only degradation
    python3 scripts/probes/measure_retrieval.py --expect-md5 503856fdeafddfe78a02820e3f557c8b

## 五条不能省的纪律

1. **只读**：`file:...?mode=ro` + `PRAGMA query_only=ON`，物理上写不进去。
   跑完再算一次 md5 与跑前对比，不一致就报装置故障。
2. **装置自证不过就不报数**（`return 2`）。「读不出来」不能渲染成「没有」：
   FTS 跑不动、词表加载不到、库是空的、chunks 与 chunks_fts 对不上、
   某个查询表达式不合法 —— 任一条不过，输出的是**故障**不是数字。
3. **每个数字带口径**。同一装置换样本就换结论（升序 60 篇 73.00%
   vs 全库 70.40%，而随机抽样 60 篇本身极差就有几个百分点）。
   ⇒ 报数不报口径就是在制造下一个「引用了一个已经不存在的东西」。
4. **md5 常驻输出**。论文库会变（去重/重建都会改分母）。数字不带
   md5 就没有可比性 —— 文档里已经吃过一次这个亏。
   `--expect-md5` 不匹配时**照常报数**，但把它顶到最前面。
5. **每个比例都带分子分母**（`657/900`），不只给百分数。
   只给百分数的话，分母一换就没人能看出结论变没变。

## 口径 C 的一个坑（照实记）

`probe_scope_sampling.py` 的口径 C 标签写「分层 60 篇」，代码却是
`[rnd.choice(s) for s in strata]` —— 6 层各抽 **1** 篇 = **6 篇**。
标签与实现不符。⇒ 本脚本实现成**标签说的**口径（6 层各 10 篇 = 60 篇），
并在输出里标出层数与每层篇数，**不复刻那个不一致**。
旧文档里 C 的 65.6% 是旧库（834 篇）上的数，不在本脚本的复现承诺内。

## 末段词那一项为什么不在这里

`PaperRetriever` 内部是 `sqlite3.connect(str(db_path))`（**读写**模式），
对真库跑会写 WAL。⇒ 末段词块级精度需要**库副本**，是另一件事，
见 `scripts/probes/measure_lastseg.py`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

# ⚠ 词表与问句是**冻结的实验材料**。改动它们 = 换了实验，
#   文档里的旧数字就再也对不上了。要改就换版本号并重算文档。
TERMS18 = ["注意力机制", "图神经网络", "大语言模型", "强化学习", "扩散模型",
           "检索增强生成", "对比学习", "多模态", "思维链", "幻觉",
           "实验设置", "相关工作", "消融实验", "生成模型", "知识图谱",
           "卷积神经网络", "微调", "预训练"]      # 20 减去 Transformer/BERT

QUESTIONS = [
    "这篇论文的扩散模型是怎么做可控生成的", "这篇用了什么注意力机制",
    "实验设置是怎样的", "作者做了哪些消融实验", "检索增强生成是怎么搭建的",
    "这篇的核心贡献是什么", "图神经网络是怎么训练的", "和大语言模型相比提升了多少",
    "训练时用了多少张显卡", "这批实验跑了多久", "作者的代码开源了吗",
    "这个方法在 ImageNet 上准确率多少", "为什么 baseline 比我们的方法好",
    "跟之前的工作比有什么优势", "这篇的局限性是什么",
]

# 标准结构小节的关键词。⚠ 顺序无关（每类独立匹配）。
CATS = {
    "实验": ("EXPERIMENT", "EVALUATION", "SETUP"),
    "方法": ("METHOD", "APPROACH", "OUR METHOD"),
    "结果": ("RESULT", "FINDING"),
    "结论": ("CONCLUSION", "DISCUSS"),
}
# 三个「精度 0.00」的排除项：全文重复 N 次，原理上无法唯一定位。
DEAD = {"基线": ("BASELINE", "COMPARISON", "COMPARATIVE"),
        "超参": ("HYPERPARAMETER", "IMPLEMENTATION DETAIL",
                 "EXPERIMENTAL SETUP"),
        "未来工作": ("FUTURE WORK", "FUTURE DIRECTION", "OUTLOOK")}

# 升序 60 篇那一栏的池子定义（块数 31~95），**冻结**
POOL_MIN, POOL_MAX, POOL_N = 31, 95, 60
# 口径 C 的分层
N_STRATA, PER_STRATUM = 6, 10
# 口径 B 的随机重复次数与种子，**冻结**（换种子就是换实验）
N_RANDOM, RANDOM_SEED = 5, 20261005
# ⑤ 判「救对不对」时每个论文最多看多少块（与 `measure_lastseg.py` 同口径）
BLOCKS_PER_PAPER = 20
# ⚠ **已核实**的「静默降级」复合词：这个词本身不在词表里，只因包含
#   一个更短的表内词才被替换，概念因此丢失。
#   `消融实验` → 被 `实验` 顶替 ⇒ 检索到的是「提到 experiment 的论文」，
#   不是「做了消融实验的论文」。
# ⚠⚠ 这里**不尝试自动检测**。第一版试过「术语两侧还有汉字就算降级」，
#   结果 **8/8 问句全部被标红**（3478/3478）—— 句子里任何非句首术语
#   两侧都有汉字，包括 `注意力机制` 这种**完整的表内词**。
#   ⇒ 那个检测器恒真，等于没检测。**一个恒真的检测器比没有检测更糟** ——
#   它会让「上界」这个警告看起来像「普遍失效」。
#   ⇒ 只能列**逐个核实过**的名单。发现新的就往这里加，并注明怎么核实的。
DEGRADED_COMPOUNDS = {
    "消融实验": "实验",     # 核实：表里有「实验」，没有「消融实验」
    "推理速度": "推理",     # 核实：同上
    "差分隐私": "隐私",     # 核实：同上
}


ALL_MEASUREMENTS = ("baseline", "terms", "degradation", "level2", "sections")


# ---------------------------------------------------------------- 工具

def md5(path: str) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def pct(num: int, den: int) -> str:
    return "%.2f%%" % (100.0 * num / den) if den else "n/a"


def depth(sec: str) -> int:
    """小节层级：`3.1. Problem` → 3；没有编号 → 99（视作最浅之外）。"""
    m = re.match(r"^(\d+(?:\.\d+)*)\b", sec)
    return m.group(1).count(".") + 1 if m else 99


# ---------------------------------------------------------------- 装置

class Device:
    """只读连接 + 装置自证。任一条不过 ⇒ 抛 `DeviceFault`，不报数。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self.md5_before = md5(db_path)
        uri = "file:%s?mode=ro" % os.path.abspath(db_path).replace("?", "%3f")
        self.con = sqlite3.connect(uri, uri=True)
        self.con.execute("PRAGMA query_only=ON")
        self.n_papers = 0
        self.n_chunks = 0
        self.terms: Dict[str, str] = {}
        self.noise_limit = 0
        self._pids_cache: Dict[str, Optional[Set[str]]] = {}
        self.verify()

    def verify(self) -> None:
        from indexer.search import _zh_en_terms, _noise_limit
        # ⚠⚠ 2026-10-20：「FTS 有几条」问的是**索引自己的账本**。
        #   external content 形状下 `COUNT(*) FROM chunks_fts` 数的是内容表，
        #   恒等于块数 ⇒ 下面那条 `n_chunks != n_fts` 的自证会**恒绿**。
        from db.fts_shape import fts_index_count
        con = self.con
        self.n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        self.n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_fts = fts_index_count(con)
        n_cjk = con.execute(
            "SELECT COUNT(*) FROM chunks WHERE text GLOB '*[一-鿿]*'"
        ).fetchone()[0]
        probe = con.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts "
                            "MATCH ?", ('"attention"',)).fetchone()[0]
        self.terms = _zh_en_terms() or {}
        self.noise_limit = _noise_limit(self.n_chunks)
        # 六条自证。任何一条不过 ⇒ 不报数。
        if self.n_papers == 0:
            raise DeviceFault("papers 表是空的")
        if self.n_chunks == 0:
            raise DeviceFault("chunks 表是空的")
        if probe <= 0:
            raise DeviceFault('FTS 跑不动：`"attention"` 全库 0 命中')
        if len(self.terms) < 100:
            raise DeviceFault("词表只加载到 %d 条（应 ≥100）" % len(self.terms))
        if n_cjk == 0:
            raise DeviceFault("含中文的块 0 个 —— 这不是本项目的库")
        if self.n_chunks != n_fts:
            raise DeviceFault("chunks %d != chunks_fts %d（中文摘要卡可能丢了）"
                              % (self.n_chunks, n_fts))

    def pids(self, expr: str) -> Optional[Set[str]]:
        """FTS 表达式 → 命中的 paper_id 集合。表达式不合法返回 `None`。

        ⚠ 返回 `None` 与返回 `set()` 是两回事：前者是「问不出来」，
        后者是「确实没有」。把它们混成同一个空集合就是本项目最恨的
        那一族假绿灯。
        """
        if not expr:
            return set()
        if expr in self._pids_cache:
            return self._pids_cache[expr]
        try:
            got: Set[str] = {r[0] for r in self.con.execute(
                "SELECT DISTINCT paper_id FROM chunks_fts "
                "WHERE chunks_fts MATCH ?", (expr,))}
        except sqlite3.Error:
            got = None                                    # type: ignore[assignment]
        self._pids_cache[expr] = got
        return got

    def pooled_sample(self) -> Dict[str, Any]:
        """升序 %d 篇那一栏的样本（块数 %d~%d 的池里最小的 %d 篇）。"""
        pool = [r[0] for r in self.con.execute(
            "SELECT paper_id, COUNT(*) n FROM chunks GROUP BY paper_id "
            "HAVING n BETWEEN ? AND ? ORDER BY n", (POOL_MIN, POOL_MAX))]
        sample = pool[:POOL_N]
        n_by = dict(self.con.execute(
            "SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id"))
        on = sorted(n_by[p] for p in sample)
        return {"pool": pool, "sample": sample, "n_by": n_by,
                "min_n": on[0] if on else 0, "max_n": on[-1] if on else 0,
                "median_n": on[len(on) // 2] if on else 0}

    def all_papers(self) -> List[str]:
        return [r[0] for r in self.con.execute(
            "SELECT DISTINCT paper_id FROM chunks")]

    def verify_unchanged(self) -> None:
        """跑完再算一次 md5。变了 ⇒ 有人在我眼皮底下写了库。"""
        after = md5(self.db_path)
        if after != self.md5_before:
            raise DeviceFault("库在测量期间被改了：%s → %s"
                              % (self.md5_before[:12], after[:12]))

    def close(self) -> None:
        self.con.close()


class DeviceFault(Exception):
    """装置故障。**不是**「结果是 0」，所以退出码是 2 而不是 0。"""


# ---------------------------------------------------------------- ① 基线

def m_baseline(dev: Device) -> Dict[str, Any]:
    from core.sections import is_plausible_section_name
    # ⚠⚠ 2026-10-20：同 `Device.verify` —— 「FTS 有几条」问索引自己的账本
    #   （external content 形状下 `COUNT(*) FROM chunks_fts` 数的是内容表）。
    from db.fts_shape import fts_index_count
    con = dev.con
    secs = [r[0] for r in con.execute(
        "SELECT DISTINCT section FROM chunks "
        "WHERE section IS NOT NULL AND TRIM(section)<>''")]
    n_emb = con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    n_card = con.execute("SELECT COUNT(*) FROM chunks WHERE seq=0").fetchone()[0]
    n_cjk = con.execute(
        "SELECT COUNT(*) FROM chunks WHERE text GLOB '*[一-鿿]*'").fetchone()[0]
    out = {
        "md5": dev.md5_before,
        "papers": dev.n_papers,
        "chunks": dev.n_chunks,
        "chunks_fts": fts_index_count(con),
        "embeddings": n_emb,
        "abstract_cards": n_card,
        "cjk_chunks": n_cjk,
        "cjk_pct": pct(n_cjk, dev.n_chunks),
        "noise_limit": dev.noise_limit,
        "term_table": len(dev.terms),
        "section_names": len(secs),
        "section_names_junk": sum(
            1 for s in secs if not is_plausible_section_name(s)),
    }
    lines = [
        "① 库基线",
        "  论文 %d 篇 · 块 %d · FTS %d · 嵌入 %d 行 · 摘要卡 %d 张"
        % (out["papers"], out["chunks"], out["chunks_fts"],
           out["embeddings"], out["abstract_cards"]),
        "  含中文块 %d (%s) · 词表 %d 条 · 噪音阈值 %d"
        % (out["cjk_chunks"], out["cjk_pct"], out["term_table"],
           out["noise_limit"]),
        "  小节名 %d 种 · 闸判脏 %d 种"
        % (out["section_names"], out["section_names_junk"]),
    ]
    return {"data": out, "lines": lines}


# ---------------------------------------------------------------- ② 18 术语

def m_terms(dev: Device) -> Dict[str, Any]:
    from indexer.search import _fts_query_bridged, _fts_query_body_bridged
    ps = dev.pooled_sample()
    sample = ps["sample"]
    rows, s1, s2 = [], 0, 0
    dead = []
    for t in TERMS18:
        e1 = _fts_query_bridged(t)[0]
        e2 = _fts_query_body_bridged(t)[0]
        p1, p2 = dev.pids(e1), dev.pids(e2)
        if p1 is None or p2 is None:
            raise DeviceFault("术语 %s 的 FTS 表达式不合法（一级 %r / 二级 %r）"
                              % (t, e1, e2))
        a = sum(1 for x in sample if x in p1)
        b = sum(1 for x in sample if x in p2)
        s1 += a
        s2 += b
        if b == a:
            dead.append("%s %d/%d" % (t, a, len(sample)))
        rows.append({"term": t, "level1": a, "level2": b, "rescued": b - a,
                     "n": len(sample)})
    den = len(TERMS18) * len(sample)
    out = {
        "basis": "升序 %d 篇（块数 %d~%d 池 %d 篇里块数最小的 %d 篇）"
                 % (POOL_N, POOL_MIN, POOL_MAX, len(ps["pool"]), POOL_N),
        "pool": len(ps["pool"]),
        "sample_chunks_min": ps["min_n"],
        "sample_chunks_max": ps["max_n"],
        "sample_chunks_median": ps["median_n"],
        "rows": rows,
        "level1": s1, "level1_den": den,
        "level2": s2, "level2_den": den,
        "fallback_dead": dead,
    }
    lines = ["② %d 术语 × %s" % (len(TERMS18), out["basis"]),
             "  样本块数 %d~%d 中位 %d"
             % (ps["min_n"], ps["max_n"], ps["median_n"])]
    for r in rows:
        lines.append("    %-14s 一级 %2d/%d · 二级 %2d/%d · 救回 %d"
                     % (r["term"], r["level1"], r["n"], r["level2"], r["n"],
                        r["rescued"]))
    lines.append("  合计  一级 %d/%d (%s) · 二级 %d/%d (%s)"
                 % (s1, den, pct(s1, den), s2, den, pct(s2, den)))
    lines.append("  ⚠ 二级 == 一级（兜底完全失效）%d 个：%s"
                 % (len(dead), " · ".join(dead) or "无"))
    return {"data": out, "lines": lines}


# ---------------------------------------------------------------- ③ 降级率

def _degrade(dev: Device, hits: Dict[str, Set[str]],
             sample: Sequence[str]) -> int:
    return sum(1 for q in QUESTIONS for pid in sample if pid not in hits[q])


def m_degradation(dev: Device) -> Dict[str, Any]:
    from indexer.search import _fts_query_bridged
    ps = dev.pooled_sample()
    sample = ps["sample"]
    allp = dev.all_papers()
    hits: Dict[str, Set[str]] = {}
    for q in QUESTIONS:
        s = dev.pids(_fts_query_bridged(q)[0])
        if s is None:
            raise DeviceFault("问句 %r 的 FTS 表达式不合法" % q)
        hits[q] = s
    n_q = len(QUESTIONS)

    def rate(sub: Sequence[str]) -> float:
        den = n_q * len(sub)
        return 100.0 * _degrade(dev, hits, sub) / den if den else 0.0

    def raw(sub: Sequence[str]) -> int:
        return _degrade(dev, hits, sub)

    rnd = random.Random(RANDOM_SEED)
    # ⚠ `random.sample` 在 k > 总体时抛 `ValueError`。小库上（论文数
    #   不到 POOL_N）那是个未处理异常，不是「装置故障」—— 报数的地方
    #   不能因为库小就崩。⇒ 取 min，并把实际抽到的篇数写进输出。
    n_b = min(POOL_N, len(allp))
    rands = []
    for _ in range(N_RANDOM):
        rands.append(rate(rnd.sample(allp, n_b)))

    srt = sorted(allp, key=lambda p: ps["n_by"][p])
    strata = [srt[i * len(srt) // N_STRATA:(i + 1) * len(srt) // N_STRATA]
              for i in range(N_STRATA)]
    strat: List[str] = []
    for s in strata:
        strat.extend(rnd.sample(s, min(PER_STRATUM, len(s))))

    a, b_mean, b_rng, c, d = (rate(sample), sum(rands) / N_RANDOM,
                              max(rands) - min(rands), rate(strat), rate(allp))
    per_q = [{"q": q,
              "sample_degraded": sum(1 for x in sample if x not in hits[q]),
              "sample_n": len(sample),
              "all_degraded": dev.n_papers - len(hits[q]),
              "all_n": dev.n_papers}
             for q in QUESTIONS]
    out = {
        "n_questions": n_q,
        "A_ascending": {"pct": a, "degraded": raw(sample),
                        "den": n_q * len(sample), "n": len(sample)},
        "B_random": {"pct_each": rands, "mean": b_mean, "range": b_rng,
                     "n": n_b, "repeats": N_RANDOM, "seed": RANDOM_SEED},
        "C_stratified": {"pct": c, "degraded": raw(strat),
                         "den": n_q * len(strat), "n": len(strat),
                         "strata": N_STRATA, "per_stratum": PER_STRATUM},
        "D_full": {"pct": d, "degraded": raw(allp),
                   "den": n_q * len(allp), "n": len(allp)},
        "A_minus_D": a - d,
        "noise_over_bias": (b_rng / (a - d)) if (a - d) else None,
        "per_question": per_q,
    }
    lines = [
        "③ %d 条问句的降级率（一级 0 命中即降级）" % n_q,
        "  口径 A 升序 %d 篇      %d/%d = %.2f%%"
        % (len(sample), out["A_ascending"]["degraded"],
           out["A_ascending"]["den"], a),
        "  口径 B 全库随机 %d×%d  %s · 均值 %.2f%% · 极差 %.2f pt"
        % (n_b, N_RANDOM, "/".join("%.1f" % x for x in rands), b_mean, b_rng),
        "  口径 C 分层 %d 篇（%d 层各 ≤%d 篇） %d/%d = %.2f%%"
        % (len(strat), N_STRATA, PER_STRATUM, out["C_stratified"]["degraded"],
           out["C_stratified"]["den"], c),
        "  口径 D 全库 %d 篇（无抽样）%d/%d = %.2f%%"
        % (len(allp), out["D_full"]["degraded"], out["D_full"]["den"], d),
        "  ⇒ A − D = %.2f pt；随机抽样 %d 篇本身极差 %.2f pt ⇒ 噪声是偏差的 %.1f 倍"
        % (a - d, n_b, b_rng, b_rng / (a - d) if (a - d) else 0.0),
    ]
    return {"data": out, "lines": lines}


# ---------------------------------------------------------------- ④ 标准小节

def _match(secs: Sequence[str], keys: Sequence[str]) -> List[str]:
    out = []
    for s in secs:
        u = re.sub(r"^\s*[\d.]+\s*", "", s).upper()
        for k in keys:
            if re.search(r"(?<![A-Z])" + k.replace(" ", r"\s+") + r"S?(?![A-Z])", u):
                out.append(s)
                break
    return out


def _uniq_top(secs: Sequence[str], keys: Sequence[str]) -> Optional[str]:
    c = _match(secs, keys)
    if not c:
        return None
    top = min(depth(s) for s in c)
    tc = [s for s in c if depth(s) == top]
    return tc[0] if len(tc) == 1 else None


def m_sections(dev: Device) -> Dict[str, Any]:
    allp = dev.all_papers()
    n = len(allp)

    def secs_of(pid: str) -> List[str]:
        return [r[0] for r in dev.con.execute(
            "SELECT DISTINCT section FROM chunks WHERE paper_id=? "
            "AND section IS NOT NULL AND TRIM(section)<>''", (pid,))]

    cats = []
    for lab, keys in CATS.items():
        hit = uniq = pairs = viol = 0
        for pid in allp:
            ss = secs_of(pid)
            if _match(ss, keys):
                hit += 1
            s = _uniq_top(ss, keys)
            tl = list(dict.fromkeys(x for x in ss if depth(x) == 1))
            if s and s in tl:
                uniq += 1
                cs = _uniq_top(ss, CATS["结论"])
                if lab != "结论" and cs and cs in tl:
                    pairs += 1
                    if tl.index(s) > tl.index(cs):
                        viol += 1
        cats.append({"cat": lab, "has_section": hit, "n": n,
                     "unique_top": uniq,
                     "unique_rate": 100.0 * uniq / max(hit, 1),
                     "pairs": pairs, "violations": viol})
    dead = []
    for lab, keys in DEAD.items():
        hit = uniq = 0
        for pid in allp:
            ss = secs_of(pid)
            if not _match(ss, keys):
                continue
            hit += 1
            if _uniq_top(ss, keys):
                uniq += 1
        dead.append({"cat": lab, "has_section": hit, "n": n, "unique_top": uniq})
    out = {"n": n, "cats": cats, "dead": dead}
    lines = ["④ 标准结构小节：全库 %d 篇口径" % n,
             "  %-6s %10s %10s %9s %7s" % ("类别", "有小节", "顶层唯一", "唯一率", "违例")]
    for c in cats:
        lines.append("  %-6s %6d/%-3d %6d/%-3d %8.0f%% %7d"
                     % (c["cat"], c["has_section"], c["n"],
                        c["unique_top"], c["n"], c["unique_rate"],
                        c["violations"]))
    lines.append("  违例 = 顺序不变式：方法/实验/结果 排在 结论 之后")
    lines.append("  三个「精度 0.00」排除项：")
    for d in dead:
        lines.append("    %-8s 有小节 %d/%d · 顶层唯一 %d"
                     % (d["cat"], d["has_section"], d["n"], d["unique_top"]))
    return {"data": out, "lines": lines}


# ---------------------------------------------------------------- ⑤ 二级兜底

def m_level2(dev: Device) -> Dict[str, Any]:
    """二级（词级）兜底到底救回多少，救回的那些**对不对**。

    ## 为什么必须单独量

    ③ 的降级率是**按一级 0 命中**算的，因为 `indexer/search.py` 的门控
    量一级（一级有结果就返回，词级只在 0 命中时发）。
    ⇒ 那个数回答的是「**第一级**有多准」，**不是**「用户问一句有多大概率
    一无所获」。两个数都是真的，混着引用就会得出错误结论。

    ## 「救对」的判据，以及一个必须标注的坑

    对每个「二级独占救回」的论文，取二级表达式命中的块，看块文本里
    **是不是也含那个英文窄短语**（字面子串，小写比较）——
    含 = 救对了（这块确实在讲那个概念，只是一级的整词形式没命中）。

    ⚠⚠ **窄短语可能已经是被降级的**：`消融实验` 不在词表里，只因包含
    子串 `实验` 才被替换成 `"experiment"` —— 「消融」的语义整个丢了。
    这时那些块只是**含 `experiment`**，跟消融实验没关系，却会被判成「救对」。
    ⇒ 本项**逐问句**报出 `narrow` 到底是什么，并在合计里单独统计
    「窄短语被降级」的占比。⇒ **「救对」是救回质量的上界，不是净收益。**

    ## 这一版踩过的坑（别再用第一版那版）

    第一版把只在二级命中的论文挑出来（`p2 - p1`），然后去查**它有没有块
    匹配一级表达式** —— 既然按定义就不在一级集合里，这个查询**恒为空**，
    于是报出「救对 0 · 假命中 100%」。
    ⇒ 那是**拿定义去验定义**，得到的是恒等式不是事实。
    """
    from indexer.search import (_fts_query_bridged, _fts_query_body_bridged,
                                _rewrite_with_hits)
    terms = dev.terms
    allp = dev.all_papers()
    den = len(QUESTIONS) * len(allp)
    d1 = d2 = 0
    hit_t = hit_f = 0
    degraded_pairs = 0
    rows = []
    for q in QUESTIONS:
        e1 = _fts_query_bridged(q)[0]
        e2 = _fts_query_body_bridged(q)[0]
        p1, p2 = dev.pids(e1), dev.pids(e2)
        if p1 is None or p2 is None:
            raise DeviceFault("问句 %r 的 FTS 表达式不合法" % q)
        _en, hit_zh = _rewrite_with_hits(q)
        narrow = " ".join(terms[z] for z in hit_zh if z in terms).lower()
        # ⚠ 逐个核实过的降级复合词（见 DEGRADED_COMPOUNDS 的说明：
        #   **不做**自动检测 —— 自动版恒真）
        degraded_by = next((c for c in DEGRADED_COMPOUNDS if c in q), None)
        only2 = p2 - p1
        qt = qf = 0
        if narrow:
            for pid in only2:
                blocks = [r[0] or "" for r in dev.con.execute(
                    "SELECT c.text FROM chunks_fts f JOIN chunks c "
                    "ON c.id = f.chunk_id WHERE chunks_fts MATCH ? "
                    "AND f.paper_id = ? LIMIT ?", (e2, pid, BLOCKS_PER_PAPER))]
                if any(narrow in b.lower() for b in blocks):
                    qt += 1
                else:
                    qf += 1
            if degraded_by:
                degraded_pairs += len(only2)
        d1 += sum(1 for x in allp if x not in p1)
        d2 += sum(1 for x in allp if x not in p2)
        hit_t += qt
        hit_f += qf
        rows.append({"q": q, "hits": list(hit_zh), "narrow": narrow or None,
                     "degraded_by": degraded_by,
                     "only_level2": len(only2), "true": qt, "false": qf,
                     "false_pct": 100.0 * qf / max(qt + qf, 1)})
    judged = hit_t + hit_f
    out = {
        "n_questions": len(QUESTIONS), "n_papers": len(allp),
        "blocks_per_paper": BLOCKS_PER_PAPER,
        "level1_degraded": d1, "level2_degraded": d2, "den": den,
        "level1_pct": 100.0 * d1 / den,
        "level2_pct": 100.0 * d2 / den,
        "relative_drop": 100.0 * (d1 - d2) / d1 if d1 else None,
        "rescued": judged, "true": hit_t, "false": hit_f,
        "false_pct": 100.0 * hit_f / judged if judged else None,
        "degraded_narrow_pairs": degraded_pairs,
        "rows": rows,
    }
    lines = ["⑤ 二级（词级）兜底：降级率与救回精度（每篇最多看 %d 块）"
             % BLOCKS_PER_PAPER]
    for r in rows:
        flag = ("  ⚠「%s」被「%s」顶替" % (r["degraded_by"],
                                        DEGRADED_COMPOUNDS[r["degraded_by"]])
                if r["degraded_by"] else "")
        lines.append("  %-26s 窄=%-22s 救回 %4d · 救对 %4d · 救错 %4d%s"
                     % (r["q"][:24], (r["narrow"] or "—")[:22], r["only_level2"],
                        r["true"], r["false"], flag))
    lines.append("  降级率  一级口径 %d/%d = %.2f%%" % (d1, den, out["level1_pct"]))
    lines.append("          含二级   %d/%d = %.2f%%  ⇒ 相对降幅 %.0f%%"
                 % (d2, den, out["level2_pct"], out["relative_drop"] or 0.0))
    lines.append("  二级独占救回 %d 对：救对 %d · 救错 %d ⇒ 假命中 %.0f%%"
                 % (judged, hit_t, hit_f, out["false_pct"] or 0.0))
    if degraded_pairs:
        lines.append("  ⚠ 其中 %d 对的「窄短语」是被更短子串顶替的"
                     "（逐个核实的复合词，见 DEGRADED_COMPOUNDS）"
                     % degraded_pairs)
        lines.append("    ⇒ 剔除后**可靠救对** = %d − %d = %d（占救回 %d 的 %.0f%%）"
                     "；上面那个 %.0f%% 假命中率是**下界**（上界是这些救对全错）"
                     % (hit_t, degraded_pairs, hit_t - degraded_pairs, judged,
                        100.0 * (hit_t - degraded_pairs) / max(judged, 1),
                        out["false_pct"] or 0.0))
    return {"data": out, "lines": lines}


MEASURES = {"baseline": m_baseline, "terms": m_terms,
            "degradation": m_degradation, "level2": m_level2,
            "sections": m_sections}


# ---------------------------------------------------------------- 主流程


def corpus_fp(db_path: str) -> Dict[str, Any]:
    """这份库的检索语料指纹 —— **走生产那一套，不重写一遍**。

    ⚠ `corpus_fingerprint()` 自己不收路径，它先读 `PAPERS_DB`
    （`harness/corpus.py::_resolve_db_path`）⇒ 这里临时喂它。
    另写一份 sha256 就是副本，副本测不出生产代码的回归。
    """
    prev = os.environ.get("PAPERS_DB")
    os.environ["PAPERS_DB"] = str(db_path)
    try:
        from benchmarks.harness.corpus import corpus_fingerprint
        return corpus_fingerprint()
    finally:
        if prev is None:
            os.environ.pop("PAPERS_DB", None)
        else:
            os.environ["PAPERS_DB"] = prev


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--json", action="store_true", help="只输出机读 JSON")
    ap.add_argument("--only", nargs="*", choices=ALL_MEASUREMENTS,
                    default=None, help="只跑这些项（默认全跑）")
    ap.add_argument("--expect-md5", default=None,
                    help="期望的库 md5；不匹配时照常报数但顶到最前面告警。"
                         "⚠ md5 变**不等于**换了语料（补向量就会），"
                         "要判可比性请用 --expect-corpus")
    ap.add_argument("--expect-corpus", default=None,
                    help="期望的语料 ids_sha256；**这才是「同一套语料」的判据**，"
                         "只有它对不上才会说「不可直接比」")
    args = ap.parse_args(argv)

    # ⚠ 仓库根从**脚本自身位置**推导，不靠 cwd。
    #   原来只在「没传 --db」时 `insert(0, os.path.abspath("."))` ——
    #   于是传了 `--db`（或从别的目录跑）就 `ModuleNotFoundError: indexer`。
    #   判据 `tests/scripts/test_measure_retrieval.py` 第一轮就撞上了。
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

    if args.db:
        db_path = os.path.abspath(args.db)
    else:
        from core.paths import resource_root
        db_path = str(resource_root() / "memory_store" / "papers.db")
    if not os.path.exists(db_path):
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3

    t0 = time.time()
    want = args.only or list(ALL_MEASUREMENTS)
    try:
        dev = Device(db_path)
        payload: Dict[str, Any] = {"md5": dev.md5_before, "db": db_path}
        lines: List[str] = []
        # ⚠⚠ 语料身份与文件身份是**两件事**（同 `measure_lastseg.py`）。
        #   md5 变 ≠ 换了语料：补 embedding 向量就会改 md5，而论文集合、
        #   块集合一个字没动 ⇒ 原实现那句「论文库变过了 ⇒ **不可直接比**」
        #   是由 md5 **推断**出来的，那个推断是错的。
        # ⇒ 只有 --expect-corpus 对不上才允许说「不可直接比」。
        fp = corpus_fp(db_path)
        ids = fp.get("ids_sha256") or ""
        payload["corpus"] = fp
        if args.expect_corpus and args.expect_corpus != ids:
            lines.append("⚠⚠ 语料指纹 %s ≠ 期望 %s"
                         % (ids[:12] or "（读不到）", args.expect_corpus[:12]))
            lines.append("    换过语料了 ⇒ 下面的数与文档里的旧数**不可直接比**。")
            lines.append("    要更新文档请在**同一语料**上重跑，而不是改数字。")
        if args.expect_md5 and args.expect_md5 != dev.md5_before:
            lines.append("⚠⚠ 库 md5 %s ≠ 期望 %s —— 文件被改过"
                         % (dev.md5_before[:12], args.expect_md5[:12]))
            lines.append("    当前语料指纹 %s（%s 篇 / %s 块）"
                         % (ids[:12] or "（读不到）", fp.get("papers"),
                            fp.get("chunks")))
            lines.append("    ⚠ md5 变**不等于**换了语料 —— 补 embedding 向量就会这样，")
            lines.append("      那时下面的数仍然完全可比。")
            lines.append("      要真判可比性请用 --expect-corpus <ids_sha256>。")
        # ⚠ 语料身份常驻：md5 会因补向量而变，它**回答不了**
        #   「这组数对应哪一套语料」。
        # ⚠ `corpus_scope_line` 与 `corpus_fingerprint` 同源 ——
        #   别处再抄一份就会和 corpus.py 的口径分家（这就是它被抽出来的原因）。
        from benchmarks.harness.corpus import corpus_scope_line
        # ⚠⚠ `%` 比逗号优先：不加这对括号会解析成
        #   `("…%s · %s" % x), corpus_scope_line(fp)`
        # ⇒ 运行期 `TypeError: not enough arguments for format string`。
        #   `ast.parse` **照样通过**（它是合法表达式），所以只能真跑发现。
        lines.append("语料指纹 %s · %s"
                     % (ids[:12] or "（读不到）", corpus_scope_line(fp)))
        for name in want:
            got = MEASURES[name](dev)
            payload[name] = got["data"]
            lines.extend(got["lines"])
        dev.verify_unchanged()
        payload["elapsed_s"] = round(time.time() - t0, 1)
    except DeviceFault as e:
        print("✗ 装置故障（不报数）：%s" % e, file=sys.stderr)
        return 2
    finally:
        try:
            dev.close()                                    # type: ignore[has-local-type]
        except (NameError, UnboundLocalError):
            pass

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True))
    else:
        print("=" * 78)
        print("论文库检索能力测量 · md5 %s" % dev.md5_before)
        print("=" * 78)
        print("\n".join(lines))
        print("\n用时 %.1f 秒 · 库全程只读（mode=ro + query_only，md5 前后一致）"
              % payload["elapsed_s"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
