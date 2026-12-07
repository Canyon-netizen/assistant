"""D-033-1-safety-rate-limit 测试用例。

测试目标：agents/bridge/channels.py 的 RateLimiter（令牌桶速率限制）

⚠⚠ **不测时间流逝**（sleep 真实等待 ⇒ 慢且 flaky）：
`_refill` 按 `elapsed * rate` 补令牌，测试里可以**直接改 `_last_refill`**
来模拟「过了多久」⇒ 确定性、无等待。

⚠⚠⚠ **一条必须记住的机制**（本文件第一版就栽在这上面）：
**`get_tokens()` 自己也会调 `_refill()`** ⇒ 「取一次令牌看还剩多少」这个动作
**本身会把桶补上一点**（`elapsed × rate`，量级是几微秒）。
⇒ 所以
    ① `get_tokens() == 0.0` 这种**严格相等**必然失败 ⇒ 一律用 `pytest.approx`
    ② **凡是量「还剩几个令牌」的用例，都必须用极小的 rate**（`_RATE_TINY`），
       否则「两次调用之间隔了 0.5 秒」就会补进 0.5 个令牌 ⇒ 断言变成 flaky
       （本机 `tests/scripts` 实测单目录 332 s ⇒ 这种间隔是真实存在的）
⚗ **只有「显式改 `_last_refill` 来模拟流逝」的用例可以用真实 rate**
（那时 elapsed 由那次赋值决定，微秒级漂移不改变结果）。

⚠⚠⚠ **本文件是 D2 十二个 per-spec 里「主覆盖不存在」的两个之一**
（另一个是 D-024 的 `skills/code/code_metrics.py`）：
`agents/tests/` 下**没有** `test_c6_phase.py`
⇒ **C6 桥接模块 10 个类（Feishu/Slack/Discord/Telegram/MultiBridge/RateLimiter/
Webhook/凭证/OAuth）目前整个没有模块级测试**。
⚖ 换句话说：**这里的每一条断言都是真·新增覆盖**，不是「换个位置重测一遍」。
⚗ 其余 10 个 D2 per-spec 文件都有既有主覆盖（`agents/tests/` 或 `skills/tests/`）
⇒ **别把「本文件有 N 条断言」说成「库里多了 N 条覆盖」**。
"""
from __future__ import annotations

import time

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.bridge.channels import RateLimiter

_HAS_RL = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


# ⚠ 极小的 rate：让 `elapsed * rate` 在任何真实时间差下都 ≈ 0
#   （rate=1e-6 时，即使隔了 1 秒也只补 1e-6 个令牌）
_RATE_TINY = 1e-6


class TestRateLimiterInit:
    """构造与参数校验。"""

    def test_defaults(self):
        """默认：rate=1.0、burst=5。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter()
        assert rl.rate == 1.0
        assert rl.burst == 5

    def test_bucket_starts_full(self):
        """初始令牌数 = burst（桶满 ⇒ 头几次都能拿到）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        assert RateLimiter(rate=_RATE_TINY, burst=3).get_tokens() == 3.0

    def test_non_positive_rate_raises(self):
        """rate <= 0 ⇒ ValueError。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        with pytest.raises(ValueError):
            RateLimiter(rate=0)
        with pytest.raises(ValueError):
            RateLimiter(rate=-1.0)

    def test_positive_rate_allowed(self):
        """正数 rate 合法。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        assert RateLimiter(rate=0.5).rate == 0.5

    def test_burst_is_not_validated(self):
        """⚠ burst **没有**参数校验（`burst=0` 不报错，只是永远拿不到令牌）。

        ⚗ 钉这条是为了**别把「burst 非法会报错」当成它的行为** ——
        实现只校验 `rate`。
        """
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=0)
        assert rl.acquire() is False


class TestAcquire:
    """acquire 的取令牌行为。"""

    def test_acquire_within_burst_succeeds(self):
        """桶里有 ⇒ 连续取 burst 次都成功。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=3)
        assert rl.acquire() is True
        assert rl.acquire() is True
        assert rl.acquire() is True

    def test_acquire_beyond_burst_fails(self):
        """超过 burst ⇒ 最后一次失败（**不抛异常**）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=2)
        assert rl.acquire() is True
        assert rl.acquire() is True
        assert rl.acquire() is False

    def test_failed_acquire_does_not_consume(self):
        """失败的 acquire **不扣令牌**（桶仍是空的）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=1)
        assert rl.acquire() is True
        assert rl.acquire() is False
        assert rl.get_tokens() == pytest.approx(0.0, abs=0.01)

    def test_cost_greater_than_one(self):
        """cost > 1 按实际量扣。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=5)
        assert rl.acquire(cost=3.0) is True
        assert rl.get_tokens() == pytest.approx(2.0, abs=0.01)

    def test_cost_exceeding_remaining_fails(self):
        """余额不足 ⇒ 失败（**不是扣成负数**）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=2)
        assert rl.acquire(cost=1.5) is True
        assert rl.acquire(cost=1.0) is False
        assert rl.get_tokens() == pytest.approx(0.5, abs=0.01)

    def test_zero_cost_always_succeeds(self):
        """⚠ cost=0 ⇒ 恒成功（且不扣令牌）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=_RATE_TINY, burst=1)
        rl.acquire(cost=1.0)
        assert rl.acquire(cost=0.0) is True


class TestRefill:
    """_refill 的补充与封顶。"""

    def test_refill_after_time(self):
        """过了一段时间 ⇒ 令牌被补上（用 _last_refill 模拟，不 sleep）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=2.0, burst=10)
        rl.acquire(cost=10.0)
        # ⚠ `get_tokens()` 自己会补一点 ⇒ 必须用 approx，不能写 `== 0.0`
        assert rl.get_tokens() == pytest.approx(0.0, abs=0.01)

        # 模拟「过了 1 秒」⇒ 补 2 个令牌
        rl._last_refill = time.time() - 1.0
        assert rl.get_tokens() == pytest.approx(2.0, abs=0.01)

    def test_refill_is_capped_at_burst(self):
        """补的令牌**封顶在 burst**（不会无限累积）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=10.0, burst=5)
        rl.acquire(cost=5.0)
        assert rl.get_tokens() == pytest.approx(0.0, abs=0.01)

        # 模拟「过了 100 秒」⇒ 理论补 1000 个，但封顶在 5
        rl._last_refill = time.time() - 100.0
        assert rl.get_tokens() == 5.0

    def test_zero_elapsed_does_not_grow(self):
        """没经过时间 ⇒ 令牌不增长。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=10.0, burst=5)
        before = rl.get_tokens()
        after = rl.get_tokens()
        assert after == pytest.approx(before, abs=0.01)
        assert after <= 5.0, "must not exceed burst"

    def test_get_tokens_refills(self):
        """get_tokens() 也会触发补充（不只 acquire）。"""
        if not _HAS_RL:
            pytest.skip("agents.bridge.channels not available")
        rl = RateLimiter(rate=1.0, burst=2)
        rl.acquire(cost=2.0)
        rl._last_refill = time.time() - 3.0
        assert rl.get_tokens() == 2.0     # 封顶在 burst
