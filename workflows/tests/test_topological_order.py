"""workflows 引擎的执行序：depends_on 拓扑排序（C7 补强）。

缺陷：run_workflow 原来 `for step_spec in spec["steps"]` 直接按 YAML 物理顺序跑，
**完全不做拓扑排序**。把 depends_on 倒着写时引擎不报错，而是静默按文件顺序跑 ——
依赖下游结果的步骤先跑了，拿到 None / 占位符照样往下走，最后产出一份
"看着全绿、实则全错"的结果。比直接报错危险得多。

修复：Kahn 拓扑排序 + 同层保持 YAML 相对顺序（稳定）+ 环/悬空依赖显式报错。
"""
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.engine import _topo_order, run_workflow


# ────────── 假 registry / llm ──────────

class RecordingRegistry:
    """按 skill 名返回预设结果，并记下真实调用顺序与入参。"""

    def __init__(self, results=None):
        self.results = results or {}
        self.order = []            # 真实执行顺序（skill 步骤）
        self.kwargs = {}           # name -> kwargs（用来验证 ${...} 替换）

    def call(self, name, **kwargs):
        self.order.append(name)
        self.kwargs[name] = kwargs
        return self.results.get(name, {"from": name})


class RecordingLLM:
    def __init__(self):
        self.prompts = []

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        self.prompts.append(user)
        return "llm-out:" + user


def _write(tmp_path, steps, name="t_topo") -> str:
    p = tmp_path / ("%s.yaml" % name)
    p.write_text(yaml.safe_dump({"name": name, "steps": steps},
                                allow_unicode=True), encoding="utf-8")
    return str(p)


# ────────── 核心验收：倒序写 depends_on 与正序写结果完全一致 ──────────

def _diamond_steps():
    """d1/d2 各自依赖 fetch，merge 同时依赖 d1/d2（汇聚，不是环）。

    拓扑序唯一：fetch → d1/d2（同层，文件内相对顺序决定谁先）→ merge。
    """
    return [
        {"id": "fetch", "skill": "fetch", "params": {"q": "dpr"}},
        {"id": "d1", "skill": "d1", "params": {"x": "${steps.fetch.result}"},
         "depends_on": ["fetch"]},
        {"id": "d2", "skill": "d2", "params": {"x": "${steps.fetch.result}"},
         "depends_on": ["fetch"]},
        {"id": "merge", "prompt": "合并 ${steps.d1.result} ${steps.d2.result}",
         "depends_on": ["d1", "d2"]},
    ]


def _layer_reversed(steps):
    """把"依赖层"的顺序整个倒过来（**同层内部顺序保持不变**）。

    这是真实场景里最容易犯的错：写 YAML 时凭直觉把下游堆在前面。
    fetch→{d1,d2}→merge 的图倒成 merge→{d1,d2}→fetch。
    """
    return [steps[3], steps[1], steps[2], steps[0]]


def test_reversed_depends_on_matches_forward_order(tmp_path):
    """验收①（最关键）：依赖层倒着写，执行序与结果与正序写完全一致。"""
    fwd = RecordingRegistry({"fetch": {"papers": [{"t": "A"}]}})
    run_fwd = run_workflow(_write(tmp_path, _diamond_steps(), "fwd"),
                           registry=fwd, llm=RecordingLLM())
    assert run_fwd.status == "ok", run_fwd.steps

    rev_spec = _layer_reversed(_diamond_steps())
    assert [s["id"] for s in rev_spec] == ["merge", "d1", "d2", "fetch"]
    rev = RecordingRegistry({"fetch": {"papers": [{"t": "A"}]}})
    run_rev = run_workflow(_write(tmp_path, rev_spec, "rev"),
                           registry=rev, llm=RecordingLLM())

    assert run_rev.status == "ok", [s.error for s in run_rev.steps]
    # 执行序、每步结果、下游实际拿到的值全部一致
    assert rev.order == fwd.order == ["fetch", "d1", "d2"]
    assert [s.id for s in run_rev.steps] == [s.id for s in run_fwd.steps]
    assert [s.result for s in run_rev.steps] == [s.result for s in run_fwd.steps]
    # 下游真的拿到了上游结果（不是占位符 / None）
    assert fwd.kwargs["d1"] == {"x": {"papers": [{"t": "A"}]}}
    assert rev.kwargs["d1"] == {"x": {"papers": [{"t": "A"}]}}
    assert run_rev.step("merge").result == run_fwd.step("merge").result
    assert "${" not in run_rev.step("merge").result   # 没有残留占位符


def test_full_reverse_still_respects_dependencies(tmp_path):
    """整张 YAML 全倒（连同同层顺序一起倒）时：**结果不变**，顺序仍是合法拓扑序。

    注意同层 d1/d2 谁先跑由它们在文件里的相对位置决定（见下面的稳定性用例），
    所以这里只断言"依赖必然先跑 + 每步结果与正序写一致"，不断言同层次序。
    """
    fwd = RecordingRegistry({"fetch": {"papers": [{"t": "A"}]}})
    run_fwd = run_workflow(_write(tmp_path, _diamond_steps(), "fwd2"),
                           registry=fwd, llm=RecordingLLM())
    rev = RecordingRegistry({"fetch": {"papers": [{"t": "A"}]}})
    run_rev = run_workflow(_write(tmp_path, list(reversed(_diamond_steps())), "rev2"),
                           registry=rev, llm=RecordingLLM())

    assert run_rev.status == "ok", [s.error for s in run_rev.steps]
    # 依赖必须先跑完
    # fetch 是两条分支共同的上游，必须都排在 d1/d2 之前
    # （merge 是 prompt 步骤，不进 registry.order）
    assert rev.order.index("fetch") < rev.order.index("d1")
    assert rev.order.index("fetch") < rev.order.index("d2")
    # 每步结果与正序写完全一致（按 id 对齐，不按下标）
    assert {s.id: s.result for s in run_rev.steps} == \
        {s.id: s.result for s in run_fwd.steps}
    # 下游拿到的是真值而不是占位符
    assert rev.kwargs["d1"] == rev.kwargs["d2"] == {"x": {"papers": [{"t": "A"}]}}
    assert "${" not in run_rev.step("merge").result


def test_reversed_linear_chain_placeholder_resolved(tmp_path):
    """验收①的最小版：三步线性链倒着写，最下游仍拿到真值。"""
    steps_fwd = [
        {"id": "a", "skill": "a", "params": {"v": 1}},
        {"id": "b", "skill": "b", "params": {"v": "${steps.a.result}"},
         "depends_on": ["a"]},
        {"id": "c", "prompt": "c<-${steps.b.result}", "depends_on": ["b"]},
    ]
    wf = _write(tmp_path, list(reversed(steps_fwd)), "lin")
    reg = RecordingRegistry({"a": "AAA", "b": "BBB"})
    run = run_workflow(wf, registry=reg, llm=RecordingLLM())
    assert run.status == "ok", [s.error for s in run.steps]
    assert reg.order == ["a", "b"]
    assert reg.kwargs["b"] == {"v": "AAA"}
    assert run.step("c").result == "llm-out:c<-BBB"   # 拿到了 b 的真值，不是占位符


# ────────── 稳定性：同层顺序 = 文件顺序，两次跑一致 ──────────

def test_same_layer_order_is_stable_and_follows_file_order(tmp_path):
    """验收②：同层（互不依赖）节点的顺序由 YAML 里的相对位置决定，可复现。"""
    steps = [
        {"id": "root", "skill": "root"},
        {"id": "p", "skill": "p", "depends_on": ["root"]},
        {"id": "q", "skill": "q", "depends_on": ["root"]},
        {"id": "r", "skill": "r", "depends_on": ["root"]},
    ]
    orders = []
    for i in range(2):
        reg = RecordingRegistry()
        run = run_workflow(_write(tmp_path, steps, "stable"), registry=reg,
                           llm=RecordingLLM())
        assert run.status == "ok"
        orders.append(reg.order)
    assert orders[0] == orders[1] == ["root", "p", "q", "r"]
    assert [s.id for s in run.steps] == ["root", "p", "q", "r"]


def test_dependency_wins_over_file_position(tmp_path):
    """**依赖优先于文件位置**：late 写在文件最前面，但它依赖 first，
    所以 first 必须先跑。这条跟"同层按文件顺序"是两件事，别混为一谈。"""
    steps = [
        {"id": "late", "skill": "late", "depends_on": ["first"]},
        {"id": "first", "skill": "first"},
    ]
    reg = RecordingRegistry()
    run = run_workflow(_write(tmp_path, steps, "same_layer"), registry=reg,
                       llm=RecordingLLM())
    assert run.status == "ok"
    assert reg.order == ["first", "late"]


def test_file_order_applies_only_among_true_peers(tmp_path):
    """依赖先于位置，同层才轮到位置：dep 在文件最后，b/c 同层且 b 在前。

    期望 first → dep 先跑（它无依赖）；dep 跑完 b、c 才就绪，二者同层
    按文件位置 b 先。若实现只看位置不认依赖，dep 就会被 b/c 抢跑。
    """
    steps = [
        {"id": "b", "skill": "b", "depends_on": ["dep"]},
        {"id": "c", "skill": "c", "depends_on": ["dep"]},
        {"id": "dep", "skill": "dep"},
    ]
    reg = RecordingRegistry()
    run = run_workflow(_write(tmp_path, steps, "peers"), registry=reg,
                       llm=RecordingLLM())
    assert run.status == "ok"
    assert reg.order == ["dep", "b", "c"]


def test_topo_order_is_deterministic_for_diamond(tmp_path):
    """验收②的纯函数版：同一输入连排两次，顺序逐项相同。"""
    steps = _diamond_steps()
    a = [s["id"] for s in _topo_order(steps)]
    b = [s["id"] for s in _topo_order(steps)]
    assert a == b == ["fetch", "d1", "d2", "merge"]


# ────────── 环：明确报错，不死循环也不乱跑 ──────────

def test_cycle_raises_explicitly(tmp_path):
    """验收③：a→b→a 成环 → ValueError，且错误里带出真实环路径。"""
    wf = _write(tmp_path, [
        {"id": "a", "skill": "a", "depends_on": ["b"]},
        {"id": "b", "skill": "b", "depends_on": ["a"]},
    ])
    with pytest.raises(ValueError) as ei:
        run_workflow(wf, registry=RecordingRegistry(), llm=RecordingLLM())
    msg = str(ei.value)
    assert "循环依赖" in msg
    assert "a -> b -> a" in msg or "b -> a -> b" in msg


def test_self_cycle_raises(tmp_path):
    wf = _write(tmp_path, [{"id": "a", "skill": "a", "depends_on": ["a"]}])
    with pytest.raises(ValueError, match="循环依赖"):
        run_workflow(wf, registry=RecordingRegistry(), llm=RecordingLLM())


def test_cycle_error_raised_before_any_step_runs(tmp_path):
    """环是在定序阶段抛的：一个 skill 都不该被执行。"""
    reg = RecordingRegistry()
    wf = _write(tmp_path, [
        {"id": "ok_step", "skill": "ok_step"},
        {"id": "x", "skill": "x", "depends_on": ["y"]},
        {"id": "y", "skill": "y", "depends_on": ["x"]},
    ])
    with pytest.raises(ValueError, match="循环依赖"):
        run_workflow(wf, registry=reg, llm=RecordingLLM())
    assert reg.order == []


def test_diamond_is_not_a_cycle(tmp_path):
    """菱形汇聚不是环：两条分支汇到 merge 必须正常跑完。"""
    order = [s["id"] for s in _topo_order(_diamond_steps())]
    assert order == ["fetch", "d1", "d2", "merge"]


# ────────── 悬空依赖：显式失败，不当成"没有依赖" ──────────

def test_missing_dependency_fails_explicitly(tmp_path):
    """验收④：depends_on 指向不存在的 step → 显式失败，绝不静默当无依赖跑。"""
    wf = _write(tmp_path, [
        {"id": "a", "skill": "a"},
        {"id": "b", "skill": "b", "depends_on": ["ghost"]},
    ])
    with pytest.raises(ValueError) as ei:
        run_workflow(wf, registry=RecordingRegistry(), llm=RecordingLLM())
    assert "ghost" in str(ei.value)


def test_missing_dependency_detected_by_topo_order_alone(tmp_path):
    """即使跳过 load_workflow（它也查这个），_topo_order 自己也要挡住。"""
    with pytest.raises(ValueError, match="ghost"):
        _topo_order([{"id": "a", "skill": "a", "depends_on": ["ghost"]}])


def test_duplicate_depends_on_is_not_treated_as_cycle(tmp_path):
    """depends_on 写重复（[a, a]）只是同一条边，不能被误判成环。"""
    order = [s["id"] for s in _topo_order([
        {"id": "a", "skill": "a"},
        {"id": "b", "skill": "b", "depends_on": ["a", "a"]},
    ])]
    assert order == ["a", "b"]


# ────────── 不破坏 2026-09-30 的三态语义 ──────────

def test_three_states_survive_topological_reordering(tmp_path):
    """拓扑定序后，skipped→partial / 失败即中断 / 悬空依赖抛错的语义都不变。"""
    # 下游依赖写在文件前面、失败的上游写在后面：仍然先跑上游、失败即中断
    wf = _write(tmp_path, [
        {"id": "after", "prompt": "不该跑", "depends_on": ["boom"]},
        {"id": "boom", "skill": "boom"},
    ])

    class BoomReg:
        def call(self, name, **kw):
            raise ValueError("skill 炸了")

    llm = RecordingLLM()
    run = run_workflow(wf, registry=BoomReg(), llm=llm)
    assert run.status == "failed"
    assert run.step("boom").status == "failed"
    # ⚠ 这里原来断言的是 `== "pending"`（2026-10-01 改）。
    # 本用例的 docstring 说的是「失败即中断」，那条意图由下面的
    # `llm.prompts == []` 守住，而 `pending` 锁住的不是中断、是一个
    # **什么信息都没有**的状态：循环 break 之后剩下的步骤全停在
    # 预登记时的初始值，没有 error、没有 warning。模型读到这份运行记录
    # 分不清「还没轮到」和「永远不会轮到」——
    # 哪怕是 after 这种独立于 boom 的步骤也一样。
    # 现在失败后仍不执行任何步骤（执行语义没变），
    # 但剩余步骤落到终态并点名是哪个步骤让 run 停的。
    after = run.step("after")
    assert after.status == "skipped", "剩余步骤没有落到终态：%s" % after.status
    assert "boom" in after.error, "没说清是谁让整条 run 停的：%r" % after.error
    # 「失败即中断」这条本用例真正要守的东西
    assert llm.prompts == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
