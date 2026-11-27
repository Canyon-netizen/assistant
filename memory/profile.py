"""memory.profile — 用户画像 + 事实抽取。

C-005-1 的核心：
- UserProfile：dataclass 持有画像快照（词频/活跃时段/平均长度）
- ProfileExtractor：从对话历史统计画像
- FactExtractor：用预编译正则抽取显式陈述的身份事实
  （"我叫 X" / "我是 X 方向" / "我在 X 工作"）

两层互补：
- ProfileExtractor 统计 → 反映习惯/偏好
- FactExtractor 规则 → 精准捕获身份字段，可直接入 long_term
"""
from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ─── UserProfile ─────────────────────────────────────────────────────────────


@dataclass
class UserProfile:
    """用户画像快照。

    字段语义：
        preferences: 任意 key-value 偏好（update_profile 可修改）
        frequent_terms: 用户消息中的高频词（去停用词）
        interaction_count: 累计用户消息条数
        avg_response_length: 用户消息平均字符长度
        active_hours: 用户活跃的小时段（0-23）列表
        topics: 主题计数（业务层通过 update_profile 注入）
    """
    user_id: str
    preferences: Dict[str, Any] = field(default_factory=dict)
    frequent_terms: Counter = field(default_factory=Counter)
    interaction_count: int = 0
    avg_response_length: float = 0.0
    active_hours: List[int] = field(default_factory=list)
    topics: Counter = field(default_factory=Counter)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "preferences": dict(self.preferences),
            "frequent_terms": dict(self.frequent_terms.most_common()),
            "interaction_count": self.interaction_count,
            "avg_response_length": self.avg_response_length,
            "active_hours": list(self.active_hours),
            "topics": dict(self.topics),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


# ─── ProfileExtractor（统计型） ──────────────────────────────────────────────


# 英文停用词 + 几个无意义中文单字
_DEFAULT_STOP_WORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "must", "shall", "can", "this", "that",
    "的", "了", "是", "我", "你", "他", "她", "它", "们", "在", "有",
})

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[一-鿿]+")


class ProfileExtractor:
    """从对话历史统计用户画像。"""

    def __init__(self, stop_words: Optional[frozenset] = None) -> None:
        self.stop_words = stop_words if stop_words is not None else _DEFAULT_STOP_WORDS

    def extract_from_conversations(
        self,
        conversations: List[Dict[str, Any]],
    ) -> UserProfile:
        """从会话列表构造画像。

        Args:
            conversations: [{"user_id": "u1", "messages": [...]}, ...]
                每条 message: {"role": "user"|"assistant", "content": "...", "timestamp": ...}
        """
        user_id = self._extract_user_id(conversations)
        profile = UserProfile(user_id=user_id)

        all_messages: List[Dict[str, Any]] = []
        for conv in conversations:
            all_messages.extend(conv.get("messages") or [])

        # 累计平均长度（增量均值公式）
        n = 0
        total_len = 0.0
        for msg in all_messages:
            if msg.get("role") != "user":
                continue
            text = str(msg.get("content") or "")
            n += 1
            total_len += len(text)
            for term in self._tokenize(text):
                profile.frequent_terms[term] += 1
            ts = msg.get("timestamp")
            if ts is not None:
                try:
                    profile.active_hours.append(time.localtime(float(ts)).tm_hour)
                except (TypeError, ValueError, OSError):
                    pass

        profile.interaction_count = n
        if n > 0:
            profile.avg_response_length = total_len / n
        return profile

    def _tokenize(self, text: str) -> List[str]:
        """英文 \\w+；中文连续汉字为一个 token；去停用词 + 短词（len ≤ 2）。"""
        if not text:
            return []
        tokens = _TOKEN_RE.findall(text.lower())
        return [t for t in tokens if t not in self.stop_words and len(t) > 2]

    @staticmethod
    def _extract_user_id(conversations: List[Dict[str, Any]]) -> str:
        if conversations and "user_id" in conversations[0]:
            return str(conversations[0]["user_id"])
        return "default"

    def update_profile(
        self,
        profile: UserProfile,
        new_data: Dict[str, Any],
    ) -> UserProfile:
        """增量更新画像：preferences/term/topic 三类入参。"""
        profile.updated_at = time.time()
        if "preferences" in new_data:
            profile.preferences.update(new_data["preferences"])
        if "term" in new_data:
            term = str(new_data["term"]).lower()
            if term and term not in self.stop_words:
                profile.frequent_terms[term] += 1
        if "topic" in new_data:
            profile.topics[str(new_data["topic"])] += 1
        return profile


# ─── FactExtractor（规则型） ─────────────────────────────────────────────────


# 抽取模板：(field_name, compiled_regex)
# value 端用非贪婪匹配到下一个标点（半角 + 全角）/空白/换行/结尾
_VALUE_TAIL = r"[^\s,。.;；:：,，\n]{1,40}"

# 字段名 -> 正则模式：捕获组 1 即抽取出的值
_FACT_PATTERNS: List[Tuple[str, re.Pattern]] = [
    # 中文：name（多种说法 OR）
    ("name", re.compile(
        r"(?:"
        r"我[叫](?:是|为)?\s*"               # 我叫 / 我叫是
        r"|我的名字(?:是|为)?\s*"              # 我的名字 / 我的名字是
        r"|本人[的]?[叫名字](?:是|为)?\s*"     # 本人叫 / 本人名字 / 本人的名字是
        r")([^\s,。.;；:：,，\n]{1,20})",
        re.UNICODE,
    )),
    # 中文：research_field（"我做的是 X 研究" / "研究方向是 X" / "X 方向"）
    ("research_field", re.compile(r"(?:我(?:做)?的?是|研究方向是|方向是)"
                                    r"\s*([^\s,。.;；:：,，\n]{1,30})"
                                    r"(?:方向|领域|研究|相关)?", re.UNICODE)),
    # 中文：affiliation（"我在 X 工作/学习/读博"）
    ("affiliation", re.compile(r"我[在]([一-龥A-Za-z\s]{1,30})(?:工作|学习|读博|读研|读书)",
                                  re.UNICODE)),
    # 英文：My name is X / I'm X
    ("name", re.compile(r"(?:my name is|i(?:'m| am))\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)",
                          re.IGNORECASE)),
    # 英文：I work at / I study at
    ("affiliation", re.compile(r"i\s+(?:work|study|am)\s+at\s+([A-Z][\w\s&.,]{2,40})",
                                 re.IGNORECASE)),
    # 英文：research field
    ("research_field", re.compile(r"(?:my (?:research|field|area)(?:\s+is)?)\s+"
                                    r"([A-Za-z\s]{3,40})", re.IGNORECASE)),
]

# 单独的、更严格的 affiliation 抽取（防止上面的捕获过大）
_AFFILIATION_CN_RE = re.compile(
    r"我[在]([一-龥]{1,15})(?:工作|学习|读博|读研|读书)",
    re.UNICODE,
)


@dataclass
class ExtractedFact:
    """抽取出的单条事实。"""
    field: str
    value: str
    source: str
    confidence: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {"field": self.field, "value": self.value,
                "source": self.source, "confidence": self.confidence}


class FactExtractor:
    """用预编译正则从单条文本抽取显式陈述的事实。

    用法：
        ex = FactExtractor()
        facts = ex.extract("我叫 Alice，在 MIT 读博，研究方向是 RLHF")
        # → [name=Alice, affiliation=MIT, research_field=RLHF]
    """

    def __init__(self, patterns: Optional[List[Tuple[str, re.Pattern]]] = None) -> None:
        self.patterns = patterns if patterns is not None else list(_FACT_PATTERNS)
        self._affiliation_cn = _AFFILIATION_CN_RE

    def extract(self, text: str, source: str = "") -> List[ExtractedFact]:
        """从单条文本抽取事实列表；去重 field（首次命中胜出）。"""
        if not text:
            return []
        text = str(text)
        out: List[ExtractedFact] = []
        seen: Dict[str, bool] = {}

        # 先跑专门的 affiliation 中文规则（更严格）
        m = self._affiliation_cn.search(text)
        if m:
            value = m.group(1).strip()
            if value and "affiliation" not in seen:
                out.append(ExtractedFact("affiliation", value, source, 0.9))
                seen["affiliation"] = True

        for field_name, pattern in self.patterns:
            if field_name in seen:
                continue
            m = pattern.search(text)
            if not m:
                continue
            value = m.group(1).strip()
            if not value:
                continue
            # 置信度：中文显式陈述 > 英文缩写
            confidence = 0.9 if "[一-龥]" in pattern.pattern else 0.7
            out.append(ExtractedFact(field_name, value, source, confidence))
            seen[field_name] = True
        return out

    def extract_many(self, texts: List[str]) -> List[ExtractedFact]:
        """从多条文本抽取；同一字段取首次出现。"""
        out: List[ExtractedFact] = []
        seen: Dict[str, bool] = {}
        for i, text in enumerate(texts):
            for f in self.extract(text, source=f"text#{i}"):
                if f.field in seen:
                    continue
                out.append(f)
                seen[f.field] = True
        return out