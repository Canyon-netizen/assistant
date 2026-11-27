"""上下文预算管理器的单元测试（G-007）。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agents.context_budget import (Budget, assemble, count_tokens,
                                   fit_history, fit_retrieved, stats)


def test_history_trim_from_oldest():
    history = [{"role": "user", "content": "字" * 1000} for _ in range(100)]
    kept = fit_history(history, 2000)
    assert len(kept) < 100            # 发生裁剪
    assert kept[-1] is history[-1]    # 最新的保留


def test_history_keeps_all_when_small():
    history = [{"role": "user", "content": "hi"} for _ in range(3)]
    assert fit_history(history, 10000) == history


def test_retrieved_partial_fill():
    chunks = [{"text": "x" * 100000, "score": 1.0}]
    kept = fit_retrieved(chunks, 700)
    assert len(kept) == 1
    assert len(kept[0]["text"]) < 100000   # 硬截生效
    assert "已截断" in kept[0]["text"]


def test_retrieved_drops_when_full():
    chunks = [{"text": "x" * 100000, "score": 1.0},
              {"text": "y" * 100000, "score": 0.5}]
    kept = fit_retrieved(chunks, 100)
    assert len(kept) <= 1


def test_system_never_trimmed():
    msgs = assemble("S" * 5000, "", [], [], "hi")
    assert msgs[0]["content"].startswith("S")
    assert msgs[-1]["content"] == "hi"


def test_memory_truncated_not_dropped():
    msgs = assemble("sys", "记" * 100000, [], [], "q")
    assert "[记忆已截断]" in msgs[0]["content"]


def test_budget_check_raises():
    b = Budget(window=100)
    try:
        b.check()
        assert False, "应该抛异常"
    except ValueError:
        pass


def test_assemble_large_input_no_crash():
    """200k 字符输入自动裁剪，不报错。"""
    history = [{"role": "assistant", "content": "y" * 10000} for _ in range(20)]
    retrieved = [{"text": "z" * 20000} for _ in range(10)]
    msgs = assemble("sys", "m" * 5000, retrieved, history, "问题")
    s = stats(msgs)
    assert s["total"] <= 131072      # 总预算内


def test_count_tokens_reasonable():
    assert count_tokens("hello world") < 20
    assert count_tokens("你好世界" * 100) > 100


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
