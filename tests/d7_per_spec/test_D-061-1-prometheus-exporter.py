"""D-061-1-prometheus-exporter 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 PrometheusExporter

⚠⚠ **本实现不需要 prometheus_client** ——
`PrometheusExporter` 的 docstring 明写「轻量 Prometheus 文本格式导出器
（**无需 prometheus_client 依赖**）」，它自己手写 `# HELP` / `# TYPE` / 样本行。

⚗ **因此本文件刻意不使用 prometheus_client**：
把它当依赖会「让整个文件在没装它的机器上跳过」，
⛔ 而被测实现根本不需要它 ⇒ **测试会隐形**。
⇒ 这里用手写的解析器验证输出（更贴实现，也零依赖）。

依赖：无（纯 stdlib）。
"""
from __future__ import annotations

import pytest


def _parse_exposition(text: str):
    """把 Prometheus 文本格式解析成 (类型, 样本名, 标签, 值) 列表。

    ⚠ 手写而非用 prometheus_client：被测实现是**自己手写**这个格式的，
    用第三方解析器去验它反而引入了「实现不需要的依赖」。
    """
    samples = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "{" in line:
            name_part, rest = line.split("{", 1)
            labels_part, value_part = rest.rsplit("}", 1)
            labels = {}
            for pair in labels_part.split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    labels[k.strip()] = v.strip().strip('"')
            value = float(value_part.strip())
        else:
            name_part, value_part = line.rsplit(" ", 1)
            labels = {}
            value = float(value_part.strip())
        samples.append((name_part.strip(), labels, value))
    return samples


def _types(text: str) -> dict:
    """解析 # TYPE 行 → {metric_name: type}。

    ⚠⚠ 2026-10-23 更正：原来写的是 `_, name, mtype = line.split(" ", 2)`
    ⇒ ⇒ **解析器自己写错了**：`"# TYPE test_requests_total counter"`
      按空格切前两刀得到的是 `["#", "TYPE", "test_requests_total counter"]`
      ⇒ ⇒ `name` 成了字符串 **"TYPE"**、`mtype` 成了 **"名字 类型"** 粘在一起
      ⇒ ⇒ 于是 `types.get("test_requests_total")` 永远是 `None`
      ⇒ ⇒ **三条判据（counter / histogram / 输出格式）全都恒红**，
        而**产品输出的格式是对的**（`# TYPE <名字> <类型>`，正是 Prometheus 规范）。
    ⇒ ⇒ 这是一条「**尺子量错了东西**」的红，不是产品缺陷 ⇒ 改尺子，不改产品。
    """
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("# TYPE "):
            name, mtype = line[len("# TYPE "):].split(" ", 1)
            out[name.strip()] = mtype.strip()
    return out


class TestPrometheusExporter:
    """PrometheusExporter 测试套件。"""

    @pytest.fixture
    def exporter(self):
        from app.backend.monitoring.monitoring import PrometheusExporter
        return PrometheusExporter(namespace="test")

    def test_exporter_starts_empty(self, exporter):
        """空 exporter 的渲染只有换行（没有样本行）。"""
        out = exporter.render()
        samples = _parse_exposition(out)
        assert samples == [], f"empty exporter should emit no samples, got {samples}"

    def test_counter_inc_creates_metric(self, exporter):
        """counter_inc() 创建一个 counter 指标。"""
        exporter.counter_inc("requests_total", 1.0)

        out = exporter.render()
        types = _types(out)
        assert types.get("test_requests_total") == "counter", f"got types {types}"

    def test_counter_inc_accumulates(self, exporter):
        """counter_inc() 重复调用会**累加**（不是覆盖）。"""
        exporter.counter_inc("requests_total", 1.0)
        exporter.counter_inc("requests_total", 2.0)

        samples = _parse_exposition(exporter.render())
        assert len(samples) == 1
        name, _labels, value = samples[0]
        assert name == "test_requests_total"
        assert value == 3.0, f"counter should accumulate to 3.0, got {value}"

    def test_gauge_set_overwrites(self, exporter):
        """gauge_set() 是**覆盖**语义（与 counter 相反）。"""
        exporter.gauge_set("memory_bytes", 1024.0)
        exporter.gauge_set("memory_bytes", 2048.0)

        samples = _parse_exposition(exporter.render())
        assert len(samples) == 1
        assert samples[0][2] == 2048.0, f"gauge should be overwritten, got {samples[0][2]}"

    def test_histogram_observe(self, exporter):
        """histogram_observe() 产生 histogram 类型指标。"""
        exporter.histogram_observe("request_duration_seconds", 0.5)

        types = _types(exporter.render())
        assert types.get("test_request_duration_seconds") == "histogram"

    def test_namespace_prefixes_metric_names(self, exporter):
        """指标名带 namespace 前缀。"""
        exporter.counter_inc("requests_total", 1.0)

        names = [n for n, _l, _v in _parse_exposition(exporter.render())]
        assert "test_requests_total" in names, f"expected namespaced name, got {names}"

    def test_labels_rendered(self, exporter):
        """labels 以 `k="v"` 形式渲染在样本行里。"""
        exporter.counter_inc("requests_total", 1.0, method="GET", endpoint="/api/chat")

        out = exporter.render()
        assert 'method="GET"' in out, f"labels should be rendered, got:\n{out}"
        assert 'endpoint="/api/chat"' in out

    def test_labels_parsed_back(self, exporter):
        """标签能被解析回字典。"""
        exporter.counter_inc("requests_total", 1.0, method="GET")

        samples = _parse_exposition(exporter.render())
        _name, labels, _value = samples[0]
        assert labels.get("method") == "GET", f"got labels {labels}"

    def test_exporter_includes_required_metrics(self, exporter):
        """关键 metric 名存在（与 telemetry/metrics.py 对应）。"""
        exporter.counter_inc("requests_total", 1.0, endpoint="chat")
        exporter.gauge_set("latency_ms", 150.0)
        exporter.counter_inc("errors_total", 1.0, error_type="llm_error")
        exporter.gauge_set("memory_bytes", 2048.0)
        exporter.counter_inc("skill_calls_total", 1.0, skill="arxiv_search")

        out = exporter.render()
        for name in (
            "test_requests_total",
            "test_latency_ms",
            "test_errors_total",
            "test_memory_bytes",
        ):
            assert name in out, f"should have metric '{name}', got:\n{out}"

    def test_output_is_valid_prometheus_text(self, exporter):
        """输出形状符合 Prometheus 文本格式：每个样本行都有 TYPE 声明。"""
        exporter.counter_inc("a", 1.0)
        exporter.gauge_set("b", 2.0)

        out = exporter.render()
        types = _types(out)
        for name, _labels, _value in _parse_exposition(out):
            assert name in types, f"sample '{name}' has no # TYPE declaration"

    def test_render_returns_string(self, exporter):
        """render() 返回 str。"""
        exporter.counter_inc("x", 1.0)
        out = exporter.render()
        assert isinstance(out, str)
        assert out.endswith("\n"), "exposition should end with a newline"

    def test_render_is_idempotent(self, exporter):
        """重复 render() 结果一致（不累积副作用）。"""
        exporter.counter_inc("x", 1.0)
        first = exporter.render()
        second = exporter.render()
        assert first == second, "render() should not mutate state"

    def test_distinct_metrics_kept_separate(self, exporter):
        """不同名字的指标互不干扰。"""
        exporter.counter_inc("a", 1.0)
        exporter.counter_inc("b", 10.0)

        samples = {n: v for n, _l, v in _parse_exposition(exporter.render())}
        assert samples["test_a"] == 1.0
        assert samples["test_b"] == 10.0
