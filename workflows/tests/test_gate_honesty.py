#!/usr/bin/env python3
# workflows/tests/test_gate_honesty.py
#
# `agent: gate` 的诚实性守护。
#
# 背景（2026-10-01 实测）：旧实现在 ctx 里没有 candidates 时会
# **自己编一个** `{"id":"p1","title":"方案1","score":8.5}`，
# 然后对着这个虚构对象判出 "promote: 0, candidate: 1, reject: 0"。
# 也就是说：一条工作流只要写了 `agent: gate`，门就在对着空气做评审，
# 还报 ok。本仓库「降级优先」的原则是降级到**如实说明**，
# 不是降级到假数据。
#
# ⚠ 本文件只测 gate 这一族。**「多 agent 串行」那条用例在
#   test_agent_step.py 里**，它原本的 workflow 同样没喂 candidates，
#   也就是说它当时是靠上面这个造假行为才通过的 —— 已按同样的理由
#   改掉（改成喂真实候选），改动理由写在那条用例自己的注释里。
"""gate 步骤的诚实性：没有候选项就响亮失败，判过的就必须列得出来。"""

import os
import sys
import tempfile
from pathlib import Path

import pytest
import yaml
import json

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.agent_runner import run_agent  # noqa: E402
from workflows.engine import run_workflow  # noqa: E402


# 四个桶各一个：promote>=9.0 / candidate>=7.0 / skip>=5.0 / reject<5.0
FOUR_BUCKETS = [
    {"id": "p1", "title": "高分", "score": 9.5},
    {"id": "p2", "title": "中分", "score": 7.5},
    {"id": "p3", "title": "擦边", "score": 5.5},
    {"id": "p4", "title": "低分", "score": 1.2},
]


# ───────────────────────── 没有候选项 ─────────────────────────

def test_gate_without_candidates_raises():
    """没有真实候选项时必须抛错，不能给一句关于虚构对象的裁决。"""
    with pytest.raises(ValueError) as ei:
        run_agent("gate", "决定是否通过", {})
    msg = str(ei.value)
    assert "candidates" in msg
    # 消息要说明「为什么不给裁决」，而不只是「参数缺失」
    assert "虚构" in msg or "没有真实候选项" in msg


def test_gate_does_not_fabricate_a_default_candidate():
    """旧实现会自己编 {"id": "p1", ... "score": 8.5} —— 那个行为不许复活。

    判据不是「报错文案里提到了 8.5」（提到是为了解释旧行为），
    而是**返回里根本没有候选**：这里只能是异常，不能是任何裁决。
    """
    with pytest.raises(ValueError):
        run_agent("gate", "决定是否通过", {"candidates": []})


@pytest.mark.parametrize("bad", [
    {"id": "x"},                       # 缺 score
    {"id": "x", "score": None},         # score 是 None
    {"id": "x", "score": "8.5"},        # 字符串分数
    {"id": "x", "score": True},         # bool 在 Python 里是 int 的子类
    {"id": "x", "score": [8]},          # 列表
    "just-a-string",                   # 整项都不是 dict
    42,                                # 同上
])
def test_candidate_without_a_real_score_is_not_silently_judged(bad):
    """没有数字分数的候选不许被 Gate 默认成 0.0 然后判 reject。

    根因：agents/gate.py 的 `float(candidate.get("score", 0))`。
    缺 score → 0.0 → 「score 0.0 < skip_threshold 5.0 → reject」。
    这是**把「没评分」说成「评了 0 分」**。在 reject 桶里的方案，
    作者会以为它被否了，实际是压根没信息可评 —— 下一步动作完全不同。
    """
    with pytest.raises(ValueError) as ei:
        run_agent("gate", "裁决", {"candidates": [bad]})
    assert "score" in str(ei.value)


def test_score_error_names_the_offending_candidate():
    """报错要点名是哪个候选，否则模板作者面对一串 id 无从下手。"""
    with pytest.raises(ValueError) as ei:
        run_agent("gate", "裁决", {"candidates": [
            {"id": "good", "score": 8.0},
            {"id": "坏的那个", "score": None},
        ]})
    msg = str(ei.value)
    assert "坏的那个" in msg
    # 好的那个不该被牵连 —— 只报了 1 个
    assert "1 个" in msg


# ───────────────────────── 四个桶都看得见 ─────────────────────────

def test_all_four_buckets_are_reported():
    """promote/candidate/skip/reject 四个桶都要出现。

    这条是本文件最核心的一条：修复前的实现只写了这三个里的
    promote/candidate/reject，**skip 桶的候选凭空消失**。
    """
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    v = r["verdict"]
    assert v["promote"] == ["p1"], v
    assert v["candidate"] == ["p2"], v
    assert v["skip"] == ["p3"], v
    assert v["reject"] == ["p4"], v


def test_verdict_accounts_for_every_candidate():
    """说评了 N 个，就得列得出 N 个 —— 逐桶求和 == evaluated。"""
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    listed = sum(len(ids) for ids in r["verdict"].values())
    assert listed == r["evaluated"] == len(FOUR_BUCKETS), (
        "裁决对不上账：evaluated=%s，逐桶合计=%s，verdict=%s"
        % (r["evaluated"], listed, r["verdict"]))
    seen = [i for ids in r["verdict"].values() for i in ids]
    assert sorted(seen) == ["p1", "p2", "p3", "p4"], seen


def test_repeated_ids_still_account_by_count_not_by_unique_id():
    """两个同名 id 是两个候选，对账按条数算，不能按去重后的 id 算。"""
    cands = [{"id": "same", "score": 9.5}, {"id": "same", "score": 1.0}]
    r = run_agent("gate", "裁决", {"candidates": cands})
    listed = sum(len(ids) for ids in r["verdict"].values())
    assert listed == 2, r["verdict"]


@pytest.mark.parametrize("score,bucket", [
    (9.0, "promote"),    # 恰好等于 promote_threshold
    (7.0, "candidate"),   # 恰好等于 candidate_threshold
    (5.0, "skip"),        # 恰好等于 skip_threshold
    (4.99, "reject"),
])
def test_threshold_boundaries_are_inclusive(score, bucket):
    """阈值是 `>=`，边界值归上一档。这几个数字是 agents/gate.py 的契约。"""
    r = run_agent("gate", "裁决", {"candidates": [{"id": "c", "score": score}]})
    hit = [b for b, ids in r["verdict"].items() if "c" in ids]
    assert hit == [bucket], "score=%s 落到了 %s，期望 %s" % (score, hit, bucket)


# ───────────────────────── 返回值形状 ─────────────────────────

def test_verdict_is_structured_not_a_prose_string():
    """旧实现返回 "promote: 1, candidate: 1, reject: 1"。

    那是**字符串**：下游想用「谁被 reject 了」只能正则去抠文本，
    而文本里恰恰没有 id。现在必须是结构化 dict。
    """
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    assert isinstance(r, dict), "gate 必须返回 dict，实际 %r" % type(r)
    assert isinstance(r["verdict"], dict)
    assert all(isinstance(v, list) for v in r["verdict"].values())


def test_thresholds_are_reported_next_to_the_verdict():
    """裁决旁边要能看到用的是哪套阈值，否则换阈值后无法解释旧结果。"""
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    assert r["thresholds"] == {"promote": 9.0, "candidate": 7.0, "skip": 5.0}


def test_enforced_is_false_because_engine_does_not_consume_the_verdict():
    """`enforced` 必须为 False 且写明「尚未生效」。

    本引擎**没有**实现 eval gate 的拦截语义（要拦得先定 on_error 怎么用）。
    引擎不消费这个裁决，判出 reject 后续步骤照跑。
    把它标成 True 就是对使用者说谎。
    """
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    assert r["enforced"] is False
    assert "尚未生效" in r["note"]


# ───────────────────────── 对账断言不是死代码 ─────────────────────────

def test_accounting_guard_fires_when_gate_silently_drops_a_candidate(monkeypatch):
    """守卫必须**能被触发**。

    规则：任何「X 应该等于 Y」的断言，都要能证明它在 X 错的时候会响。
    这里的 X 是「Gate 逐个候选给出的 decisions」。假装 Gate 漏判一个，
    对账守卫必须抛错 —— 否则它就是一行永远成立的装饰。
    """
    import agents.gate as gate_mod

    real_decide = gate_mod.Gate.decide

    def leaky_decide(self, candidates):
        res = real_decide(self, candidates)
        res.decisions = res.decisions[:-1]   # 吞掉最后一个候选
        return res

    monkeypatch.setattr(gate_mod.Gate, "decide", leaky_decide)
    with pytest.raises(ValueError) as ei:
        run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    assert "对不上账" in str(ei.value)


def test_accounting_guard_also_catches_an_unknown_bucket_name(monkeypatch):
    """Gate 将来新增一个桶名时，不能被 verdict 静默吞掉。"""
    import agents.gate as gate_mod

    real_decide = gate_mod.Gate.decide

    def renamed_decide(self, candidates):
        res = real_decide(self, candidates)
        for d in res.decisions:
            d.bucket = "needs_human"
        return res

    monkeypatch.setattr(gate_mod.Gate, "decide", renamed_decide)
    r = run_agent("gate", "裁决", {"candidates": FOUR_BUCKETS})
    # setdefault 应当自动接住新桶名，而不是丢候选
    assert len(r["verdict"]["needs_human"]) == 4, r["verdict"]
    assert sum(len(v) for v in r["verdict"].values()) == 4


# ───────────────────────── 经引擎端到端 ─────────────────────────

def _run_yaml(spec):
    f = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
    yaml.dump(spec, f)
    f.flush()
    f.close()
    return f


class _ProtocolClient:
    """本文件只验证 gate 接线；生成响应是显式测试材料。"""
    def chat(self, system, user, **kwargs):
        if '设计师' in system:
            return json.dumps([dict(id='p1',title='测试甲',content='软件材料甲'),
                               dict(id='p2',title='测试乙',content='软件材料乙')])
        return '{"score":4,"confidence":0.2,"rationale":"协议测试，未做实验"}'


def test_engine_serial_chain_with_real_candidates_is_ok():
    """designer → feedback → gate 串起来，喂真实候选时全绿。"""
    f = _run_yaml({
        "name": "t_gate_ok",
        # params 的形状是 {名字: {default: 值}} —— 裸值列表会在这里崩
        "params": {"candidates": {"default": FOUR_BUCKETS}},
        "steps": [
            {"id": "d", "type": "agent", "agent": "designer", "task": "设计"},
            {"id": "f", "type": "agent", "agent": "feedback",
             "task": "评估", "params": {"proposals": "${steps.d.result.proposals}"}, "depends_on": ["d"]},
            {"id": "g", "type": "agent", "agent": "gate",
             "task": "裁决", "depends_on": ["f"]},
        ],
    })
    try:
        run = run_workflow(f.name, llm=_ProtocolClient())
        assert run.status == "ok", "expected ok, got %s: %s" % (
            run.status, run.step("g").error)
        assert run.step("g").result["verdict"]["reject"] == ["p4"]
    finally:
        os.unlink(f.name)


def test_engine_serial_chain_without_candidates_fails_at_the_gate_step():
    """同样的链，不喂候选 → 前两步照跑，gate 响亮失败。

    关键在「响亮」：旧实现这一步是 ok，run 报 ok，界面全绿。
    """
    f = _run_yaml({
        "name": "t_gate_bad",
        "params": {},
        "steps": [
            {"id": "d", "type": "agent", "agent": "designer", "task": "设计"},
            {"id": "g", "type": "agent", "agent": "gate",
             "task": "裁决", "depends_on": ["d"]},
        ],
    })
    try:
        run = run_workflow(f.name, llm=_ProtocolClient())
        assert run.step("g").status == "failed"
        assert "candidates" in (run.step("g").error or "")
        # 上游不该被连累
        assert run.step("d").status == "ok"
    finally:
        os.unlink(f.name)


# ───────────────────── 怎么真的把 gate 接到模板上 ─────────────────────
#
# 上面 10 条全绿，却没人说得清「模板里写了 `agent: gate` 到底能不能跑通」。
# 2026-10-02 实测：默认**不能**（引擎从不往 agent_ctx 里放 candidates，
# 那一步必然 failed）。但有一条没人知道的接法：**workflow 的 params 会
# 整个进 agent_ctx**，所以传一个名为 `candidates` 的参数就能喂进去。
#
# 把这条钉住有两个用处：
#   ① 模板作者不必靠撞才知道怎么写
#   ② 哪天有人改了 ctx 的合并方式，这里立刻红
#
# ⚠ 顺带钉住「全 reject 也不拦」这件事：裁决是**给人读的报告**，
#   不是控制流。想让下游跟着裁决走，得先实现 condition/branch
#   （`workflows/schema.py` 声明了、零实现；`type: branch` 已被加载期拒绝）。

GATE_STEP = {"id": "g", "type": "agent", "agent": "gate", "task": "裁决",
             "on_error": "skip"}


def test_params里的candidates能喂进gate():
    """实测出来的接法：把 `candidates` 作为**工作流参数**传进去。

    ⚠ 与上面 `test_engine_serial_chain_with_real_candidates_is_ok` **有重叠** ——
      那条走「YAML 里声明 `params.candidates.default`、运行时不传参」，
      这条走「YAML 只声明名字、值在 `run_workflow(params=...)` 运行时给」。
      两者是不同入口（YAML 声明 vs 运行时覆盖），所以都留着；
      别把这条当成"params 路径只有我覆盖了"。
    """
    f = _run_yaml({
        "name": "t_gate_from_params",
        "params": {"candidates": {}},
        "steps": [GATE_STEP],
    })
    try:
        run = run_workflow(f.name, params={"candidates": [
            {"id": "a", "score": 9.5},
            {"id": "b", "score": 6.0},
            {"id": "c", "score": 2.0},
        ]})
        assert run.step("g").status == "ok", run.step("g").error
        v = run.step("g").result["verdict"]
        # 阈值 9.0 / 7.0 / 5.0（agents/gate.py 的 GatePolicy）
        assert v["promote"] == ["a"], v
        assert v["skip"] == ["b"], v
        assert v["reject"] == ["c"], v
    finally:
        os.unlink(f.name)


def test_全被判reject时工作流仍然是ok():
    """裁决不拦：这是「尚未生效」的**行为**证据，不只是 enforced 那个标志位。

    只钉 `enforced is False` 是不够的 —— 引擎完全可能在别处已经拦了，
    只是标志位忘了改。这条从外部观测：三个候选全 reject，步骤 ok、run ok。
    """
    f = _run_yaml({
        "name": "t_gate_all_reject",
        "params": {"candidates": {}},
        "steps": [GATE_STEP],
    })
    try:
        run = run_workflow(f.name, params={"candidates": [
            {"id": "x", "score": 1.0},
            {"id": "y", "score": 0.0},
        ]})
        assert run.step("g").status == "ok", run.step("g").error
        assert run.status == "ok", "全 reject 却让工作流失败 = 已经在拦了，enforced 就该是 True"
        v = run.step("g").result["verdict"]
        assert sorted(v["reject"]) == ["x", "y"], v
        assert run.step("g").result["enforced"] is False
    finally:
        os.unlink(f.name)


def test_模板作者无法自己造出候选():
    """负控：现在**没有任何 skill 能产出带分数的候选**。

    所以「gate 用在论文筛选上」这条路是断的 ——
    要接上去得先有一个打分步骤，而那正是要定的设计。
    钉住「现在造不出来」比钉「以后能造出来」有用：
    它让断点保持可见，而不是等某天有人以为这条路通了。
    """
    import glob
    tmpl_dir = ROOT / "workflows" / "templates"
    yamls = glob.glob(str(tmpl_dir / "*.yaml"))
    assert yamls, "模板目录空了"
    hit = [y for y in yamls
           if "type: agent" in Path(y).read_text(encoding="utf-8")
           and "agent: gate" in Path(y).read_text(encoding="utf-8")]
    assert not hit, (
        "有模板开始用 gate 了：%s —— 说明已经有打分步骤能产出候选，"
        "上面那条「造不出候选」和 enforced=False 都要一起重新评估" % hit)
