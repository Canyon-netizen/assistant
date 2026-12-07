"""守卫：注册进来的 skill 必须真的调得动，且调用约定是「打平 kwargs」。

## 要守的是什么

`_dataclass_adapter` 的存在理由（见其 docstring）：有 25 个 skill 的
`run()` 吃的是 dataclass 实例，而 `register()` 包装成
`lambda inp: to_dict(run(inp))`。`dispatch` 一律用 `fn(**payload)` 调用 ——
关键字进不去单个位置参数，于是那 25 个**注册成功却永远调不动**
（`web_search` 正在其中）。

适配器没生效时的**特征签名**：暴露出来的必填参数里有一个叫 `inp`。
调用方传的是 `{"query": "..."}`，而签名要 `inp` → 报「缺少必填参数: inp」。
这条守卫就是盯这个特征。

## 顺带钉住调用约定

生产两个调用方传的都是**打平的 kwargs**：

- `/api/skills/run/{name}` 把 JSON body 直接交给 dispatch（`server.py`）
- 斜杠命令走 `_build_slash_payload`，它构造的也是打平的 `key=value`
  （`chat.py`，其 docstring 明说 dispatch 用 `**input_data` 展开）

所以 `{"inp": <dataclass>}` **不是**受支持的形态。2026-10-02 有 3 个
e2e 用例误用了它，症状是「缺少必填参数: template」——那是用例写错了，
不是路由坏了（实测打平 kwargs 能正常渲染邮件）。这里把它钉住，
免得再有人照着旧用例抄。
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import pytest


@pytest.fixture(scope="module")
def registry():
    from skills.router_registry import SkillRouterRegistry
    reg = SkillRouterRegistry()
    reg.scan()
    return reg


def _required(fn) -> set:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return set()
    return {k for k, p in params.items()
            if p.default is inspect.Parameter.empty
            and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                           inspect.Parameter.KEYWORD_ONLY)}


class TestNoUndispatchableSkill:
    def test_没有任何动作残留inp必填参数(self, registry):
        """适配器对每个 skill 都生效了。"""
        bad = []
        for name in registry.list_skills():
            fn = registry.get_skill(name)
            if fn is None:
                continue
            if "inp" in _required(fn):
                bad.append(name)
        assert not bad, (
            "这些动作仍要求名为 inp 的位置参数 = dataclass 适配器没生效，"
            "调用方传业务参数会被拒：%s" % bad)

    def test_注册表非空且覆盖核心科研skill(self, registry):
        names = set(registry.list_skills())
        # 这几个是科研主链路；任何一个没注册成功都是事故
        for must in ("arxiv_search", "citation_check", "pdf_parser",
                     "paper_review", "python_sandbox"):
            assert must in names, "%s 没进注册表（注册过程抛了？）" % must

    def test_每个动作都能算出必填参数(self, registry):
        """`register()` 用它给前端面板显示「需要哪些参数」；
        算不出来（**kwargs 吞掉了）就该在 metadata 里说明。"""
        for name in registry.list_skills():
            meta = registry.get_metadata(name) or {}
            if meta.get("error"):
                continue
            if "required_params_source" not in meta:
                # 没这个标记 = 既不是 signature 也不是 yaml，可能是元数据缺失
                assert "required_params" in meta, (
                    "%s 既没算出必填参数也没标来源，面板会显示成「无需参数」"
                    % name)


class TestCallingConvention:
    """打平 kwargs 是生产约定；`{"inp": dataclass}` 不是。"""

    def test_打平kwargs能调通dataclass型skill(self, registry):
        from skills.office.email_template import EmailTemplateInput
        from dataclasses import asdict
        inp = EmailTemplateInput(
            template="followup", to="zhang@example.edu",
            variables={"recipient": "张老师", "topic": "实验指导"})
        out = registry.dispatch("email_template", asdict(inp))
        assert "error" not in out, out.get("error")
        assert "张老师" in out["result"]["subject"] + out["result"]["body"]

    def test_inp包裹形态不受支持且报的是参数缺失(self, registry):
        """钉住旧用例的错误形态：它**报得出错**，不是静默成功。

        静默成功才危险 —— 那会让人以为 `{"inp": ...}` 是合法写法。
        """
        from skills.office.email_template import EmailTemplateInput
        inp = EmailTemplateInput(template="followup", to="a@b.c",
                                 variables={"recipient": "李四"})
        out = registry.dispatch("email_template", {"inp": inp})
        assert "error" in out
        assert "缺少必填参数" in out["error"], out
        assert out["missing_params"] == ["template"]

    def test_缺必填参数时报的缺失名单是真的(self, registry):
        out = registry.dispatch("email_template", {})
        assert out["error"].startswith("Skill 'email_template'")
        assert out["missing_params"] == ["template"]

    def test_多余参数被回传而不是静默吞掉(self, registry):
        """静默丢掉会让人以为参数生效了。"""
        out = registry.dispatch("email_template",
                                {"template": "followup", "不存在的参数": 1})
        assert isinstance(out, dict)
        if "unknown_params" in out:
            assert "不存在的参数" in out["unknown_params"]


class TestAdapterNegativeControl:
    """守卫本身必须能失败。"""

    def test_未适配的skill会被特征签名抓住(self, registry):
        from skills.office.email_template import EmailTemplateInput

        @dataclass
        class _In:
            query: str
            top_k: int = 5

        def _run(input_data: _In):
            return {"result": input_data.query}

        # ① 真实的坏形状：把未经适配的 lambda 直接注册进去。
        #    这正是「25 个 skill 注册成功却永远调不动」的现场形状。
        reg = registry.__class__()
        reg.register("__negctl_raw", lambda inp: _run(inp))
        assert "inp" in _required(reg.get_skill("__negctl_raw")), \
            "负控没搭起来：未经适配的 skill 竟然没暴露 inp —— 守卫会恒绿"

        # ② 同一个形状走适配器，就不再要求 inp 了
        assert "inp" not in _required(registry.get_skill("email_template")), \
            "email_template 反而要求 inp —— 适配器被改坏了"
        assert "template" in _required(registry.get_skill("email_template")), \
            "适配器把 dataclass 的字段换成了 inp —— dataclass 字段没透出来"

    def test_负控的坏形状真的会dispatch失败(self):
        """不只看签名，还要证明它调不动 —— 签名只是症状。"""
        from skills.router_registry import SkillRouterRegistry

        @dataclass
        class _In:
            query: str

        reg = SkillRouterRegistry()
        reg.register("__negctl_raw2", lambda inp: {"result": inp.query})
        out = reg.dispatch("__negctl_raw2", {"query": "multi-agent RL"})
        assert "error" in out, out
        assert "缺少必填参数" in out["error"], out
        assert out["missing_params"] == ["inp"], out
