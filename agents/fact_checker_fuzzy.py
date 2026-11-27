"""Fact-Checker fuzzy 增强 — 在规则版基础上加语义模糊匹配。

解决原版 regex 解决不了的问题：
- "GPT-5" / "ChatGPT" 这种**别名引用** vs 已知论文集的 fuzzy 匹配
- "Vaswani et al." vs 已知作者名 fuzzy 比对
- arXiv ID 拼写错误（difflib 容错）

本质上是 **difflib.SequenceMatcher**，不是真 fuzzy embedding（避免额外依赖）。
效果：给定 known_paper_metadata，能识别"近似但不精确"的引用。

用法：
    from agents.fact_checker_fuzzy import FuzzyFactChecker
    fc = FuzzyFactChecker(known=...)
    result = fc.check(text, context)
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from agents.fact_checker import (
    ARXIV_RE,
    BRACKET_CITE_RE,
    DOI_RE,
    NUMBER_RE,
    PERCENT_RE,
    URL_RE,
    FactChecker,
    FactCheckResult,
    FactIssue,
)


# 常见别名映射（可扩展）
KNOWN_ALIASES: Dict[str, List[str]] = {
    "GPT-4": ["gpt-4", "gpt4", "gpt-4-turbo", "openai gpt4"],
    "GPT-5": ["gpt-5", "gpt5"],
    "ChatGPT": ["chatgpt", "chat-gpt", "chat gpt"],
    "BERT": ["bert", "bert-base", "bert-large"],
    "Transformer": ["transformer", "transformers", "vanilla transformer"],
    "LLM": ["llm", "large language model", "large-language-model"],
    "RLHF": ["rlhf", "reinforcement learning from human feedback"],
}


def _levenshtein_ratio(a: str, b: str) -> float:
    """SequenceMatcher.ratio() — 0-1 相似度。"""
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


@dataclass
class FuzzyMatch:
    """一条 fuzzy 命中。"""
    query: str         # 文本里的字符串
    matched_known: str  # 匹配到的 known key
    score: float        # 0-1
    kind: str          # arxiv_id / author / alias / title


class FuzzyFactChecker(FactChecker):
    """在 FactChecker 之上加 fuzzy 能力。"""

    def __init__(
        self,
        known_paper_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
        fuzzy_threshold: float = 0.80,
        check_fuzzy_alias: bool = True,
        check_fuzzy_arxiv: bool = True,
        check_fuzzy_author: bool = True,
        **kwargs,
    ):
        super().__init__(known_paper_metadata=known_paper_metadata, **kwargs)
        self.fuzzy_threshold = fuzzy_threshold
        self.check_fuzzy_alias = check_fuzzy_alias
        self.check_fuzzy_arxiv = check_fuzzy_arxiv
        self.check_fuzzy_author = check_fuzzy_author

        # 预索引 known
        self._known_arxiv_ids = list((known_paper_metadata or {}).keys())
        self._known_authors: List[Tuple[str, str]] = []  # (arxiv_id, last_name)
        for arxiv_id, meta in (known_paper_metadata or {}).items():
            for a in meta.get("authors", []) or []:
                last = a.split()[-1].lower() if a.split() else ""
                if last:
                    self._known_authors.append((arxiv_id, last))

    # ── 覆盖：check 时加 fuzzy checks ──

    def check(self, text: str, context: Optional[Dict[str, Any]] = None) -> FactCheckResult:
        # 先跑父类（拿到所有规则 issues）
        result = super().check(text=text, context=context)
        # 再加 fuzzy
        fuzzy_issues = self._check_fuzzy(text)
        result.issues.extend(fuzzy_issues)
        if fuzzy_issues:
            result.checks_run.append("fuzzy_match")
        # 重算 valid
        result.valid = not any(i.severity == "error" for i in result.issues)
        return result

    # ── fuzzy 子检查 ──

    def _check_fuzzy(self, text: str) -> List[FactIssue]:
        issues: List[FactIssue] = []
        if self.check_fuzzy_arxiv:
            issues.extend(self._check_fuzzy_arxiv(text))
        if self.check_fuzzy_author:
            issues.extend(self._check_fuzzy_author(text))
        if self.check_fuzzy_alias:
            issues.extend(self._check_fuzzy_alias(text))
        return issues

    def _check_fuzzy_arxiv(self, text: str) -> List[FactIssue]:
        """检测 arXiv ID 拼写错误。"""
        issues: List[FactIssue] = []
        if not self._known_arxiv_ids:
            return issues
        for m in ARXIV_RE.finditer(text):
            arxiv_id = m.group(1)
            if arxiv_id in [k for k in self._known_arxiv_ids]:
                continue
            # 找最近的已知 ID
            best = max(
                self._known_arxiv_ids,
                key=lambda k: _levenshtein_ratio(arxiv_id, k),
                default=None,
            )
            if best:
                score = _levenshtein_ratio(arxiv_id, best)
                if 0.70 <= score < 1.0:
                    issues.append(FactIssue(
                        type="fuzzy_arxiv_mismatch",
                        severity="warning",
                        message=f"arxiv:{arxiv_id} 与已知 {best} 相似度 {score:.2f}（可能是拼写错）",
                        span=m.span(),
                        details={"query": arxiv_id, "candidate": best, "score": round(score, 3)},
                    ))
        return issues

    def _check_fuzzy_author(self, text: str) -> List[FactIssue]:
        """检测文本中作者姓氏是否拼写接近已知作者。"""
        issues: List[FactIssue] = []
        if not self._known_authors:
            return issues
        # 抽出 (Lastname, YYYY) 模式
        author_year_re = re.compile(r"\b([A-Z][a-z]{2,15})\s*(?:et\s+al\.?)?,?\s*(\d{4})\b")
        for m in author_year_re.finditer(text):
            last_in_text = m.group(1).lower()
            best_score = 0.0
            best_match = None
            for arxiv_id, known_last in self._known_authors:
                s = _levenshtein_ratio(last_in_text, known_last)
                if s > best_score:
                    best_score = s
                    best_match = (arxiv_id, known_last)
            if best_match and 0.80 <= best_score < 1.0:
                arxiv_id, known_last = best_match
                issues.append(FactIssue(
                    type="fuzzy_author_mismatch",
                    severity="warning",
                    message=f"作者 {last_in_text!r} 与已知 {known_last!r}（{arxiv_id}）相似 {best_score:.2f}",
                    span=m.span(),
                    details={
                        "query": last_in_text,
                        "candidate": known_last,
                        "arxiv_id": arxiv_id,
                        "score": round(best_score, 3),
                    },
                ))
        return issues

    def _check_fuzzy_alias(self, text: str) -> List[FactIssue]:
        """检测已知别名引用是否合规（如 "GPT-5" 是否对应到已知论文）。"""
        issues: List[FactIssue] = []
        text_lower = text.lower()
        for canonical, aliases in KNOWN_ALIASES.items():
            for alias in aliases:
                if alias in text_lower:
                    # 找到了别名，但 known 没这个 canonical 的 paper → warning
                    if not any(
                        canonical.lower() in (m.get("title") or "").lower()
                        for m in (self.known_paper_metadata or {}).values()
                    ):
                        issues.append(FactIssue(
                            type="fuzzy_alias_unresolved",
                            severity="info",
                            message=f"别名 {alias!r}（→ {canonical}）未匹配到已知论文",
                            details={"alias": alias, "canonical": canonical},
                        ))
                    break  # 一个 canonical 只报一次
        return issues


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys
    from pathlib import Path

    ap = argparse.ArgumentParser(description="FuzzyFactChecker")
    ap.add_argument("--input", help="JSON {text, context?, known?} 文件")
    ap.add_argument("--text", help="直接传文本")
    ap.add_argument("--known", help="已知论文 metadata JSON 路径")
    ap.add_argument("--threshold", type=float, default=0.80)
    args = ap.parse_args()

    if args.input:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        text = data.get("text", "")
        context = data.get("context")
        known = data.get("known")
    elif args.text:
        text = args.text
        context = None
        known = None
    else:
        data = json.loads(sys.stdin.read())
        text = data.get("text", "")
        context = data.get("context")
        known = data.get("known")

    if not known and args.known and Path(args.known).exists():
        known = json.loads(Path(args.known).read_text(encoding="utf-8"))

    fc = FuzzyFactChecker(
        known_paper_metadata=known,
        fuzzy_threshold=args.threshold,
    )
    result = fc.check(text=text, context=context)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()