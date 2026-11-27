"""workflow 端到端接线测试（2026-09-30）。

## 为什么要有这个文件

`workflows/engine.py` 的 `run_workflow()` 一直**接受** registry / llm / hub /
on_human_step 四个依赖，引擎本身也支持 skill / prompt / human / bridge 四种步骤。
真正的问题在 HTTP 层：`app/backend/workflows_api.py` 里那句
`run_workflow(path, params)` **一个依赖都没传**。

后果实测（修之前）：
    paper_ingest      search=failed(RuntimeError: skill 步骤需要 registry)
                      confirm=pending, index=pending
    daily_paper_digest 同样第一个 step 就死

也就是**两个内置模板没有一个能跑**，而 /api/workflows 列表接口还返回 200、
把 step 类型照常报给前端，看上去一切正常。

## 这里钉住的行为
1. SkillRouterRegistry 满足 core.contracts.RegistryLike（原来只有
   get_skill/list_skills，缺 call，协议不满足）
2. HTTP 层真的把三个依赖传进了引擎
3. LLM / hub 缺失时**降级**而不是让整条 run 失败 —— 检索到的论文是真干完的活
4. human 步骤默认**拒绝**：无头 HTTP 里没有真人，替用户点"同意"等于让
   "下载 PDF 并写本地"在没有确认的情况下发生
5. 任何步骤 skipped 时 run.status 必须是 partial，不能报 ok
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml

from core.contracts import RegistryLike
from skills.router_registry import SkillRouterRegistry
from workflows.engine import run_workflow

TEMPLATES = Path(__file__).resolve().parents[2] / "workflows" / "templates"


# ──────────────────── 1. registry 契约 ────────────────────

def test_router_registry_satisfies_registry_like():
    reg = SkillRouterRegistry()
    assert isinstance(reg, RegistryLike), (
        "缺 call/get/list 就不满足 RegistryLike，"
        "工作流引擎的 registry.call() 拿不到可用实现")


def test_call_invokes_the_skill_run_fn():
    reg = SkillRouterRegistry()
    called = {}

    def fake_run(query, max_results=10):
        called.update(query=query, max_results=max_results)
        return [{"title": "x"}]

    reg.register("fake_skill", fake_run)
    assert reg.call("fake_skill", query="diffusion", max_results=3) == [{"title": "x"}]
    assert called == {"query": "diffusion", "max_results": 3}


def test_call_raises_on_unknown_skill():
    """必须抛异常而不是返回 None。

    返回 None 会被上层误判成"跑通了但没结果"——那正是最难查的一类假象。
    """
    reg = SkillRouterRegistry()
    with pytest.raises(KeyError):
        reg.call("no_such_skill")


def test_get_and_list_are_aliases():
    reg = SkillRouterRegistry()
    reg.register("a", lambda: 1)
    assert reg.get("a") is reg.get_skill("a")
    assert reg.list() == reg.list_skills() == ["a"]


# ──────────────────── 2. 引擎：skipped 必须让 run 不是 ok ────────────────────

def _write(tmp_path: Path, steps, **kw) -> str:
    spec = {"name": "t", "steps": steps}
    spec.update(kw)
    p = tmp_path / "t.yaml"
    p.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    return str(p)


def test_skipped_step_makes_run_partial_not_ok(tmp_path):
    """回归：曾经 summarize 失败后按 on_error=skip 变 skipped，
    而 run.status 只在"步骤状态恰好是 failed"时才置失败，
    于是整个 run 报 ok —— 前端画成全绿，而那一步压根没跑。"""
    class Boom:
        def chat(self, *a, **k):
            raise RuntimeError("网络炸了")

    wf = _write(tmp_path, [
        {"id": "s1", "skill": "noop"},
        {"id": "s2", "prompt": "总结", "depends_on": ["s1"], "on_error": "skip"},
    ])

    class Reg:
        def call(self, name, **kw):
            return "ok"

    run = run_workflow(wf, registry=Reg(), llm=Boom(),
                       on_human_step=lambda *a, **k: False)
    assert [s.status for s in run.steps] == ["ok", "skipped"]
    assert run.status == "partial", "有步骤没干成，整体不能报 ok"


def test_all_ok_run_is_ok(tmp_path):
    class Reg:
        def call(self, name, **kw):
            return "ok"

    class Llm:
        def chat(self, *a, **k):
            return "总结完毕"

    wf = _write(tmp_path, [
        {"id": "s1", "skill": "noop"},
        {"id": "s2", "prompt": "总结", "depends_on": ["s1"]},
    ])
    run = run_workflow(wf, registry=Reg(), llm=Llm(),
                       on_human_step=lambda *a, **k: False)
    assert run.status == "ok"
    assert run.steps[1].result == "总结完毕"


# ──────────────────── 3. human 步骤默认拒绝 ────────────────────

def test_http_layer_human_step_defaults_to_reject():
    """无头 HTTP 请求里没有真人，引擎同步执行也不会等谁点按钮。

    替用户点"同意"意味着让"下载 PDF 并写入本地"在没有确认的情况下发生，
    所以默认必须拒绝，且要让调用方显式传 auto_approve 才能放行。
    """
    from app.backend.workflows_api import _on_human_step
    assert _on_human_step("confirm", {"prompt": "将下载以上论文并索引。继续？"}) is False


def test_http_layer_wires_all_three_dependencies():
    """HTTP 端点必须把 registry / llm / hub 都传进引擎。

    原来那句 `run_workflow(path, params)` 一个都没传，
    于是内置模板第一个 step 就 RuntimeError。
    """
    from app.backend import workflows_api as M
    src = (Path(M.__file__)).read_text(encoding="utf-8")
    assert "registry=registry" in src, "端点没有传 registry"
    assert "llm=llm" in src, "端点没有传 llm"
    assert "hub=hub" in src, "端点没有传 hub"
    assert "on_human_step=human_cb" in src, "端点没有传 human 回调"


def test_degradable_llm_lets_other_steps_keep_their_results(tmp_path):
    """没有 LLM 时，prompt 步骤要降级，**不能**让整条 run 失败。

    科研场景里"总结失败"不该把"检索到的 5 篇论文"一起丢掉 —— 那是真干完的活。

    ⚠ 2026-10-01 改过方向。原来这里断言的是
        `assert "没有 LLM" in stub.chat(...)` —— 也就是要求替身
        **返回一段说明文字当作模型输出**。那正是要修的 bug：
        引擎看到非空字符串就判步骤 ok、run ok，而那段话会被
        `_save_step_output` 原样写进交付物 `outline.md`。
        整条 run 界面上全绿，而真正的产出一步都没做。
        现在替身返回空串 + `degraded=True`，由引擎把该步骤判失败。
        本函数 docstring 的意图（run 不整体失败）由下面这段
        端到端真正守住 —— 原来那个断言反而在守相反的东西。
    """
    from app.backend.workflows_api import _DegradableLLM, _is_degradable
    stub = _DegradableLLM("未配置可用的 LLM")
    assert stub.chat(system="x", user="y") == "", "替身又在伪造正文"
    assert _is_degradable(stub) is True
    assert getattr(stub, "degraded", False) is True

    class RealLLM:
        def chat(self, *a, **k):
            return "真结果"
    assert _is_degradable(RealLLM()) is False

    # 意图落地：检索那一步的结果必须保住，run 落 partial 而不是 failed
    from workflows.engine import run_workflow
    wf = tmp_path / "wf.yaml"
    wf.write_text(
        "name: deg\nsteps:\n"
        "  - id: a\n    skill: upstream\n"
        "  - id: outline\n    depends_on: [a]\n    type: prompt\n"
        "    on_error: skip\n    prompt: '基于 ${steps.a.result} 写骨架'\n",
        encoding="utf-8")

    class Reg:
        def call(self, name, **kw):
            return {"papers": [{"title": "DPR"}]}

    run = run_workflow(str(wf), registry=Reg(), llm=stub,
                       outputs_dir=str(tmp_path / "out"))
    assert run.step("a").result == {"papers": [{"title": "DPR"}]}, \
        "检索到���论文的结果被一起丢掉了"
    assert run.status == "partial", "run 不该整体失败：%s" % run.status
    assert not list((tmp_path / "out").rglob("*.md")), "落盘了假交付物"


# ──────────────────── 4. 两个内置模板本身是合法的 ────────────────────

@pytest.mark.parametrize("name", ["paper_ingest", "daily_paper_digest"])
def test_builtin_templates_parse(name):
    spec = yaml.safe_load((TEMPLATES / f"{name}.yaml").read_text(encoding="utf-8"))
    assert spec["name"] == name
    assert spec["steps"], "模板不能没有步骤"


def test_builtin_templates_reference_real_skills():
    """模板里写的 skill 名必须真的注册了。

    skill 名字写错时，引擎会抛 KeyError —— 但那要等到真跑才发现，
    模板校验阶段就该拦住。
    """
    from skills.router_registry import init_router_registry
    reg = init_router_registry()
    known = set(reg.list_skills())
    missing = []
    for yml in TEMPLATES.glob("*.yaml"):
        spec = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        for s in spec.get("steps") or []:
            if s.get("skill") and s["skill"] not in known:
                missing.append(f"{yml.name}:{s['skill']}")
    assert not missing, f"模板引用了未注册的 skill: {missing}"
