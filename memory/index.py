"""memory.index — Long-term 倒排索引 + TF-IDF 检索。

C-004-1 的核心：
- InvertedIndex：term → {doc_id} 与 doc_id → {term} 双向索引
- TF（词频）用 multiset 记录，否则 set 去重后 tf 永远 ≤1
- IDF：log(N / df + 1)（+1 避免 log(1)=0 边界）
- 序列化：to_dict / from_dict（重启后能重建索引）

修复 spec 中的两个潜在 bug：
1. @dataclass 直接给 defaultdict 默认值 → 多实例共享同一字典
   → 用 field(default_factory=...)
2. TF 从 set 里数 = 1（set 已去重）→ 改用 dict 统计词频
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


def _default_term_dict() -> "defaultdict[str, Set[int]]":
    return defaultdict(set)


def _default_doc_terms() -> "defaultdict[int, Set[str]]":
    return defaultdict(set)


def _default_doc_tf() -> "defaultdict[int, Dict[str, int]]":
    return defaultdict(dict)


@dataclass
class InvertedIndex:
    """倒排索引：TF-IDF 评分。"""
    term_to_docids: "defaultdict[str, Set[int]]" = field(default_factory=_default_term_dict)
    docid_to_terms: "defaultdict[int, Set[str]]" = field(default_factory=_default_doc_terms)
    docid_to_tf: "defaultdict[int, Dict[str, int]]" = field(default_factory=_default_doc_tf)
    doc_count: int = 0
    # 正则预编译：\w+ 对中文不友好；保留 ASCII + 长度 ≥ 1 的中文字符序列
    _TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[一-鿿]+")

    # ── 增删改 ──

    def add_document(self, doc_id: int, text: str) -> None:
        """添加文档到索引；doc_id 必须唯一。"""
        tokens = self._tokenize(text)
        if not tokens:
            # 空文档也要登记 terms（空集合）以便 remove 时能找到
            self.docid_to_terms[doc_id] = set()
            self.docid_to_tf[doc_id] = {}
        else:
            self.docid_to_terms[doc_id] = set(tokens)
            tf: Dict[str, int] = {}
            for t in tokens:
                tf[t] = tf.get(t, 0) + 1
            self.docid_to_tf[doc_id] = tf
            for term in self.docid_to_terms[doc_id]:
                self.term_to_docids[term].add(doc_id)
        self.doc_count = max(self.doc_count, doc_id + 1)

    def remove_document(self, doc_id: int) -> None:
        """从索引中移除文档。"""
        if doc_id not in self.docid_to_terms:
            return
        terms = self.docid_to_terms.pop(doc_id)
        self.docid_to_tf.pop(doc_id, None)
        for term in terms:
            bucket = self.term_to_docids.get(term)
            if bucket is not None:
                bucket.discard(doc_id)
                if not bucket:
                    # 空 bucket 删掉，避免术语表无限增长
                    self.term_to_docids.pop(term, None)

    def clear(self) -> None:
        """清空索引。"""
        self.term_to_docids.clear()
        self.docid_to_terms.clear()
        self.docid_to_tf.clear()
        self.doc_count = 0

    # ── 检索 ──

    def search(self, query: str, top_k: int = 10) -> List[Tuple[int, float]]:
        """搜索并返回 top-k (doc_id, score)，按分数降序。

        评分：sum(term_tf_in_doc * idf(term))，idf = log(N/df + 1)。
        """
        query_terms = self._tokenize(query)
        if not query_terms:
            return []
        if self.doc_count == 0:
            return []

        scores: Dict[int, float] = defaultdict(float)
        for term in query_terms:
            if term not in self.term_to_docids:
                continue
            df = len(self.term_to_docids[term])
            idf = math.log(self.doc_count / df + 1)
            for doc_id in self.term_to_docids[term]:
                tf = self.docid_to_tf.get(doc_id, {}).get(term, 0)
                scores[doc_id] += tf * idf

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return ranked[:max(0, int(top_k))]

    def get_document_terms(self, doc_id: int) -> Set[str]:
        """获取某文档的词项集合；空集表示空文档或不存在。"""
        return set(self.docid_to_terms.get(doc_id, set()))

    def get_document_tf(self, doc_id: int) -> Dict[str, int]:
        """获取某文档的词频映射（test/调试用）。"""
        return dict(self.docid_to_tf.get(doc_id, {}))

    def doc_count_containing(self, term: str) -> int:
        """含某 term 的文档数（df）。"""
        return len(self.term_to_docids.get(term, set()))

    # ── 分词 ──

    def _tokenize(self, text: str) -> List[str]:
        """英文按 \\w+；中文按连续汉字为一个 token。"""
        if not text:
            return []
        return self._TOKEN_RE.findall(text.lower())

    # ── 序列化 ──

    def to_dict(self) -> Dict[str, Any]:
        return {
            "term_to_docids": {k: sorted(v) for k, v in self.term_to_docids.items()},
            "docid_to_terms": {k: sorted(v) for k, v in self.docid_to_terms.items()},
            "docid_to_tf": {k: v for k, v in self.docid_to_tf.items()},
            "doc_count": self.doc_count,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "InvertedIndex":
        idx = cls()
        for term, ids in (data.get("term_to_docids") or {}).items():
            idx.term_to_docids[term] = set(ids)
        for doc_id, terms in (data.get("docid_to_terms") or {}).items():
            idx.docid_to_terms[int(doc_id)] = set(terms)
        for doc_id, tf in (data.get("docid_to_tf") or {}).items():
            idx.docid_to_tf[int(doc_id)] = dict(tf)
        idx.doc_count = int(data.get("doc_count") or 0)
        return idx