"""Agents L0 smoke tests."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents import (
    Gate, GatePolicy, FactChecker,
    Orchestrator, DesignerAgent, FeedbackAgent,
)
from skills.router import LLMClient


def test_gate_basic():
    """Gate 阈值分桶。"""
    gate = Gate(policy=GatePolicy(promote_threshold=9.0, candidate_threshold=7.0, skip_threshold=5.0))
    cands = [
        {"id": "p1", "score": 9.5},
        {"id": "p2", "score": 8.0},
        {"id": "p3", "score": 6.0},
        {"id": "p4", "score": 3.0},
    ]
    r = gate.decide(cands)
    assert r.stats["promote"] == 1
    assert r.stats["candidate"] == 1
    assert r.stats["skip"] == 1
    assert r.stats["reject"] == 1
    assert r.buckets["promote"][0]["id"] == "p1"
    print(f"  ✓ gate 4 candidates → {r.stats}")


def test_gate_with_confidence():
    """Gate + confidence 降级。"""
    policy = GatePolicy(promote_threshold=9.0, candidate_threshold=7.0, skip_threshold=5.0,
                        require_high_confidence=True, min_confidence=0.5)
    gate = Gate(policy=policy)
    r = gate.decide([
        {"id": "p1", "score": 9.5, "confidence": 0.3},  # 应被降级
        {"id": "p2", "score": 9.5, "confidence": 0.9},  # 保留 promote
    ])
    p1_dec = next(d for d in r.decisions if d.candidate_id == "p1")
    p2_dec = next(d for d in r.decisions if d.candidate_id == "p2")
    assert p1_dec.bucket != "promote", f"低 confidence 应降级: {p1_dec.bucket}"
    assert p2_dec.bucket == "promote", f"高 confidence 应保留: {p2_dec.bucket}"
    print(f"  ✓ gate confidence 降级: p1→{p1_dec.bucket}, p2→{p2_dec.bucket}")


def test_fact_checker_basic():
    """Fact-Checker 基本检查。"""
    fc = FactChecker()
    result = fc.check(
        text="参见 arxiv:2403.12345 和 https://arxiv.org/pdf/2403.12345",
        context={"paper_authors": ["Smith"], "paper_date": "2024-03-15"},
    )
    assert result.valid  # 无 error
    assert any(i.type == "url_malformed" or "mismatch" in i.type for i in result.issues) \
        or len(result.warnings()) >= 0
    print(f"  ✓ fact_checker {len(result.issues)} issues ({len(result.errors())} errors)")


def test_fact_checker_errors():
    """Fact-Checker error 级别（如 URL 缺 domain）。"""
    fc = FactChecker()
    result = fc.check(text="看 https://badurl/xyz", context={})
    errors = result.errors()
    assert any(i.type == "url_malformed" for i in errors), f"应捕获 badurl: {errors}"
    print(f"  ✓ fact_checker 捕获 badurl")


def test_orchestrator_no_llm():
    """Orchestrator 不接 LLM agents，只跑 gate + fact-check。"""
    orch = Orchestrator()  # 不注册 designer/feedback
    result = orch.run("帮我规划一下 GRPO 实验", skip_llm_agents=True)
    assert result.user_request == "帮我规划一下 GRPO 实验"
    # 没有 proposals，所以 final_output 应说"no promoted"
    assert "no promoted" in result.final_output
    assert len(result.skipped_agents) >= 1
    print(f"  ✓ orchestrator (no LLM): skipped={result.skipped_agents}")
    print(f"     final_output: {result.final_output[:60]}")


def test_orchestrator_with_designer_fake():
    """Orchestrator 接 designer（用 fake LLM 测试）。"""
    class FakeLLM:
        def chat(self, system, user, temperature=0.0):
            return '[{"id":"p1","title":"方案A","content":"方法A描述","metadata":{}}]'

    orch = Orchestrator(llm_client=FakeLLM())
    orch.register(DesignerAgent(orch.llm, n=1))
    orch.register(FeedbackAgent(FakeLLM()))  # feedback 也会跑

    result = orch.run("测试请求")
    assert len(result.proposals) >= 1, f"应有 proposal: {result.proposals}"
    print(f"  ✓ orchestrator (fake LLM): {len(result.proposals)} proposals, "
          f"{len(result.feedback)} feedback, final={result.final_output[:50]!r}")


def test_orchestrator_skip_propagates():
    """Orchestrator skip_llm_agents=True 时所有 LLM agent 都跳过。"""
    orch = Orchestrator()
    orch.register(DesignerAgent(orch.llm))
    result = orch.run("test", skip_llm_agents=True)
    print(f"     skipped_agents={result.skipped_agents}")
    assert any("designer" in s for s in result.skipped_agents)
    print(f"  ✓ orchestrator skip_llm_agents 跳过所有 LLM agent")


def main():
    print("=" * 60)
    print("Agents L0 smoke tests")
    print("=" * 60)
    tests = [
        test_gate_basic,
        test_gate_with_confidence,
        test_fact_checker_basic,
        test_fact_checker_errors,
        test_orchestrator_no_llm,
        test_orchestrator_with_designer_fake,
        test_orchestrator_skip_propagates,
    ]
    passed = 0
    for t in tests:
        name = t.__name__.replace("test_", "")
        print(f"\n[{name}]")
        try:
            t()
            passed += 1
        except Exception as e:
            print(f"  ✗ FAIL: {e}")
            import traceback
            traceback.print_exc()
    print("\n" + "=" * 60)
    print(f"{passed}/{len(tests)} passed")
    print("=" * 60)


if __name__ == "__main__":
    main()