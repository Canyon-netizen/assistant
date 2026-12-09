"""汇总三组基线结果 → markdown 报告（G-002）。

用法：
    python3 scripts/probes/summarize_baseline.py --model qwen3:8b
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def load(pattern: str):
    rows = []
    for f in glob.glob(pattern):
        with open(f, encoding="utf-8") as fp:
            rows.extend(json.loads(ln) for ln in fp if ln.strip())
    return rows


def group_stats(rows, prefix: str):
    sub = [r for r in rows if r["qid"].startswith(prefix) and not r.get("error")]
    if not sub:
        return None, None
    avg = sum(r["score"] for r in sub) / len(sub)
    lat = sum(r["latency_ms"] for r in sub) // len(sub)
    return avg, lat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:8b")
    args = ap.parse_args()
    model_key = args.model.replace(":", "_")

    lines = []
    lines.append("# 基线报告（自动生成）\n")
    lines.append("**模型**: %s  |  **题目**: 50（paper 20 / code 20 / math 10）\n" % args.model)
    lines.append("| 组 | 平均分 | paper | code | math | 平均延迟 | 有效样本 |")
    lines.append("|----|--------|-------|------|------|---------|---------|")

    summary = {}
    for mode in ("bare", "rag", "tools"):
        rows = load(str(_ROOT / "benchmarks" / "results" / ("%s-%s.jsonl" % (mode, model_key))))
        if not rows:
            lines.append("| %s | — | — | — | — | — | 未运行 |" % mode)
            continue
        valid = [r for r in rows if not r.get("error")]
        avg = sum(r["score"] for r in valid) / len(valid) if valid else 0
        lat = sum(r["latency_ms"] for r in valid) // len(valid) if valid else 0
        p, _ = group_stats(rows, "paper")
        c, _ = group_stats(rows, "code")
        m, _ = group_stats(rows, "math")
        fmt = lambda x: ("%.1f%%" % (x * 100)) if x is not None else "—"
        lines.append("| %s | %.1f%% | %s | %s | %s | %dms | %d |" %
                     (mode, avg * 100, fmt(p), fmt(c), fmt(m), lat, len(valid)))
        summary[mode] = avg

    if "bare" in summary:
        lines.append("")
        lines.append("## 框架增益（相对裸模型）")
        base = summary["bare"]
        for mode in ("rag", "tools"):
            if mode in summary and base > 0:
                lines.append("- +%s: %+.1f%%" % (mode.upper(), (summary[mode] - base) * 100))

    out = _ROOT / "benchmarks" / "results" / ("baseline-%s.md" % model_key)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("\n报告已写入: %s" % out)


if __name__ == "__main__":
    main()
