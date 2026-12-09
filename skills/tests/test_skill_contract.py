#!/usr/bin/env python3
# skills/tests/test_skill_contract.py
#
# 被测对象：registry.yaml / <skill>.yaml 声明的 input_schema
#        必须与实现真实签名一致 —— 声明是**给 LLM 路由看的契约**
#
# 为什么钉：2026-10-01 真机冒烟 + 全量契约核对抓到两处，
# 都是「照文档写必然失败」级别：
#
#   ① citation_network.yaml 声明 `inputs:`，而两个加载器
#      （skills/registry.py:89、skills/router_registry.py:483）
#      读的都是 `input_schema:` —— 整份声明被静默丢弃，
#      sd.inputs 是空的，路由器/LLM 完全无从知道要传什么。
#      全库 89 个 yaml 里只有这一个写错了键名。
#      而且它还把参数名写成了 `seed_papers`，实现要的是 `seeds`，
#      文件自带的 example 照抄就是失败的。
#
#   ② risk_var.yaml 把 exposures / scenarios / custom_shocks / answers
#      声明成 run() 的入参，但它们分别属于子动作 stress_test 和
#      risk_profile_score。调用方按声明传，_fit_input 会当垃圾丢掉。
#
# 检查方式上有过一个教训：早期版本直接 introspect `mod.run`，
# 报出 html_to_markdown / markdown_render / pdf_to_image 三个**假阳性** ——
# 那三个走数据类入参，router_registry 实际注册的是 `run_adapter` 包装，
# 签名完全正确。守卫把它们当场拦下，改成 introspect 生产真正注册的函数。
"""skill 声明的入参契约必须与实现一致。"""

import inspect
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.registry import SkillRegistry  # noqa: E402


@pytest.fixture(scope="module")
def reg():
    return SkillRegistry.from_dir(ROOT / "skills")


def _effective_params(sd, prod_names=None, prod=None):
    """这个 skill 在**生产路径**上真正被调用的那个函数的签名参数。

    收 **kwargs 的（citation_network 就是）要回落到 run() 看 ——
    因为 _fit_input 对 **kwargs 直接原样放行、不做校验，
    只有 run() 的签名才是真正的契约。
    """
    fn = None
    if prod is not None and sd.name in prod_names:
        fn = prod._skills[sd.name]
    params = None
    if fn is not None:
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = None
    if params is not None and not any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return params, False
    mod = __import__("skills." + sd.module, fromlist=["run"])
    fn2 = getattr(mod, "run", None)
    return (inspect.signature(fn2).parameters if fn2 else {}), True


def _declared(sd):
    sch = sd.inputs or {}
    props = sch.get("properties")
    if isinstance(props, dict):
        return set(props.keys())
    # 旧式 list 形状：[{name, type, description}, ...]
    out = {d.get("name") for d in (props or []) if isinstance(d, dict)}
    out.discard(None)
    return out


# ────────── 全量扫描 ──────────

def test_全库没有契约错位(reg):
    """所有 skill：声明的参数必须真的存在，且不能漏声明真实必填。"""
    from skills.router_registry import init_router_registry
    prod = init_router_registry()
    prod_names = set(prod.list_skills())

    ghosts, undeclared = {}, {}
    for sd in reg.list():
        if sd.name not in prod_names:
            continue
        params, is_var_kw = _effective_params(sd, prod_names, prod)
        declared = _declared(sd)
        kw = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        accepted = {k for k, p in params.items() if p.kind in kw}
        required = {k for k, p in params.items()
                    if p.kind in kw and p.default is inspect.Parameter.empty}

        g = sorted(declared - accepted)
        if g:
            ghosts[sd.name] = g
        if not is_var_kw:
            u = sorted(required - declared)
            if u:
                undeclared[sd.name] = u

    assert not ghosts, "声明了但实现里没有的参数（会被 _fit_input 静默丢弃）：%s" % ghosts
    assert not undeclared, "实现必填但没声明（LLM 无从知道要传什么）：%s" % undeclared


def test_每个skill的声明非空(reg):
    """空 schema 意味着「对 LLM 什么都没说」。

    2026-10-01：citation_network.yaml 用了 `inputs:` 而不是 `input_schema:`，
    整份声明被静默丢弃，sd.inputs 变成 {}，没有任何报错。
    """
    empty = sorted(sd.name for sd in reg.list() if not _declared(sd))
    assert not empty, "这些 skill 的入参声明是空的：%s" % empty


# ────────── citation_network：两处错位的具体回归 ──────────

def test_citation_network声明的是seeds不是seed_papers(reg):
    sd = reg.get("citation_network")
    declared = _declared(sd)
    assert "seeds" in declared, "没声明实现真正要的 seeds：%s" % sorted(declared)
    assert "seed_papers" not in declared, (
        "seed_papers 是实现里不存在的参数名，"
        "照着声明调用 100% 失败（实测报「需要非空的 seeds 参数」）")


def test_citation_network声明能被读到(reg):
    """键名必须是 input_schema —— 写成 inputs 会被整份丢弃。"""
    import yaml
    raw = yaml.safe_load((ROOT / "skills" / "research" / "citation_network.yaml")
                         .read_text(encoding="utf-8"))
    assert "inputs" not in raw, (
        "又用回 `inputs:` 了 —— 两个加载器读的都是 `input_schema:`，"
        "写错键名会让整份声明被静默丢弃")
    assert "input_schema" in raw


def test_citation_network示例里的参数名真的能跑(reg):
    """把 yaml 自带的 example 真的解析出来跑一遍。

    原来 example 写 `seed_papers=[...]`，照抄必然失败 ——
    「文档里的示例是错的」只有真跑才能发现。
    """
    import re
    import yaml
    raw = yaml.safe_load((ROOT / "skills" / "research" / "citation_network.yaml")
                         .read_text(encoding="utf-8"))
    example = raw.get("example", "")
    m = re.search(r"citation_network\((.*)\)", example, re.S)
    assert m, "example 里没解析出调用：%r" % example
    used = set(re.findall(r"(\w+)\s*=", m.group(1)))
    from skills.research.citation_network import run
    accepted = set(inspect.signature(run).parameters)
    bad = sorted(used - accepted)
    assert not bad, "示例里用了实现不存在的参数 %s，照抄必然失败" % bad


# ────────── risk_var：子动作参数不能混进 run() 的声明 ──────────

def test_risk_var不把子动作参数声明成run的入参(reg):
    """exposures/scenarios/custom_shocks 属于 stress_test，answers 属于 risk_profile。"""
    from skills.finance.risk_var import run
    declared = _declared(reg.get("risk_var"))
    accepted = set(inspect.signature(run).parameters)
    bad = sorted(declared - accepted)
    assert not bad, (
        "risk_var.input_schema 声明了 run() 没有的参数 %s —— "
        "调用方按声明传，_fit_input 会当垃圾丢掉" % bad)


# ────────── 变异自测 ──────────

_YAML = ROOT / "skills" / "research" / "citation_network.yaml"
_ORIG = _YAML.read_text(encoding="utf-8")


def _mutate_yaml(old, new, check):
    assert old in _ORIG, "变异锚点失效：找不到 %r" % old[:60]
    mutated = _ORIG.replace(old, new, 1)
    assert mutated != _ORIG, "变异没有生效：%r" % old[:60]
    try:
        _YAML.write_text(mutated, encoding="utf-8")
        check(SkillRegistry.from_dir(ROOT / "skills"))
    finally:
        _YAML.write_text(_ORIG, encoding="utf-8")
    assert _YAML.read_text(encoding="utf-8") == _ORIG, "还原失败"


def test_变异_把键名改回inputs_声明必须变空():
    # ⚠ 锚点必须是 `\ninput_schema:\n` 而不是 `input_schema:` ——
    #   文件里第 17 行的**注释**也含这个串，先出现的会是注释，
    #   变异改到注释上、真正的键纹丝不动，守卫立刻报「变异未生效」。
    #   这就是「锚点里不能有别的东西」那条教训的现场复现。
    def check(r):
        assert not _declared(r.get("citation_network")), (
            "变异未生效：键名改回 inputs: 后声明并没有变空")
    _mutate_yaml("\ninput_schema:\n", "\ninputs:\n", check)


def test_变异_把seeds改回seed_papers_必须报幽灵参数():
    def check(r):
        props = _declared(r.get("citation_network"))
        assert "seed_papers" in props, "变异未生效：seed_papers 没进声明"
    _mutate_yaml("    seeds:", "    seed_papers:", check)
