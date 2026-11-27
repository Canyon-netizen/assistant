"""基线报告生成器（G1）：Markdown + JSON 报告输出。

用法（两种都可用）：
    python3 -m benchmarks.baselines.report --bare benchmarks/results/bare-*.jsonl
    python3 benchmarks/baselines/report.py --bare benchmarks/results/bare-*.jsonl

⚠ 2026-10-01：上面第二种（脚本直跑）曾经**必然崩溃** ——
ModuleNotFoundError: No module named 'benchmarks'。原因是 compute_stats 里
那句延迟导入 `from benchmarks.baselines.scorer import ...`：脚本直跑时
sys.path[0] 是 benchmarks/baselines/，包根本不在路径上。
同目录的 runner.py 早就做了 sys.path 注入，只有这里漏了，
于是 docstring 里写给用户的那条命令一次都没跑通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def load_results(path: str) -> List[Dict[str, Any]]:
    """加载单或多文件结果。"""
    results = []
    for p in Path(path).parent.glob(Path(path).name):
        with open(p, encoding="utf-8") as f:
            results.extend(json.loads(ln) for ln in f if ln.strip())
    return results


def describe_model(results: List[Dict[str, Any]]) -> Optional[str]:
    """从结果数据里读出**被评测的**模型名，读不出就返回 None。

    ⚠ 2026-10-02：原来报告头的「**模型**」是 `--model` 的默认值 `qwen3:8b`，
    写死在 argparse 里。实测一份**纯 --dry-run、根本没调过任何模型**的产物，
    渲染出来的报告照样写着「**模型**: qwen3:8b」。
    评测报告断言一个它没测过的模型，比没有这个字段更糟 ——
    读者会拿它当「本地模型基线」和别的组比。

    只统计**真被评测过**的行（`score is not None`）：一份全 dry-run 的产物
    读出来的应该是 None，也就是「没测过任何模型」，而不是把 model 字段
    里的字面量 "dry-run" 当成一个模型名报上去。
    """
    names = {r.get("model") for r in results
             if r.get("model") and r.get("score") is not None and not r.get("error")}
    names.discard("dry-run")
    if len(names) == 1:
        return names.pop()
    if not names:
        return None
    return "、".join(sorted(names))


def compute_stats(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """计算统计数据。

    ⚠ accuracy 在**一题都没被评测过**时是 None，不是 0.0。
    2026-10-01 实测：CLI 对一份 50/50 全 dry-run 的产物渲染出
    「| 裸模型 | 0/50 | 0.0% | — | — | — | 0ms |」——
    同一行里「0/50 被评测」和「平均分 0.0%」互相打脸。
    """
    if not results:
        return {"accuracy": None, "latency_ms": 0, "by_type": {},
                "total": 0, "evaluated": 0, "unevaluated": 0,
                "coverage": 0.0, "unevaluated_reasons": {},
                "model": None}

    from benchmarks.baselines.scorer import (
        compute_accuracy, compute_by_type, compute_coverage, compute_latency,
    )
    cov = compute_coverage(results)
    return {
        # 直接复用 scorer.compute_accuracy，而不是在这里再抄一遍求平均。
        # 抄第二份正是 2026-10-01 那个「同一份数据、两个数」缺陷的成因：
        # 两份实现在空集时给出不同答案（compute_accuracy 40% vs 本函数 80%）。
        # 只有一个实现，就没有对不上的可能。
        "accuracy": compute_accuracy(results),
        "latency_ms": compute_latency(results),
        "by_type": compute_by_type(results),
        "total": len(results),
        "evaluated": cov["evaluated"],
        "unevaluated": cov["unevaluated"],
        "coverage": cov["coverage"],
        "unevaluated_reasons": cov["reasons"],
        # 模型名放进 stats，而不是留在渲染时才传进来。
        # 2026-10-02：原来它只经 `main()` 的局部变量传给 generate_markdown，
        # 于是任何**别的**调用方（直接调 generate_markdown、或将来的
        # generate_json）拿到的头部都是「未提供」——数据在手上却报不出来。
        # 放进 stats 之后，头部就成了数据的函数，不会和产物分叉。
        "model": describe_model(results),
    }


def _cell(stats: Dict, key: str) -> str:
    """没测过的类别渲染成「—」而不是 0.0%。

    「这类题全错」和「这类题没测」对读者是两条相反的行动指令，
    表格必须能把它们区分开。
    """
    if key not in stats.get("by_type", {}):
        return "—"
    return f"{stats['by_type'][key]:.1%}"


def _acc(stats: Dict) -> str:
    """总平均分：一题没测过 → 「未评测」，不画成 0.0%。

    和 _cell() 同理。旧实现 `st["accuracy"] * 100` 配 `%.1f%%`：
    accuracy 改成 None 之后这里会直接 TypeError 崩掉整个报告。
    """
    a = stats.get("accuracy")
    return "未评测" if a is None else "%.1f%%" % (a * 100)


def _cov(stats: Dict) -> str:
    return "%d/%d" % (stats.get("evaluated", 0), stats.get("total", 0))


def format_table(bare: Dict, rag: Optional[Dict] = None,
                tools: Optional[Dict] = None) -> str:
    """生成 Markdown 对比表格。"""
    lines = [
        "| 组 | 覆盖 | 平均分 | paper | code | math | 平均延迟 |",
        "|----|------|--------|-------|------|------|---------|",
    ]

    def _row(label: str, st: Dict) -> str:
        return "| %s | %s | %s | %s | %s | %s | %dms |" % (
            label, _cov(st), _acc(st),
            _cell(st, "paper"), _cell(st, "code"), _cell(st, "math"),
            st["latency_ms"])

    # 裸模型
    lines.append(_row("裸模型", bare))

    if rag:
        lines.append(_row("+RAG", rag))

    if tools:
        lines.append(_row("+Tools", tools))

    return "\n".join(lines)


def compute_gains(bare: Dict, rag: Optional[Dict] = None,
                  tools: Optional[Dict] = None) -> Dict[str, str]:
    """计算框架增益。**任何一侧未评测就不产出这一条**，而不是产出 0%。

    旧实现 `base = bare.get("accuracy", 0)` + `if rag and base > 0`：
    accuracy 改成 None 之后 `None > 0` 会直接 TypeError。
    这里与 scorer.compute_gain 判据一致（None / 0 分母都算无定义）。
    """
    gains = {}
    base = bare.get("accuracy")

    for key, st in (("rag", rag), ("tools", tools)):
        if not st:
            continue
        other = st.get("accuracy")
        if base is None or other is None or base <= 0:
            continue
        gain = (other - base) / base * 100
        gains[key] = f"+{gain:.1f}%" if gain > 0 else f"{gain:.1f}%"

    return gains


def generate_markdown(bare: Dict, rag: Optional[Dict] = None,
                     tools: Optional[Dict] = None,
                     model: Optional[str] = None,
                     date: Optional[str] = None) -> str:
    """生成 Markdown 报告。

    ⚠ `model` / `date` 默认 None = 「数据里读不出来」，渲染成 `—`，
    **不再默认 qwen3:8b / 2026-09-25**。这两个字段曾经是硬编码字面量
    （`--model` 的默认值 + f-string 里的日期），意味着无论你跑的是什么模型、
    哪一天，报告都会署上同一个名字和同一个日期。2026-10-02 实测：
    一份纯 dry-run、没调过任何模型的产物，生成的报告照样写着
    「**模型**: qwen3:8b / **日期**: 2026-09-25」。

    评测报告的头部必须是**数据**的一部分，不能是模板的一部分 ——
    署上一个没测过的模型名，比不写这个字段更糟。
    """
    gains = compute_gains(bare, rag, tools)

    if model:
        模型行 = model
    elif bare.get("model"):
        # 数据里读出来的（compute_stats 带过来的），比模板可信
        模型行 = bare["model"]
    elif bare.get("evaluated", 0) == 0:
        # 一题都没评测过 ⇒ 产物里没有任何模型信息可报。
        # 不能退而报 model 字段的字面值：那行数据自己的 model 写的就是
        # "dry-run"，把它当模型名报上去等于换个姿势撒谎。
        模型行 = "—（本次没有一题被评测过；产物里没有模型信息）"
    else:
        模型行 = "—（未提供；用 --model 指定）"

    日期行 = date or "—（产物里没有时间戳；用 --date 指定）"

    md = f"""# 基线报告

**模型**: {模型行}
**日期**: {日期行}

## 三组对比

{format_table(bare, rag, tools)}

## 框架增益

"""
    if gains:
        if "rag" in gains:
            md += f"- +RAG: {gains['rag']}\n"
        if "tools" in gains:
            md += f"- +Tools: {gains['tools']}\n"
    elif not rag and not tools:
        # 只有基线、没有对比组 —— 说的是「你没跑那两组」，
        # 不是「数据有问题」。第一版把两种情况合并成同一句话
        # （2026-10-01 实测时 `generate_markdown(bare)` 单组调用，
        #  被说成「一题都没被评测过」，把用法问题误报成了数据问题）。
        md += ("- 未提供对比组：只跑了基线，+RAG / +Tools 都没有数据，"
               "因此没有增益可言。\n"
               "  需要时用 `--rag results/rag-*.jsonl --tools results/tools-*.jsonl` 补上。\n")
    else:
        # 有对比组但算不出来：无定义 ≠ 0%。
        # 2026-10-01：这里原本什么都不输出，只留一个空标题，
        # 读者看到「## 框架增益」下面是空的，只能猜是哪一步没跑。
        md += ("- 无可比较的增益：基线或对比组**一题都没被评测过**"
               "（judge/依赖不可用），或基线准确率为 0%"
               "——这两种情况下相对增益都无定义。\n"
               "  硬算会得到「-100.0%」这种编造结论"
               "（2026-10-01 实测：无 RAG 组时被算成 -100%）。\n")

    md += """
## 结论

"""
    if gains:
        md += "- 框架增益：如上所示\n"
    elif not rag and not tools:
        md += "- 框架增益：**无对比组，未计算**（见上）\n"
    else:
        md += "- 框架增益：**未评测，不予报告**（见上）\n"
    md += "- 下一步：根据结果调整 RAG 策略或 Skill 路由\n\n"
    return md


def generate_json(bare: Dict, rag: Optional[Dict] = None,
                 tools: Optional[Dict] = None) -> Dict[str, Any]:
    """生成 JSON 报告。"""
    return {
        "bare": bare,
        "rag": rag,
        "tools": tools,
        "gains": compute_gains(bare, rag, tools),
    }


def main():
    ap = argparse.ArgumentParser(description="基线报告生成器")
    ap.add_argument("--bare", required=True, help="裸模型结果路径（支持通配符）")
    ap.add_argument("--rag", help="RAG 结果路径")
    ap.add_argument("--tools", help="Tools 结果路径")
    ap.add_argument("--model", default=None,
                    help="模型名称；不给就从结果数据里读，读不出则报「—」")
    ap.add_argument("--date", default=None,
                    help="报告日期；产物里没有时间戳，不给就报「—」")
    ap.add_argument("--out", help="输出路径（默认 stdout）")
    ap.add_argument("--format", choices=["md", "json"], default="md",
                   help="输出格式")
    args = ap.parse_args()

    bare_rows = load_results(args.bare)
    bare = compute_stats(bare_rows)
    rag = compute_stats(load_results(args.rag)) if args.rag else None
    tools = compute_stats(load_results(args.tools)) if args.tools else None

    # 三组里报哪个模型？取**被评测过的那几组**里出现过的模型名；
    # 全都没评测过就返回 None，报告头会如实说「没测过任何模型」。
    def _测到的模型() -> Optional[str]:
        候选 = [describe_model(bare_rows)]
        if args.rag:
            候选.append(describe_model(load_results(args.rag)))
        if args.tools:
            候选.append(describe_model(load_results(args.tools)))
        实际 = [m for m in 候选 if m]
        if not 实际:
            return None
        唯一 = set(实际)
        return 实际[0] if len(唯一) == 1 else "、".join(sorted(唯一))

    if args.format == "md":
        output = generate_markdown(bare, rag, tools,
                                   args.model or _测到的模型(), args.date)
    else:
        output = json.dumps(generate_json(bare, rag, tools), indent=2, ensure_ascii=False)

    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
