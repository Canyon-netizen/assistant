r"""github_search skill — 用 GitHub Search API 找论文对应的代码仓库。

依赖 urllib（Python 标准库）。

功能：
1. 搜索 GitHub 仓库（按 stars/forks/updated 排序）
2. 把论文标题改写成搜索关键词
3. 识别限流并给出可执行的提示
4. 候选仓库打分排序（stars/log缩放 + 官方 + 近期更新 + README关键词）

v1.1.0: 添加打分排序功能
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

SKILL_NAME = "github_search"
SKILL_VERSION = "1.1.0"

API_BASE = "https://api.github.com"
SEARCH_URL = f"{API_BASE}/search/repositories"

DEFAULT_WEIGHTS = {"stars": 0.35, "official": 0.30, "recency": 0.20, "readme": 0.15}
DEFAULT_README_KEYWORDS = [
    "official", "reference implementation", "reproduce", "ours",
    "released with the paper",
]


def _http_get(url: str, timeout: int = 20) -> Dict[str, Any]:
    """GET + 限流识别；403/429 且 remaining=0 时给出可执行的报错。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "research-assistant/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
            reset = e.headers.get("X-RateLimit-Reset", "?")
            raise RuntimeError(
                f"GitHub 限流，reset(unix)={reset}；未认证为 10 req/min，"
                "设置 GITHUB_TOKEN 可提到 30 req/min"
            )
        raise RuntimeError(f"GitHub HTTP {e.code}: {e.reason}")
    except Exception as e:
        raise RuntimeError(f"GitHub 请求失败: {e}")


def _rewrite_query(paper_title: str, extra: str = "") -> str:
    """论文标题 -> 关键词：去标点、丢单字符词、限 8 个词。"""
    # 去标点，空格分隔
    words = [w for w in re.sub(r"[^\w\s-]", " ", paper_title).split() if len(w) > 1]
    query = " ".join(words[:8])
    return f"{query} {extra}".strip() if extra else query


def _normalize_repo(repo: Dict[str, Any]) -> Dict[str, Any]:
    """GitHub 响应 -> 统一字段（只留排序要用的）。"""
    return {
        "full_name": repo.get("full_name"),
        "owner": (repo.get("owner") or {}).get("login"),
        "description": repo.get("description") or "",
        "html_url": repo.get("html_url"),
        "stars": repo.get("stargazers_count", 0),
        "forks": repo.get("forks_count", 0),
        "language": repo.get("language"),
        "topics": repo.get("topics") or [],
        "pushed_at": repo.get("pushed_at"),
        "archived": repo.get("archived", False),
    }


# ─── 打分排序 ─────────────────────────────────────────────────────────────────


def _fetch_readme(full_name: str, max_chars: int = 4000) -> str:
    """contents API 取 README（base64），失败返回空串。"""
    try:
        raw = _http_get(f"{API_BASE}/repos/{full_name}/readme")
        content = raw.get("content") or ""
        return base64.b64decode(content).decode("utf-8", "ignore")[:max_chars]
    except Exception:
        return ""


def _star_score(stars: int, cap: int = 5000) -> float:
    """log 缩放：cap 个 star 记满分，避免大 repo 一家独大。"""
    if stars <= 0:
        return 0.0
    return min(1.0, math.log10(stars + 1) / math.log10(cap + 1))


def _recency_score(pushed_at: Optional[str], half_life_days: int = 365) -> float:
    """指数衰减：一年没更新衰减到 0.5，时间戳解析失败记 0。"""
    if not pushed_at:
        return 0.0
    try:
        when = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    days = max((datetime.now(timezone.utc) - when).days, 0)
    return 0.5 ** (days / half_life_days)


def _readme_hit_rate(readme: str, keywords: List[str]) -> float:
    """README 命中的关键词占比（大小写不敏感）。"""
    if not readme or not keywords:
        return 0.0
    low = readme.lower()
    return sum(1 for k in keywords if k.lower() in low) / len(keywords)


def score_repo(
    repo: Dict[str, Any],
    weights: Optional[Dict[str, float]] = None,
    readme_keywords: Optional[List[str]] = None,
    official_owners: Optional[List[str]] = None,
    stars_cap: int = 5000,
    fetch_readme: bool = True,
) -> Dict[str, Any]:
    """四项加权打分（0-1）+ 分项明细 + 可读的 reasons。"""
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    owners = {o.lower() for o in (official_owners or [])}
    owner_login = (repo.get("owner") or "").lower()
    official = 1.0 if owner_login in owners else 0.0

    readme = _fetch_readme(repo["full_name"]) if fetch_readme else ""
    parts = {
        "stars": _star_score(repo.get("stars", 0), stars_cap),
        "official": official,
        "recency": _recency_score(repo.get("pushed_at")),
        "readme": _readme_hit_rate(readme, readme_keywords or DEFAULT_README_KEYWORDS),
    }

    reasons = [
        f"stars={repo.get('stars', 0)}" if parts["stars"] > 0.5 else "",
        "owner looks official" if official else "",
        "recently updated" if parts["recency"] > 0.5 else "",
        f"readme keyword hits {parts['readme']:.0%}" if parts["readme"] > 0 else "",
    ]

    return {
        **repo,
        "score": round(sum(parts[k] * w.get(k, 0.0) for k in parts), 4),
        "parts": {k: round(v, 4) for k, v in parts.items()},
        "reasons": [r for r in reasons if r],
    }


def rank_repos(
    repos: List[Dict[str, Any]],
    top_n: int = 5,
    **kwargs,
) -> List[Dict[str, Any]]:
    """打分后排序；archived 仓库分数减半但不剔除。"""
    scored = [score_repo(r, **kwargs) for r in repos]
    for r in scored:
        if r.get("archived"):
            r["score"] = round(r["score"] * 0.5, 4)
            r["reasons"].append("archived, score halved")
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored[: max(1, int(top_n))]


def run(
    query: Optional[str] = None,
    paper_title: Optional[str] = None,
    limit: int = 10,
    sort: str = "stars",
    language: Optional[str] = None,
    extra_qualifiers: str = "",
    rank: bool = True,
    top_n: int = 5,
    weights: Optional[Dict[str, float]] = None,
    official_owners: Optional[List[str]] = None,
    readme_keywords: Optional[List[str]] = None,
    fetch_readme: bool = True,
    stars_cap: int = 5000,
) -> Dict[str, Any]:
    """搜仓库；paper_title 会被改写成关键词。限流时返回 error 字段。

    Args:
        query: 直接给定搜索词（与 paper_title 二选一）
        paper_title: 论文标题，内部会改写成关键词
        limit: 返回数量（1-30）
        sort: stars / forks / updated / best_match
        language: 语言过滤，如 python
        extra_qualifiers: 附加 GitHub 查询限定
        rank: 是否按综合分重排
        top_n: rank=true 时返回前几名
        weights: 四项权重（stars/official/recency/readme）
        official_owners: 已知官方账号列表
        readme_keywords: README 关键词列表
        fetch_readme: 是否抓取 README
        stars_cap: log 缩放的满分 star 数
    """
    if not (query or paper_title):
        return {
            "error": "需要 query 或 paper_title 参数之一",
            "data": [],
            "total": 0,
        }

    q = query or _rewrite_query(paper_title or "", extra_qualifiers)
    limit = max(1, min(int(limit), 30))

    params: Dict[str, Any] = {"q": q, "per_page": limit}
    if sort in ("stars", "forks", "updated"):
        params["sort"] = sort
        params["order"] = "desc"

    if language:
        params["q"] = f"{q} language:{language}"

    try:
        raw = _http_get(f"{SEARCH_URL}?{urllib.parse.urlencode(params)}")
    except RuntimeError as e:
        return {
            "error": str(e),
            "data": [],
            "total": 0,
            "query": params["q"],
        }

    repos = [_normalize_repo(r) for r in raw.get("items", [])[:limit]]

    if rank and repos:
        repos = rank_repos(
            repos,
            top_n=top_n,
            weights=weights,
            official_owners=official_owners,
            readme_keywords=readme_keywords,
            fetch_readme=fetch_readme,
            stars_cap=stars_cap,
        )

    return {
        "total": raw.get("total_count", 0),
        "query": params["q"],
        "data": repos,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--query", help="GitHub 搜索词")
    grp.add_argument("--paper-title", dest="paper_title", help="论文标题（自动改写）")
    ap.add_argument("--limit", type=int, default=10, help="返回数量（1-30）")
    ap.add_argument(
        "--sort",
        default="stars",
        choices=["stars", "forks", "updated", "best_match"],
        help="排序方式"
    )
    ap.add_argument("--language", help="语言过滤，如 python")
    # ranking 参数
    ap.add_argument("--no-rank", dest="no_rank", action="store_true", help="禁用打分排序")
    ap.add_argument("--top-n", dest="top_n", type=int, default=5, help="返回前几名")
    ap.add_argument(
        "--official-owner", dest="official_owners", action="append", default=[],
        help="官方账号（如 google-research），可多次指定"
    )
    ap.add_argument("--fetch-readme", dest="fetch_readme", action="store_true", default=True)
    ap.add_argument("--no-fetch-readme", dest="fetch_readme", action="store_false")

    args = ap.parse_args()
    result = run(
        query=args.query,
        paper_title=args.paper_title,
        limit=args.limit,
        sort=args.sort,
        language=args.language,
        rank=not args.no_rank,
        top_n=args.top_n,
        official_owners=args.official_owners or None,
        fetch_readme=args.fetch_readme,
    )

    if "error" in result:
        print(f"❌ {result['error']}")
        return

    print(f"🔍 找到 {result['total']} 个仓库（查询：{result['query']}）\n")
    for repo in result["data"]:
        stars = "⭐" * min(repo.get("stars", 0) // 100, 5)
        archived = " [archived]" if repo.get("archived") else ""
        lang = f" | {repo['language']}" if repo.get("language") else ""
        topics = " | ".join(repo.get("topics", [])[:3])
        score_str = ""
        if "score" in repo:
            score_str = f" | 📊 {repo['score']:.3f}"
        print(f"📦 {repo['full_name']}{archived}")
        print(f"   {repo['html_url']}")
        if repo.get("description"):
            print(f"   {repo['description'][:80]}")
        print(f"   ⭐ {repo.get('stars', 0)} | 🍴 {repo.get('forks', 0)}{lang}{score_str}")
        if topics:
            print(f"   标签: {topics}")
        if repo.get("reasons"):
            print(f"   💡 {', '.join(repo['reasons'])}")
        print()


if __name__ == "__main__":
    main()
