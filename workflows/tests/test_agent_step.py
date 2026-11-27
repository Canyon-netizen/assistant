"""测试 agent step type。"""
import os
from pathlib import Path
import sys
import tempfile
import yaml
import json

# 确保 workflows 在 path 中
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from workflows.engine import run_workflow


class AgentProtocol:
    """明确的软件模型替身；生产运行必须提供真实客户端。"""
    def chat(self, system="", user="", **kwargs):
        if "设计师" in system:
            return json.dumps([dict(id='p1', title='输入关联方案', content='软件验证方案A'),
                               dict(id='p2', title='对照方案', content='软件验证方案B')], ensure_ascii=False)
        if "评审员" in system:
            return '{"score":4,"confidence":0.2,"rationale":"仅协议测试，未验证任何实验"}'
        return "机器学习论文列表: LSTM, Transformer, BERT"


def test_single_agent():
    """测试单 agent 调用。"""
    workflow = {
        "name": "test_agent",
        "params": {},
        "steps": [
            {
                "id": "design_step",
                "type": "agent",
                "agent": "designer",
                "task": "帮我设计一个项目方案",
            }
        ],
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(workflow, f)
        f.flush()
        run = run_workflow(f.name, llm=AgentProtocol())
        assert run.status == "ok", f"expected ok, got {run.status}: {run.steps[0].error}"
        assert run.steps[0].result is not None
        assert run.steps[0].result['proposals'][0]['title'] == '输入关联方案'
        os.unlink(f.name)
    print("test_single_agent PASSED")


def test_agent_with_dependency():
    """测试依赖顺序（depends_on）。"""
    workflow = {
        "name": "test_dependency",
        "params": {},
        "steps": [
            {
                "id": "search",
                "type": "prompt",
                "prompt": "搜索机器学习论文",
            },
            {
                "id": "design_step",
                "type": "agent",
                "agent": "designer",
                "task": "总结: ${steps.search.result}",
                "depends_on": ["search"],
            },
        ],
    }

    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(workflow, f)
        f.flush()
        run = run_workflow(f.name, llm=AgentProtocol())
        assert run.status == "ok", f"expected ok, got {run.status}"
        # design_step 应该在 search 之后执行
        design_step = run.step("design_step")
        assert design_step is not None
        assert design_step.status == "ok"
        os.unlink(f.name)
    print("test_agent_with_dependency PASSED")


def test_multiple_agents_serial():
    """测试多 agent 串行。

    ⚠ 2026-10-01 改：这条用例原本 `params` 是空的，gate 那一步却断言 ok。
    它当时能过，**靠的是 agent_runner 里的造假行为** —— 旧实现在
    拿不到 candidates 时会自己编一个 `{"id":"p1","score":8.5}`，
    然后对着这个虚构对象判出 "promote: 0, candidate: 1, reject: 0"。
    也就是说：本用例原本锁住的不是「串行能跑通」，而是
    「gate 可以在什么都没有的情况下给出一句像模像样的裁决」。

    这正是本会话一直在修的那一族（拿不到就如实说拿不到），
    所以这里改喂**真实候选**，保住本用例真正要验的东西 ——
    designer → feedback → gate 三步按依赖序执行且全绿。
    断言没动：仍然是 run ok + 三步都 ok。
    gate 自身的诚实性由 test_gate_honesty.py 单独守护。
    """
    workflow = {
        "name": "test_serial",
        # params 的形状是 {名字: {default: 值}}。四个分数刻意覆盖
        # promote / candidate / skip / reject 四个桶。
        "params": {
            "candidates": {
                "default": [
                    {"id": "p1", "title": "A", "score": 9.5},
                    {"id": "p2", "title": "B", "score": 7.5},
                    {"id": "p3", "title": "C", "score": 5.5},
                    {"id": "p4", "title": "D", "score": 1.2},
                ],
            },
        },
        "steps": [
            {
                "id": "design",
                "type": "agent",
                "agent": "designer",
                "task": "设计一个 AI 项目",
            },
            {
                "id": "feedback",
                "type": "agent",
                "agent": "feedback",
                "task": "评估设计方案",
                "params": {"proposals": "${steps.design.result.proposals}"},
                "depends_on": ["design"],
            },
            {
                "id": "gate",
                "type": "agent",
                "agent": "gate",
                "task": "决定是否通过",
                "depends_on": ["feedback"],
            },
        ],
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(workflow, f)
        f.flush()
        run = run_workflow(f.name, llm=AgentProtocol())
        assert run.status == "ok", f"expected ok, got {run.status}: {run.steps[2].error}"
        # 验证每个步骤都执行成功
        assert run.step("design").status == "ok"
        assert run.step("feedback").status == "ok"
        assert run.step("gate").status == "ok"
        # 顺带钉住「裁决落到了真实候选上」：reject 里必须是分数最低的 p4。
        # 旧实现在这里返回的是一句关于虚构 p1 的文本，压根没有 verdict 键。
        assert run.step("gate").result["verdict"]["reject"] == ["p4"]
        os.unlink(f.name)
    print("test_multiple_agents_serial PASSED")


def test_agent_on_error_skip():
    """测试 on_error skip。"""
    workflow = {
        "name": "test_error_skip",
        "params": {},
        "steps": [
            {
                "id": "unknown_agent",
                "type": "agent",
                "agent": "nonexistent_agent",
                "task": "这个 agent 不存在",
                "on_error": "skip",
            },
        ],
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(workflow, f)
        f.flush()
        run = run_workflow(f.name)
        # 应该被跳过而不是失败
        assert run.step("unknown_agent").status == "skipped"
        os.unlink(f.name)
    print("test_agent_on_error_skip PASSED")


def test_unknown_agent_error():
    """测试未知 agent name 报错。"""
    workflow = {
        "name": "test_unknown",
        "params": {},
        "steps": [
            {
                "id": "bad_agent",
                "type": "agent",
                "agent": "invalid_agent_name",
                "task": "测试",
            },
        ],
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(workflow, f)
        f.flush()
        run = run_workflow(f.name)
        # 应该失败并报错
        assert run.step("bad_agent").status == "failed"
        assert "未知 agent" in run.step("bad_agent").error
        os.unlink(f.name)
    print("test_unknown_agent_error PASSED")


if __name__ == "__main__":
    test_single_agent()
    test_agent_with_dependency()
    test_multiple_agents_serial()
    test_agent_on_error_skip()
    test_unknown_agent_error()
    print("\n=== All 5 tests PASSED ===")


# ══════════════════════════════════════════════════════════════════
# agent 步的产出必须落盘（2026-10-03 实测加的）
# ══════════════════════════════════════════════════════════════════
#
# 起因：一次真跑。`method_contrast` 的 `verify` 步
# （`type: agent` / `agent: fact_checker`）跑完 `status=ok`，
# 而产物目录里**只有 contrast.md，没有 verify.md**。
#
# 丢掉的是什么：`agent_runner.run_agent` 对 fact_checker 返回
#   「fact check: 未发现问题。已核查 2 项规则（…）；**未核查**：check_numbers（…）」
# ——它**明确点名了自己没查什么**，而那句话只在内存里转了一圈就没了。
# 用户看到「verify ✅ 跑完了」，却看不到「数字出处这一项没查」。
#
# 本组三条缺一不可：
#   ① 有落盘、且内容就是 agent 真正返回的那句（含「未核查」字样）
#   ② output_path 指向的文件**真的存在**（不是路径写出来了就当成功）
#   ③ 落盘失败必须挂 warning —— 这一条是 prompt 步早就有的，agent 步
#      照抄不能只抄成功那一半


def _write_tpl(spec, path):
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(spec, f)
    return path


def test_agent步的产出真的落盘且含未核查声明():
    import glob
    spec = {
        "name": "t_agent_out",
        "params": {},
        "steps": [{
            "id": "verify",
            "type": "agent",
            "agent": "fact_checker",
            "task": "核查：见 arXiv:1706.03762 与 [1]，DOI: 10.1234/abcd",
        }],
    }
    with tempfile.TemporaryDirectory() as td:
        tpl = _write_tpl(spec, os.path.join(td, "t.yaml"))
        # ⚠ 2026-10-03：数据根指到 td，`outputs_dir` 用**相对**路径
        #   （override 已收敛到 data_root()/workflow_runs 之内，
        #   原来那个 td 里的绝对路径早就被拒 ⇒ 落盘成功 ⇒
        #   「落盘失败」根本不会发生，判据会悄悄测不到东西）。
        os.environ["ASSISTANT_DATA_DIR"] = os.path.join(td, "data")
        try:
            from core.paths import data_path
            Path(data_path("workflow_runs")).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        run = run_workflow(tpl, outputs_dir="out")
        outdir = os.path.join(td, "data", "workflow_runs", "out")
        sr = run.steps[0]
        assert sr.status == "ok", "前提不成立：agent 步没跑成功：%r / %s" % (
            sr.status, sr.error)
        assert "fact check" in (sr.result or ""), \
            "前提不成立：agent 没返回 fact check 字样：%r" % (sr.result or "")[:120]
        assert "未核查" in (sr.result or ""), \
            "前提变了：fact_checker 不再点名未核查项 ⇒ 本组测的不是「丢没丢」"

        assert sr.output_path, (
            "agent 步 status=ok 却没落盘 —— 结果只在内存里，"
            "用户看到的是「✅ 跑完了」而实际拿不到任何东西")
        assert os.path.exists(sr.output_path), \
            "output_path=%r 指向的文件不存在 —— 路径写出来了就当成功" % sr.output_path
        body = open(sr.output_path, encoding="utf-8").read()
        assert "未核查" in body, \
            "落盘了但内容不是 agent 真正返回的那句：\n%s" % body[:300]

        # 反向：目录里确实有 verify.md。
        # ⚠ 要**递归**找：`_resolve_outputs_dir` 会在 out_dir 下再建一层
        #   `run名-时间戳/`，第一版只 glob 了一层就判「没落盘」——
        #   那是我的断言错了，不是产品没写。
        names = [os.path.basename(p) for p in
                 glob.glob(os.path.join(outdir, "**", "*.md"), recursive=True)]
        assert "verify.md" in names, "产物目录里没有 verify.md，实际有：%s" % names


def test_agent步落盘失败必须挂warning():
    """落盘失败**不许静默**。prompt 步早就要求点名，agent 步照抄。"""
    spec = {
        "name": "t_agent_savefail",
        "params": {},
        "steps": [{
            "id": "verify",
            "type": "agent",
            "agent": "fact_checker",
            "task": "核查：见 arXiv:1706.03762 与 [1]",
        }],
    }
    with tempfile.TemporaryDirectory() as td:
        tpl = _write_tpl(spec, os.path.join(td, "t.yaml"))
        # ⚠ 第一版用「不存在的父目录」当 outputs_dir，实测**根本不会失败** ——
        #   `_save_step_output` 自己会 `mkdir(parents=True)`，目录被造出来了。
        #   那是我的前提错了，不是产品不报错。
        #   改成：outputs_dir 的**祖先是一个普通文件** ⇒ mkdir 必然失败。
        os.environ["ASSISTANT_DATA_DIR"] = os.path.join(td, "data")
        from core.paths import data_path
        root = Path(data_path("workflow_runs"))
        root.mkdir(parents=True, exist_ok=True)
        blocker = root / "i_am_a_file"
        blocker.write_text("not a directory", encoding="utf-8")
        run = run_workflow(tpl, outputs_dir="i_am_a_file/under")
        sr = run.steps[0]
        assert sr.status == "ok", \
            "前提不成立：落盘失败不该让 agent 步本身失败（%r）" % sr.status
        assert not sr.output_path, "落盘失败了却报出了 output_path：%r" % sr.output_path
        assert sr.warning and ("存" in sr.warning or "Permission" in sr.warning
                                or "No such" in sr.warning), \
            "落盘失败**一句话都没说** —— 步骤报 ok、用户永远拿不到产出：%r" % (sr.warning,)
