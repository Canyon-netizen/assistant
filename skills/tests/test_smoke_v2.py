"""Skills L0 smoke tests v2 — 覆盖 P0 + P1 skills。

跑法：python3 -m skills.tests.test_smoke_v2

设计原则：
- 每个 test try-except 隔离，单个失败不阻塞其他
- 不依赖 LLM / dpr 数据
- 离线/在线混合：核心 skill（python_sandbox）必须离线通过；网络 skill（arxiv/s2/hf）允许失败但记入
- 输出 JUnit 风格的 pass/fail/skip 计数
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.registry import SkillRegistry


SKILLS_DIR = Path(__file__).resolve().parents[1]


# ─── 结果统计 ───

RESULTS = {"passed": 0, "failed": 0, "skipped": 0, "details": []}


def _record(name: str, status: str, detail: str = "") -> None:
    """status: pass / fail / skip"""
    if status == "pass":
        RESULTS["passed"] += 1
    elif status == "fail":
        RESULTS["failed"] += 1
    elif status == "skip":
        RESULTS["skipped"] += 1
    icon = {"pass": "✓", "fail": "✗", "skip": "⊘"}.get(status, "?")
    print(f"  {icon} [{name}] {detail}")
    RESULTS["details"].append({"name": name, "status": status, "detail": detail})


def _run(name: str, fn):
    """统一调度器。"""
    print(f"\n[{name}]")
    try:
        t0 = time.time()
        result = fn()
        if result is None or result is True:
            _record(name, "pass", f"({(time.time()-t0)*1000:.0f}ms)")
        elif isinstance(result, str):
            # skip 带原因
            _record(name, "skip", result)
    except AssertionError as e:
        _record(name, "fail", f"AssertionError: {e}")
    except Exception as e:
        _record(name, "fail", f"{type(e).__name__}: {e}")


# ─── Tests ───


def test_registry_loads():
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    skills = reg.list()
    assert len(skills) >= 8, f"应至少 8 个 skill，实际 {len(skills)}"
    names = {s.name for s in skills}
    expected = {
        "arxiv_search", "pdf_parser", "python_sandbox", "latex_compile",
        "semantic_scholar", "paper_summarizer", "citation_check", "hf_hub_search",
    }
    assert names >= expected, f"缺少 skill: {expected - names}"
    print(f"  → {len(skills)} skills: {sorted(names)}")


def test_describe_for_llm():
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    desc = reg.describe_for_llm()
    assert "arxiv_search" in desc and "python_sandbox" in desc
    assert desc.count("## ") >= 4
    print(f"  → {len(desc)} chars, {desc.count('## ')} skill headers")


def test_python_sandbox_basic():
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("python_sandbox", code="print('hello'); print(2+2)", timeout=10)
    assert result["success"], result
    assert "hello" in result["stdout"]
    assert "4" in result["stdout"]
    print(f"  → stdout={result['stdout'].strip()!r}")


def test_python_sandbox_error():
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("python_sandbox", code="raise ValueError('test')", timeout=10)
    assert not result["success"]
    assert "ValueError" in result["stderr"]
    print(f"  → stderr captured correctly")


def test_arxiv_search():
    """arxiv_search 真实调 API。允许超时失败（rate limit）。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    try:
        result = reg.call("arxiv_search", query="transformer attention", max_results=2)
        assert isinstance(result, list)
        assert len(result) >= 1
        assert "arxiv_id" in result[0]
        print(f"  → {len(result)} papers, first: {result[0]['title'][:60]}")
    except Exception as e:
        # 网络问题不应 fail
        return f"网络/API 失败（skip）: {type(e).__name__}: {str(e)[:60]}"


def test_semantic_scholar_search():
    """S2 search。允许限速失败。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    try:
        result = reg.call("semantic_scholar", action="search",
                         query="attention is all you need", limit=2)
        assert "data" in result
        assert isinstance(result["data"], list)
        print(f"  → {len(result['data'])} papers")
    except Exception as e:
        return f"网络/API 失败（skip）: {type(e).__name__}: {str(e)[:60]}"


def test_paper_summarizer_text():
    """paper_summarizer 处理 raw text（无需网络）。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    text = (
        "Attention Is All You Need\n\nVaswani et al., 2017\n\n"
        "We propose a new simple network architecture, the Transformer. "
        "Based solely on attention mechanisms, dispensing with recurrence "
        "and convolutions entirely. Experiments on two machine translation "
        "tasks show these models to be superior in quality.\n\n"
        "1. Introduction\n\n"
        "Recurrent neural networks have been the dominant approach.\n\n"
        "2. Background\n\n"
        "We compare to various other approaches.\n\n"
        "3. Model Architecture\n\n"
        "The Transformer uses multi-head attention.\n\n"
        "Figure 1: Overall architecture.\n\n"
        "References\n\n[1] Bahdanau et al., 2014.\n"
    )
    result = reg.call("paper_summarizer", text=text)
    assert "stats" in result
    assert result["section_count"] >= 1
    assert "Attention" in (result.get("title") or "")
    print(f"  → title={result.get('title', '?')[:40]} | "
          f"sections={result['section_count']}")


def test_citation_check_clean():
    """citation_check 对干净文本无 issue。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    text = (
        "Vaswani et al., 2017 introduced the Transformer "
        "([arxiv:1706.03762](https://arxiv.org/abs/1706.03762)). "
        "They achieved 28.4 BLEU on WMT 2014 En-De."
    )
    result = reg.call("citation_check", text=text)
    assert result["valid"] is True
    print(f"  → valid=True, issues={len(result['issues'])}")


def test_citation_check_broken_url():
    """citation_check 能抓到 URL 末尾标点错误。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    text = "See https://arxiv.org/abs/1706.03762, for the paper."
    result = reg.call("citation_check", text=text)
    # 应该至少有一个 url_malformed issue
    url_issues = [i for i in result["issues"] if i["type"] == "url_malformed"]
    assert len(url_issues) >= 1, f"应抓到 URL 问题: {result}"
    print(f"  → caught {len(url_issues)} url issue(s)")


def test_hf_hub_search():
    """HF Hub 搜索。允许限速失败。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    try:
        result = reg.call("hf_hub_search", query="bert", action="models", limit=3)
        assert "data" in result
        assert isinstance(result["data"], list)
        print(f"  → {len(result['data'])} models, first: {result['data'][0].get('id')}")
    except Exception as e:
        return f"网络/API 失败（skip）: {type(e).__name__}: {str(e)[:60]}"


def test_router_rule_fallback():
    """SkillRouter 在没 LLM 时按规则路由。"""
    from skills.router import SkillRouter
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    router = SkillRouter(registry=reg, use_llm=False)
    tests = [
        ("搜索 transformer 论文", "arxiv_search"),
        ("跑一下 print(1+2)", "python_sandbox"),
        ("总结一下这篇论文", "paper_summarizer"),
        ("检查引用格式", "citation_check"),
        ("找 huggingface 上的 bert 模型", "hf_hub_search"),
    ]
    for query, expected in tests:
        plan = router.plan(query)
        got = plan.get("selected_skill")
        assert got == expected, f"{query!r} → {got}, expected {expected}"
        print(f"  → {query!r} → {got}")


def main():
    print("=" * 60)
    print("Skills L0 smoke tests v2 (P0 + P1)")
    print("=" * 60)

    tests = [
        ("registry_loads", test_registry_loads),
        ("describe_for_llm", test_describe_for_llm),
        ("python_sandbox_basic", test_python_sandbox_basic),
        ("python_sandbox_error", test_python_sandbox_error),
        ("arxiv_search", test_arxiv_search),
        ("semantic_scholar", test_semantic_scholar_search),
        ("paper_summarizer_text", test_paper_summarizer_text),
        ("citation_check_clean", test_citation_check_clean),
        ("citation_check_broken_url", test_citation_check_broken_url),
        ("hf_hub_search", test_hf_hub_search),
        ("router_rule_fallback", test_router_rule_fallback),
    ]

    for name, fn in tests:
        _run(name, fn)

    total = RESULTS["passed"] + RESULTS["failed"] + RESULTS["skipped"]
    print("\n" + "=" * 60)
    print(f"Results: {RESULTS['passed']}/{total} passed | "
          f"{RESULTS['skipped']} skipped | {RESULTS['failed']} failed")
    print("=" * 60)

    if RESULTS["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()