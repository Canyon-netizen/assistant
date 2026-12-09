"""hf_hub_search skill — 搜索 HuggingFace Hub 上的 models / datasets / spaces。

API 文档：https://huggingface.co/docs/hub-api

依赖：纯 stdlib（urllib + json）。限速：~1000 req/hour 无 token，认证后更高。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

SKILL_NAME = "hf_hub_search"
SKILL_VERSION = "1.0.0"

API_BASE = "https://huggingface.co/api"


def _http_get(url: str, token: Optional[str] = None, timeout: int = 20) -> Any:
    """GET + JSON 解码。

    HF 在限流 / 网关异常时会返回 HTML 或空 body，json.loads 抛出的
    JSONDecodeError 不该冒给调用方（DEF-04），这里统一降级成 {"error": ...}，
    由 search_* / get_model 转成结果结构。
    """
    headers = {"User-Agent": "research-assistant/1.0", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except Exception as e:  # 网络中断 / 超时 / HTTP 4xx-5xx
        return {"error": f"HuggingFace Hub 请求失败：{e}"}
    if not body.strip():
        return {"error": "HuggingFace Hub 返回空响应（多为限流），请稍后重试"}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        head = body[:120].decode("utf-8", "replace").strip()
        return {"error": f"HuggingFace Hub 返回的不是合法 JSON（{e}）。收到的开头是：{head!r}"}


def _is_error(payload: Any) -> bool:
    """_http_get 降级时返回的是 {"error": ...} 而不是预期结构。"""
    return isinstance(payload, dict) and "error" in payload


def search_models(query: str, limit: int = 20, token: Optional[str] = None) -> Dict[str, Any]:
    """搜索 models。

    排序：默认按 downloads，可通过 sort 参数改。
    """
    limit = max(1, min(int(limit), 100))
    params = {"search": query, "limit": limit, "full": "true", "config": "true"}
    url = f"{API_BASE}/models?{urllib.parse.urlencode(params)}"
    raw = _http_get(url, token=token)
    if _is_error(raw):
        return {"total": 0, "data": [], "query": query, "error": raw["error"]}
    models = []
    for m in raw[:limit]:
        models.append(_normalize_model(m))
    return {"total": len(raw), "data": models, "query": query}


def search_datasets(query: str, limit: int = 20, token: Optional[str] = None) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    params = {"search": query, "limit": limit, "full": "true"}
    url = f"{API_BASE}/datasets?{urllib.parse.urlencode(params)}"
    raw = _http_get(url, token=token)
    if _is_error(raw):
        return {"total": 0, "data": [], "query": query, "error": raw["error"]}
    datasets = []
    for d in raw[:limit]:
        datasets.append({
            "id": d.get("id"),
            "tags": d.get("tags", []),
            "downloads": d.get("downloads", 0),
            "likes": d.get("likes", 0),
            "last_modified": d.get("lastModified"),
            "private": d.get("private", False),
        })
    return {"total": len(raw), "data": datasets, "query": query}


def get_model(model_id: str, token: Optional[str] = None) -> Dict[str, Any]:
    """按 ID 查单个 model 详情。"""
    url = f"{API_BASE}/models/{urllib.parse.quote(model_id)}"
    raw = _http_get(url, token=token)
    if _is_error(raw):
        return {**_normalize_model({}), "error": raw["error"]}
    return _normalize_model(raw)


def _normalize_model(m: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": m.get("id") or m.get("modelId"),
        "author": m.get("author"),
        "downloads": m.get("downloads", 0),
        "likes": m.get("likes", 0),
        "tags": m.get("tags", []),
        "pipeline_tag": m.get("pipeline_tag"),
        "library": (m.get("library_name") or (m.get("config") or {}).get("library_name")),
        "last_modified": m.get("lastModified"),
        "private": m.get("private", False),
        "gated": m.get("gated", False),
    }


# ────────────────────────── run() + CLI ──────────────────────────


def run(
    query: str,
    action: str = "models",
    limit: int = 20,
    hf_token: Optional[str] = None,
) -> Dict[str, Any]:
    """统一入口。"""
    query = (query or "").strip()
    if not query:
        return {"error": "query 不能为空", "valid_actions": ["models", "datasets"]}
    hf_token = hf_token or _load_token()
    if action == "models":
        return search_models(query, limit=limit, token=hf_token)
    if action == "datasets":
        return search_datasets(query, limit=limit, token=hf_token)
    return {"error": f"未知 action: {action}", "valid_actions": ["models", "datasets"]}


def _load_token() -> Optional[str]:
    """从环境 / .env 读 HF_TOKEN（不是必须）。"""
    import os
    return os.environ.get("HF_TOKEN")


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--query", required=True, help="搜索关键词")
    ap.add_argument("--action", default="models", choices=["models", "datasets"])
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    result = run(query=args.query, action=args.action, limit=args.limit)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()