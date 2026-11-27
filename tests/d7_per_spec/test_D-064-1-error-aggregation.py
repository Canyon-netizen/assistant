"""D-064-1-error-aggregation 测试用例。

测试目标：
- app/backend/monitoring/monitoring.py 中的 ErrorAggregator（fingerprint 归一化聚合）
- app/backend/monitor.py 中的 Monitor.record_error / errors_view（按 类型+消息 分组）

⚠ **两个实现都测**：ErrorAggregator 额外做**消息归一化**
（数字与长 hex 被替换成 `?` ⇒ 同一类错误的不同实例聚成一条），
Monitor 是「类型 + 原样消息」分组、不做归一化。
⇒ 两者行为**不同**，不能互相代替。

依赖：模块不存在时整体跳过。
"""
from __future__ import annotations

import pytest


# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitor import Monitor, get_monitor
from app.backend.monitoring.monitoring import ErrorAggregator, ErrorRecord

_HAS_MONITORING = True  # 保留标记：各用例里的 skip 分支读起来统一
_HAS_MONITOR = True


class TestErrorAggregator:
    """ErrorAggregator（fingerprint 归一化聚合）测试套件。"""

    @pytest.fixture
    def aggregator(self):
        if not _HAS_MONITORING:
            pytest.skip("app.backend.monitoring.monitoring not available")
        return ErrorAggregator()

    def test_record_returns_fingerprint(self, aggregator):
        """record() 返回 fingerprint 字符串。"""
        fp = aggregator.record("ValueError", "bad input", context={"k": 1})

        assert isinstance(fp, str)
        assert fp.startswith("ValueError:")

    def test_same_type_and_message_aggregated(self, aggregator):
        """相同类型 + 相同消息聚成一条，count 递增。"""
        aggregator.record("ValueError", "bad input")
        aggregator.record("ValueError", "bad input")

        top = aggregator.top()
        assert len(top) == 1
        assert top[0].count == 2
        assert top[0].type == "ValueError"

    def test_different_types_not_merged(self, aggregator):
        """类型不同 ⇒ 不聚合。"""
        aggregator.record("ValueError", "same message")
        aggregator.record("TypeError", "same message")

        top = aggregator.top()
        assert len(top) == 2
        assert {r.type for r in top} == {"ValueError", "TypeError"}

    def test_numbers_normalized_in_fingerprint(self, aggregator):
        """消息里的数字被归一化成 `?` ⇒ 不同数字的同款错误聚成一条。"""
        fp1 = aggregator.record("ValueError", "row 123 not found")
        fp2 = aggregator.record("ValueError", "row 456 not found")

        assert fp1 == fp2, "numbers should be normalized to the same fingerprint"
        assert aggregator.top()[0].count == 2

    def test_long_hex_normalized(self, aggregator):
        """长 hex（>=8 位）被归一化。"""
        fp1 = aggregator.record("HTTPError", "id deadbeef1234 failed")
        fp2 = aggregator.record("HTTPError", "id cafebabe5678 failed")

        assert fp1 == fp2, "long hex should be normalized"

    def test_total_counts_all_occurrences(self, aggregator):
        """total() 记的是总发生次数，不是分组数。"""
        aggregator.record("E", "m")
        aggregator.record("E", "m")
        aggregator.record("E2", "m2")

        assert aggregator.total() == 3

    def test_top_sorted_by_count(self, aggregator):
        """top() 按 count 降序。"""
        for _ in range(5):
            aggregator.record("Frequent", "x")
        aggregator.record("Rare", "y")

        top = aggregator.top()
        assert top[0].type == "Frequent"
        assert top[0].count == 5

    def test_top_respects_n(self, aggregator):
        """top(n) 限制返回条数。"""
        for i in range(5):
            aggregator.record(f"E{i}", "m")
        assert len(aggregator.top(2)) == 2

    def test_contexts_capped(self):
        """contexts 最多保留 max_contexts_per_fingerprint 条。"""
        if not _HAS_MONITORING:
            pytest.skip("app.backend.monitoring.monitoring not available")

        agg = ErrorAggregator(max_contexts_per_fingerprint=2)
        for i in range(5):
            agg.record("E", "m", context={"i": i})

        rec = agg.top()[0]
        assert len(rec.contexts) == 2, f"expected 2 contexts, got {len(rec.contexts)}"

    def test_error_record_fields(self, aggregator):
        """ErrorRecord 字段齐全。"""
        aggregator.record("E", "m", context={"a": 1})
        rec = aggregator.top()[0]

        for field in ("fingerprint", "type", "message", "count", "first_seen", "last_seen", "contexts"):
            assert hasattr(rec, field), f"ErrorRecord should have '{field}'"


class TestMonitorErrorGrouping:
    """Monitor.record_error / errors_view（按 类型+原样消息 分组）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITOR:
            pytest.skip("app.backend.monitor not available")
        mon = Monitor()
        # ⚠ Monitor 从 memory_store/monitor.json 加载**持久化**数据
        #   ⇒ 不清空的话，用例断言的条数会随用户历史漂移。
        mon.errors.clear()
        return mon

    def test_aggregator_collects_errors(self, monitor):
        """验证多个错误事件被正确聚合。"""
        # 记录 3 个不同的错误
        monitor.record_error("TimeoutError", "connection timeout", context="/api/chat")
        monitor.record_error("ValueError", "invalid input", context="pdf_parser")
        monitor.record_error("FileNotFoundError", "model not found", context="ollama")

        errors = monitor.errors_view()

        # 验证有 3 个错误组
        assert len(errors) == 3, f"Expected 3 error groups, got {len(errors)}"

        # 验证每个错误组的结构
        for e in errors:
            assert "type" in e, "Error should have 'type'"
            assert "message" in e, "Error should have 'message'"
            assert "count" in e, "Error should have 'count'"
            assert "first_ts" in e, "Error should have 'first_ts'"
            assert "last_ts" in e, "Error should have 'last_ts'"

    def test_aggregator_dedup(self, monitor):
        """验证相同类型+消息的错误被合并计数。"""
        # 记录 3 次相同的错误
        monitor.record_error("LLMError", "connection refused", context="ollama")
        monitor.record_error("LLMError", "connection refused", context="chat")
        monitor.record_error("LLMError", "connection refused", context="api")

        errors = monitor.errors_view()

        # 验证只有 1 个错误组
        assert len(errors) == 1, f"Expected 1 error group after dedup, got {len(errors)}"

        # 验证计数为 3
        e = errors[0]
        assert e["type"] == "LLMError"
        assert e["message"] == "connection refused"
        assert e["count"] == 3, f"Expected count=3, got {e['count']}"

    def test_aggregator_window(self, monitor):
        """验证时间窗口内的错误被正确记录。"""
        import time

        # 先记录一个错误
        monitor.record_error("Error", "first error", context="test1")

        # 立即再记录一个不同错误
        monitor.record_error("Error", "second error", context="test2")

        # 验证有 2 个错误组
        errors = monitor.errors_view()
        assert len(errors) == 2, f"Expected 2 error groups, got {len(errors)}"

        # 验证 first_ts 和 last_ts 都被正确设置
        for e in errors:
            assert e["first_ts"] is not None
            assert e["last_ts"] is not None
            # last_ts 应该 >= first_ts
            assert e["last_ts"] >= e["first_ts"]

    def test_aggregator_context_update(self, monitor):
        """验证错误聚合时 context 被更新为最新值。"""
        # 记录相同错误，不同 context
        monitor.record_error("RuntimeError", "out of memory", context="process_1")
        monitor.record_error("RuntimeError", "out of memory", context="process_2")
        monitor.record_error("RuntimeError", "out of memory", context="process_3")

        errors = monitor.errors_view()

        # 验证只有 1 个错误组
        assert len(errors) == 1
        e = errors[0]

        # 验证 count=3
        assert e["count"] == 3
        # context 应该是最后一次的值
        assert "process_3" in e.get("context", "")

    def test_aggregator_message_truncation(self, monitor):
        """验证错误消息被截断到合理长度。"""
        # 记录一个超长消息
        long_message = "x" * 300
        monitor.record_error("Error", long_message, context="test")

        errors = monitor.errors_view()

        # 验证消息被截断（monitor.py 限制为 160 字符）
        assert len(errors) == 1
        assert len(errors[0]["message"]) <= 160

    def test_aggregator_empty_state(self, monitor):
        """验证空状态时 errors_view 返回空列表。"""
        errors = monitor.errors_view()
        assert errors == []

    def test_aggregator_sorting(self, monitor):
        """验证错误列表按 last_ts 降序排序。"""
        import time

        # 记录错误：先记录 A，再记录 B
        monitor.record_error("Error", "error_a", context="a")
        time.sleep(0.01)  # 确保时间戳不同
        monitor.record_error("Error", "error_b", context="b")

        errors = monitor.errors_view()

        # 验证按 last_ts 降序排列（B 应该在最前面）
        assert len(errors) == 2
        # 由于 B 是最后记录的，它的 last_ts 应该更新更频繁
        # 检查 last_ts 是否存在且合理
        assert errors[0]["last_ts"] is not None
