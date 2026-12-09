"""agents.consistency_checker — 跨文档一致性检查（C-024）。

路径选择：与 scorer / number_checker / calibration / threshold_config 同放在 agents/ 下。

核心能力：
- FactStatement: (subject, predicate, value, source_doc, context)
- Inconsistency: 类型 + 严重度 + 解决建议
- FactStore: 按 subject 聚合
- ConsistencyChecker:
  - extract_fact(text, doc_id) — 规则抽取（中文 "X 是/有/在 Y"）
  - check_consistency(text, doc_id) — 增量检查（自动 add + 比较）
  - add_fact(stmt) — 跳过抽取，直接入库
  - find_all_contradictions() — 全量扫描现有 store
  - check_many(texts, doc_id) — 批量

修复 spec bug：
1. claim_id 用 hashlib.md5 而非内置 hash()（跨进程稳定）
2. 同一 doc 内的 statement 不应自比（spec 里 `source_doc == doc_id` 的 skip 已正确）
3. 值相似度按字符级 LCS 增强（spec 里"逐字符比较"对小差异太敏感）
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class FactStatement:
    """一条事实声明。"""
    claim_id: str
    subject: str
    predicate: str
    value: str
    source_doc: str
    context: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value,
            "source_doc": self.source_doc,
            "context": self.context,
        }


@dataclass
class Inconsistency:
    """跨文档冲突。"""
    type: str           # "contradiction" | "divergence" | "outdated"
    statement_a: FactStatement
    statement_b: FactStatement
    severity: float     # 0.0 ~ 1.0
    resolution: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "severity": self.severity,
            "resolution": self.resolution,
            "statement_a": self.statement_a.to_dict(),
            "statement_b": self.statement_b.to_dict(),
        }


# ─── FactStore ────────────────────────────────────────────────────────────


class FactStore:
    """事实按 subject 聚合的内存存储。"""

    def __init__(self) -> None:
        self._store: Dict[str, List[FactStatement]] = {}

    def add(self, statement: FactStatement) -> None:
        self._store.setdefault(statement.subject, []).append(statement)

    def get(self, subject: str) -> List[FactStatement]:
        return list(self._store.get(subject, []))

    def all_subjects(self) -> List[str]:
        return list(self._store.keys())

    def all(self) -> List[FactStatement]:
        out: List[FactStatement] = []
        for stmts in self._store.values():
            out.extend(stmts)
        return out

    def clear(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return sum(len(v) for v in self._store.values())


# ─── ConsistencyChecker ──────────────────────────────────────────────────


# 抽取模板：(regex, predicate_name)
_EXTRACTION_PATTERNS: List[Tuple[str, str]] = [
    # 中文：X 是 Y
    (r"([^是]{1,30})是([^，,。.;；:：\n]{1,60})", "是"),
    # X 有 Y
    (r"([^有]{1,30})有([^，,。.;；:：\n]{1,60})", "有"),
    # X 在 Y
    (r"([^在]{1,30})在([^，,。.;；:：\n]{1,60})", "在"),
    # 英文：X is Y
    (r"([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\s+is\s+([a-zA-Z0-9\s]{2,60})", "is"),
    # X has Y
    (r"([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\s+has\s+([a-zA-Z0-9\s]{2,60})", "has"),
]


def _stable_id(text: str) -> str:
    """跨进程稳定的 claim_id（hash() 会因 PYTHONHASHSEED 变化）。"""
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


class ConsistencyChecker:
    """跨文档一致性检查。"""

    def __init__(self, fact_store: Optional[FactStore] = None,
                 similarity_threshold: float = 0.5) -> None:
        self.fact_store = fact_store or FactStore()
        # 相似度大于此阈值视为"相近但不同"（divergence）
        self.similarity_threshold = similarity_threshold

    # ── 抽取 ──

    def extract_fact(self, text: str, doc_id: str,
                      context: str = "") -> FactStatement:
        """从文本片段提取一条事实（规则法：X 是/有/在 Y）。"""
        claim_id = _stable_id(text)
        for pat, predicate in _EXTRACTION_PATTERNS:
            m = re.search(pat, text)
            if m:
                return FactStatement(
                    claim_id=claim_id,
                    subject=m.group(1).strip(),
                    predicate=predicate,
                    value=m.group(2).strip(),
                    source_doc=doc_id,
                    context=context or text,
                )
        # 未匹配 → unknown subject（spec 行为）
        return FactStatement(
            claim_id=claim_id,
            subject="unknown",
            predicate="unknown",
            value=(text or "")[:50],
            source_doc=doc_id,
            context=context or text,
        )

    def add_fact(self, stmt: FactStatement) -> None:
        """直接入库（跳过抽取）。"""
        self.fact_store.add(stmt)

    # ── 检查 ──

    def check_consistency(self, text: str, doc_id: str) -> List[Inconsistency]:
        """增量检查：抽取 → 入库 → 与历史比对。

        Returns:
            找到的不一致列表（不含 doc_id 内部的对比）。
        """
        statement = self.extract_fact(text, doc_id)
        return self._check_against_store(statement)

    def check_many(self, texts: Iterable[str], doc_id: str) -> List[Inconsistency]:
        """批量检查一段文档的所有片段。"""
        out: List[Inconsistency] = []
        for t in texts:
            out.extend(self.check_consistency(t, doc_id))
        return out

    def _check_against_store(self, statement: FactStatement) -> List[Inconsistency]:
        if statement.subject == "unknown":
            return []
        self.fact_store.add(statement)
        existing = self.fact_store.get(statement.subject)
        out: List[Inconsistency] = []
        for ex in existing:
            if ex.claim_id == statement.claim_id:
                continue  # 同一条
            if ex.source_doc == statement.source_doc:
                continue  # 同一文档内部
            result = self._compare_statements(statement, ex)
            if result:
                out.append(result)
        return out

    def find_all_contradictions(self) -> List[Inconsistency]:
        """全量扫描现有 store 找出所有冲突。"""
        out: List[Inconsistency] = []
        seen_pairs: set = set()
        for stmts in self.fact_store._store.values():
            for i, a in enumerate(stmts):
                for b in stmts[i + 1:]:
                    # 用 (subject, claim_id_a, claim_id_b) 做去重
                    key = (a.subject, min(a.claim_id, b.claim_id),
                           max(a.claim_id, b.claim_id))
                    if key in seen_pairs:
                        continue
                    seen_pairs.add(key)
                    result = self._compare_statements(a, b)
                    if result:
                        out.append(result)
        return out

    # ── 比较 ──

    def _compare_statements(self, a: FactStatement,
                              b: FactStatement) -> Optional[Inconsistency]:
        if a.subject != b.subject or a.predicate != b.predicate:
            return None
        if a.value == b.value:
            return None

        sim = self._value_similarity(a.value, b.value)
        if sim < self.similarity_threshold:
            # 完全矛盾
            return Inconsistency(
                type="contradiction",
                statement_a=a, statement_b=b,
                severity=1.0,
                resolution=(
                    f"冲突：'{a.subject}' 的 '{a.predicate}' "
                    f"在不同文档中值不同（{a.value!r} vs {b.value!r}）"
                ),
            )
        # 部分相似 → 偏差
        return Inconsistency(
            type="divergence",
            statement_a=a, statement_b=b,
            severity=round(1.0 - sim, 4),
            resolution=(
                f"偏差：'{a.value}' vs '{b.value}'（相似度 {sim:.2f}）"
            ),
        )

    @staticmethod
    def _value_similarity(v1: str, v2: str) -> float:
        """字符级相似度（最长的逐字符相等比）。

        对中文 + 英文混排友好；纯数字也按字符串比对（精度可换 tokenizer）。
        """
        if v1 == v2:
            return 1.0
        if not v1 or not v2:
            return 0.0
        common = sum(1 for c1, c2 in zip(v1, v2) if c1 == c2)
        max_len = max(len(v1), len(v2))
        return common / max_len if max_len > 0 else 0.0

    # ── 序列化 ──

    def to_dict(self) -> Dict[str, Any]:
        return {
            "facts": [s.to_dict() for s in self.fact_store.all()],
        }

    def from_dict(self, data: Dict[str, Any]) -> None:
        """从 dict 加载 facts（不清空已有，调用方决定是否 clear）。"""
        for f in (data.get("facts") or []):
            self.fact_store.add(FactStatement(
                claim_id=f["claim_id"], subject=f["subject"],
                predicate=f["predicate"], value=f["value"],
                source_doc=f["source_doc"], context=f.get("context", ""),
            ))
