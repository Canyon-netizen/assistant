"""基线评分器（G1）：准确率/延迟/成本计算。

三种打分方式：
- exec：跑测试断言
- exact：精确匹配
- rubric：LLM 判分

统计：
- 按题目类型（paper/code/math）分组统计
- 计算框架增益（相对裸模型）
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def load_results(results_path: str) -> List[Dict[str, Any]]:
    """加载评测结果 JSONL。"""
    with open(results_path, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def is_evaluated(row: Dict[str, Any]) -> bool:
    """这一行**真的被评测过**吗？——全模块唯一的判据。

    为什么必须是函数而不是各写各的：2026-10-01 修过一次「同一份数据、
    两个不同分数」的缺陷（compute_accuracy 给 40%、compute_stats 给 80%），
    靠的是让两处**写一样的条件**。那靠自觉，不靠结构 ——
    2026-10-02 给 compute_coverage 加上 `model == "dry-run"` 判据时，
    compute_accuracy 立刻和它分叉，同一份数据又出现两个数：
    coverage 说「0 题评测过」，accuracy 却给「0.0%」。
    条件收进一个函数，分叉就不可能发生了。

    三种「没测过」：
    - `score is None`：judge 没给出分
    - 有 error：生成答案或打分时抛了
    - `model == "dry-run"`：管线自检，压根没调模型
      （2026-09-20 旧版 runner 写的是 `score: 0.0` + `error: ""`，
        只看前两个判据会被当成「测了、全错」）
    """
    if row.get("score") is None or row.get("error"):
        return False
    return row.get("model") != "dry-run"


def compute_accuracy(results: List[Dict[str, Any]]) -> Optional[float]:
    """计算平均准确率。

    ⚠ 只对**被评测过**的题求平均，判据用 `is_evaluated` —— 与
    compute_coverage 共用同一个函数，不允许两处各写一份。
    2026-10-01 实测过条件不一致的后果：同一份数据算出两个分数
    （40% vs 80%），「没人知道该信哪个」比一个错的数更糟。

    ⚠ 2026-10-01 补这一层：空集曾返回 0.0，于是 CLI 对一份 50/50 全未评测
    的 dry-run 产物打印「准确率: 0.0%」。0.0 的含义是「测了、全错」，
    而真相是「一次都没测」。同一个 runner 走 summarize 出口时说的是
    「无可计分结果：50/50 未评测（dry_run×50）」——两个出口说两句话。
    """
    scored = [r for r in results if is_evaluated(r)]
    if not scored:
        return None
    return sum(r["score"] for r in scored) / len(scored)


def compute_latency(results: List[Dict[str, Any]]) -> int:
    """计算平均延迟（毫秒）。"""
    if not results:
        return 0
    latencies = [r["latency_ms"] for r in results if r.get("latency_ms")]
    return sum(latencies) // len(latencies) if latencies else 0


def compute_coverage(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """有多少题**真的被评测过**。

    为什么必须单独算：score=None 的题不是「答错」，是「没测」
    （judge 挂了 / dry-run / 生成答案时抛异常）。
    2026-10-01 实测：50 题 RAG 基线里 20 道 paper 题 judge 全挂，
    旧代码按 0 分计入分类型平均，paper 一栏显示 0.0%——
    读起来像「RAG 在论文类问题上全军覆没」，实际是「一题都没测」。

    返回值里 evaluated/unevaluated 让调用方能区分这两种 0。

    ⚠ 2026-10-02 补：`model == "dry-run"` 的行**无论 score 是什么都算没测**。
    上面 docstring 早就把 dry-run 列为「没测」，但旧实现只认 `score is None`，
    声明的意图没实现。而本仓真的存在过一份**踩中这个洞**的入库产物：
    `benchmarks/results/bare-qwen3_8b.jsonl`（2026-09-20，旧版 runner 写的）
    50 行全是 `model: "dry-run"` 却 `score: 0.0` + `error: ""`，
    于是报告渲染成「裸模型 50/50 覆盖、0.0%、0ms」——
    一份**没跑过任何模型**的管线自检，被当成「本地模型基线 0 分」端上桌。
    （该文件已改名 bare-dryrun-selftest.jsonl 并按现版 runner 重新生成。）
    现在的 runner 写 `score: null` + `error: "dry_run"`，本来就能被识破；
    这里再加一道，是为了**陈旧产物和外部产物**同样识破。
    判据本身在 `is_evaluated` 里，与 compute_accuracy 共用。
    """
    def _没测(r: Dict[str, Any]) -> bool:
        return not is_evaluated(r)

    total = len(results)
    evaluated = [r for r in results if not _没测(r)]
    reasons: Dict[str, int] = {}
    for r in results:
        if not _没测(r):
            continue
        if r.get("error"):
            key = str(r["error"]).split(":")[0]
        elif r.get("score") is None:
            key = "unknown"
        else:
            # 有分、没报错，但 model 是 dry-run —— 旧版 runner 留下的形状。
            # 不给它一个 key 的话 unevaluated 会是 50 而 reasons 是空的，
            # 报告里就会出现「没评测 50 题」却不知道为什么。
            key = "dry-run"
        reasons[key] = reasons.get(key, 0) + 1
    return {
        "total": total,
        "evaluated": len(evaluated),
        "unevaluated": total - len(evaluated),
        "coverage": (len(evaluated) / total) if total else 0.0,
        "reasons": reasons,
    }


def compute_by_type(results: List[Dict[str, Any]]) -> Dict[str, float]:
    """按题目类型（paper/code/math）统计准确率。

    ⚠ 只对**被评测过**的题取平均。没评测的题（score=None）不能按 0 分算 ——
    那是把「没测」说成「答错」。某一类一题都没测过时，这里干脆**不出现**，
    调用方负责渲染成「—」而不是 0.0%。
    """
    by_type: Dict[str, List[float]] = {}
    for r in results:
        if r.get("score") is None or r.get("error"):
            continue
        qid = r.get("qid", "")
        for t in ["paper", "code", "math"]:
            if qid.startswith(t):
                by_type.setdefault(t, []).append(r["score"])
                break
    return {t: sum(scores) / len(scores) for t, scores in by_type.items()}


def compute_type_coverage(results: List[Dict[str, Any]]) -> Dict[str, int]:
    """每一类各有多少题**被评测过**。用来区分「0.0%」和「没测」。"""
    out: Dict[str, int] = {}
    for r in results:
        if r.get("score") is None or r.get("error"):
            continue
        qid = r.get("qid", "")
        for t in ["paper", "code", "math"]:
            if qid.startswith(t):
                out[t] = out.get(t, 0) + 1
                break
    return out


def compute_gain(baseline: Optional[float],
                 enhanced: Optional[float]) -> Tuple[Optional[float], str]:
    """计算相对增益。**任一侧无定义时返回 (None, "N/A")**，不返回 0.0。

    三种「算不出」都必须归到 None：
      · baseline is None —— 基线一题没测过，没有分母
      · baseline == 0.0 —— 测了、确实是 0%，(x-0)/0 无定义
      · enhanced is None —— 对比组一题没测过

    ⚠ 2026-10-01 实测到的两个坑：
      ① generate_report 曾用 `enhanced=0` 表示「这一组根本没跑」，
         旧实现算出 (0-0.5)/0.5 = **-100.0%** —— 给一个从未测过的
         RAG 组编造了「框架让成绩掉了 100%」的结论。
      ② 返回值第一个槽写 0.0 而 desc 写 "N/A"，自相矛盾：
         既然承认无定义，数字槽就不该再假装有定义。
    """
    if baseline is None or enhanced is None or baseline <= 0:
        return None, "N/A"
    gain = (enhanced - baseline) / baseline * 100
    desc = f"+{gain:.1f}%" if gain > 0 else f"{gain:.1f}%"
    return gain, desc


def compute_cost_estimate(results: List[Dict[str, Any]],
                          llm_cost_per_1k: float = 0.002) -> Dict[str, float]:
    """估算 API 成本（基于 token 计数粗估）。"""
    total_tokens = 0
    for r in results:
        ans = r.get("answer", "")
        total_tokens += len(ans) // 4  # 粗估 4 字符/token
    return {
        "estimated_tokens": total_tokens,
        "estimated_cost": total_tokens / 1000 * llm_cost_per_1k,
    }


def _cell(by_type: Dict[str, float], key: str) -> str:
    """一题都没测过的类别渲染成「—」。

    渲染成 0.0% 等于宣称「这类题全错」，而事实是「这类题没测」。
    这两句话对读者的行动指令完全相反。
    """
    if key not in by_type:
        return "—"
    return f"{by_type[key]:.1%}"


def _pct(v: Optional[float]) -> str:
    """总平均分的渲染：None（未评测）画成「未评测」，绝不画成 0.0%。

    与 _cell() 同一个理由，只是作用在总平均上：那一句「这类题全错」
    和「这类题没测」对读者是两条相反的行动指令。
    """
    return "未评测" if v is None else f"{v:.1%}"


def _cov(results: List[Dict[str, Any]]) -> str:
    c = compute_coverage(results)
    return "%d/%d" % (c["evaluated"], c["total"])


def generate_report(baseline_results: List[Dict[str, Any]],
                    rag_results: Optional[List[Dict[str, Any]]] = None,
                    tools_results: Optional[List[Dict[str, Any]]] = None,
                    model: str = "qwen3:8b") -> str:
    """生成 Markdown 报告。"""
    lines = [
        f"# 基线报告",
        "",
        f"**模型**: {model}",
        f"**日期**: 2026-09-25",
        "",
        "## 三组对比",
        "",
        "| 组 | 覆盖 | 平均分 | paper | code | math | 平均延迟 |",
        "|----|------|--------|-------|------|------|---------|",
    ]

    # 裸模型
    bare_acc = compute_accuracy(baseline_results)
    bare_lat = compute_latency(baseline_results)
    bare_type = compute_by_type(baseline_results)
    lines.append(f"| 裸模型 | {_cov(baseline_results)} | "
                  f"{_pct(bare_acc)} | "
                  f"{_cell(bare_type, 'paper')} | "
                  f"{_cell(bare_type, 'code')} | "
                  f"{_cell(bare_type, 'math')} | {bare_lat}ms |")

    # +RAG
    rag_acc: Optional[float] = None
    if rag_results:
        rag_acc = compute_accuracy(rag_results)
        rag_lat = compute_latency(rag_results)
        rag_type = compute_by_type(rag_results)
        gain, _ = compute_gain(bare_acc, rag_acc)
        lines.append(f"| +RAG | {_cov(rag_results)} | "
                      f"{_pct(rag_acc)} | "
                      f"{_cell(rag_type, 'paper')} | "
                      f"{_cell(rag_type, 'code')} | "
                      f"{_cell(rag_type, 'math')} | {rag_lat}ms |")

    # +Tools
    tools_acc: Optional[float] = None
    if tools_results:
        tools_acc = compute_accuracy(tools_results)
        tools_lat = compute_latency(tools_results)
        tools_type = compute_by_type(tools_results)
        gain, _ = compute_gain(bare_acc, tools_acc)
        lines.append(f"| +Tools | {_cov(tools_results)} | "
                      f"{_pct(tools_acc)} | "
                      f"{_cell(tools_type, 'paper')} | "
                      f"{_cell(tools_type, 'code')} | "
                      f"{_cell(tools_type, 'math')} | {tools_lat}ms |")

    # 增益必须用**整组准确率**，不能拿某一题的分充数，也不能拿 0 充「没跑」。
    # 旧实现 `tools_results[0]['score']` 取的是第一题的分数：
    # 2026-10-01 实测一组真实均值 0.25 的数据，结论行报的是 +0.0%（真值 -50.0%）；
    # 而 `compute_gain(bare_acc, 0)` 又给从未跑过的 RAG 组编造出 -100.0%。
    gain_bits = []
    for label, rs, acc in (("+RAG", rag_results, rag_acc),
                           ("+Tools", tools_results, tools_acc)):
        gain_bits.append("%s = %s" % (
            label, "未跑" if rs is None else compute_gain(bare_acc, acc)[1]))

    unmeasured = [n for n, rs in
                  (("裸模型", baseline_results), ("+RAG", rag_results or []),
                   ("+Tools", tools_results or []))
                  if rs and compute_coverage(rs)["unevaluated"]]
    lines.extend([
        "",
        "## 结论",
        "",
        "- 框架增益：" + "，".join(gain_bits),
    ] + ([f"  - ⚠ {n} 有题未评测（judge/依赖不可用），该行数字只反映被测的子集"
          for n in unmeasured] if unmeasured else []) + [
        "- 下一步：",
    ])

    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="基线评分器")
    ap.add_argument("--results", required=True, help="结果 JSONL 路径")
    args = ap.parse_args()

    results = load_results(args.results)
    print(f"准确率: {_pct(compute_accuracy(results))}")
    print(f"延迟: {compute_latency(results)}ms")
    print(f"按类型: {compute_by_type(results)}")
