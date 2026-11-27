#!/usr/bin/env python3
# tests/workflows/test_paper_ingest_hold_flow.py
#
# 被测对象：paper_ingest 模板的「没有 PDF 路径就先问」整条链
#           workflows/compose.py 的 build_plan / hold_plan / confirm_plan
#           + workflows/engine.run_workflow + skills/paper_indexer
#
# 为什么钉：paper_ingest 原来带一个 `type: human` 的 confirm 步骤，而
# app/backend/chat.py:1555 恒传 `on_human_step=lambda *a, **k: False` ——
# 模板在聊天链路里 100% 失败（实测 confirm failed / run=failed）。
# 现在 human 步骤已删，改用 commit 47d431b 引入的 required + hold_plan 机制。
#
# 关键性质：**没有路径就问，而不是默默扫一个默认目录**。
# 默默跑 = 用户以为入库了，实际什么都没做 —— 和本项目这轮消灭的
# 其它假绿是同一种。
#
# 运行：python3 -m pytest tests/workflows/test_paper_ingest_hold_flow.py -q
"""paper_ingest：没给路径就挂起确认，确认后才真索引。"""

import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.auto_route import RouteDecision  # noqa: E402
from workflows.compose import (  # noqa: E402
    build_plan, clear_pending, confirm_plan, hold_plan, pending_count,
)
from workflows.engine import load_workflow, run_workflow  # noqa: E402
from workflows.library import TemplateLibrary  # noqa: E402

TEMPLATE = str(ROOT / "workflows" / "templates" / "paper_ingest.yaml")


def _templates():
    lib = TemplateLibrary()
    lib.load_from_directory(str(ROOT / "workflows" / "templates"))
    return [t for t in lib.list() if t.name == "paper_ingest"]


def _decision(params=None):
    return RouteDecision(use_workflow=True, name="paper_ingest",
                         reason="用户要入库", confidence=0.9,
                         params=params or {})


def _make_pdf(path: Path) -> Path:
    fitz = pytest.importorskip("fitz", reason="需要 PyMuPDF")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((60, 80), "Retrieval Augmented Generation Survey")
    page.insert_textbox(fitz.Rect(50, 100, 550, 760),
                        ("dense retrieval augmented generation " * 300)[:4000],
                        fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(autouse=True)
def _clean_pending():
    clear_pending()
    yield
    clear_pending()


# ────────────────────────── 挂起判定 ──────────────────────────

def test_用户没给路径_必须挂起():
    plan = build_plan(_decision(), _templates(), message="把这篇论文入库")
    assert plan.missing_required == ["pdf_paths"]


def test_路径在原话里但路由没抽出来_仍然挂起():
    """用户确实在原话里给了路径，但 params 里是空的（模型没抽出来）。

    此时 st.value 是模板默认值 `""`，`_value_in_message("", msg)` 返回 None（空值无法判定）
    → 视为没拿到 → 挂起让用户确认。

    **这是正确的**：如果放行，就会默默扫 workspace/papers/ 并向用户伪称入库完成。
    确认页会把参数摆出来给用户补，所以挂起的成本只是一个问句。
    """
    plan = build_plan(_decision(), _templates(),
                      message="把 ~/Downloads/某论文.pdf 入库")
    assert plan.missing_required == ["pdf_paths"]


def test_模型用模板默认值兜底_用原话复核后仍挂起():
    """这才是 47d431b 引入原话复核的原因：模型填了模板默认值，
    与「用户真的说了这个值」在 params 里长得一模一样。
    """
    plan = build_plan(_decision({"pdf_paths": ""}), _templates(),
                      message="把这篇论文入库")
    assert plan.missing_required == ["pdf_paths"]


def test_模型明确给了非默认值_相信它():
    """模型给了一个**非默认**值时不挂起 —— 这是设计意图，不是漏洞。

    无法区分「模型合法抽取到的路径」和「模型自会凭空缔的一个路径」，
    强行拦截会连真实抽取的也一起杀掉。只有「值等于模板默认值」
    那个无法区分的情况才用原话复核。
    """
    plan = build_plan(_decision({"pdf_paths": "/Users/me/papers/x.pdf"}),
                      _templates(), message="把这篇论文入库")
    assert plan.missing_required == []

# ────────────────────────── 往返 ──────────────────────────

def test_挂起_确认_执行_完整往返(tmp_path):
    from skills.router import SkillRegistry
    pdf = _make_pdf(tmp_path / "survey.pdf")
    out = tmp_path / "runs"
    out.mkdir()

    plan = build_plan(_decision(), _templates(), message="把这篇论文入库")
    pid = hold_plan(plan)
    assert pending_count() == 1

    res = confirm_plan(pid, overrides={"pdf_paths": str(pdf)})
    assert res and res["template"] == "paper_ingest"
    assert res["params"]["pdf_paths"] == str(pdf)

    run = run_workflow(TEMPLATE, res["params"],
                       registry=SkillRegistry.from_dir(str(ROOT / "skills")),
                       outputs_dir=str(out))
    assert run.status == "ok", run.steps[0].error
    files = run.steps[0].result.get("files") or []
    assert files and files[0]["chunks"] > 0
    assert pending_count() == 0


def test_确认是单次的():
    """点两下按钮是极常见的误操作，而重复跑一次是真的花钱。"""
    plan = build_plan(_decision(), _templates(), message="把这篇论文入库")
    pid = hold_plan(plan)
    assert confirm_plan(pid, overrides={"pdf_paths": "/x.pdf"}) is not None
    assert confirm_plan(pid, overrides={"pdf_paths": "/x.pdf"}) is None


def test_陌生键被丢掉():
    """模型/前端塞进来的多余键会一路传到 skill 才炸，不如当场丢。"""
    plan = build_plan(_decision(), _templates(), message="把这篇论文入库")
    pid = hold_plan(plan)
    res = confirm_plan(pid, overrides={"pdf_paths": "/x.pdf", "rm_rf": "--no-preserve-root"})
    assert "rm_rf" not in res["params"]


# ────────────────────────── 模板结构 ──────────────────────────

def test_模板里没有human步骤():
    """chat.py 恒传 on_human_step=False —— human 步骤在聊天链路必 failed。"""
    for s in load_workflow(TEMPLATE)["steps"]:
        assert s.get("type") != "human"


def test_模板里没有prompt步骤():
    """prompt 步骤是无工具的 LLM 假装能干活的地方。"""
    for s in load_workflow(TEMPLATE)["steps"]:
        assert s.get("type") != "prompt"


def test_index是真skill步骤():
    steps = load_workflow(TEMPLATE)["steps"]
    idx = [s for s in steps if s["id"] == "index"][0]
    assert idx["skill"] == "paper_indexer"
