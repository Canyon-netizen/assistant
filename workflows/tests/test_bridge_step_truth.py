"""bridge 步骤的"投递真伪"：status 必须反映真实投递结果。

起因（2026-10-01 真机实测，非推测）：
  用户问「帮我调研一下扩散模型的可控生成有哪些方法」，走 literature_map（5 步），
  SSE 回的 workflow_result 是 5 步全 ok —— 而最后一步 notify 一条通知都没发出去，
  因为用户根本没配飞书/Slack（app/backend/workflows_api.py:_hub()
  给的是 transports=[] 的空 hub）。

根因：MultiBridgeHub.broadcast() 的契约是"永不抛异常"
  - agents/bridge/channels.py:265  gather(return_exceptions=True) 把单平台异常摊平成 False
  - agents/bridge/channels.py:262  没有 transport 时直接 return {}
而引擎对 bridge 步骤**完全不做结果判定**（只判 skill/agent），
于是 {} 和全 False 都拿到 sr.status = "ok"。

这里锁住三种情形下 status / error / warning 分别是什么。
"""
from __future__ import annotations

from pathlib import Path

from workflows.engine import (
    _classify_bridge_delivery,
    run_workflow,
)


# ────────── 替身 ──────────


class _OkTransport:
    """投递成功的平台。source 与 agents/bridge 里的真 transport 同名。"""

    def __init__(self, source: str) -> None:
        self.source = source
        self.sent = []

    async def send(self, msg) -> bool:
        self.sent.append(msg)
        return True


class _FailTransport:
    """投递失败的平台：send 抛异常（真实平台网络/鉴权失败的形态）。"""

    def __init__(self, source: str) -> None:
        self.source = source
        self.attempts = 0

    async def send(self, msg) -> bool:
        self.attempts += 1
        raise ConnectionError("%s 鉴权失败" % self.source)


class _SilentFailTransport:
    """投递失败但**不抛异常**、只返回 False 的平台。

    这才是"假成功"最难抓的一种形态：send 正常返回，异常路径完全没被触发。
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self.attempts = 0

    async def send(self, msg) -> bool:
        self.attempts += 1
        return False


def _write(tmp_path: Path, body: str) -> str:
    f = tmp_path / "wf.yaml"
    f.write_text(body, encoding="utf-8")
    return str(f)


def _hub(*transports):
    from agents.bridge import MultiBridgeHub
    return MultiBridgeHub(transports=list(transports))


# ────────── 1. 判定函数本身 ──────────


class TestClassifyBridgeDelivery:
    """_classify_bridge_delivery 的三态契约。"""

    def test_all_delivered_is_ok(self):
        assert _classify_bridge_delivery({"slack": True, "feishu": True}) == ("ok", "")

    def test_partial_is_partial(self):
        state, msg = _classify_bridge_delivery({"slack": True, "feishu": False})
        assert state == "partial"
        assert "slack" in msg and "feishu" in msg

    def test_all_failed_is_none(self):
        state, msg = _classify_bridge_delivery({"slack": False, "feishu": False})
        assert state == "none"
        assert "全部失败" in msg

    def test_empty_result_is_none_not_ok(self):
        """核心回归：{} 不许塌成 ok（旧行为就是 ok）。"""
        state, msg = _classify_bridge_delivery({}, requested=["slack", "feishu"])
        assert state == "none"
        assert "未配置任何可用的通知平台" in msg
        assert "slack" in msg          # 把用户写的目标平台回显出来，便于排查
        assert "feishu" in msg

    def test_empty_result_without_target_names_plain_reason(self):
        state, msg = _classify_bridge_delivery({})
        assert state == "none"
        assert "未配置任何可用的通知平台" in msg

    def test_empty_result_lists_enabled_platforms(self):
        """配了别的平台、但 target_platforms 指向没配的平台 —— 要说清差在哪。"""
        state, msg = _classify_bridge_delivery(
            {}, requested=["feishu"], available=["slack"])
        assert state == "none"
        assert "slack" in msg
        assert "feishu" in msg

    def test_unverifiable_result_is_not_ok(self):
        """自定义 hub 返回非 dict —— 无法核对投递，一律不认成功。"""
        state, msg = _classify_bridge_delivery(None)
        assert state == "none"
        assert "无法确认" in msg


# ────────── 2. 无可用平台（真机场景的复现）──────────


class TestBridgeNoAvailablePlatform:
    """用户没配任何推送平台：不能静默 ok。"""

    def test_empty_hub_reports_skipped_with_reason(self, tmp_path):
        wf = _write(tmp_path,
                    "name: no_platform\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    message_type: notification\n"
                    "    content: '领域扫描完成'\n"
                    "    target_platforms: [slack, feishu]\n")
        run = run_workflow(wf, hub=_hub())          # 一个 transport 都没有
        step = run.step("notify")

        assert step.status == "skipped", "空 hub 时报 ok 就是这次要修的 bug"
        assert "未配置任何可用的通知平台" in step.error
        assert "slack" in step.error and "feishu" in step.error
        assert step.error != ""                     # 要能进 _workflow_steps_brief
        assert step.warning == ""
        # 整体不能还报 ok，否则前端照样画全绿
        assert run.status == "partial"

    def test_literature_map_notify_step_is_not_ok(self, tmp_path):
        """复现真机那条：模板里 target_platforms 写了平台，但用户一个都没配。"""
        wf = _write(tmp_path,
                    "name: literature_map\n"
                    "params:\n"
                    "  topic: {default: '扩散模型'}\n"
                    "steps:\n"
                    "  - id: search\n"
                    "    type: skill\n"
                    "    skill: arxiv_search\n"
                    "    params: {query: '${topic}'}\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    message_type: notification\n"
                    "    content: '「${topic}」领域扫描完成'\n"
                    "    target_platforms: [slack, feishu]\n"
                    "    depends_on: [search]\n")

        class _Registry:
            def call(self, name, **kw):
                return {"papers": [{"title": "T", "id": "1"}]}

        run = run_workflow(wf, registry=_Registry(), hub=_hub())
        search = run.step("search")
        notify = run.step("notify")

        assert search.status == "ok"                # 检索是真跑了的
        assert notify.status == "skipped"           # 但通知确实没发出去
        assert "未配置任何可用的通知平台" in notify.error
        assert run.status == "partial"

    def test_failure_does_not_break_later_steps(self, tmp_path):
        """优雅降级：投递失败不该让整条工作流崩掉。

        模板里 notify 是最后一步 on_error: skip，但引擎层面不能依赖这个 ——
        这里 notify 后面还有一步，且 notify **没有**写 on_error（默认 fail）。
        """
        wf = _write(tmp_path,
                    "name: degrade\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n"
                    "  - id: after\n"
                    "    type: skill\n"
                    "    skill: echo\n"
                    "    params: {x: 1}\n"
                    "    depends_on: [notify]\n")

        class _Registry:
            def call(self, name, **kw):
                return {"echoed": kw}

        run = run_workflow(wf, registry=_Registry(), hub=_hub())
        assert run.step("notify").status == "skipped"
        # notify 不是 failed → 不阻断依赖它的后续步骤
        after = run.step("after")
        assert after.status == "ok", after.error
        assert after.result == {"echoed": {"x": 1}}
        assert run.status == "partial"

    def test_target_platforms_filter_matching_nothing_does_not_fall_back(self, tmp_path):
        """过滤后为空不许退回全量 hub（那会把消息发给用户明确排除的平台）。"""
        wf = _write(tmp_path,
                    "name: filter_miss\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'only feishu'\n"
                    "    target_platforms: [feishu]\n")
        slack = _OkTransport("slack")
        run = run_workflow(wf, hub=_hub(slack))
        step = run.step("notify")

        assert step.status == "skipped"
        assert "feishu" in step.error and "slack" in step.error
        assert slack.sent == [], "不该回退到全量 hub 乱发"
        assert step.result == {}


# ────────── 3. 部分平台成功 ──────────


class TestBridgePartialDelivery:
    """一部分平台收到、一部分没收到：不能算全成功。"""

    def test_partial_delivery_is_warning_not_ok(self, tmp_path):
        wf = _write(tmp_path,
                    "name: partial\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n"
                    "    target_platforms: [slack, feishu]\n")
        slack = _OkTransport("slack")
        feishu = _FailTransport("feishu")
        run = run_workflow(wf, hub=_hub(slack, feishu))
        step = run.step("notify")

        assert step.status == "ok"                  # 有产出（slack 真收到了）
        assert step.error == ""
        assert "部分投递成功" in step.warning       # 但必须留痕，前端按 warning 画 ⚠️
        assert step.result == {"slack": True, "feishu": False}
        assert run.status == "partial"
        assert slack.sent and feishu.attempts == 1  # 两个平台都真的被尝试过

    def test_silent_false_return_is_caught(self, tmp_path):
        """send 正常返回但结果为 False：异常路径没触发，最容易漏判。"""
        wf = _write(tmp_path,
                    "name: silent_fail\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n")
        run = run_workflow(wf, hub=_hub(_SilentFailTransport("slack")))
        step = run.step("notify")

        assert step.status == "skipped"
        assert "全部失败" in step.error
        assert run.status == "partial"


# ────────── 4. 全部平台失败 ──────────


class TestBridgeAllFailed:
    """配了平台、也确实尝试了，但一个都没送到。"""

    def test_all_transports_failing_is_skipped(self, tmp_path):
        wf = _write(tmp_path,
                    "name: all_fail\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n")
        slack = _FailTransport("slack")
        feishu = _SilentFailTransport("feishu")
        run = run_workflow(wf, hub=_hub(slack, feishu))
        step = run.step("notify")

        assert step.status == "skipped"
        assert "全部失败" in step.error
        assert "slack" in step.error and "feishu" in step.error
        assert run.status == "partial"
        assert slack.attempts == 1 and feishu.attempts == 1   # 真的试过了

    def test_exc_and_false_failures_are_reported_together(self, tmp_path):
        """抛异常的平台与返回 False 的平台要一起出现在 error 里。"""
        wf = _write(tmp_path,
                    "name: mixed_fail\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n")
        run = run_workflow(wf, hub=_hub(
            _FailTransport("slack"), _SilentFailTransport("feishu"),
            _FailTransport("discord")))
        step = run.step("notify")

        assert step.status == "skipped"
        for name in ("slack", "feishu", "discord"):
            assert name in step.error
        assert step.result == {"slack": False, "feishu": False, "discord": False}


# ────────── 5. 全部成功（不许被误伤）──────────


class TestBridgeAllDelivered:
    def test_all_delivered_stays_ok(self, tmp_path):
        wf = _write(tmp_path,
                    "name: all_ok\n"
                    "steps:\n"
                    "  - id: notify\n"
                    "    type: bridge\n"
                    "    content: 'scan done'\n"
                    "    target_platforms: [slack, feishu]\n")
        run = run_workflow(wf, hub=_hub(
            _OkTransport("slack"), _OkTransport("feishu")))
        step = run.step("notify")

        assert step.status == "ok"
        assert step.error == "" and step.warning == ""
        assert step.result == {"slack": True, "feishu": True}
        assert run.status == "ok"
