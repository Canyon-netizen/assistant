#!/usr/bin/env python3
"""tests/agents/test_designer_json_extraction.py

守卫：`DesignerAgent._parse_proposals` 必须能处理 **LLM 真实会输出的形态**，
而不是「模型守住了指令」这一种。

## 缺陷（2026-10-07 真打 /api/design/vote 发现）

原来的解析：

    text = raw.strip()
    a, b = text.find("["), text.rfind("]")
    items = json.loads(text[a:b + 1])

prompt 里写着「只输出 JSON 数组（**不要任何其他文字**）」，
但**模型不守它是常态**。实测那次真实返回：

    LLM 输出解析失败: Expecting value: line 1 column 1 (char 0)
    raw=# 思考过程

    ## 步骤 1 — 分析（子问题拆解）
    …

⇒ `find("[")` 返回 **-1**，而 `text[-1:0]` 在 Python 里是**空串**
（不是「最后一个字符到第 0 个」）⇒ `json.loads("")` 必抛
⇒ 整条设计链降级成 fallback，用户只看到「生成失败」，
**完全不知道模型其实答了、只是格式没对上**。

⚠ 这与本项目反复治的「一格没跑却判 ok」是同一族，只是**方向相反**：
那次是「没做却宣称做了」，这次是「做了却因为格式没对上而说没做」。
**两种都在骗用户。**

## 另一个被实测抓出来的形态

正文里出现 markdown 引用 `[1]` / `[注2]` 时，
`find` 会命中 `[1]` 而 `rfind` 命中真数组末尾 ⇒ 截出垃圾 ⇒ 抛
`Extra data`。这一条**不在最初的设想里**，是写本判据时
把真实形态列全才想起来的。

运行：.venv/bin/python -B -m pytest tests/agents/test_designer_json_extraction.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.orchestrator import (  # noqa: E402
    DesignerAgent,
    _extract_json_array,
)

ARR = '[{"id":"p1","title":"甲","content":"x"}]'
FENCE = "```json\n[{\"id\":\"p1\",\"title\":\"甲\",\"content\":\"x\"}]\n```"


# ═════════════ ① 七种真实形态 ═════════════

@pytest.mark.parametrize("名,输入,期望项数", [
    ("A 裸 JSON 数组", ARR, 1),
    ("B ```json 围栏", FENCE, 1),
    ("C 思考过程 + 数组（实测遇到过）",
     "# 思考过程\n\n## 步骤 1 — 分析\n拆成三个子问题…\n\n"
     '[\n  {"id":"p1","title":"甲","content":"x"}\n]', 1),
    ("D 正文有 [1] 之类引用，后面才是数组",
     "参考 [1] 与 [注2]，方案如下：\n" + ARR, 1),
    ("E 字符串里带方括号与转义引号",
     '[{"id":"p1","title":"用 [数组] 存","content":"说 \\" 引号"}]', 1),
    ("F 嵌套对象带数组",
     '[{"id":"p1","title":"甲","content":"x","metadata":{"tags":["a","b"]}}]', 1),
    ("G 根本没有数组（实测遇到过）",
     '# 思考过程\n\n## 步骤 1\n把"加速文献检索"拆成三个子问题', None),
])
def test_七种真实形态(名, 输入, 期望项数):
    出 = _extract_json_array(输入)
    if 期望项数 is None:
        assert 出 is None, f"{名}：本该返回 None，却返回了 {出!r}"
        return
    assert isinstance(出, list), f"{名}：返回的不是 list（{type(出).__name__}）"
    assert len(出) == 期望项数, f"{名}：项数 {len(出)} != {期望项数}"
    assert isinstance(出[0], dict), f"{名}：第一项不是 dict"


def test_没有方括号时不得静默变空串():
    """⚠ 负控：原实现在这里 `find` 返回 -1，
    `text[-1:0]` 是空串 ⇒ `json.loads("")` 抛的是
    「Expecting value: line 1 column 1」——
    **错误信息完全不提模型返回了什么**，排查时无从下手。"""
    t = "# 思考过程\n\n拆成三个子问题"
    assert _extract_json_array(t) is None
    # 顺带钉住「负下标不是空串的别名」这个 Python 事实，
    # 免得有人以为 text[-1:0] 会取到最后
    assert t[t.find("["):t.rfind("]") + 1] == ""


def test_围栏里有嵌套围栏时取最外层():
    入 = "说明文字\n```\n" + ARR + "\n```\n尾部"
    出 = _extract_json_array(入)
    assert isinstance(出, list) and len(出) == 1, 出


def test_数组前有说明文字但后面没有数组时返回None():
    """⚠ 负控：不能把说明文字里的 `[1]` 当成数组。"""
    出 = _extract_json_array("见 [1] 与 [2]。没有给出数组。")
    assert 出 is None, 出


# ═════════════ ② _parse_proposals 端到端 ═════════════

def _agent():
    class 假Client:
        model = "fake"
    return DesignerAgent(假Client(), n=3)


def test_parse_proposals能吃思考过程加数组():
    r = _agent()._parse_proposals(
        "# 思考过程\n\n先拆成三个子问题…\n\n" + ARR, {})
    assert "error" not in r, r
    assert len(r["proposals"]) == 1, r


def test_parse_proposals失败时错误必须带raw():
    """⚠⚠ 失败时错误信息里**必须能看到模型答了什么**。
    原来那句是 `Expecting value: line 1 column 1 (char 0)`，
    完全不提 raw ⇒ 用户和开发者都不知道是模型没按格式输出。"""
    r = _agent()._parse_proposals("# 思考过程\n拆成三个子问题：…", {})
    assert r["proposals"] == [], r
    err = r.get("error", "")
    assert "raw=" in err, f"错误里没有模型原文：{err}"
    assert "思考过程" in err, f"错误里没带上模型实际说了什么：{err}"
    assert "Expecting value" not in err.split("raw=")[0], \
        "错误前缀仍是那句无从排查的 JSON 解析错"


def test_parse_proposals跳过数组里的非对象项():
    """⚠ 模型偶尔会在数组里混进字符串。
    原来 `it.get(...)` 会抛 AttributeError ⇒ **整批降级**。"""
    r = _agent()._parse_proposals(
        '["只是一个字符串", {"id":"p1","title":"甲","content":"x"}]', {})
    assert "error" not in r, r
    assert len(r["proposals"]) == 1, r
    assert r["proposals"][0].title == "甲"


def test_parse_proposals对非dict的metadata不崩():
    """⚠⚠ 判据第一次写成了 `metadata == {}`，**那条断言是错的**：
    解析成功后 `_parse_proposals` 会写入 `confidence`（校准后的默认值 0.5），
    所以 metadata 一定是 `{'confidence': 0.5}` 而不是 `{}`。
    ⇒ 断言的是「**不崩且拿到了那条提案**」，不是 metadata 的确切内容 ——
      钉「模型给的不是对象时不能整批降级」这个契约。
    """
    r = _agent()._parse_proposals(
        '[{"id":"p1","title":"甲","content":"x","metadata":"不是对象"}]', {})
    assert "error" not in r, f"metadata 不是对象就让整批降级了：{r}"
    assert len(r["proposals"]) == 1, r
    assert r["proposals"][0].title == "甲"
    # 原来的字符串 metadata 不该被塞进结果里
    assert r["proposals"][0].metadata.get("confidence") == 0.5, \
        "应该用默认置信度 0.5，而不是把「不是对象」原样带进去"


# ═════════════ ③ 前提自证 ═════════════

def test_前提_prompt确实要求只输出JSON():
    """⚠ 本文件整个建立在这个前提上。
    prompt 不要求时，解析器容错就是**掩盖问题**而不是解决问题。"""
    assert "不要任何其他文字" in DesignerAgent.DESIGNER_PROMPT, \
        "prompt 不再要求「只输出 JSON」⇒ 本判据的前提变了，要重新评估"


def test_前提_旧写法确实在这些形态上失败():
    """⚠⚠ 反向自证：拿**旧实现**跑同一组形态，必须真的会失败。
    否则本文件可能在测一个「本来就对」的实现。"""
    def 旧(text: str):
        t = text.strip()
        a, b = t.find("["), t.rfind("]")
        return json.loads(t[a:b + 1])

    with pytest.raises(Exception):
        旧("# 思考过程\n拆成三个子问题")
    with pytest.raises(Exception):
        旧("参考 [1] 与 [注2]：\n" + ARR)      # Extra data
    # 负控：裸数组旧实现本来就对
    assert len(旧(ARR)) == 1