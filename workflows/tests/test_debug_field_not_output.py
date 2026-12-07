#!/usr/bin/env python3
# workflows/tests/test_debug_field_not_output.py
#
# 被测对象：workflows/engine.py 的 `_META_KEYS` / `_has_substantive_output` /
# `_classify_result` 三者的配合。
#
# 缺陷（2026-10-01，6 个真实模板端到端实跑时抓出来的）：
#
# `skills/research/paper_review.py` 两次 schema 校验都失败时返回
#     {"valid": False, "errors": [...], "markdown": None, "review": None,
#      "attempts": 2, "raw": "<LLM 原始输出>", ...}
#
# 一个可用产出都没有（markdown/review 都是 None，attempts 是裸数字不算产出），
# 但 `raw` 是非空字符串且不在 `_META_KEYS` 里 → `_has_substantive_output`
# 判 True → 判成 **partial**，步骤报 ok，前端画 ✅。
#
# 而 paper_review 自己的 docstring 写得很清楚：
#     raw: str,  # 最后一次 LLM 输出，**便于调试**
# 它是调试串，不是交付物。一条调试串把「彻底失败」撑成 partial，
# 正是本会话一直在清的那一族假绿灯。
"""调试字段不能算产出。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    _classify_result, _has_substantive_output, _META_KEYS,
)


# paper_review 两次 schema 校验失败时的**真实**返回形状
REVIEW_FAILED = {
    "valid": False,
    "review": None,
    "markdown": None,
    "raw": '{"summary": "s", "strengths": ["s1"], "rating": 6}',
    "attempts": 2,
    "truncated": False,
    "truncated_ratio": 1.0,
    "errors": ["summary: String should have at least 20 characters",
               "strengths.0: Input should be a valid dictionary"],
}

# 同函数成功时的返回形状：markdown / review 都在
REVIEW_OK = {
    "valid": True,
    "review": {"summary": "a real summary long enough to pass validation"},
    "markdown": "## Summary\n...",
    "raw": "...",
    "attempts": 1,
    "truncated": False,
    "errors": [],
}


class TestDebugFieldIsNotOutput:
    def test_彻底失败不许因为raw判成有产出(self):
        assert _has_substantive_output(REVIEW_FAILED) is False, \
            "只有调试串 raw 不算产出 —— markdown/review 都是 None"

    def test_彻底失败必须判failed(self):
        state, msg = _classify_result(REVIEW_FAILED)
        assert state == "failed", \
            "判成 %r 意味着前端画 ✅，而这一步一个可用产出都没有" % state
        assert "strengths.0" in msg, "失败原因要带出来：%r" % msg

    def test_成功路径不受影响(self):
        """防止把修复做成「凡 raw 就算失败」—— 那会误伤真产出。"""
        assert _has_substantive_output(REVIEW_OK) is True
        state, _ = _classify_result(REVIEW_OK)
        assert state == "ok", "成功路径被判成 %r" % state

    def test_成功但有错误信号时仍是partial(self):
        """真产出 + 有告警 = partial，不是 failed（写盘失败但论文拿到了）。"""
        r = dict(REVIEW_OK)
        r["error"] = "写盘失败：只读文件系统"
        state, _ = _classify_result(r)
        assert state == "partial", state


class TestRawIsInMetaKeys:
    def test_raw必须在白名单里(self):
        assert "raw" in _META_KEYS

    def test_被降级的键清单要写清理由(self):
        """白名单是全局共享的，加键时必须留下可核对的依据。

        这里钉住注释里的关键事实：paper_review 的 raw 是调试串。
        注释一旦被后人删掉、而依据没写在这里，下一个人会重复今天的调研。
        """
        src = (ROOT / "workflows" / "engine.py").read_text(encoding="utf-8")
        i = src.find('"raw",')
        assert i != -1
        段 = src[max(0, i - 2600):i]
        assert "调试" in 段, "_META_KEYS 里 raw 的注释必须写明它是调试串"
        assert "paper_review" in 段, "注释必须点名是哪个 skill 的 raw"


class TestOtherRawProducersUnaffected:
    """加键前核对过的其余返回 raw 的 skill —— 钉住它们不受影响。

    这些是本次加 `raw` 时逐个查过的。加白名单是全局动作，
    必须在测试里固定住「没有误伤别的 skill」。
    """

    def test_bibtex的raw嵌在list里本来就不是判定依据(self):
        """非空 list **本身**就算产出 —— 它不是靠里面的 raw 才为真的。

        `_has_substantive_output` 不递归 list，所以 list 内部的内容
        （bibtex 的 entry、experiment_compare 的单元格）从不参与判定；
        决定成败的是「这个 list 空不空」。

        写成 `assert ... is False` 是错的：非空容器就该算有产出。
        这条钉的是「list 内部内容不参与判定」这个既有决定 ——
        将来若改成递归 list，bibtex 的 raw 就可能变成判定依据之一，
        那时这条会红并提醒重新核对那批 skill。
        """
        assert _has_substantive_output({"entries": [{"raw": "x"}]}) is True, \
            "非空 list 本身就是产出"
        assert _has_substantive_output({"entries": []}) is False, \
            "空 list 没有产出"
        # 把内容换成完全空的东西，判定不变 —— 证明内部内容不参与
        assert _has_substantive_output({"entries": [{}, {}, {}]}) is True, \
            "list 内部不递归：[{},{},{}] 与 [{'raw':'x'}] 判定应当相同"

    def test_子dict里剔掉raw后仍有真字段(self):
        """postgres_inspect 的形状：raw 旁边是 total_cost / plan_rows。"""
        r = {"plans": [{"total_cost": "12.5", "plan_rows": 100,
                        "seq_scans": ["t1"], "raw": "{...}"}]}
        assert _has_substantive_output(r) is True, \
            "只有 raw 一个字段时会被判没产出，但 postgres_inspect 还有真字段"

    def test_只有raw的dict判没产出(self):
        assert _has_substantive_output({"raw": "some debug text"}) is False


# ── 端到端：模板里那一步必须真的被判成 skipped ──────────────────────────

def test_模板里paper_review失败必须是skipped不是ok(tmp_path):
    """真跑一遍 paper_deep_read，验证修复在**模板链路**上也生效。

    单测打的是 _classify_result；这条打的是「模板 + 引擎 + skill」的整条路。
    两者不能互相替代 —— 中间任何一环没接上，单测照样全绿。
    """
    import io
    import json
    from unittest.mock import patch

    BAD = json.dumps({"summary": "s", "strengths": ["s1"], "weaknesses": ["w1"],
                      "questions": ["q1"], "recommendation": "weak accept",
                      "rating": 6, "overall": 6.0, "confidence": 0.7})

    class _L:
        degraded = False

        def chat(self, system="", user="", **kw):
            return BAD

        def __call__(self, system="", user="", **kw):
            return BAD

    def fake_urlopen(req, timeout=None):
        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        atom = ('<?xml version="1.0"?>'
                '<feed xmlns="http://www.w3.org/2005/Atom" '
                'xmlns:arxiv="http://arxiv.org/schemas/atom">'
                '<entry><id>http://arxiv.org/abs/2607.00001v1</id>'
                '<published>2026-01-01T00:00:00Z</published><title>T</title>'
                '<summary>We propose a controllable diffusion sampler that '
                'improves fidelity across benchmarks and datasets.</summary>'
                '<author><name>A</name></author>'
                '<link href="http://arxiv.org/abs/2607.00001v1" rel="alternate"/>'
                '</entry></feed>')
        return R(atom.encode())

    from skills.registry import SkillRegistry
    from workflows.engine import run_workflow

    reg = SkillRegistry.from_dir(str(ROOT / "skills"))
    with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
         patch("skills.router.LLMClient", side_effect=lambda *a, **k: _L()):
        run = run_workflow(str(ROOT / "workflows" / "templates" / "paper_deep_read.yaml"),
                           params={"arxiv_id": "2607.00001"}, registry=reg,
                           llm=_L(), hub=None, outputs_dir="")
    step = run.step("structured_review")
    assert step.status != "ok", \
        "schema 校验两次全失败却报 ok（raw 调试串被当成了产出）"
    assert step.status == "skipped", \
        "模板写的是 on_error: skip，所以应是 skipped，实际 %r" % step.status
    assert "strengths.0" in (step.error or ""), \
        "必须带上真实失败原因，实际 %r" % step.error
    # 上游抽摘要那步是真成功的，别被这次修复误伤
    assert run.step("extract").status == "ok"
