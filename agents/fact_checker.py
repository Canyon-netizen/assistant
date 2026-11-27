"""Fact-Checker — 检查 text 中的引用格式 + 数字一致性 + URL 格式。

设计要点：
- 纯规则实现，无需 LLM
- 用正则识别 arxiv:xxxx / [1] / (Author, YYYY) 等引用模式
- 检查数字一致性：摘要中的数字 vs 正文里的数字
- 输出 issue 列表，按 severity 分级

可检测的 issue 类型：
- citation_format: 引用格式不规范
- citation_unresolved: 引用未在参考文献中解析到
- number_inconsistency: 数字在不同位置不一致
- url_malformed: URL 格式不对
- author_mismatch: 作者不一致
- date_mismatch: 日期不一致

C3 委派（可选）：
- citation_graph: CitationGraph 实例，可查询引用溯源
- hallucination_detector: HallucinationDetector 实例，可检测幻觉
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

# C3 模块延迟导入，避免循环依赖
if TYPE_CHECKING:
    from agents.citation_graph import CitationGraph
    from agents.hallucination_detector import HallucinationDetector


# ────────────────────────── Types ──────────────────────────

@dataclass
class FactIssue:
    type: str  # citation_format / number_inconsistency / url_malformed / ...
    severity: str  # error / warning / info
    message: str
    location: Optional[str] = None  # 文本中的位置（如 "line 12"）
    span: Optional[tuple] = None  # (start, end) 字符位置
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class FactCheckResult:
    text: str
    issues: List[FactIssue]
    checks_run: List[str]
    valid: bool

    def errors(self) -> List[FactIssue]:
        return [i for i in self.issues if i.severity == "error"]

    def warnings(self) -> List[FactIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid,
            "checks_run": self.checks_run,
            "issues": [
                {
                    "type": i.type,
                    "severity": i.severity,
                    "message": i.message,
                    "location": i.location,
                    "span": i.span,
                    "details": i.details,
                } for i in self.issues
            ],
            "stats": {
                # ⚠ total 是**发现的问题数**，不是「被检查的项目数」。
                # 它恒等于 errors + warnings —— 正因为如此，它和另外两个
                # 字段完全冗余，很容易被误读成「一共检查了 N 项」。
                #
                # 2026-10-01 实踩：拿 total == 0 当「什么都没检查」的判据，
                # 结果把每一段干净文本都误判成没核查 —— 判据和事实相反。
                # issues_found 是同一个值的无歧义别名；total 保留是为了
                # 不动现有消费者（模板、前端、测试都读它）。
                "total": len(self.issues),
                "issues_found": len(self.issues),
                "errors": len(self.errors()),
                "warnings": len(self.warnings()),
            },
        }


# ────────────────────────── Patterns ──────────────────────────

ARXIV_RE = re.compile(r"arxiv(?:\.org)?[/:](\d{4}\.\d{4,5}(v\d+)?)", re.IGNORECASE)
DOI_RE = re.compile(r"\bdoi[:\s]+(10\.\d{4,9}/[^\s]+)", re.IGNORECASE)
BRACKET_CITE_RE = re.compile(r"\[(\d+)\]")  # [1] [2]
AUTHOR_YEAR_RE = re.compile(r"\(([A-Z][a-z]+(?:\s+(?:et\s+al\.?|and\s+[A-Z][a-z]+))?),\s*(\d{4}[a-z]?)\)")
URL_RE = re.compile(r"https?://[^\s)\]]+", re.IGNORECASE)
PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
NUMBER_RE = re.compile(r"\b(\d+(?:\.\d+)?)\b")


# ────────────────────────── FactChecker ──────────────────────────

class FactChecker:
    """对 text 跑一组规则检查。"""

    def __init__(
        self,
        check_citations: bool = True,
        check_numbers: bool = True,
        check_urls: bool = True,
        check_metadata_consistency: bool = True,
        known_paper_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
        # C3 高级模块（可选）
        citation_graph: Optional["CitationGraph"] = None,
        hallucination_detector: Optional["HallucinationDetector"] = None,
    ):
        self.check_citations = check_citations
        self.check_numbers = check_numbers
        self.check_urls = check_urls
        self.check_meta = check_metadata_consistency
        # known_paper_metadata: {arxiv_id: {title, authors, date, ...}}
        self.known = known_paper_metadata or {}
        # C3 模块
        self.citation_graph = citation_graph
        self.hallucination_detector = hallucination_detector

    def check(self, text: str, context: Optional[Dict[str, Any]] = None) -> FactCheckResult:
        """跑所有启用的检查，返回 FactCheckResult。"""
        issues: List[FactIssue] = []
        checks_run: List[str] = []

        if self.check_citations:
            checks_run.append("citations")
            issues.extend(self._check_citations(text))

        if self.check_urls:
            checks_run.append("urls")
            issues.extend(self._check_urls(text))

        if self.check_numbers and context:
            checks_run.append("numbers")
            issues.extend(self._check_numbers(text, context))

        if self.check_meta and context:
            checks_run.append("metadata_consistency")
            issues.extend(self._check_metadata_consistency(text, context))

        # C3 模块：引用图查询
        if self.citation_graph:
            checks_run.append("citation_graph")
            issues.extend(self._check_citation_graph(text))

        # C3 模块：幻觉检测
        if self.hallucination_detector:
            checks_run.append("hallucination_detection")
            issues.extend(self._check_hallucination(text))

        valid = not any(i.severity == "error" for i in issues)
        return FactCheckResult(text=text, issues=issues, checks_run=checks_run, valid=valid)

    def check_with_c3(self, text: str) -> FactCheckResult:
        """只走 C3 模块的快速检查路径（跳过正则规则）。

        适用于已有其他规则检查，只需 C3 高级能力时。
        """
        issues: List[FactIssue] = []
        checks_run: List[str] = []

        # C3 模块：引用图查询
        if self.citation_graph:
            checks_run.append("citation_graph")
            issues.extend(self._check_citation_graph(text))

        # C3 模块：幻觉检测
        if self.hallucination_detector:
            checks_run.append("hallucination_detection")
            issues.extend(self._check_hallucination(text))

        # 如果没有 C3 模块，返回空结果
        if not checks_run:
            return FactCheckResult(text=text, issues=[], checks_run=[], valid=True)

        valid = not any(i.severity == "error" for i in issues)
        return FactCheckResult(text=text, issues=issues, checks_run=checks_run, valid=valid)

    # ──── C3 委派检查 ────

    def _check_citation_graph(self, text: str) -> List[FactIssue]:
        """使用 CitationGraph 检查引用溯源。"""
        issues: List[FactIssue] = []
        if not self.citation_graph:
            return issues

        # 提取文本中的 arxiv ID 和 DOI
        for m in ARXIV_RE.finditer(text):
            arxiv_id = m.group(1)
            # 检查节点是否存在于图中
            if arxiv_id not in self.citation_graph.nodes:
                # 图中找不到该论文
                issues.append(FactIssue(
                    type="citation_unresolved",
                    severity="warning",
                    message=f"arxiv:{arxiv_id} 在引用图中未找到",
                    span=m.span(),
                    details={"arxiv_id": arxiv_id},
                ))
            else:
                # 节点存在，获取其上游溯源
                provenance = self.citation_graph.get_provenance(arxiv_id)
                # 检查是否有足够的来源支撑
                sources = [n for n in provenance if n.node_type == "source"]
                if not sources:
                    issues.append(FactIssue(
                        type="citation_unresolved",
                        severity="warning",
                        message=f"arxiv:{arxiv_id} 缺少来源支撑",
                        span=m.span(),
                        details={"arxiv_id": arxiv_id, "provenance_count": len(provenance)},
                    ))

        # 检查 DOI
        for m in DOI_RE.finditer(text):
            doi = m.group(1)
            # 检查节点是否存在于图中
            if doi not in self.citation_graph.nodes:
                issues.append(FactIssue(
                    type="citation_unresolved",
                    severity="warning",
                    message=f"DOI:{doi} 在引用图中未找到",
                    span=m.span(),
                    details={"doi": doi},
                ))

        return issues

    def _check_hallucination(self, text: str) -> List[FactIssue]:
        """使用 HallucinationDetector 检测幻觉。"""
        issues: List[FactIssue] = []
        if not self.hallucination_detector:
            return issues

        report = self.hallucination_detector.detect(text)

        # 将幻觉告警转换为 FactIssue
        for alert in report.alerts:
            severity_map = {
                "unsourced": "warning",
                "overconfident": "warning",
                "self_contradict": "error",
                "unverifiable": "info",
                "vague": "info",
            }
            issues.append(FactIssue(
                type=f"hallucination_{alert.alert_type}",
                severity=severity_map.get(alert.alert_type, "warning"),
                message=f"[幻觉检测] {alert.reason}",
                details=alert.to_dict(),
            ))

        return issues

    # ──── 子检查 ────

    def _check_citations(self, text: str) -> List[FactIssue]:
        """检查引用格式。"""
        issues: List[FactIssue] = []

        # arxiv: 引用必须有合法 ID 格式
        for m in ARXIV_RE.finditer(text):
            arxiv_id = m.group(1)
            if self.known:
                meta = self.known.get(arxiv_id)
                if meta is None:
                    issues.append(FactIssue(
                        type="citation_unresolved",
                        severity="warning",
                        message=f"arxiv:{arxiv_id} 未在已知论文集中",
                        span=m.span(),
                        details={"arxiv_id": arxiv_id},
                    ))

        # [N] 引用必须 ≤ 50（粗略检查参考文献数量）
        max_cite = 0
        for m in BRACKET_CITE_RE.finditer(text):
            n = int(m.group(1))
            max_cite = max(max_cite, n)
        if max_cite > 50:
            issues.append(FactIssue(
                type="citation_format",
                severity="warning",
                message=f"[N] 引用编号过大: {max_cite}，参考文献缺失或格式错",
                details={"max_bracket_citation": max_cite},
            ))

        # DOI 格式
        for m in DOI_RE.finditer(text):
            doi = m.group(1)
            # DOI 必须以 / 结尾的合法字符
            if not re.match(r"^10\.\d{4,9}/[\w./:()<>;\-]+$", doi):
                issues.append(FactIssue(
                    type="citation_format",
                    severity="warning",
                    message=f"DOI 格式不规范: {doi}",
                    span=m.span(),
                    details={"doi": doi},
                ))
        return issues

    def _check_urls(self, text: str) -> List[FactIssue]:
        """检查 URL 格式。"""
        issues: List[FactIssue] = []
        for m in URL_RE.finditer(text):
            url = m.group(0)
            # URL 末尾不能有标点错误（, ; . 等）
            last = url[-1]
            if last in ".,;:" and not url.endswith(("...", "://")):
                issues.append(FactIssue(
                    type="url_malformed",
                    severity="warning",
                    message=f"URL 末尾有可疑标点: {url[-10:]}",
                    span=m.span(),
                    details={"url": url},
                ))
            # 必须有 .
            if "." not in url[8:]:  # 跳过 https://
                issues.append(FactIssue(
                    type="url_malformed",
                    severity="error",
                    message=f"URL 缺少 domain: {url}",
                    span=m.span(),
                    details={"url": url},
                ))
        return issues

    def _check_numbers(self, text: str, context: Dict[str, Any]) -> List[FactIssue]:
        """检查数字一致性：context.abstract_numbers vs text.numbers。"""
        issues: List[FactIssue] = []
        abstract_nums = context.get("abstract_numbers") or set()
        text_nums = {m.group(1) for m in NUMBER_RE.finditer(text)}
        if not abstract_nums:
            return issues
        # 找出只在 text 里出现但 abstract 没有的"未声明数字"
        # 注意：这只标记 warning，因为 body 完全可以有 abstract 没的数字
        declared = abstract_nums & text_nums
        undeclared = text_nums - abstract_nums
        # 跳过常见小数（年份、token 数、百分比之外的）
        # 这里只标记 > 100 的数字差异
        suspicious = {n for n in undeclared if float(n) > 100 and float(n) not in declared}
        if suspicious:
            issues.append(FactIssue(
                type="number_inconsistency",
                severity="warning",
                message=f"正文出现未在摘要声明的大数字: {sorted(suspicious)[:10]}",
                details={"suspicious_numbers": sorted(suspicious)[:20]},
            ))
        return issues

    def _check_metadata_consistency(self, text: str, context: Dict[str, Any]) -> List[FactIssue]:
        """检查作者/日期一致性：context.paper_authors vs text 中提到的作者。"""
        issues: List[FactIssue] = []
        paper_authors = context.get("paper_authors") or []
        paper_date = context.get("paper_date")
        if not paper_authors:
            return issues
        # 把 first author 最后一个姓抽出来
        first_author_last = paper_authors[0].split()[-1] if paper_authors else None
        if first_author_last and first_author_last not in text:
            issues.append(FactIssue(
                type="author_mismatch",
                severity="info",
                message=f"第一作者姓氏 {first_author_last} 未在 text 中出现（可能不是引用文）",
            ))
        if paper_date and str(paper_date)[:4] not in text:
            issues.append(FactIssue(
                type="date_mismatch",
                severity="info",
                message=f"论文年份 {str(paper_date)[:4]} 未在 text 中提及",
            ))
        return issues


@dataclass
class SourceReviewResult:
    """已验证引句出处的模型建议；不提供总通过状态或置信度。"""
    entries: List[Dict[str, Any]]
    model_reviewed: int = 0
    reason: str = ""
    prompt_version: str = ""
    prompt_digest: str = ""
    prompt_id: str = ""


class SourceClaimReviewer:
    """逐句支持关系核查。候选句及编号由调用方从已保存回复中提取。"""

    @staticmethod
    def _parse(text):
        import json
        if not isinstance(text, str) or len(text) > 100_000:
            raise ValueError("核查输出无法判读")
        value = text.strip()
        if value.startswith("```json\n") and value.endswith("\n```"):
            value = value[8:-4]
        def unique(pairs):
            obj = {}
            for key, val in pairs:
                if key in obj:
                    raise ValueError("核查输出字段重复")
                obj[key] = val
            return obj
        data = json.loads(value, object_pairs_hook=unique,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("核查输出缺少逐句结果")
        return data["items"]

    def review_single(self, claim, sources, client=None):
        """手动单句入口，只发送所引原片段目录；整句/分项仍由守卫验证。"""
        from core.evidence_catalog import build_catalog
        selected = {n: sources[n] for n in claim["citations"] if n in sources}
        if claim.get("reason") or client is None:
            return self.review([claim], selected, client)
        catalog = build_catalog(selected, claim["citations"])
        return self.review([claim], selected, client, _catalog=catalog)

    def review_single_indexed(self, claim, sources, client=None):
        """保存提示触发的单句：模型回分段编号，原字由可信清单重建。"""
        from core.evidence_catalog import build_catalog
        from core.claim_units import build_units
        selected = {n: sources[n] for n in claim["citations"] if n in sources}
        if claim.get("reason") or client is None:
            return self.review([claim], selected, client)
        try:
            units = build_units(claim["text"])
        except ValueError:
            return self.review([dict(claim, reason="原句超出可信分段预算，未调用模型")], selected, None)
        return self.review([claim], selected, client,
                           _catalog=build_catalog(selected, claim["citations"]), _units=units)

    def review(self, claims, sources, client=None, *, _catalog=None, _units=None):
        """sources 是本次实际发送片段，绝不拿未发送的完整原文替模型作证。"""
        import json
        from prompts import get_prompt
        from agents import NumberChecker
        from core.numeric_evidence import unknown_number_check
        if not isinstance(claims, list) or not isinstance(sources, dict):
            return SourceReviewResult([], reason="候选句或来源格式无法判读，支持关系未知")
        entries = [dict(claim, verdict="unknown", evidence=[], number_check=unknown_number_check()) for claim in claims]
        result = SourceReviewResult(entries)
        eligible = [c for c in claims if not c.get("reason")]
        if not eligible:
            result.reason = "没有带可用证据的候选句，未调用模型"
            return result
        if client is None:
            result.reason = "未配置可用模型，支持关系未知"
            return result
        try:
            prompt = get_prompt("claim_review.single_indexed" if _units is not None else "claim_review.single" if _catalog is not None else "claim_review.evidence")
            result.prompt_version, result.prompt_digest = prompt.version, prompt.digest()
            result.prompt_id = prompt.key
            payload = {"claims": [{k: c[k] for k in ("id", "text", "citations")} for c in eligible],
                       "sources": [{"n": n, "snippet": src["snippet"]} for n, src in sources.items()]}
            if _catalog is not None:
                payload = {"claims": payload["claims"], "evidence_catalog": _catalog}
            if _units is not None:
                payload["claim_units"] = _units
            output = client.chat_full(system="仅核对提供片段与候选句的关系，返回 JSON。",
                                      user=prompt.render(payload=json.dumps(payload, ensure_ascii=False)),
                                      temperature=0.0, thinking=False, max_tokens=4096)
            if not isinstance(output, dict) or output.get("truncated"):
                raise ValueError("模型输出截断或格式不可用")
            items = self._parse(output.get("text"))
            if _catalog is not None:
                from core.evidence_catalog import resolve_catalog_item
                if len(items) != 1 or len(eligible) != 1:
                    raise ValueError("单句结果数量无效")
                if _units is not None:
                    from core.claim_units import resolve_unit_item
                    items = [resolve_unit_item(items[0], _units, eligible[0]["id"])]
                items = [resolve_catalog_item(items[0], _catalog, eligible[0]["id"])]
            by_id = {}
            for item in items:
                if isinstance(item, dict) and type(item.get("id")) is int:
                    by_id.setdefault(item["id"], []).append(item)
            for entry in entries:
                if entry.get("reason"):
                    continue
                matches = by_id.get(entry["id"], [])
                if len(matches) != 1:
                    entry["reason"] = "模型遗漏此句或重复返回编号，判断未知"
                    continue
                item = matches[0]
                verdict = item.get("verdict")
                reason = item.get("reason")
                evidence = item.get("evidence", [])
                if (verdict not in {"supported", "contradicted", "insufficient", "non_claim"}
                        or not isinstance(reason, str) or not reason.strip()
                        or not isinstance(evidence, list) or len(evidence) > 16):
                    entry["reason"] = "模型返回非法或不完整判断，未采纳"
                    continue
                quotes, invalid = [], False
                for ev in evidence:
                    if not isinstance(ev, dict):
                        invalid = True
                        break
                    n, quote = ev.get("n"), ev.get("quote")
                    if (type(n) is not int or n not in entry["citations"] or n not in sources
                            or not isinstance(quote, str) or not 8 <= len(quote.strip()) <= 800):
                        invalid = True
                        break
                    from core.quote_evidence import locate_quote
                    if _catalog is None:
                        located = locate_quote(sources[n]["snippet"], quote)
                    else:
                        row = next((r for r in _catalog if r["evidence_id"] == ev.get("catalog_id")), None)
                        located = None
                        if row and row["n"] == n and row["text"] == quote:
                            a, b = row["span"]
                            if sources[n]["snippet"][a:b] == quote:
                                located = dict(quote=quote, quote_span=[a, b], quote_match="exact",
                                               quote_origin="catalog_selection", evidence_id=row["evidence_id"])
                    if located is None:
                        invalid = True
                        break
                    src = sources[n]
                    quotes.append({"n": n, **located,
                                   "source": {k: src.get(k) for k in ("paper_id", "chunk_id", "title", "url", "section")}})
                if invalid:
                    entry["reason"] = "原文引句无法在所引片段唯一定位，判断未知"
                    continue
                warnings = ["模型引句未逐字复制；仅折叠ASCII空白找到唯一原窗，以下保留原字。字面出处不认证支持关系。"] if any(q.get("quote_match")=="whitespace_candidate" for q in quotes) else []
                from core.citation_groups import mask_bound_groups
                # 仅遮已声明组编号的副本；原句/数值偏移保持，未绑定数组不屏蔽。
                numeric_text = mask_bound_groups(entry["text"], entry["citations"], entry.get("citation_spans", []))
                from core.claim_parts import validate_parts, aggregate_parts
                parts = validate_parts(entry["text"], item.get("parts"), len(quotes), numeric_text)
                if parts is None:
                    entry["reason"] = "逐项原字覆盖或证据绑定无效，或将含文字/符号项标为非断言，判断未知"
                    continue
                for part in parts:
                    a, b = part["span"]
                    part_check = NumberChecker().check_literal_evidence(
                        numeric_text[a:b], [quotes[i-1]["quote"] for i in part["evidence"]])
                    part["number_check"] = part_check
                    if part["verdict"] == "supported" and part_check["state"] not in {"values_found", "not_applicable"}:
                        part["verdict"] = "insufficient"
                        part["reason"] += "；" + part_check["reason"]
                derived = aggregate_parts(parts)
                if verdict != derived:
                    warnings.append("整句模型结论与逐项结果不一致，采用逐项结果；仍需人工核对语义。")
                model_verdict, verdict = verdict, derived
                if verdict == "supported" and not set(entry["citations"]).issubset({q["n"] for q in quotes}):
                    entry["reason"] = "逐项支持仍未覆盖所有引用，判断未知"
                    continue
                number_check = NumberChecker().check_literal_evidence(numeric_text, [q["quote"] for q in quotes])
                if verdict == "supported" and number_check["state"] not in {"values_found", "not_applicable"}:
                    verdict = "insufficient"
                    warnings.append(number_check["reason"])
                entry.update(verdict=verdict, reason=reason[:800], evidence=quotes, warnings=warnings,
                             number_check=number_check, parts=parts, model_verdict=model_verdict)
                result.model_reviewed += 1
        except Exception as exc:
            # 不存带端点、密钥或模型原始输出的异常正文。
            result.reason = f"模型核查不可用或输出未采纳（{type(exc).__name__}），支持关系未知"
        return result


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description="Fact-Checker")
    ap.add_argument("--input", help="JSON {text, context?} 文件；否则 stdin")
    ap.add_argument("--no-citations", action="store_true")
    ap.add_argument("--no-numbers", action="store_true")
    ap.add_argument("--no-urls", action="store_true")
    ap.add_argument("--no-meta", action="store_true")
    args = ap.parse_args()

    if args.input:
        data = json.loads(open(args.input).read())
    else:
        data = json.loads(sys.stdin.read())

    fc = FactChecker(
        check_citations=not args.no_citations,
        check_numbers=not args.no_numbers,
        check_urls=not args.no_urls,
        check_metadata_consistency=not args.no_meta,
    )
    result = fc.check(text=data.get("text", ""), context=data.get("context"))
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
