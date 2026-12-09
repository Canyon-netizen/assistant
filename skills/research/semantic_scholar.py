"""semantic_scholar skill — 调 Semantic Scholar Graph API 搜论文 / 查引用。

依赖：纯 stdlib（urllib + json）。
API 文档：https://api.semanticscholar.org/graph/v1

常用端点：
- /paper/search?query=...&limit=...
- /paper/{id}?fields=title,authors,year,citationCount,abstract,...
- /paper/{id}/citations
- /paper/{id}/references

无 API key 时限速（~100 req/5min），足够个人用。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

SKILL_NAME = "semantic_scholar"
SKILL_VERSION = "1.0.0"

API_BASE = "https://api.semanticscholar.org/graph/v1"
DEFAULT_FIELDS = "title,abstract,authors,year,venue,citationCount,referenceCount,externalIds,url"


def _http_get(url: str, timeout: int = 20) -> Dict[str, Any]:
    """HTTP GET → JSON。失败抛 RuntimeError。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "research-assistant/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RuntimeError("S2 rate-limited (429). 等待 1-5 min 后重试。")
        raise RuntimeError(f"S2 HTTP {e.code}: {e.reason}")
    except Exception as e:
        raise RuntimeError(f"S2 request failed: {e}")


def search(query: str, limit: int = 10, year: Optional[str] = None) -> Dict[str, Any]:
    """搜索论文。

    Args:
        query: 关键词
        limit: 最多返回条数（默认 10，上限 100）
        year: 年份过滤，格式 'YYYY' 或 'YYYY-YYYY'

    Returns:
        {"total": int, "data": [{paper_id, title, abstract, ...}]}
    """
    limit = max(1, min(int(limit), 100))
    params = {"query": query, "limit": limit, "fields": DEFAULT_FIELDS}
    if year:
        params["year"] = year
    url = f"{API_BASE}/paper/search?{urllib.parse.urlencode(params)}"
    raw = _http_get(url)
    papers = []
    for p in raw.get("data", []) or []:
        papers.append(_normalize_paper(p))
    return {
        "total": raw.get("total", len(papers)),
        "data": papers,
        "query": query,
    }


def get_paper(paper_id: str) -> Dict[str, Any]:
    """按 ID 查论文（支持 DOI / arXiv / S2 自有 ID / title）。"""
    paper_id = paper_id.strip()
    # S2 API 接受 arXiv:xxxx 或 DOI:xxxx 或纯 ID
    if paper_id.startswith("arxiv:") or paper_id.startswith("arXiv:"):
        sid = "arXiv:" + paper_id.split(":", 1)[1]
    elif paper_id.startswith("10."):
        sid = "DOI:" + paper_id
    else:
        sid = paper_id
    url = f"{API_BASE}/paper/{urllib.parse.quote(sid)}?fields={DEFAULT_FIELDS}"
    return _normalize_paper(_http_get(url))


def _paged(paper_id: str, out: List[Dict[str, Any]], raw: Dict[str, Any],
           limit: int) -> Dict[str, Any]:
    """组装分页结果，并说清「返回了几条」与「还有没有」。

    ⚠ 2026-10-01 修：原来直接 `return {..., "count": len(out)}`，把 S2 响应里
    的 `next` 游标整个丢掉。于是：

        一篇被引 17 万次的论文，limit=50  ->  count=50
        一篇正好被引 50 次的论文          ->  count=50

    两者返回值**逐字段相同**。在文献综述场景里这会直接导致错误结论
    ——「这篇被引 50 次」和「被引 17 万次，我只看了前 50 条」
    是完全不同的两件事。

    S2 的 citations/references 端点**不返回 total**（只有 data + next），
    所以 `count` 这个名字本身就有歧义：
      returned     本次实际返回了几条（无歧义）
      truncated    还有没有下一页（next 游标非空即有）
      next_offset  下一页的游标，可直接拿去翻页
    `count` 保留为 `returned` 的别名，免得动到现有消费者。
    """
    nxt = raw.get("next")
    return {
        "paper_id": paper_id,
        "data": out,
        "count": len(out),          # 保留：旧消费者在读
        "returned": len(out),       # 无歧义的名字
        "limit": limit,
        "truncated": bool(nxt),
        "next_offset": nxt,
    }


def get_citations(paper_id: str, limit: int = 50) -> Dict[str, Any]:
    """查一篇论文的引用了它的论文（citations / inbound）。"""
    paper_id = paper_id.strip()
    limit = max(1, min(int(limit), 1000))
    url = (
        f"{API_BASE}/paper/{urllib.parse.quote(paper_id)}"
        f"/citations?fields={DEFAULT_FIELDS}&limit={limit}"
    )
    raw = _http_get(url)
    out = []
    for c in raw.get("data", []) or []:
        # citations 端点的结构是 {citingPaper: {...}, isInfluential: bool}
        cp = c.get("citingPaper") or {}
        out.append({
            **_normalize_paper(cp),
            "is_influential": c.get("isInfluential", False),
        })
    return _paged(paper_id, out, raw, limit)


def get_references(paper_id: str, limit: int = 50) -> Dict[str, Any]:
    """查一篇论文的参考文献列表（references / outbound）。"""
    paper_id = paper_id.strip()
    limit = max(1, min(int(limit), 1000))
    url = (
        f"{API_BASE}/paper/{urllib.parse.quote(paper_id)}"
        f"/references?fields={DEFAULT_FIELDS}&limit={limit}"
    )
    raw = _http_get(url)
    out = []
    for r in raw.get("data", []) or []:
        cp = r.get("citedPaper") or {}
        out.append({
            **_normalize_paper(cp),
            "is_influential": r.get("isInfluential", False),
        })
    return _paged(paper_id, out, raw, limit)


def _normalize_paper(p: Dict[str, Any]) -> Dict[str, Any]:
    """统一字段命名。"""
    ext = p.get("externalIds") or {}
    return {
        "paper_id": p.get("paperId"),
        "title": p.get("title"),
        "abstract": p.get("abstract"),
        "authors": [a.get("name") for a in (p.get("authors") or []) if a.get("name")],
        "year": p.get("year"),
        "venue": p.get("venue"),
        "citation_count": p.get("citationCount"),
        "reference_count": p.get("referenceCount"),
        "arxiv_id": ext.get("ArXiv"),
        "doi": ext.get("DOI"),
        "url": p.get("url"),
    }


# ────────────────────────── run() + CLI ──────────────────────────


def run(
    query: Optional[str] = None,
    paper_id: Optional[str] = None,
    action: str = "search",
    limit: int = 10,
    year: Optional[str] = None,
) -> Dict[str, Any]:
    """统一入口。

    action: search | get | citations | references
    """
    if action == "search":
        if not query:
            return {"error": "search 需要 query 参数"}
        return search(query, limit=limit, year=year)
    elif action == "get":
        if not paper_id:
            return {"error": "get 需要 paper_id 参数"}
        return get_paper(paper_id)
    elif action == "citations":
        if not paper_id:
            return {"error": "citations 需要 paper_id 参数"}
        return get_citations(paper_id, limit=limit)
    elif action == "references":
        if not paper_id:
            return {"error": "references 需要 paper_id 参数"}
        return get_references(paper_id, limit=limit)
    else:
        return {"error": f"未知 action: {action}", "valid_actions": ["search", "get", "citations", "references"]}


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--action", default="search",
                    choices=["search", "get", "citations", "references"])
    ap.add_argument("--query", help="搜索关键词（action=search 用）")
    ap.add_argument("--paper-id", dest="paper_id",
                    help="论文 ID（action=get/citations/references 用，可 arxiv:xxxx 或 DOI）")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--year", help="年份过滤（action=search），如 2024 或 2020-2024")
    args = ap.parse_args()
    result = run(
        query=args.query,
        paper_id=args.paper_id,
        action=args.action,
        limit=args.limit,
        year=args.year,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
_RUN_KEYS = ("query", "paper_id", "action", "limit", "year")

METADATA = {
    "description": "Semantic Scholar 学术图谱检索：搜论文 / 按 ID 查详情 / 查引用与参考文献",
    "version": SKILL_VERSION,
    "inputs": {
        "action": {"type": "str", "required": False, "default": "search",
                   "description": "search | get | citations | references"},
        "query": {"type": "str", "required": False,
                  "description": "搜索关键词（action=search 必填）"},
        "paper_id": {"type": "str", "required": False,
                     "description": "论文 ID（action=get/citations/references 必填，支持 arxiv:xxxx / DOI / S2 ID）"},
        "limit": {"type": "int", "required": False, "default": 10, "description": "返回条数上限"},
        "year": {"type": "str", "required": False,
                 "description": "年份过滤，如 2024 或 2020-2024（仅 action=search）"},
    },
    "outputs": {"type": "dict", "description": "S2 Graph API 原始响应；参数不对时返回 {'error': ...}"},
    "notes": "需要外网访问 api.semanticscholar.org；无 Key 有限流，网络不通会返回 error dict",
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 网络超时/限流一律降级，不让 dispatch 冒泡
        return {"error": f"semantic_scholar 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    main()