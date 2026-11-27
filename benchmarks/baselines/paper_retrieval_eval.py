"""论文检索评测：拿真库量**真实问题**的召回，而不是凭印象说"效果不错"。

## 为什么需要它

2026-10-02 修过中→英术语桥接（`4c16f9f` 那一批），当时量的是
「注意力机制 / graph neural network」这类**词对词**的对照，结论是持平。
但那不是用户会问的问题。研究者问的是：

    「怎么让 LLM 的输出更可控」
    「训练大模型时怎么防止灾难性遗忘」
    「RAG 召回不准怎么定位」

这些是**句子**，不是术语。桥接对它们有没有用、句子级的召回到底如何，
**从来没量过** —— 而这正是产品的核心。

## 金标怎么来的（不靠我拍脑袋）

对每个"概念"从真库里找**标题或摘要里出现该概念**的论文，取前若干篇做金标。
所以金标是"库里确实存在且确实在讲这个的论文"，不是我凭记忆写的 id。

## 口径纪律

- 量的是**生产函数**（`PaperRetriever.retrieve`），不自己重写查询。
  自己抄一份曾经得出过"中文 0 召回"的错误结论。
- 中英成对：同一个概念用中文问和英文问，**比值**才是有意义的指标。
  单看中��或单看英文都可能只是这批词好打。
- 每一档都报 `k`，不只报"大概能找到"。

真库 `memory_store/papers.db` **全程只读**。
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Tuple

# ⚠ parents[2] 才是仓库根：文件在 assistant/benchmarks/baselines/ 下。
#   写成 parents[1] 会拿到 .../assistant/benchmarks，DB 路径跟着错，
#   报出来的是 `unable to open database file` —— 与"库坏了"无关。
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DB = ROOT / "memory_store/papers.db"

# 概念 → (英文写法, 中文写法, 判定"这篇在讲它"的正则)
# 覆盖研究者真实会问的四类：方法、机制、问题、数据/评测
CONCEPTS: List[Tuple[str, str, str]] = [
    # ── 方法类 ──
    ("multi-agent reinforcement learning", "多智能体强化学习", r"multi[- ]agent"),
    ("diffusion model", "扩散模型", r"diffusion model|denoising diffusion|\bDDPM\b"),
    ("graph neural network", "图神经网络", r"graph neural network|\bGNN\b|message passing"),
    ("mixture of experts", "混合专家", r"mixture[- ]of[- ]experts|\bMoE\b"),
    ("retrieval augmented generation", "检索增强生成", r"retrieval[- ]augmented|\bRAG\b"),
    ("chain of thought", "思维链", r"chain[- ]of[- ]thought|\bCoT\b"),
    ("knowledge distillation", "知识蒸馏", r"knowledge distillation|distillation"),
    # ── 机制类 ──
    ("attention mechanism", "注意力机制", r"attention"),
    ("positional encoding", "位置编码", r"positional (?:encoding|embedding)"),
    ("reward model", "奖励模型", r"reward model|\bRLHF\b|RL from human feedback"),
    ("catastrophic forgetting", "灾难性遗忘", r"catastrophic forgetting"),
    # ── 问题类 ──
    ("hallucination", "幻觉", r"hallucinat\w+"),
    ("factual consistency", "事实一致性", r"factual (?:consistency|correctness)"),
    ("out of distribution", "分布外", r"out[- ]of[- ]distribution|\bOOD\b"),
    ("data contamination", "数据污染", r"data contamination|contaminated benchmark"),
    # ── 评测 / 工程类 ──
    ("benchmark evaluation", "基准评测", r"benchmark"),
    ("instruction tuning", "指令微调", r"instruction[- ]tuning|instruction[- ]following"),
    ("long context", "长上下文", r"long[- ]context|context window"),
    ("simulator", "仿真环境", r"simulator|simulation environment"),
    ("embodied agent", "具身智能", r"embodied"),
    ("world model", "世界模型", r"world model"),
]

# 金标最少要这么多篇才有意义：金标=1 时 recall 只能是 0 或 1，
# 18 个概念里 6 个金标为 1，指标就退化成了"命中过没有"。
MIN_GOLD = 5
GOLD_CAP = 60

KS = (5, 10, 20)


def _ro() -> sqlite3.Connection:
    """只读打开真库。

    ⚠ URI 要用 `Path.as_uri()`（file:///… 三斜杠）。手写
    `f"file:{DB}?mode=ro"` 在 DB 是绝对路径时给出的是
    `file:/Users/…` —— sqlite 打不开，报
    `unable to open database file`（实测 2026-10-02）。
    """
    return sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)


def build_gold(conn: sqlite3.Connection, pattern: str) -> List[str]:
    """按概念的正则从**全文块**里取金标论文 id。

    ⚠⚠ 金标必须与检索器**同一口径**（2026-10-02 实测踩过）：

      第一版拿 `papers.title / papers.abstract` 判"这篇在讲 X"，
      而 `retrieve()` 搜的是 `chunks.text`（全文块）。于是

        「注意力机制」的真库金标 = **0 篇**（标题摘要里没人写 attention），
        但检索器能召回 376 篇正文里讲了注意力的论文。

      把那 376 篇判成"漏召"是**方法论错误**，不是检索的错。
      改成按 `chunks` 建金标后：attention 376 / GNN 62 / diffusion 71。

    另：不再 `ORDER BY id` —— 那是按 id 字典序取前 N，会系统性地偏向
    `10.1101/…` 开头的那两篇 biorxiv，gold 就不是"所有讲 X 的论文"
    而是"id 排最前的 N 篇讲 X 的论文"。
    """
    rx = re.compile(pattern, re.I)
    counts: Dict[str, int] = {}
    for pid, text in conn.execute("SELECT paper_id, text FROM chunks"):
        if rx.search(text or ""):
            counts[pid] = counts.get(pid, 0) + 1
    # 出现次数多的排前面：讲得多的更像"这篇的主题就是这个"
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [pid for pid, _ in ranked[:GOLD_CAP]]


def retrieve_ids(query: str, k: int) -> List[str]:
    """走**产品路径** `retrieve_sources_detailed`，不是裸检索器。

    ⚠ 这是 2026-10-02 修的第二个 harness 错位：第一版直接调
      `PaperRetriever.retrieve()`，而聊天真正走的是
      `chat.retrieve_sources_detailed()` —— 后者才有按论文去重
      （`RAG_DEDUPE_FACTOR` over-fetch）。
      量裸检索器时 `unique@4` 只有 2.29 篇，用户实际拿到的是去重后的数。
      **指标必须落在用户走的那条路上**，否则量的是没人用的路径。
    """
    import os

    from app.backend.chat import retrieve_sources_detailed

    old_dir = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        src, status = retrieve_sources_detailed(query, k)
    finally:
        if old_dir is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old_dir
    return [str(x.get("paper_id")) for x in src if x.get("paper_id")]


def _smoke() -> None:
    """开跑前的自检：先证明这条链路能取到东西，再信任何比率。"""
    ids = retrieve_ids("graph neural network", 4)
    assert ids, (
        "产品路径返回 0 条 —— 先怀疑 harness（取字段取错 / 库路径错 / "
        "ASSISTANT_DATA_DIR 没生效），不要急着下「检索坏了」的结论")
    dup = len(ids) != len(set(ids))
    assert not dup, f"产品路径仍然给出重复论文：{ids}"
    print(f"[自检] retrieve_sources_detailed('graph neural network', 4) → "
          f"{len(ids)} 条 / {len(set(ids))} 篇，例如 {ids[0]}")


def evaluate(k: int = 4) -> Dict[str, object]:
    """量**产品真正给用户看的东西**。

    ⚠⚠ 指标设计（2026-10-02 踩过一次坑，写下来免得再犯）：

    第一版报 `recall@20`，金标最多 60 篇。**recall@20 的理论上限只有
    20/60 = 0.33**，所以实测的 0.145 不是"漏召 85%"，而是"打到了上限的 44%"。
    用一个被 k 封顶的指标去判断"检索好不好"，数字越小反而看着越糟 ——
    方向都是错的。

    用户在聊天里实际看到的是 **`RAG_TOP_K = 4` 条**引用。所以：

      **precision@k** = 召回的 k 条里有多少真在讲这个概念。
          这才是"我提问时它给我看的 4 条出处靠不靠谱"。
      **recall@k**    = 金标 ≤ k 时才有意义（needle 式）。
          这里金标远大于 k，所以只作为参考列，**不作为结论**。
      **unique@k**    = k 条里有多少**篇不同论文**。
          引用位被同一篇的多个片段占掉，是本轮修的那个 bug。
    """
    conn = _ro()
    rows: List[Dict[str, object]] = []
    try:
        for en, zh, pattern in CONCEPTS:
            gold = build_gold(conn, pattern)
            if len(gold) < MIN_GOLD:
                rows.append({"en": en, "zh": zh, "gold": len(gold),
                             "note": f"全文只命中 {len(gold)} 篇（< {MIN_GOLD}），跳过"})
                continue
            g = set(gold)
            en_ids = retrieve_ids(en, k)
            zh_ids = retrieve_ids(zh, k)
            rows.append({
                "en": en, "zh": zh, "gold": len(g),
                "en_p": len(g & set(en_ids)) / max(1, len(en_ids)),
                "zh_p": len(g & set(zh_ids)) / max(1, len(zh_ids)),
                "en_u": len(set(en_ids)),
                "zh_u": len(set(zh_ids)),
                "en_recall": len(g & set(en_ids)) / min(len(g), k),
                "zh_recall": len(g & set(zh_ids)) / min(len(g), k),
            })
    finally:
        conn.close()

    usable = [r for r in rows if r["gold"] >= MIN_GOLD]

    def mean(key):
        vals = [r[key] for r in usable]
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    return {
        "k": k,
        "concepts": len(usable),
        "precision_en": mean("en_p"),
        "precision_zh": mean("zh_p"),
        "unique_en": mean("en_u"),
        "unique_zh": mean("zh_u"),
        "rows": rows,
    }


if __name__ == "__main__":
    k = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    _smoke()
    rep = evaluate(k)
    print(f"概念 {rep['concepts']} 个，k={k}（= 聊天里实际给的 RAG_TOP_K）")
    print(f"  precision@{k}  英文 {rep['precision_en']:.3f}   中文 {rep['precision_zh']:.3f}")
    print(f"  unique@{k}     英文 {rep['unique_en']:.2f} 篇  中文 {rep['unique_zh']:.2f} 篇")
    print()
    print(f"{'概念':<36}{'金标':>5}{'英P':>6}{'中P':>6}{'英篇':>6}{'中篇':>6}")
    for r in rep["rows"]:
        if r["gold"] < MIN_GOLD:
            print(f"{r['en']:<36}{r['gold']:>5}{'-':>6}{'-':>6}{'-':>6}{'-':>6}   {r.get('note','')}")
            continue
        flag = '  ⚠中文为 0' if r["zh_p"] == 0 else ('  ⚠英文为 0' if r["en_p"] == 0 else '')
        print(f"{r['en']:<36}{r['gold']:>5}{r['en_p']:>6.2f}{r['zh_p']:>6.2f}"
              f"{r['en_u']:>6}{r['zh_u']:>6}{flag}")
