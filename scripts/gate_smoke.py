#!/usr/bin/env python3
"""评测门禁 smoke：用构造数据验证三种判定与退出码都符合契约。

为什么单测之外还要这个：`tests/benchmarks/` 只证明**函数**对，
不证明 **CLI 契约**对 —— 退出码、JSON 输出、基线拒写这几件事只有
真的跑一次命令行才知道。而 CI 最需要的就是退出码。

三种场景的期望：

==============  ======  ==========================================
场景            退出码  说明
==============  ======  ==========================================
judge 全部挂掉  2       INCONCLUSIVE —— 绝不能报 0（通过）
judge 健康+退步  1       FAIL —— 真的质量回归要说出来
judge 健康+达标  0       PASS
==============  ======  ==========================================

Usage::

    python3 scripts/gate_smoke.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

PASS_EXIT, FAIL_EXIT, INCONCLUSIVE_EXIT = 0, 1, 2


def _write_jsonl(path: Path, rows) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def _run_gate(results: Path, baseline: Path = None):
    """真的调一次 CLI，拿退出码 —— 这是 smoke 的意义所在。"""
    cmd = [sys.executable, "-m", "benchmarks.gate",
           "--results", str(results), "--json"]
    if baseline is not None:
        cmd += ["--baseline", str(baseline)]
    proc = subprocess.run(cmd, cwd=str(_ROOT), capture_output=True, text=True)
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        payload = {}
    return proc.returncode, payload, proc.stderr


def main() -> int:
    failures = []

    def check(cond: bool, msg: str):
        if not cond:
            failures.append(msg)
        print("  %s %s" % ("OK  " if cond else "FAIL", msg))

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)

        # ── 场景 1：judge 全挂 ──
        print("\n[1] judge 全部判不出分 -> 期望 INCONCLUSIVE / 退出码 2")
        p1 = td / "broken.jsonl"
        _write_jsonl(p1, [{"qid": "q%03d" % i, "score": -1.0} for i in range(20)])
        rc, out, _ = _run_gate(p1)
        check(out.get("verdict") == "inconclusive",
              "verdict == inconclusive（实际 %r）" % out.get("verdict"))
        check(rc == INCONCLUSIVE_EXIT,
              "退出码 == 2（实际 %d）—— **绝不能是 0**" % rc)
        check(out.get("win_rate") == 0.0,
              "没有有效数字时 win_rate 为 0")

        # ── 场景 2：judge 健康但相对基线退步 ──
        print("\n[2] judge 健康 + 胜率 40% vs 基线 85% -> 期望 FAIL / 退出码 1")
        p2 = td / "regressed.jsonl"
        corpus_fp = {"status": "ok", "ids_sha256": "smoke-corpus-v1", "papers": 20}
        rows = []
        for i in range(20):
            s = 1.0 if i < 8 else 0.0
            rows.append({"qid": "q%03d" % i, "score": s, "fallback_score": s, "corpus": corpus_fp})
        _write_jsonl(p2, rows)
        base = td / "base.json"
        base.write_text(json.dumps({"win_rate": 0.85, "mean_score": 0.85, "meta": {"corpus": corpus_fp}}),
                        encoding="utf-8")
        rc, out, _ = _run_gate(p2, base)
        check(out.get("verdict") == "fail",
              "verdict == fail（实际 %r）" % out.get("verdict"))
        check(rc == FAIL_EXIT, "退出码 == 1（实际 %d）" % rc)
        check(out.get("delta", 0) < -0.4, "delta 反映明显退步（实际 %r）"
              % out.get("delta"))

        # ── 场景 3：judge 健康 + 达标 ──
        print("\n[3] judge 健康 + 胜率 70% -> 期望 PASS / 退出码 0")
        p3 = td / "healthy.jsonl"
        rows = []
        for i in range(20):
            s = 1.0 if i < 14 else 0.0
            rows.append({"qid": "q%03d" % i, "score": s, "fallback_score": s})
        _write_jsonl(p3, rows)
        rc, out, _ = _run_gate(p3)
        check(out.get("verdict") == "pass",
              "verdict == pass（实际 %r）" % out.get("verdict"))
        check(rc == PASS_EXIT, "退出码 == 0（实际 %d）" % rc)

        # ── 场景 4：INCONCLUSIVE 时拒绝写基线 ──
        print("\n[4] INCONCLUSIVE 时必须拒绝写基线")
        newbase = td / "new_base.json"
        proc = subprocess.run(
            [sys.executable, "-m", "benchmarks.gate", "--results", str(p1),
             "--save-baseline", str(newbase)],
            cwd=str(_ROOT), capture_output=True, text=True)
        check(not newbase.exists(),
              "坏基线不该被写出来（写出来之后每次都拿坏尺子量）")
        check(proc.returncode == INCONCLUSIVE_EXIT, "退出码仍为 2")

    print("\n" + "=" * 60)
    if failures:
        print("smoke 失败 %d 项：" % len(failures))
        for f in failures:
            print("  - %s" % f)
        return 1
    print("smoke 全部通过：三种判定与退出码契约均正确")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
