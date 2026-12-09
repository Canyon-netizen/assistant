"""检索必要性预判闸门（供联网搜索与本地论文库检索共用）。"""
from __future__ import annotations

import re
from typing import Tuple

# 寒暄 / 致谢 / 确认：整句就是这些，没有研究对象。
_WS_SKIP_SMALLTALK = frozenset({
    "你好", "您好", "hi", "hello", "hey", "在吗", "在不在",
    "谢谢", "多谢", "感谢", "thanks", "thank you", "3q",
    "好的", "好", "行", "ok", "okay", "收到", "明白", "知道了",
    "再见", "拜拜", "bye", "晚安",
})

_WS_SKIP_SMALLTALK_BARE = frozenset(
    re.sub(r"(?:吗|呢|啊|呀|哦|噢|嘛|哈|呗)$", "", w)
    for w in _WS_SKIP_SMALLTALK
)

# 问助手自己是谁 / 有哪些能力：主语是「你」，宾语是「你自己」。
_WS_SKIP_META_EXACT = frozenset({
    "你是谁", "你叫什么", "你叫什么名字", "你是什么", "你是什么模型",
    "你是什么助手", "你是机器人吗", "你是ai吗", "你是chatgpt吗",
    "你有哪些功能", "你有什么功能", "你有什么能力", "你有哪些能力",
    "你能干什么", "你都能做什么", "你会做什么", "你可以做什么",
    "你有什么技能", "你有哪些技能", "你能帮我做什么",
    "你现在有哪些功能", "你现在有什么功能", "你现在有哪些能力", "你现在有什么能力",
    "你现在能做什么", "你目前有哪些功能", "你目前有什么功能", "你都有哪些功能",
    "你都有什么功能", "介绍一下你自己", "自我介绍一下", "你有什么用", "你能干嘛",
    "介绍一下你的功能", "简单介绍一下你的功能", "介绍一下你的能力", "简单介绍一下你自己",
    "who are you", "what are you", "what can you do", "what can you help me with",
    "what are your capabilities", "what features do you have", "what tools do you have",
    "introduce yourself",
})

_WS_META_QUESTION_RE = re.compile(
    r"^(?:简单|大概|简要|稍微|先)?(?:介绍|说|讲)(?:一下|下)?(?:你|您|你自己|自己)(?:的)?(?:功能|能力|技能|用途|作用|特点|定位)?$"
    r"|^(?:那|那么|所以|然后)?"
    r"(?:你|您|咱)(?:现在|目前|当前|如今)?(?:都|还|一共)?"
    r"(?:能不能|会不会|能|会|可以|给我)?(?:帮|给)?(?:我)?"
    r"(?:"
    r"(?:有|拥有|具备|支持|提供)(?:什么|啥|哪些|哪个|哪一些|哪一种|多少)(?:功能|能力|技能|服务|用|用途)"
    r"|(?:做|干|搞)?(?:什么|啥|哪些|哪个|哪一些|哪一种|多少)(?:内容|东西|事|事情|功能|能力|技能|服务)?"
    r"|干嘛)$"
)


def _normalize_for_prejudge(message: str) -> str:
    """把客套壳和语气词剥掉，只留问题的核心。"""
    s = (message or "").strip().lower()
    for _ in range(3):
        s2 = re.sub(
            r"^(?:请帮我|麻烦你|请你|帮我|请(?!问)|那么|然后|所以|你好|您好|哈喽|请问|麻烦|嗯|诶|喂|那|我)"
            r"[，,、。.\s]*",
            "",
            s,
        )
        if s2 == s:
            break
        s = s2
    s = re.sub(r"(?<![\s?？!！。\.~～…])[\s?？!！。\.~～…]+$", "", s)
    s = re.sub(r"(?:吗|呢|啊|呀|哦|噢|(?<!干)嘛|哈|呗)$", "", s)
    return s.strip()


def judge_web_search_need(message: str) -> Tuple[bool, str]:
    """这条提问需不需要检索外部/本地资料。返回 `(要不要搜, 理由)`。"""
    raw = (message or "").strip()
    core = _normalize_for_prejudge(raw)
    if not raw:
        # 空消息交给上游处理，这里不代替它做「不该搜」的判断
        return True, ""
    if not core:
        return False, "寒暄/致谢，无需检索"
    if core in _WS_SKIP_SMALLTALK or core in _WS_SKIP_SMALLTALK_BARE:
        return False, "寒暄/致谢，无需检索"
    if core in _WS_SKIP_META_EXACT:
        return False, "问的是助手自身能力，无需检索"
    if _WS_META_QUESTION_RE.match(core):
        return False, "问的是助手自身能力，无需检索"
    return True, ""
