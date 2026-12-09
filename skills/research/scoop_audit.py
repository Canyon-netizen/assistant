"""用本机论文、文献架和显式输入审计研究构想的术语碰撞。"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import date

from skills._research_habits import decode, dispatch, entries, integer, project_shelf, read_only, table, text as _clean

SKILL_NAME = "scoop_audit"
SKILL_VERSION = "1.0.0"

_STOPWORDS = frozenset("""
a an the of to for and or in on at by with from as via into using use is are be can will we our it its
this that their they have has paper idea method methods approach based new proposed study toward which
work through under across over between about more both these those than how what show result results
一种 一个 我们 本文 使用 采用 基于 以及 进行 可以 方法 论文 提出 通过 用于 实现 研究 构建 其中
""".split())
_LEXEMES = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.I)
_HAN = re.compile(r"[\u3400-\u9fff]")
_HAN_STOPWORDS = re.compile("|".join(sorted((word for word in _STOPWORDS if _HAN.search(word)),
                                          key=lambda word: (-len(word), word))))
_ARXIV = re.compile(r"(?<![\w.])(?P<id>\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*/\d{7})(?:v\d+)?(?![\w.])", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_PLACEHOLDER = re.compile(r"(?:<missing>|none|null|未解析|\[\s*\]|\{\s*\})", re.I)
_FACETS = {
    "3d": ("3d", "三维"), "scene": ("scene", "scenes", "场景"), "city": ("city", "urban", "城市"),
    "building": ("building", "buildings", "建筑"), "world model": ("world model", "world models", "世界模型"),
    "code": ("code", "代码"), "agent": ("agent", "agents", "智能体"),
    "layout": ("layout", "layouts", "布局"), "benchmark": ("benchmark", "benchmarks", "基准"),
    "metric": ("metric", "metrics", "指标"), "diffusion": ("diffusion", "扩散"),
    "vlm": ("vlm", "vision language model", "视觉语言模型"),
    "rag": ("rag", "retrieval augmented generation", "检索增强生成"),
    "memory": ("memory", "记忆"), "retrieval": ("retrieval", "检索"),
    "geometry": ("geometry", "geometric", "几何"), "semantic": ("semantic", "语义"),
    "generation": ("generation", "generative", "生成"), "simulation": ("simulation", "仿真"),
}


def _normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _features(value):
    tokens, phrases = Counter(), set()
    previous = None
    for match in _LEXEMES.finditer(_normalize(value)):
        word = match[0]
        if _HAN.search(word):
            previous = None
            for chunk in _HAN_STOPWORDS.split(word):
                if chunk:
                    units = [chunk[i:i + 2] for i in range(len(chunk) - 1)]
                    tokens.update(units)
                    phrases.update(chunk[i:i + 3] for i in range(len(chunk) - 2))
        elif word not in _STOPWORDS and len(word) > 1 and not word.isdecimal():
            tokens[word] += 1
            if previous:
                phrases.add(f"{previous} {word}")
            previous = word
    normalized = re.sub(r"[-_]+", " ", _normalize(value))
    facets = {key for key, aliases in _FACETS.items()
              if any(alias in normalized if _HAN.search(alias) else
                     re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", normalized)
                     for alias in aliases)}
    return tokens, phrases, facets


def _year(value):
    match = _YEAR.search(str(value or ""))
    return int(match[0]) if match else None


def _arxiv_year(arxiv_id):
    if not arxiv_id:
        return None
    stamp = arxiv_id.rsplit("/", 1)[-1]
    year, month = int(stamp[:2]), int(stamp[2:4])
    if 1 <= month <= 12:
        return (1900 if year >= 91 and "/" in arxiv_id else 2000) + year
    return None


def _missing_paper(value):
    if isinstance(value, dict):
        return "error" in value or value.get("skipped") is True
    value = _clean(value)
    return not value or bool(_PLACEHOLDER.fullmatch(value)) or value.startswith(
        ("${steps", "«未解析:", "未解析:", "未解析：")
    )


def _paper(value):
    if _missing_paper(value):
        return None
    if isinstance(value, str):
        value = {"title": value, "notes": value, "year": _year(_ARXIV.sub("", value)),
                 "arxiv_id": value if re.search(r"\barxiv\b", value, re.I) or _ARXIV.fullmatch(value) else ""}
    if not isinstance(value, dict):
        return None
    title = _clean(value.get("title")) or _clean(value.get("title_at_add"))
    raw_id = next((_clean(value.get(key)) for key in ("arxiv_id", "paper_id", "id", "arxiv_url", "url")
                   if _ARXIV.search(_clean(value.get(key)))), "")
    match = _ARXIV.search(raw_id)
    arxiv_id = match["id"].casefold() if match else None
    if _missing_paper(title):
        title = f"arXiv:{arxiv_id}" if arxiv_id else ""
    if not title:
        return None
    notes = _clean(value.get("notes") or value.get("note"))
    marker = _clean(value.get("overlap_level") or value.get("overlap") or value.get("collision"))
    explicit = (value.get("high_overlap") is True or marker.casefold() in {"high", "red", "red_collision"}
                or bool(re.search(r"\b(?:high[-_ ]overlap|red_collision)\b|高重叠|直接撞车", notes, re.I)))
    return dict(title=title, arxiv_id=arxiv_id,
                year=_year(value.get("year")) or _year(value.get("published")) or _arxiv_year(arxiv_id),
                source=_clean(value.get("venue") or value.get("source") or value.get("journal_ref")),
                abstract=_clean(value.get("abstract") or value.get("summary")), notes=notes,
                boundary=_clean(value.get("boundary") or value.get("redline")), high_overlap=explicit)


def _papers(value):
    value = decode(value)
    papers = []
    for item in entries(value):
        if _missing_paper(item):
            continue
        if isinstance(item, dict) and (key := next((key for key in ("papers", "result", "results", "items")
                                                    if key in item), None)):
            papers.extend(_papers(item[key]))
        elif paper := _paper(item):
            papers.append(paper)
    return papers


def _title_key(title):
    return " ".join(_LEXEMES.findall(_normalize(title)))


def _deduplicate(papers):
    aliases = {}
    groups = {}
    for index, paper in enumerate(papers):
        keys = {("id", paper["arxiv_id"]), ("title", _title_key(paper["title"]))}
        keys = {key for key in keys if key[1]}
        matched = sorted({aliases[key] for key in keys if key in aliases})
        if not matched:
            groups[index] = (paper.copy(), keys)
            aliases.update(dict.fromkeys(keys, index))
            continue
        group = matched[0]
        merged, known = groups[group]
        for duplicate in matched[1:]:
            other, other_keys = groups.pop(duplicate)
            _merge(merged, other)
            keys.update(other_keys)
        _merge(merged, paper)
        known.update(keys)
        aliases.update(dict.fromkeys(keys, group))
    return [paper for paper, _ in groups.values()]


def _merge(merged, other):
    for key in ("arxiv_id", "year", "source", "abstract", "boundary"):
        if not merged[key]:
            merged[key] = other[key]
    merged["notes"] = " ".join(dict.fromkeys(filter(None, (merged["notes"], other["notes"]))))
    merged["high_overlap"] = merged["high_overlap"] or other["high_overlap"]


def _local_papers(tokens, limit):
    from core.pull_state import current_db_path
    from indexer.search import cjk_segment

    if not tokens:
        return []
    ranked = sorted(tokens, key=lambda word: (-tokens[word], -len(word), word))
    # 两种语言各有候选配额，避免某一种语言命中后压掉另一种语言的召回。
    keyword_groups = ([word for word in ranked if not _HAN.search(word)][:8],
                      [word for word in ranked if _HAN.search(word)][:8])
    with read_only(current_db_path()) as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(papers)")}
        fields = ", ".join(f'"{field}"' if field in columns else f'NULL AS "{field}"'
                           for field in ("id", "title", "abstract", "year", "venue", "source", "url"))
        # 优先使用论文库现有的标题/摘要索引，并限制大库的回退扫描。
        remaining = 0

        def budget():
            nonlocal remaining
            remaining -= 1
            return int(remaining <= 0)

        conn.set_progress_handler(budget, 2000)
        records = []
        has_fts = "id" in columns and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'papers_fts'"
        ).fetchone()
        candidate_text = "lower(title)"
        if "abstract" in columns:
            candidate_text = "lower(coalesce(title, '') || ' ' || coalesce(abstract, ''))"
        order = ", ".join(field for field in ("year DESC", "title COLLATE NOCASE", "id")
                          if field.split()[0] in columns)
        error = None
        for keywords in filter(None, keyword_groups):
            if has_fts:
                remaining = 2500
                query = " OR ".join(f'"{cjk_segment(word)}"' for word in keywords)
                try:
                    matches = conn.execute(
                        f"""SELECT {fields} FROM papers WHERE id IN (
                            SELECT paper_id FROM papers_fts WHERE papers_fts MATCH ?
                            ORDER BY bm25(papers_fts, 2.0, 1.0), paper_id LIMIT ?
                        ) ORDER BY id""",
                        (query, limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    matches = []
                if matches:
                    records.extend(matches)
                    continue
            remaining = 2500
            predicates = " OR ".join(f"instr({candidate_text}, ?) > 0" for _ in keywords)
            try:
                records.extend(conn.execute(
                    f"SELECT {fields} FROM papers WHERE {predicates} ORDER BY {order} LIMIT ?",
                    (*keywords, limit),
                ).fetchall())
            except sqlite3.OperationalError as exc:
                error = exc
        if not records and error is not None:
            raise error
    return _papers([dict(row) for row in records])


def _overlap(idea_features, paper_features):
    idea_tokens, idea_bigrams, idea_facets = idea_features
    tokens, bigrams, facets = paper_features
    shared = idea_tokens.keys() & tokens.keys()

    def jaccard(left, right):
        union = left | right
        return len(left & right) / len(union) if union else 0.0

    # 词项 Jaccard 衡量整体相似，短语和领域面向补足长摘要稀释掉的交集。
    score = (0.65 * jaccard(idea_tokens.keys(), tokens.keys())
             + 0.20 * jaccard(idea_bigrams, bigrams)
             + 0.15 * jaccard(idea_facets, facets))
    keywords = sorted(shared, key=lambda word: (-idea_tokens[word], word))
    keywords.extend(sorted((idea_facets & facets) - shared))
    return score, keywords[:10]


def _matrix_row(paper, idea_features):
    score, keywords = _overlap(idea_features, _features(" ".join(
        paper[key] for key in ("title", "abstract", "notes"))))
    level = ("RED_COLLISION" if score >= 0.32 or paper["high_overlap"]
             else "YELLOW_OVERLAP" if score >= 0.14 else "GREEN_COMPLEMENT")
    boundary = paper["boundary"]
    topic = "、".join(keywords[:3]) or "其论文任务和实验设定"
    if not boundary:
        boundary = {
            "RED_COLLISION": f"逐项核对{topic}，明确双方的输入假设、机制与待验证贡献。",
            "YELLOW_OVERLAP": f"围绕{topic}固定共同数据、预算和指标，进行公平基线比较。",
            "GREEN_COMPLEMENT": f"标注文献在{topic}方面的作用，界定其适用场景。",
        }[level]
    return dict(paper, overlap=score, level=level, classification=level,
                overlap_keywords=keywords, boundary=boundary)


def run(*, idea_title=None, our_idea=None, idea=None, text=None, competitors=None, extra_papers=None,
        project_id=None, search_local=True, current_year=None, max_competitors=12):
    """汇总明确提供和本机可读的论文，生成逐篇碰撞边界。"""
    title = _clean(idea_title) or "Untitled Research Idea"
    description = _clean(our_idea) or _clean(idea) or _clean(text)
    findings = []
    rows = []
    year = integer(current_year, date.today().year)
    limit = max(1, integer(max_competitors, 12))
    if not description:
        findings.append(dict(code="MISSING_IDEA", severity="fail", message="请提供待审计的研究构想。"))
    else:
        features = _features(" ".join(filter(None, (_clean(idea_title), description))))
        candidates = _papers(competitors) + _papers(extra_papers)
        if _clean(project_id):
            try:
                candidates.extend(_papers(project_shelf(project_id)))
            except Exception:
                findings.append(dict(code="PROJECT_SHELF_UNAVAILABLE", severity="info",
                                     message="课题文献架无法读取，已继续审计其他供应的论文。"))
        if search_local and _clean(search_local).casefold() not in {"false", "0", "no", "off"}:
            try:
                candidates.extend(_local_papers(features[0], min(200, limit * 5)))
            except (ImportError, OSError, ValueError, sqlite3.Error):
                findings.append(dict(code="LOCAL_SEARCH_UNAVAILABLE", severity="info",
                                     message="本机论文检索未完成。"))
        levels = {"RED_COLLISION": 0, "YELLOW_OVERLAP": 1, "GREEN_COMPLEMENT": 2}
        rows = sorted((_matrix_row(paper, features) for paper in _deduplicate(candidates)),
                      key=lambda row: (levels[row["level"]], -row["overlap"], -(row["year"] or 0),
                                       _title_key(row["title"])))[:limit]

    counts = Counter(row["level"] for row in rows)
    stale = bool(rows) and not any(row["year"] in {year, year - 1} for row in rows)
    if stale:
        findings.append(dict(code="STALE_COVERAGE", severity="warn",
                             message="审计矩阵缺少本年或上年论文。宣称新颖性前须查近 6–12 个月的 arXiv 预印本。"))
    if description and not rows:
        findings.append(dict(code="NO_COMPETITORS_FOUND", severity="warn", message="没有可分析的竞品论文。"))
    for row in rows:
        if row["level"] == "RED_COLLISION":
            findings.append(dict(code="RED_COLLISION", severity="fail", metric=row["title"],
                                 message=f"「{row['title']}」需要明确碰撞边界。"))
    questions = []
    for row in rows:
        scope = "、".join(row["overlap_keywords"][:3]) or "任务与机制"
        if row["level"] == "RED_COLLISION":
            questions.append(f"与《{row['title']}》在{scope}上有哪些可验证的差异？什么对照能证伪这个差异？")
        elif row["level"] == "YELLOW_OVERLAP":
            questions.append(f"与《{row['title']}》比较{scope}时，如何统一数据划分、算力预算和评估指标？")

    status = ("fail" if not description or counts["RED_COLLISION"]
              else "warn" if not rows or stale or counts["YELLOW_OVERLAP"] else "pass")
    signal = {}
    if status != "pass":
        signal["hint"] = next((finding["message"] for finding in findings if finding["severity"] == status),
                              "存在部分重叠的竞品，需要明确差异化边界。")
    lines = [f"# 竞品碰撞矩阵 / Scoop Audit — {title}", ""]
    lines.extend(table(["论文", "年份与来源", "碰撞等级", "重叠关键词", "必须划清的边界"], (
        [row["title"], f"{row['year'] or '年份未知'} · {row['source'] or ('arXiv' if row['arxiv_id'] else '来源未注明')}",
         row["level"], "、".join(row["overlap_keywords"]) or "—", row["boundary"]] for row in rows)))
    lines.extend(["", "## 差异化问题", "",
                  *(f"- {question}" for question in questions or ["当前无红色或黄色条目。"])])
    summary = (f"**竞品碰撞审计 · {status}** · 分析 {len(rows)} 篇 · 红 {counts['RED_COLLISION']} / "
               f"黄 {counts['YELLOW_OVERLAP']} / 绿 {counts['GREEN_COMPLEMENT']}")
    summary += "\n\n" + "\n".join(f"- {finding['message']}" for finding in findings) if findings else ""
    return dict(status=status, idea_title=title, total_analyzed=len(rows),
                red_count=counts["RED_COLLISION"], yellow_count=counts["YELLOW_OVERLAP"],
                green_count=counts["GREEN_COMPLEMENT"], stale_warning=stale,
                matrix_rows=rows, differentiation_questions=questions, findings=findings,
                matrix_markdown="\n".join(lines) + "\n", summary_markdown=summary, **signal)


METADATA = {
    "description": "以真实竞品论文审计研究构想的撞车风险、近期覆盖和差异化边界。",
    "version": SKILL_VERSION,
    "inputs": {
        key: {"type": kind, "required": False, "description": description}
        for key, kind, description in (
            ("idea_title", "str", "研究构想标题"), ("our_idea", "str", "研究构想正文，可用 idea 或 text"),
            ("idea", "str", "研究构想别名"), ("text", "str", "研究构想文本别名"),
            ("competitors", "list", "对手论文列表、JSON 或文本"),
            ("extra_papers", "list", "上游论文检索结果"),
            ("project_id", "str", "可选课题文献架 ID"), ("search_local", "bool", "查询已有本机论文库"),
            ("current_year", "int", "时效审计基准年"), ("max_competitors", "int", "矩阵的论文数上限"),
        )
    },
    "outputs": {"type": "dict", "description": "碰撞矩阵、待核对边界和时效审计结果"},
    "notes": "术语相似度与显式重叠标记均可重放，审计只使用所提供和本机可读的论文。",
}


def _dispatch(**kwargs):
    return dispatch(SKILL_NAME, run, METADATA["inputs"], kwargs)


def register(router):
    router.register(SKILL_NAME, _dispatch, METADATA)
