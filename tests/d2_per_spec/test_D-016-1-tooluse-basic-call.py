"""D-016-1-tooluse-basic-call 测试用例。

测试目标：`skills/router.py` 的 `SkillRouter`（选 skill 再调 = 本仓的「基本工具调用」）

⚠ **测的是真实现**（`skills/router.py`）：
- `plan(user_query)` ⇒ 选一个 skill + 给参数 + 给置信度
  （**LLM 优先，不可用时按 `KEYWORD_RULES` 规则回落**）
- `route(user_query)` ⇒ **plan + 真的调那个 skill + 汇总成一份载荷**

⚠⚠⚴ **本文件与既有覆盖的分工（别把重复当增量）**

⚗ ⚠⚠ **账本上一轮说「D-016 已被 `skills/tests/test_skill_router.py` 覆盖」——
那个说法是错的**：那个文件测的是 **`skills.router_registry.SkillRouterRegistry`**
（register / dispatch / list_skills / get_metadata），**是另一个类**，
⚠ 文件名与被测对象对不上 ⇒ **按文件名找主覆盖会找错对象**。

⚗ 真正测到 `SkillRouter` 的是 `skills/tests/test_smoke_v2.py::test_router_rule_fallback`
—— **1 条**，只断言 5 个查询选对了 skill（走的是 `plan()`，**没调过 skill**）。

⚗ **本文件补的是那一整条「基本工具调用」链路**：
`plan()` 的参数语义 · `route()` 的执行与错误处理 · LLM 路径与三条降级路径。

⚠⚠⚴ **本文件最要紧的一条发现**（见 `TestRoute` 段）：

> 🔴 **`plan()` 给的 `params` 是**占位提示**，不是真实参数**。
> ⚠ **规则回落路径下没人填它** ⇒ `route()` 会把
> `{"query": "<extract from user>"}` 这种**字面占位串**直接递给 skill。
> ⇒ 而 **D-Phase 自己的评测 harness 正是这么调的**
> （`benchmarks/harness/runner.py:112`、`benchmarks/baselines/runner.py:121`）
> ⇒ ⚠⚠ **tools 档基线一直在拿占位串调 skill**。

⚠ **纯内存、无 IO、无网络、无外部依赖**（夹具用假注册表 ⇒ 不读 skills 目录）⇒ 任何环境都能跑。
"""
from __future__ import annotations

import json

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from skills.router import SkillRouter

_HAS_ROUTER = True  # 保留标记：各用例里的 skip 分支读起来统一


class _FakeRegistry:
    """假注册表：记下每次调用，够 `SkillRouter` 用。

    ⚠ `SkillRouter.__init__` 只要四样东西：
    `describe_for_llm()` / `get(name)` / `call(name, **params)` / `list()`。
    """

    def __init__(self, names=("arxiv_search",), raises=None):
        self._names = list(names)
        self._raises = raises
        self.calls = []          # [(name, params)]
        self._meta = {n: {"name": n, "description": "fake"} for n in self._names}

    def describe_for_llm(self):
        return "fake skills: " + ", ".join(self._names)

    def get(self, name):
        return self._meta.get(name)

    def list(self):
        return [type("S", (), self._meta[n])() for n in self._names]

    def call(self, name, **params):
        self.calls.append((name, params))
        if self._raises is not None:
            raise self._raises
        return {"ok": True, "echo": params}


class _FakeLLM:
    """假 LLM 客户端。"""

    def __init__(self, reply=None, raises=None):
        self._reply = reply
        self._raises = raises
        self.seen = []

    def chat(self, system=None, user=None):
        self.seen.append((system, user))
        if self._raises is not None:
            raise self._raises
        return self._reply


def _router(reg=None, llm=None, use_llm=False):
    if not _HAS_ROUTER:
        pytest.skip("skills.router not available")
    return SkillRouter(registry=reg or _FakeRegistry(), llm_client=llm, use_llm=use_llm)


class TestRuleFallbackRouting:
    """规则回落路径（`use_llm=False`）。"""

    def test_no_llm_uses_rule_fallback(self):
        """⚠ 没有 LLM ⇒ `source` 是 `"rules"`。"""
        r = _router()
        assert r.plan("搜索 transformer 论文")["source"] == "rules"

    def test_query_matching_a_rule_selects_that_skill(self):
        """⚠ 关键词命中 ⇒ 选中对应 skill。

        ⚖ 这 5 组映射由既有主覆盖 `test_smoke_v2.py::test_router_rule_fallback`
        断言过 ⇒ 本条是**同一事实的独立复现**（不是新增覆盖面）。
        """
        r = _router()
        cases = [
            ("搜索 transformer 论文", "arxiv_search"),
            ("跑一下 print(1+2)", "python_sandbox"),
            ("总结一下这篇论文", "paper_summarizer"),
            ("检查引用格式", "citation_check"),
            ("找 huggingface 上的 bert 模型", "hf_hub_search"),
        ]
        for query, expected in cases:
            got = r.plan(query).get("selected_skill")
            assert got == expected, "%r → %r, expected %r" % (query, got, expected)

    def test_unmatched_query_selects_nothing(self):
        """⚠ 一条都匹配不上 ⇒ `selected_skill` 是 `None`，置信度 0。

        ⚠⚠⚴ **本条自己证明前提，而不是「希望」样本匹配不上**：
        匹配是**子串**匹配（关键词 `kw.lower() in q_lower`、tag 同理）
        ⇒ 一个两三个字母的短词就能撞进任何文本。
        ⚗⇒ 所以先拿**真实的规则表**把样本验一遍
        （`KEYWORD_RULES` 是 `skills.router` 的模块级名字），
        ⛔ **不许**只写一句「这个样本应该匹配不上」。
        """
        from skills.router import KEYWORD_RULES

        r = _router()
        q = "zzzzqqqqwwwwvvvvxxxx"
        low = q.lower()
        for rule in KEYWORD_RULES:
            for kw in rule["keywords"]:
                assert kw.lower() not in low, "sample accidentally matches %r" % kw
            for tag in rule["tags"]:
                assert tag.lower() not in low, "sample accidentally matches tag %r" % tag

        plan = r.plan(q)
        assert plan["selected_skill"] is None
        assert plan["confidence"] == 0.0
        assert plan["reasoning"] == "no keyword matched any skill"
        assert plan["params"] == {}

    def test_confidence_is_bounded_and_rounded(self):
        """⚠ 置信度被归一到 `[0,1]` 且**保留两位小数**。"""
        r = _router()
        plan = r.plan("搜索 transformer 论文")
        assert 0.0 <= plan["confidence"] <= 1.0
        assert plan["confidence"] == round(plan["confidence"], 2)

    def test_all_matches_is_capped_at_five(self):
        """⚠ `all_matches` 最多给 5 条（给的是「排前面的」）。"""
        r = _router()
        plan = r.plan("搜索 arxiv 论文 找文献 paper search literature")
        assert "all_matches" in plan
        assert len(plan["all_matches"]) <= 5

    def test_params_are_placeholders_not_the_user_query(self):
        """⚠⚠⚴ **`plan()` 给的 `params` 是**占位提示**，不是真实参数**。

        ⚗ `_plan_by_rules` 返回 `dict(top_rule["params_hint"])`
        ⇒ 值是 `"<extract from user>"` / `"<url or path>"` 这种**占位串**。
        ⚖ docstring 自己写着「**占位 hint，让上层知道怎么填**」
        ⇒ ⚠ **「填」那一步不在 `plan()` 里**。
        ✅ 本条钉住当前真实行为。
        """
        r = _router()
        plan = r.plan("搜索 transformer 论文")
        assert plan["params"], "a rule match should carry params"
        for value in plan["params"].values():
            assert value.startswith("<") and value.endswith(">"), (
                "params values are placeholders, not the user's text: %r" % (plan["params"],)
            )
        assert "transformer" not in json.dumps(plan["params"], ensure_ascii=False)


class TestRoute:
    """`route()` = plan + 执行 + 汇总（D-016「基本工具调用」的正体）。"""

    def test_route_returns_the_full_payload_shape(self):
        """⚠ 返回值是**固定的 9 个键**。"""
        r = _router()
        out = r.route("搜索 transformer 论文")
        assert set(out) == {
            "user_query", "selected_skill", "confidence", "reasoning",
            "params", "result", "skill_error", "router_error", "llm_raw",
        }

    def test_route_executes_the_selected_skill(self):
        """⚠ 真的调了那个 skill。"""
        reg = _FakeRegistry()
        r = _router(reg=reg)
        r.route("搜索 transformer 论文")
        assert len(reg.calls) == 1
        assert reg.calls[0][0] == "arxiv_search"

    def test_route_returns_the_skill_result(self):
        """⚠ skill 的返回值原样出现在 `result` 里。"""
        reg = _FakeRegistry()
        r = _router(reg=reg)
        out = r.route("搜索 transformer 论文")
        assert out["result"] == {"ok": True, "echo": reg.calls[0][1]}

    def test_route_captures_skill_errors(self):
        """⚠⚠ skill 抛异常 ⇒ **不外溢**，记进 `skill_error`，`result` 留 `None`。

        ⚗ 错误文案是 `f"{type(e).__name__}: {e}"` ⇒ **带异常类名**（便于定位）。
        """
        reg = _FakeRegistry(raises=ValueError("boom"))
        r = _router(reg=reg)
        out = r.route("搜索 transformer 论文")
        assert out["skill_error"] == "ValueError: boom"
        assert out["result"] is None

    def test_route_passes_the_placeholder_params_to_the_skill(self):
        """⚠⚠⚴ **规则回落路径下，skill 收到的是字面占位串**。

        🔴 **这是本文件最重要的发现**：
        `plan()` 给的 `params` 是**占位提示** ⇒ `route()` 原样递给 skill
        ⇒ skill 收到的 `query` 是 `"<extract from user>"` 而不是用户的问题。

        ⚖ **两个评测 harness 正是这么调的**：
        `benchmarks/harness/runner.py:112` 与 `benchmarks/baselines/runner.py:121`
        ⇒ `router.reg.call(plan["selected_skill"], **(plan.get("params") or {}))`
        ⇒ ⚠⚠ **tools 档基线一直在拿占位串调 skill**，
        而因为**参数名是对的**（`query`），skill **不会抛异常**
        ⇒ ⚠ **失败是静默的**（harness 把它记成 `"empty"`）。

        ⚖ 对照：**LLM 路径给的是真参数**（见 `TestLlmPath`）
        ⇒ ⇒ 坏的**只有规则回落这一条**，而评测用的**正是那一条**。
        ✅ 本条钉住当前真实行为。
        """
        reg = _FakeRegistry()
        r = _router(reg=reg)
        r.route("搜索 transformer 论文")
        _name, params = reg.calls[0]
        assert params == {"query": "<extract from user>"}, (
            "the rule path hands the skill a literal placeholder, not the user's query"
        )

    def test_route_llm_raw_is_always_none(self):
        """⚠⚠⚴ **`route()["llm_raw"]` 永远是 `None`** —— 键名对不上。

        ⚗ `plan()` 写的是 `"llm_raw"`（降级路径），
        而 `route()` 读的是 `plan.get("raw")` ⇒ **读不到**。
        ⇒ ⚠ **LLM 的原始输出永远不会被带出来** ⇒ 降级时无法排查。
        ✅ 本条钉住当前真实行为。
        """
        llm = _FakeLLM(reply="这不是 JSON")
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("搜索 transformer 论文")
        assert plan.get("llm_raw"), "the plan does carry llm_raw"
        out = r.route("搜索 transformer 论文")
        assert out["llm_raw"] is None, "route() reads plan['raw'], but plan writes 'llm_raw'"

    def test_route_router_error_comes_from_the_plan(self):
        """⚠ `router_error` 取的是 plan 里的 `"error"` 键。"""
        llm = _FakeLLM(reply=json.dumps({
            "selected_skill": "arxiv_search",
            "params": {"query": "真实问题"},
            "error": "模型自己说选不了",
        }))
        r = _router(llm=llm, use_llm=True)
        out = r.route("搜索 transformer 论文")
        assert out["router_error"] == "模型自己说选不了"

    def test_route_skips_execution_when_the_plan_has_an_error_key(self):
        """⚠⚠ plan 带 `"error"` ⇒ **skill 根本不被调用**。

        ⚖ ⚠ **但 `skill_error` 仍是 `None`** ⇒ 调用方**分不清**
        「没执行」与「执行了但返回 None」⇒ 两种情况在载荷里长得一样。
        """
        reg = _FakeRegistry()
        llm = _FakeLLM(reply=json.dumps({
            "selected_skill": "arxiv_search",
            "params": {"query": "x"},
            "error": "选不了",
        }))
        r = _router(reg=reg, llm=llm, use_llm=True)
        out = r.route("搜索 transformer 论文")
        assert reg.calls == [], "the skill must not be called when the plan carries an error"
        assert out["skill_error"] is None, (
            "but skill_error stays None ⇒ 'not executed' and 'returned None' look identical"
        )


class TestLlmPath:
    """LLM 路径与它的三条降级路径。"""

    def test_llm_plan_is_marked_as_such(self):
        """⚠ LLM 可用且解析成功 ⇒ `source` 是 `"llm"`。"""
        llm = _FakeLLM(reply=json.dumps({
            "selected_skill": "arxiv_search",
            "params": {"query": "transformer"},
            "confidence": 0.9,
            "reasoning": "像检索类",
        }))
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("找 transformer 论文")
        assert plan["source"] == "llm"
        assert plan["selected_skill"] == "arxiv_search"

    def test_llm_params_are_passed_through_unchanged(self):
        """✅⚠ **LLM 路径给的是真参数**（不是占位串）—— 与规则路径**正好相反**。

        ⚖ ⇒ 坏的**只有**规则回落那一条。
        """
        reg = _FakeRegistry()
        llm = _FakeLLM(reply=json.dumps({
            "selected_skill": "arxiv_search",
            "params": {"query": "transformer"},
        }))
        r = _router(reg=reg, llm=llm, use_llm=True)
        r.route("找 transformer 论文")
        _name, params = reg.calls[0]
        assert params == {"query": "transformer"}

    def test_llm_choosing_an_unknown_skill_falls_back_to_rules(self):
        """⚠⚠ LLM 编造了一个不存在的 skill ⇒ **回落**到规则，并说清原因。"""
        llm = _FakeLLM(reply=json.dumps({
            "selected_skill": "不存在的技能",
            "params": {"query": "x"},
        }))
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("搜索 transformer 论文")
        assert plan["source"] == "rules"
        assert plan["selected_skill"] == "arxiv_search", "should have fallen back to the rule match"
        assert "不存在的技能" in plan["llm_fallback_reason"]
        assert "available_skills" in plan

    def test_llm_returning_non_json_falls_back_and_keeps_the_raw_text(self):
        """⚠⚠ LLM 输出的不是 JSON ⇒ 回落，**并保留原始输出**（便于排查）。"""
        llm = _FakeLLM(reply="模型今天说了一堆人话")
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("搜索 transformer 论文")
        assert plan["source"] == "rules"
        assert plan["llm_raw"] == "模型今天说了一堆人话"
        assert "JSON parse failed" in plan["llm_fallback_reason"]

    def test_llm_raising_falls_back(self):
        """⚠⚠ LLM 完全不通（网络/超时/认证）⇒ 回落，说清异常类型。"""
        llm = _FakeLLM(raises=ConnectionError("连不上"))
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("搜索 transformer 论文")
        assert plan["source"] == "rules"
        assert "ConnectionError" in plan["llm_fallback_reason"]
        assert "连不上" in plan["llm_fallback_reason"]

    def test_llm_exception_path_does_not_keep_the_raw_text(self):
        """⚠⚠ **两条降级路径的字段不对称**：JSON 解析失败**保留** `llm_raw`，
        而 LLM 直接抛异常那条**根本没有这个键**。

        ⚗ 前者有 `raw` 变量可取，后者压根没拿到输出 ⇒ 键就不存在。
        ⚖ 对消费者：想读 `llm_raw` 就必须用 `.get()`，不能用 `[...]`。
        """
        llm = _FakeLLM(raises=ConnectionError("连不上"))
        r = _router(llm=llm, use_llm=True)
        plan = r.plan("搜索 transformer 论文")
        assert "llm_raw" not in plan

    def test_use_llm_false_ignores_the_llm_client(self):
        """⚠ `use_llm=False` ⇒ **连 LLM 都不问**（省一次网络往返）。"""
        llm = _FakeLLM(reply=json.dumps({"selected_skill": "arxiv_search"}))
        r = _router(llm=llm, use_llm=False)
        r.plan("搜索 transformer 论文")
        assert llm.seen == [], "the LLM must not be called when use_llm is False"

    def test_llm_prompt_contains_the_user_query(self):
        """⚠ 提示词里带上了用户原话。"""
        llm = _FakeLLM(reply=json.dumps({"selected_skill": "arxiv_search"}))
        r = _router(llm=llm, use_llm=True)
        r.plan("找 transformer 论文")
        _system, user = llm.seen[0]
        assert "找 transformer 论文" in user
