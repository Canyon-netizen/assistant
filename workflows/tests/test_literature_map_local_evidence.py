"""literature_map 的本地全文腿判据（2026-10-18）。

不变量：
1) 模板里存在 local_fulltext 步骤，调 local_literature skill；
2) outline 的 prompt 真的引用它，且 depends_on 覆盖；
3) prompt 对「没有本地全文证据」和「basis=abstract 不是全文」有明确指令；
4) 默认路径（本地库不存在/空/0 命中）**不能**被 accept 判红 ——
   那不是坏，是用户还没建设本地库；状态由 status/note 带进 prompt。
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "workflows" / "templates" / "literature_map.yaml"


def _spec():
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def _step(spec, sid):
    return next(s for s in spec["steps"] if s.get("id") == sid)


def test_local_fulltext_step_exists_and_calls_skill():
    step = _step(_spec(), "local_fulltext")
    assert step.get("skill") == "local_literature"
    params = step.get("params") or {}
    assert params.get("topic") == "${topic}"
    assert int(params.get("max_chars")) > 0
    assert "accept" not in step, "默认空态不能被判红，状态应由 status/note 表达"


def test_outline_references_local_evidence_and_depends_on_it():
    spec = _spec()
    outline = _step(spec, "outline")
    prompt = outline["prompt"]
    assert "${steps.local_fulltext.result}" in prompt, "outline 没引用本地证据"
    assert "local_fulltext" in outline.get("depends_on", []), \
        "prompt 引用了 local_fulltext 却不在 depends_on 里"


def test_prompt_requires_honest_degradation():
    prompt = _step(_spec(), "outline")["prompt"]
    assert "没有本地全文证据" in prompt, "未要求模型坦白本地证据缺失"
    assert "basis=abstract" in prompt and "不得说成读到了全文" in prompt, \
        "未要求区分摘要与全文"
    assert "coverage" in prompt, "未要求披露覆盖范围"


def test_skill_registered_and_importable():
    from skills.research import local_literature
    assert callable(local_literature.run)
    assert local_literature.SKILL_NAME == "local_literature"
    meta = yaml.safe_load(
        (ROOT / "skills" / "research" / "local_literature.yaml").read_text(encoding="utf-8"))
    assert meta["name"] == "local_literature"
