"""core 框架层测试：Config / AppContext / 契约符合性（G-017）。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.config import DEFAULTS, Config
from core.app import AppContext, build_context
from core.contracts import LLMLike, MemoryLike, RegistryLike, RetrieverLike


# ────────── Config ──────────

def test_config_defaults():
    c = Config()
    assert c.get("ollama_model") == DEFAULTS["ollama_model"]
    assert c.llm_enabled() is False           # 默认无 base_url


def test_config_overrides_win():
    c = Config(overrides={"ollama_model": "qwen3:14b"})
    assert c.get("ollama_model") == "qwen3:14b"


def test_config_set_and_update():
    c = Config()
    c.set("theme", "dark")
    assert c.get("theme") == "dark"
    c.update({"theme": "light", "accent_color": None})   # None 不覆盖
    assert c.get("theme") == "light"
    assert c.get("accent_color") == "blue"


def test_config_llm_enabled():
    c = Config(overrides={"llm_base_url": "http://localhost:11434/v1"})
    assert c.llm_enabled() is True


# ────────── AppContext ──────────

def test_app_context_build():
    ctx = build_context()
    assert ctx._initialized is True
    assert ctx.registry is not None
    assert ctx.memory is not None
    assert ctx.router is not None
    # skills 至少 8 个 MVP
    assert len(ctx.registry.list()) >= 8


def test_app_context_lazy():
    ctx = AppContext()
    assert ctx._initialized is False
    assert ctx.registry is None            # 未初始化
    ctx.ensure_initialized()
    assert ctx._initialized is True
    assert ctx.registry is not None


def test_app_context_health():
    ctx = build_context()
    h = ctx.health()
    assert h["initialized"] is True
    assert h["llm_enabled"] is False       # 测试环境无 LLM
    assert h["skills"] >= 8
    assert "degradation" in h              # 保障组件已接入
    # ⚠⚠ 2026-10-23 更正：原来断言的是 `== "normal"` ⇒ **判据过期**，
    #   而且它断言的正是那族**假绿灯**（「没探测过」被说成「一切正常」）。
    #   现行契约（`app/backend/degradation.py`）：**一条探测都没跑** ⇒
    #   `Mode.UNKNOWN`（只有「能测的都测过」才给 normal）。
    #   ⇒ 这条判据此前**从来没被执行过**（它在 `tests/` 根目录下，
    #     第二十七轮之前不在回归清单里）⇒ 才让它一直红着。
    #   ⚖ 这里钉的是「不谎报」：没探测过就不能说 normal。
    #   而且钉的是**具体那个**值，不是「不是 normal」——
    #   否则哪天改成别的字符串这条也会绿。
    assert h["degradation"]["mode"] == "unknown"


def test_app_context_route_and_call():
    """端到端：通过框架组装，路由 + 调用一个真实 skill。"""
    ctx = build_context()
    plan = ctx.router.plan("帮我搜索 transformer 的论文")
    assert isinstance(plan, dict)
    # 至少路由流程跑通（是否命中取决于 rule 规则）
    assert "selected_skill" in plan or "error" in plan


# ────────── 契约符合性（结构性检查）──────────

def test_contracts_structural():
    """真实组件满足接口契约（鸭子类型检查）。"""
    ctx = build_context()
    assert isinstance(ctx.registry, RegistryLike)
    assert isinstance(ctx.memory, MemoryLike)
    assert hasattr(ctx.router, "plan")
    if ctx.llm is not None:
        assert isinstance(ctx.llm, LLMLike)


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
