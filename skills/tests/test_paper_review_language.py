r"""paper_review 的语言一致性守卫（2026-10-02 修）。

真实缺陷是**两层的语言约定各写各的**：
  ① `REVIEW_SYSTEM_PROMPT` 通篇英文、**没有任何语言指令**；
  ② `render_markdown()` 把「证据:」「建议:」「_无_」写死成中文。

调用方 `workflows/templates/paper_deep_read.yaml` 的 structured_review 步骤
传的 text 和请求句都是中文（"请以审稿人视角评估：…"），所以用户的意图明确是
中文 —— 但模型只看得到英文 system prompt，于是用英文写 summary/claim/
evidence/suggestion，渲染层再贴上中文行内标签，一份 review 里中英混排。

修法分两半，缺一不可：
  - system prompt 里加语言指令（正文中文 / 术语英文）；
  - 渲染标签随 lang 走，且 `lang="zh"` **逐字复刻 1.1.0 的输出**，
    所以现有调用方和既有测试零影响。

下面的断言刻意只咬**新加的那几句**（`write the review content in Chinese` /
`in their original English` / `do NOT translate`）。把这整段从 prompt 里删掉，
本文件里至少 test_语言指令* 三条会红 —— 守卫是真的，不是摆设。
"""
from __future__ import annotations

import json
from typing import List

import pytest

from skills.research.paper_review import (
    DEFAULT_RENDER_LANG,
    REVIEW_SYSTEM_PROMPT,
    generate_review,
    render_markdown,
)


# ─── 夹具 ────────────────────────────────────────────────────────────────────


def _valid_review_dict(**overrides) -> dict:
    d = {
        "summary": "本文提出一种基于对比学习的检索方法，实验覆盖 5 个数据集。",
        "strengths": [
            {"claim": "方法新颖且实用", "evidence": "Sec 3", "suggestion": "补充代码链接"},
        ],
        "weaknesses": [
            {"claim": "缺少关键组件消融", "evidence": "Table 4", "suggestion": "补 3 个变体"},
        ],
        "questions": ["作者是否考虑过跨语言场景？"],
        "soundness": 3,
        "contribution": 4,
        "presentation": 3,
        "overall": 7,
        "confidence": 4,
        "recommendation": "weak_accept",
        "meta": {},
    }
    d.update(overrides)
    return d


class FakeLLM:
    """记录每次调用的 system / user，用来确认指令真的送进了 LLM。"""

    def __init__(self, responses: List[str]) -> None:
        self.responses = list(responses)
        self.calls: List[dict] = []

    def __call__(self, system: str, user: str, temperature: float) -> str:
        self.calls.append({"system": system, "user": user, "temperature": temperature})
        if not self.responses:
            return ""
        return self.responses.pop(0)


# ─── ① system prompt 必须带语言指令（变异测试的主要着力点） ──────────────────


class TestSystemPromptLanguageDirective:
    def test_语言指令要求正文用中文(self):
        assert "write the review content in Chinese" in REVIEW_SYSTEM_PROMPT, (
            "system prompt 没有要求正文用中文 —— 英文论文 + 英文 prompt "
            "= 英文 review，配上中文渲染标签就是中英混排"
        )

    def test_语言指令要求术语保留英文(self):
        """不能写成「把一切都译成中文」—— 那会毁掉术语准确性和可核查性。"""
        assert "in their original English" in REVIEW_SYSTEM_PROMPT
        assert "do NOT translate" in REVIEW_SYSTEM_PROMPT

    def test_语言指令点名了必须保留原文的几类东西(self):
        for token in ("technical terms", "dataset", "table numbers", "citation markers"):
            assert token in REVIEW_SYSTEM_PROMPT, \
                "语言指令漏了 %r —— 保留原文的范围没写清楚" % token

    def test_语言指令没破坏JSON契约(self):
        """加语言指令不能把「只返回 JSON」这条挤掉。"""
        assert "Return ONLY a JSON object" in REVIEW_SYSTEM_PROMPT
        assert "never invent citations" in REVIEW_SYSTEM_PROMPT
        assert "recommendation enum" in REVIEW_SYSTEM_PROMPT

    def test_语言指令真的送进了LLM调用(self):
        """端到端：不是常量里写了就算数，要真的进到 chat() 的 system 参数。"""
        llm = FakeLLM([json.dumps(_valid_review_dict(), ensure_ascii=False)])
        result = generate_review("论文正文 …", llm=llm)
        assert result["valid"] is True
        assert "write the review content in Chinese" in llm.calls[0]["system"]

    def test_重试时语言指令仍在(self):
        """重试只改 user 段；system 必须原样复用，否则第二次会退回英文。"""
        broken = _valid_review_dict()
        del broken["overall"]
        llm = FakeLLM([
            json.dumps(broken, ensure_ascii=False),
            json.dumps(_valid_review_dict(), ensure_ascii=False),
        ])
        result = generate_review("正文", llm=llm)
        assert result["attempts"] == 2
        assert all("write the review content in Chinese" in c["system"]
                   for c in llm.calls)


# ─── ② 渲染标签参数化，且默认逐字不变 ───────────────────────────────────────


#: 1.1.0 的真实输出（修之前 render_markdown 的逐字结果）。
#: 任何对默认渲染的改动都必须先改这里并说明理由 —— 悄悄改格式会让
#: 已经粘进 OpenReview 的 review 和这里对不上。
_GOLDEN_ZH = """## Summary

本文提出一种基于对比学习的检索方法，实验覆盖 5 个数据集。

## Scores

| soundness | contribution | presentation | overall | confidence |
|---|---|---|---|---|
| 3/4 | 4/4 | 3/4 | 7/10 | 4/5 |

**Recommendation**: `weak_accept`

## Strengths

- **方法新颖且实用** — 证据: Sec 3
  - 建议: 补充代码链接

## Weaknesses

- **缺少关键组件消融** — 证据: Table 4
  - 建议: 补 3 个变体

## Questions

1. 作者是否考虑过跨语言场景？
"""


class TestRenderLanguageDefaultUnchanged:
    def test_默认语种是zh(self):
        assert DEFAULT_RENDER_LANG == "zh"

    def test_默认渲染与1_1_0逐字一致(self):
        """不加参数必须和修之前一字不差 —— 这是「不破坏现有调用方」的证明。"""
        assert render_markdown(_valid_review_dict()) == _GOLDEN_ZH

    def test_显式传zh等同于默认(self):
        assert render_markdown(_valid_review_dict(), lang="zh") == _GOLDEN_ZH

    def test_空列表占位符保持中文(self):
        md = render_markdown(_valid_review_dict(strengths=[], weaknesses=[], questions=[]))
        assert md.count("_无_") == 3


class TestRenderLanguageEnglish:
    def test_英文语种下行内标签是英文(self):
        md = render_markdown(_valid_review_dict(), lang="en")
        assert "Evidence: Sec 3" in md
        assert "Suggestion: 补充代码链接" in md

    def test_英文语种下没有残留中文标签(self):
        md = render_markdown(_valid_review_dict(strengths=[], weaknesses=[], questions=[]),
                             lang="en")
        assert "_None_" in md
        assert "_无_" not in md
        assert "证据" not in md and "建议:" not in md

    def test_两种语种都保留结构表头(self):
        """H2 表头是 review form 的排版约定，两种语种都保持英文。"""
        for lang in ("zh", "en"):
            md = render_markdown(_valid_review_dict(), lang=lang)
            for head in ("## Summary", "## Scores", "## Strengths",
                         "## Weaknesses", "## Questions"):
                assert head in md, "lang=%s 丢了结构表头 %s" % (lang, head)


class TestUnknownLangDegrades:
    """渲染失败不该让一份已经生成成功的 review 拿不到 —— 未知语种降级不抛。"""

    @pytest.mark.parametrize("bad", ["fr", "ZH", "", "zh-CN", None])
    def test_未知语种降级到默认(self, bad):
        assert render_markdown(_valid_review_dict(), lang=bad) == _GOLDEN_ZH
