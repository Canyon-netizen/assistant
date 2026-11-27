#!/usr/bin/env python3
# workflows/tests/test_repro_bench_template.py
#
# 「做实验」这条线上最大的缺口是**模板断层**：引擎早就能按名字调
# `code_reproduce` / `benchmark_runner` / `experiment_viz`（`registry.call`），
# 但原来 6 条模板**一条都没用它们** —— 能力全在，链是断的。
# `repro_bench.yaml` 补的就是这段，零新代码。
#
# 本文件守的是这个模板里那几条**写死在注释里的规矩**。
# 规矩写在 YAML 注释里是没人会看的 —— 有人「简化」模板时，
# 这些断言是唯一会让改动变红的东西。
"""复现+benchmark 模板的安全性与诚实性判据。"""

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TPL = ROOT / "workflows" / "templates" / "repro_bench.yaml"


@pytest.fixture(scope="module")
def spec():
    assert TPL.exists(), "repro_bench 模板不见了"
    return yaml.safe_load(TPL.read_text(encoding="utf-8"))


def _step(spec, sid):
    for s in spec["steps"]:
        if s["id"] == sid:
            return s
    raise AssertionError("模板里没有 step %r" % sid)


# ───────────────── ① 链真的接上了吗 ─────────────────


def test_模板串起了引擎本来就能调但没人用的四个skill(spec):
    """这条是这个模板存在的**全部理由**，所以钉在最前面。

    负控意义：如果哪天有人把某一步删掉「因为用不上」，
    这里立刻红 —— 那是模板断层的复发。"""
    used = {s.get("skill") for s in spec["steps"] if s.get("skill")}
    for name in ("code_reproduce", "benchmark_runner", "experiment_viz"):
        assert name in used, "模板没用 %s —— 断层的原样还在" % name


def test_仓库地址为空时不能被搜索结果自动顶替(spec):
    """`github_search` 命中**不等于**那是论文的官方仓库。

    猜错的后果比找不到更糟：clone 一个不相干的仓库，再拿它的数字去
    和论文里的数字比 —— 那是一个**看着像对的错**。
    所以 `repo_url` 默认空，且没有任何一步把 find_repo 的结果喂回它。"""
    assert spec["params"]["repo_url"]["default"] == "", \
        "repo_url 不该有默认值 —— 空值才是「我不知道」的诚实表达"
    prepare = _step(spec, "prepare")
    assert "${repo_url}" in prepare["params"]["repo_url"], \
        "prepare 必须直接用参数，不能用别处的产物顶"
    find_repo_params = _step(spec, "find_repo")["params"]
    assert "repo_url" not in find_repo_params, \
        "find_repo 不许写回 repo_url"


# ───────────────── ② 跑别人代码的安全边界 ─────────────────


def test_默认必须干跑(spec):
    """`code_reproduce` 的 `dry_run` 本身默认 true，但**不能依赖 skill 的
    默认值** —— 模板是显式接线的一层，它必须自己把这条线写死。"""
    assert spec["params"]["dry_run"]["default"] is True
    assert "${dry_run}" in _step(spec, "run_repro")["params"]["dry_run"]


def test_超时给得够跑完一次训练(spec):
    """`code_reproduce` 自己的 `step_timeout` 上限是 7200s。
    默认给 1800（30 分钟）而不是照抄 600 —— 训练脚本跑到一半被杀，
    用户看到的是「失败」，看不到「超时不够」这个真实原因。"""
    assert spec["params"]["step_timeout"]["default"] >= 1800


# ───────────────── ③ 依赖默认值会静默不跑 ─────────────────


def test_benchmark的validate_only必须显式写出来(spec):
    """`benchmark_runner.validate_only` 在 skill 侧**默认就是 true**
    （只解析校验，不展开矩阵）。不显式写就等于把「跑没跑」这件事
    交给了一个上游随时可能改的默认值。"""
    assert "validate_only" in _step(spec, "bench")["params"], \
        "bench 步必须显式声明 validate_only"


def test_bench步必须透传全部三个开关(spec):
    """`validate_only` 只是三个开关之一，另两个漏了整条链就跑不起来。

    ⚠ 2026-10-04 变异台逼出来的：这一条**原本不存在**。
      当时 bench 步只传 `config` + `validate_only`，而 `run()` 的
      `execute` 默认 False、`dry_run` 默认 True，两个都没透传
      ⇒ 就算 validate_only 变成假，也只是去 `runs/` 收旧结果，
      **一个进程都不起**，而参数描述写着「要真跑矩阵必须显式改成 false」。

    ⇒ 「三个开关全部显式透传」是这一族唯一的护栏：
      少任何一个，「跑 benchmark」都退回成「看起来跑了」。
    """
    params = _step(spec, "bench")["params"]
    for k in ("validate_only", "execute", "dry_run"):
        assert k in params, \
            "bench 步必须显式透传 %s —— 缺了它「跑 benchmark」就只是收旧结果" % k
        assert isinstance(params[k], str) and params[k].startswith("${"), \
            "bench 步的 %s 必须由模板参数驱动，不能写死（现在写的是 %r）" % (k, params[k])


def test_bench的三个开关都必须有模板参数(spec):
    """透传了 `${bench_execute}` 却没定义 `bench_execute`，
    展开时会变成 `«未解析:bench_execute»` —— 而那是个**非空字符串**，
    落在 skill 侧会被 `_as_bool` 判成**真**。

    ⇒ 方向正好反了：拼错的参数名会让「关」变成「开」。
      这与 `test_依赖默认值会静默不跑` 是同一族，
      但这一条钉的是**「变量必须有定义」**而不是「不要依赖默认值」。
    """
    p = spec["params"]
    for k in ("bench_validate_only", "bench_execute", "bench_dry_run"):
        assert k in p, "模板参数 %s 未定义（展开后是非空字符串 ⇒ 会被判成真）" % k
        assert "default" in p[k], "模板参数 %s 必须有 default" % k


def test_bench执行真的需要同时关掉两个开关(spec):
    """把「怎么才算真跑」钉成一张表。

    `run()` 里真跑的条件是 `execute and not dry_run`，
    而矩阵展开还额外要 `not validate_only` ——
    **三个开关里有两个是「关」才推进**。

    ⚠ 这条看着像在测 skill，其实它守的是**模板参数描述**：
      描述里如果只说「把 validate_only 改成 false 就能跑」，
      用户照做之后拿到的是「展开了矩阵、收集了旧结果」，
      而描述还写着「要真跑」—— 又一句兑现不了的承诺。
    """
    desc = spec["params"]["bench_execute"]["description"]
    assert "validate_only" in desc, \
        "bench_execute 的描述必须点明它要与 validate_only **同时**为 false 才推进"



# ───────────────── ④ 缺输入时要跳过，不要假装跑过 ─────────────────


def test_可能因缺少用户输入而失败的步都必须能跳过(spec):
    """`repo_url` / `bench_config` / `bench_csv` 默认全是空。
    拿空值去调 skill 会报错，**报错会让整条链红掉**，
    而用户的真实情况是「我只想复现不想跑 benchmark」。
    没有 on_error: skip 的话，他连复现都做不了。"""
    for sid in ("find_repo", "prepare", "run_repro", "bench", "viz"):
        assert _step(spec, sid).get("on_error") == "skip", \
            "%s 步缺 on_error: skip" % sid


# ───────────────── ⑤ 报告不许编数字 ─────────────────


def test_报告步骤必须显式禁止编造数字(spec):
    """「论文没报的指标」和「我们没跑出来的指标」，
    在报告里都必须**原样说出来**，不能拿相近指标顶替。
    这是本模板存在的意义 —— 用户要的是「这个数字可不可信」的答案。"""
    prompt = _step(spec, "report")["prompt"]
    for must in ("未取得", "不得从日志猜数", "不设默认容差", "出处尚未自动核查", "统计显著性"):
        assert must in prompt, "报告提示里少了「%s」" % must


def test_报告必须先说有没有数据再下结论(spec):
    """缺数据的那一段如果直接跳过，读者会以为那段不存在。
    提示词要求每段第一句先讲有没有数据。"""
    prompt = _step(spec, "report")["prompt"]
    assert "先说明该段有没有数据" in prompt or "先说" in prompt, \
        "没要求「先说有没有数据」—— 缺数据会被读成没有这回事"


# ───────────────── ⑥ 负控：别把它悄悄改成一条文献模板 ─────────────────


def test_它不是文献模板_不许出现文献类skill(spec):
    """负控。仓库里另外 6 条模板全是文献向的；这个模板要占住
    「做实验」这一格。混进 `arxiv_search` 之类会让它的定位变模糊，
    也会让它和 `method_contrast` 职责重叠。"""
    used = {s.get("skill") for s in spec["steps"] if s.get("skill")}
    literature = {"arxiv_search", "paper_summarizer", "paper_review",
                  "semantic_scholar", "citation_check", "bibtex_manager"}
    assert not (used & literature), \
        "混进了文献类 skill %r —— 那不是这条模板的职责" % (used & literature)
