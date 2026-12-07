"""python_sandbox 失败分支必须带顶层 error 键 —— 工作流引擎的三态判定只看它。

回归背景（实跑复现，修复前 5 个失败场景全被判 ok）：
    workflows/engine.py 的 _classify_result 只看返回 dict **顶层**
    _ERROR_KEYS = ("error", "errors", "write_error", "warning", "warnings")，
    而 `success` 被 _META_KEYS 显式排除、**根本不算错误信号**。
    python_sandbox 的失败分支（子进程非零退出 / AST 策略拦截 / 超时 /
    内存超限）原本只写 success=False + returncode，于是
    `{"returncode": 1, "success": False, "stderr": "<完整 Traceback>"}`
    在引擎眼里是一次干净的成功 → 前端画成全绿，但零产出。

注意这些是**实跑**测试：每个场景都真的起子进程 / 真编译，
不 mock subprocess，因此回退实现（去掉 error 键）必然变红。
"""
from __future__ import annotations

import pytest

from skills.code.python_sandbox import _ERROR_TEXT_LIMIT, _failure_error, run
from workflows.engine import _classify_result


# ── 失败场景矩阵：每个都是 (用例 id, run() kwargs) ────────────────────────────
#
# 全部来自实跑复现：修复前它们连 _ERROR_KEYS 一个键都不带。
_FAILURE_CASES = [
    pytest.param(
        {"code": "1/0", "timeout": 10}, id="runtime-error",
    ),
    pytest.param(
        {"code": "import os", "timeout": 10}, id="ast-blocked-import",
    ),
    pytest.param(
        {"code": "def (: ", "timeout": 10}, id="syntax-error",
    ),
    pytest.param(
        {"code": "while True: pass", "timeout": 2}, id="timeout",
    ),
    pytest.param(
        {
            "code": (
                "chunks = []\n"
                "for _ in range(1000):\n"
                "    chunks.append('a' * (8 * 1024 * 1024))\n"
            ),
            "max_memory_mb": 64,
            "timeout": 20,
        },
        id="memory-exceeded",
    ),
]


class TestFailureSignals:
    """失败分支的顶层 error 键（直接对应修复点）。"""

    @pytest.mark.parametrize("kwargs", _FAILURE_CASES)
    def test_failure_has_toplevel_error(self, kwargs):
        result = run(**kwargs)
        # 前置：确认这个场景确实是失败（否则测试会假绿）
        assert result["success"] is False, f"场景没复现失败: {result}"
        assert "error" in result, f"失败分支缺顶层 error 键: {sorted(result)}"
        assert str(result["error"]).strip(), "error 键不能是空串（引擎按 _is_blank 忽略）"

    @pytest.mark.parametrize("kwargs", _FAILURE_CASES)
    def test_failure_verdict_is_not_ok(self, kwargs):
        """端到端护栏：真正的判据是引擎三态，不能是 ok。"""
        result = run(**kwargs)
        assert result["success"] is False
        state, message = _classify_result(result)
        assert state != "ok", f"引擎仍判 ok（零产出被画成全绿）: {result}"
        assert message, "非 ok 判定必须带可读的 message"


class TestErrorTextContent:
    """error 文本要能定位问题，而不只是凑个非空值。"""

    def test_runtime_error_text_carries_traceback_tail(self):
        result = run(code="1/0", timeout=10)
        assert result["returncode"] == 1
        assert "ZeroDivisionError" in result["error"]

    def test_ast_block_text_carries_policy_reason(self):
        result = run(code="import os", timeout=10)
        assert result["returncode"] == -2
        assert "hard deny list" in result["error"]

    def test_timeout_text_carries_timeout_marker(self):
        result = run(code="while True: pass", timeout=2)
        assert result["timed_out"] is True
        assert "[sandbox] timeout" in result["error"]

    def test_memory_text_carries_limit_evidence(self):
        result = run(
            code=("chunks = []\n"
                  "for _ in range(1000):\n"
                  "    chunks.append('a' * (8 * 1024 * 1024))\n"),
            max_memory_mb=64,
            timeout=20,
        )
        assert result["memory_exceeded"] is True
        assert "memory limit exceeded" in result["error"]


class TestSuccessPathUnchanged:
    """成功路径的返回形状必须逐字节不变 —— 不加 error 键。"""

    def test_success_has_no_error_key(self):
        result = run(code="print(1 + 1)", timeout=10)
        assert result["success"] is True
        assert "error" not in result, "成功路径不该出现 error 键（会误导只认 _ERROR_KEYS 的调用方）"
        assert _classify_result(result)[0] == "ok"


# 未覆盖（已知缺口，不在本次修复范围）：run() 里 frozen 降级分支返回
# {"ok": False, ..., "degraded": "sandbox_unavailable_frozen"}，同样没有顶层
# error 键 → 打包版里沙箱不可用也会被判 ok。本机 sys.frozen 恒为 False，
# 测不到，故不在这里假装覆盖。


class TestFailureErrorHelper:
    """只测新 helper 本身 —— 抓不住"忘记在 run() 里接线"的回退。"""

    def test_prefers_stderr_tail(self):
        assert _failure_error("boom\nTraceback here", 1) == "boom\nTraceback here"

    def test_truncates_long_text_keeping_tail(self):
        text = "x" * (_ERROR_TEXT_LIMIT * 3) + "NEEDLE"
        out = _failure_error(text, 1)
        assert len(out) <= _ERROR_TEXT_LIMIT + 3
        assert out.endswith("NEEDLE"), "截断必须保留尾部（Traceback 在末尾）"

    def test_falls_back_to_returncode_when_stderr_empty(self):
        assert _failure_error("", 137) == "returncode=137"
        assert _failure_error("   \n ", -1) == "returncode=-1"
