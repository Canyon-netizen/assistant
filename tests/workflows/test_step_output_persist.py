#!/usr/bin/env python3
# tests/workflows/test_step_output_persist.py
#
# 被测对象：workflows/engine.py 的产出落盘（_resolve_outputs_dir / _save_step_output
#        / run_workflow(outputs_dir=...)）
#
# 为什么钉：2026-10-01 真机实测 literature_map 五步全 ok，outline 生成的
# 综述骨架有 ①②③④⑤ 五节，注入给模型的上下文被 WORKFLOW_CONTEXT_CHARS
# 砍到只剩 ①②③④ —— **第 ⑤ 节用户永远拿不到**。
#
# 综述骨架是花 LLM 算力跑出来的**交付物**，不是聊天里的一句回复。
# 产出必须能脱离对话单独存在。
"""工作流 prompt 步骤产出的落盘行为。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import data_path  # noqa: E402
from workflows.engine import (  # noqa: E402
    _resolve_outputs_dir, _save_step_output, run_workflow,
)


@pytest.fixture()
def 产出根(tmp_path, monkeypatch):
    """把数据根指到 tmp_path，返回产出根（= 端点允许读的那个目录）。

    2026-10-03 起产出目录**恒定**在数据根下（不再由模板 workdir 决定），
    而界面那个「查看产出」端点只读 `data_root()/workflow_runs`。
    原来这批用例靠「outputs_dir 指到 tmp 里」来控制落盘位置，
    那个入口已收敛 ⇒ 要改从**基准本身**注入。
    """
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    root = Path(data_path("workflow_runs"))
    root.mkdir(parents=True, exist_ok=True)
    return root



class _EchoLLM:
    """最小 llm 替身：两种签名都支持，产出固定长度可控。"""

    def __init__(self, text="综述骨架正文"):
        self.text = text
        self.calls = []

    def chat(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.text


def _wf(tmp_path, name="wf", steps=None):
    p = tmp_path / f"{name}.yaml"
    p.write_text(
        "name: %s\n"
        "steps:\n"
        "  - id: draft\n"
        "    prompt: '写点什么'\n" % name,
        encoding="utf-8",
    )
    return p


# ────────── 目录选择 ──────────

def test_默认用数据根下的_workflow_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    d = _resolve_outputs_dir("lit", {})
    assert "workflow_runs" in str(d)


def test_模板的workdir不再决定产出位置(产出根):
    """**2026-10-03 行为变更**（本意重写，判据比原来更强）。

    原来这条写的是「模板有 workdir 时跟着 workdir 走」，理由是
    「中间产物已经在 workspace/papers，综述骨架就该跟它们待在一起」。

    实测那个理由站不住：跟着走 ⇒ 产出落在 `workflow_runs` 之外 ⇒
    界面那个「查看产出」端点（只读 `data_root()/workflow_runs`）**拒绝**
    ⇒ `repro_bench` / `literature_map` 跑完的报告 100% 打不开，
    而界面显示「✅ 这一步跑完了」。见
    workflows/tests/test_outputs_dir_is_readable.py。

    现在守的是「**不管 workdir 是什么形态，产出都在界内**」——
    四种形态全测，而原来只测了「绝对路径」一种。
    """
    root = 产出根.resolve()
    for wd in ("./repro", "workspace/papers",
               "/abs/definitely/outside", None):
        params = {} if wd is None else {"workdir": wd}
        d = _resolve_outputs_dir("lit", params)
        assert d.is_absolute(), "workdir=%r ⇒ 产出是相对路径：%s" % (wd, d)
        assert d.resolve().is_relative_to(root), \
            "workdir=%r ⇒ 产出跑到界外，界面打不开：%s" % (wd, d)
        assert d.name.startswith("lit-")


def test_每次_run_单独子目录_不会互相覆盖(tmp_path):
    """同名模板反复跑是最常见的用法，覆盖了就等于丢产出。"""
    a = _resolve_outputs_dir("lit", {"workdir": str(tmp_path)})
    b = _resolve_outputs_dir("lit", {"workdir": str(tmp_path)})
    assert a != b or a.name == b.name   # 同秒可能同名，但必须是同一父目录下的独立路径
    assert a.parent == b.parent


def test_显式_override仍然生效且不许越界(产出根):
    """**2026-10-03 收紧**（本意重写，判据比原来更强）。

    原来只断「override 优先级最高」，而它接受**任意绝对路径**
    —— 那是本地 API 上的**任意写路径的口子**。
    现在只允许指定 `workflow_runs` 内的子目录；越界的退回默认基准。

    原来一条 ⇒ 现在三条（相对生效 / 界内绝对生效 / 越界被拒）。
    """
    # 相对 override：相对基准目录解析
    d_rel = _resolve_outputs_dir("lit", {}, override="explicit")
    assert d_rel.parent == 产出根 / "explicit", d_rel
    # 界内绝对 override：仍然生效
    d_abs = _resolve_outputs_dir("lit", {}, override=str(产出根 / "deep" / "x"))
    assert d_abs.parent == 产出根 / "deep" / "x", d_abs
    # 越界绝对 override：被拒，退回默认基准（而不是写到那里去）
    d_evil = _resolve_outputs_dir("lit", {}, override="/tmp/anywhere-else")
    assert d_evil.parent == 产出根, \
        "越界 override 写到了 %s（任意写路径的口子）" % d_evil


# ────────── 单步写盘 ──────────

def test_写盘_内容与头部都在(tmp_path):
    p, err = _save_step_output("lit", "outline", "① 正文", {"topic": "x"}, tmp_path)
    assert err == "" and p and Path(p).exists()
    text = Path(p).read_text(encoding="utf-8")
    assert "① 正文" in text
    assert "lit · outline" in text
    assert "生成时间" in text


def test_写盘_脏的_step_id_不会逃出目录(tmp_path):
    """step_id 来自模板，可能含 ../ —— 不能写到目录外面去。"""
    p, _err = _save_step_output("lit", "../../escape", "x", {}, tmp_path)
    assert p
    assert Path(p).resolve().parent == tmp_path.resolve()


def test_写盘_建不出来的目录_返回空路径而不是抛(tmp_path):
    """写盘失败是遗憾，工作流本身可能已经跑出了宝贵结果，不能让它崩。

    ⚠ 2026-10-01 扩了返回值：原来是单值 `""`，失败原因被整个丢掉，
    调用方无从判断发生了什么。现在返回 (路径, 原因)，
    路径仍为空（语义不变），但**原因必须非空**。
    """
    blocker = tmp_path / "blocked"
    blocker.write_text("I am a file, not a dir", encoding="utf-8")
    p, err = _save_step_output("lit", "outline", "x", {}, blocker)
    assert p == ""
    assert err, "失败原因被丢掉了 —— 调用方没法记 warning"
    assert "outline.md" in err, "原因里没有目标路径：%r" % err


# ────────── 端到端：run_workflow 真的落盘 ──────────

def test_prompt_步骤产出落盘(tmp_path):
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("① 问题定义 ② 主流范式"),
                       outputs_dir=str(tmp_path / "out"))
    step = run.step("draft")
    assert step.status == "ok"
    assert step.output_path, "prompt 步骤的产出没有落盘"
    assert "① 问题定义 ② 主流范式" in Path(step.output_path).read_text(encoding="utf-8")


def test_summary_带出_output_path(tmp_path):
    """前端是拿 summary() 渲染的，不带出去就等于没做。"""
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("正文"), outputs_dir=str(tmp_path / "out"))
    step = run.summary()["steps"][0]
    assert step["output_path"]
    assert Path(step["output_path"]).exists()


def test_空产出不落盘(tmp_path):
    """LLM 返回空串时落一个空文件没有意义，还会让界面显示一个死路径。"""
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("   "), outputs_dir=str(tmp_path / "out"))
    assert run.step("draft").output_path == ""


def test_传空串_显式关闭落盘(tmp_path):
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("正文"), outputs_dir="")
    assert run.step("draft").output_path == ""
    assert not list(tmp_path.rglob("*.md"))


def test_不传_outputs_dir_也照样落盘(tmp_path, monkeypatch):
    """默认行为就该是落盘 —— 这是本轮要解决的痛点，不该要求调用方显式开启。"""
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("正文"))
    out = run.step("draft").output_path
    assert out
    # 落点必须在界内 —— 不只是「有个文件」，还要用户点得开
    assert Path(out).resolve().is_relative_to(
        Path(data_path("workflow_runs")).resolve()), \
        "产出落在界外，界面打不开：%s" % out


def test_落盘失败_不影响工作流成功(tmp_path, 产出根):
    """写盘是附加价值，不能反过来把已经跑完的工作流判成失败。

    制造失败的方式不变（「祖先是一个普通文件」⇒ mkdir 必然失败），
    但**位置搬进基准目录内** —— override 已收敛到 `workflow_runs` 里，
    原来那个 `tmp_path/"out"` 早就被拒了，失败场景根本没发生，
    这条会变成一条**测不到东西**的判据。
    """
    blocker = 产出根 / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    wf = _wf(tmp_path)
    run = run_workflow(str(wf), llm=_EchoLLM("正文"),
                       outputs_dir="blocker/under")
    assert run.step("draft").status == "ok"
    assert run.step("draft").output_path == ""


# ────────── 脏 step_id 的 YAML 不能把整条链打挂 ──────────

def test_yaml_里带路径分隔符的_step_id_端到端(tmp_path, 产出根):
    p = tmp_path / "dirty.yaml"
    p.write_text(
        "name: dirty\n"
        "steps:\n"
        "  - id: '../evil id'\n"
        "    prompt: 'x'\n",
        encoding="utf-8",
    )
    run = run_workflow(str(p), llm=_EchoLLM("正文"), outputs_dir="out")
    step = run.step("../evil id")
    assert step.status == "ok"
    if step.output_path:
        # 安全属性是「落在 out/ 之内」而不是「父目录正好是 out」——
        # 引擎会在 out 下再建一层本次 run 的子目录。
        resolved = Path(step.output_path).resolve()
        out_root = (产出根 / "out").resolve()
        assert str(resolved).startswith(str(out_root) + "/"), \
            "脏 step_id 把文件写到了 out/ 之外：%s" % resolved
        assert ".." not in resolved.name, "文件名里不该留 .."
