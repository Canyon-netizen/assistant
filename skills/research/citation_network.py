r"""citation_network skill — 引用网络构建与导出（Mermaid / DOT / JSON）。

依赖 semantic_scholar skill 获取引用关系。

功能：
1. 从种子论文出发，按深度遍历引用/被引关系
2. 导出为 JSON / Mermaid flowchart / Graphviz DOT
3. 统计 top-cited、年份分布、孤立点
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

SKILL_NAME = "citation_network"
SKILL_VERSION = "1.1.0"

# 节点标签截断长度
_MAX_LABEL_LEN = 40
# 标题停用词（生成 key 时去除）
_TITLE_STOPWORDS = {"a", "an", "the", "on", "of", "for", "in", "to", "with", "and", "via", "is"}
# 失败明细最多留多少条（网络全挂时会有很多条，但总次数由 failed_count 给出）
_MAX_ERRORS_KEPT = 20


def _fmt_failures(errors: List[Dict[str, Any]], limit: int = 3) -> str:
    """把失败明细压成一句人话：同一条原因只出现一次并带上次数。

    报错必须带出**真实原因**（"S2 rate-limited (429)"），
    "网络构建失败"这种话没有任何排查价值 —— 实测 429 时就是这么被吞掉的。
    """
    counts: Dict[str, int] = {}
    for rec in errors:
        key = "%s: %s" % (rec.get("type", "Error"), rec.get("message", ""))
        counts[key] = counts.get(key, 0) + 1
    parts = ["%s（×%d）" % (k, n) if n > 1 else k for k, n in list(counts.items())[:limit]]
    if len(counts) > limit:
        parts.append("另有 %d 种失败原因" % (len(counts) - limit))
    return "；".join(parts)


def _label(node: Dict[str, Any], max_len: int = _MAX_LABEL_LEN) -> str:
    """节点标签：标题截断 + 年份，供 mermaid/dot 共用。"""
    title = (node.get("title") or node.get("paperId") or "?").replace('"', "'")
    if len(title) > max_len:
        title = title[: max_len - 1] + "…"
    year = node.get("year")
    return f"{title} ({year})" if year else title


def _sanitize_id(paper_id: str) -> str:
    """Mermaid/DOT 的节点 ID 不能含 `:`、`/` 等字符，映射成 safe id。"""
    return f"p{abs(hash(paper_id)) % 100000}"


def _edge_pairs(graph: Dict[str, Any]) -> List[tuple[str, str]]:
    """从图结构中提取 (source, target) 边对。"""
    return [(e.get("source", ""), e.get("target", "")) for e in graph.get("edges", [])]


def to_mermaid(graph: Dict[str, Any], max_label_len: int = _MAX_LABEL_LEN) -> str:
    """导出 Mermaid flowchart。

    节点 ID 用 safe id 映射（S2 的 paper_id 可能含冒号）。
    """
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])

    id_map = {n["paperId"]: _sanitize_id(n["paperId"]) for n in nodes}

    lines = ["graph LR"]
    for node in nodes:
        pid = node["paperId"]
        safe_id = id_map.get(pid, _sanitize_id(pid))
        label = _label(node, max_label_len)
        lines.append(f'  {safe_id}["{label}"]')

    for src, dst in edges:
        safe_src = id_map.get(src, _sanitize_id(src))
        safe_dst = id_map.get(dst, _sanitize_id(dst))
        lines.append(f"  {safe_src} --> {safe_dst}")

    return "\n".join(lines) + "\n"


def to_dot(graph: Dict[str, Any], max_label_len: int = _MAX_LABEL_LEN) -> str:
    """导出 Graphviz DOT（有向图，rankdir=LR）。"""
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])

    id_map = {n["paperId"]: _sanitize_id(n["paperId"]) for n in nodes}

    lines = [
        "digraph citation_network {",
        '  rankdir="LR";',
        '  node [shape=box, fontsize=10];',
    ]

    for node in nodes:
        pid = node["paperId"]
        safe_id = id_map.get(pid, _sanitize_id(pid))
        label = _label(node, max_label_len).replace('"', '\\"')
        lines.append(f'  "{safe_id}" [label="{label}"];')

    for src, dst in edges:
        safe_src = id_map.get(src, _sanitize_id(src))
        safe_dst = id_map.get(dst, _sanitize_id(dst))
        lines.append(f'  "{safe_src}" -> "{safe_dst}";')

    lines.append("}")
    return "\n".join(lines) + "\n"


def _year_histogram(nodes: List[Dict[str, Any]]) -> Dict[str, int]:
    """按年份分桶，缺年份归到 unknown。"""
    hist: Dict[str, int] = {}
    for n in nodes:
        key = str(n.get("year") or "unknown")
        hist[key] = hist.get(key, 0) + 1
    return dict(sorted(hist.items()))


def summarize(graph: Dict[str, Any], top_n: int = 5) -> Dict[str, Any]:
    """入度 top-N + 年份分布 + 孤立点；入度高 = 圈子里被引最多。"""
    nodes = {n["paperId"]: n for n in graph.get("nodes", [])}
    in_degree: Dict[str, int] = {pid: 0 for pid in nodes}

    for _, dst in _edge_pairs(graph):
        if dst in in_degree:
            in_degree[dst] += 1

    ranked = sorted(in_degree.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    return {
        "top_cited": [
            {
                "paper_id": pid,
                "title": nodes[pid].get("title"),
                "in_degree": deg,
            }
            for pid, deg in ranked
        ],
        "year_histogram": _year_histogram(graph.get("nodes", [])),
        "isolated_nodes": sum(1 for deg in in_degree.values() if deg == 0),
    }


def build_network(
    seeds: List[str],
    depth: int = 1,
    direction: str = "references",
    max_nodes: int = 50,
    max_per_node: int = 25,
) -> Dict[str, Any]:
    """从种子论文出发构建引用网络。

    Args:
        seeds: 种子论文 ID 列表（arXiv:xxx 或 S2 paperId）
        depth: 遍历深度（1-3）
        direction: references（引用）/ citations（被引）/ both
        max_nodes: 最大节点数
        max_per_node: 每个节点最多扩展多少条边

    Returns:
        {nodes, edges, truncated, ok_count, failed_count, errors}。
        errors 是失败明细（stage / paper_id / type / message），failed_count 是它的总次数
        （明细有上限，总数没有）。**取不到节点的事实必须在这里说清楚**：
        修复前两处 `except Exception: continue` 让"每次请求都 429"和
        "种子论文确实没有参考文献" 返回完全一样的空图，上层判成功。
    """
    from skills.research.semantic_scholar import get_paper, get_references, get_citations

    nodes: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, str]] = []
    queue: List[tuple[str, int]] = [(s, 0) for s in seeds]
    visited: Set[str] = set()
    errors: List[Dict[str, Any]] = []
    failed_count = 0

    def _fail(stage: str, pid: str, exc_type: str, message: str) -> None:
        nonlocal failed_count
        failed_count += 1
        if len(errors) < _MAX_ERRORS_KEPT:
            errors.append({"stage": stage, "paper_id": pid,
                           "type": exc_type, "message": message})

    def _fail_exc(stage: str, pid: str, exc: BaseException) -> None:
        # str(exc) 为空时（自定义异常忘了传 msg）退回 repr，别写成空字符串
        _fail(stage, pid, type(exc).__name__, str(exc) or repr(exc))

    while queue and len(nodes) < max_nodes:
        paper_id, current_depth = queue.pop(0)
        if current_depth >= depth or paper_id in visited:
            continue
        visited.add(paper_id)

        # 获取论文信息
        try:
            paper = get_paper(paper_id)
        except Exception as e:
            _fail_exc("get_paper", paper_id, e)
            continue
        pid = (paper or {}).get("paperId")
        if not pid:
            # 请求成功但没给出 paperId（ID 写错 / 论文不存在 / 返回体异常）。
            # 这跟"论文拿到了但没有引用"是两回事，同样得记一笔 ——
            # 否则 seed 全写错时返回值是一张干净的空图 + failed_count=0。
            _fail("get_paper", paper_id, "NoPaperId",
                  "Semantic Scholar 未返回 paperId：%s" % repr(paper)[:120])
            continue
        if pid not in nodes:
            nodes[pid] = paper

        # 获取引用 / 被引：两个方向各记各的失败。
        # 修复前它们共用一个 try，references 挂掉会把 citations 一起吞掉，
        # 一次失败被记成"这一跳整个没成功"，图的缺口也说不清在哪一侧。
        if direction in ("references", "both"):
            try:
                refs = get_references(paper_id, limit=max_per_node)
                for ref in refs.get("data", [])[:max_per_node]:
                    ref_pid = ref.get("paperId")
                    if ref_pid:
                        edges.append({"source": pid, "target": ref_pid})
                        if ref_pid not in visited and len(nodes) < max_nodes:
                            queue.append((ref_pid, current_depth + 1))
            except Exception as e:
                _fail_exc("get_references", paper_id, e)

        if direction in ("citations", "both"):
            try:
                cits = get_citations(paper_id, limit=max_per_node)
                for cit in cits.get("data", [])[:max_per_node]:
                    cit_pid = cit.get("paperId")
                    if cit_pid:
                        edges.append({"source": cit_pid, "target": pid})
                        if cit_pid not in visited and len(nodes) < max_nodes:
                            queue.append((cit_pid, current_depth + 1))
            except Exception as e:
                _fail_exc("get_citations", paper_id, e)

    return {
        "nodes": list(nodes.values()),
        "edges": edges,
        "truncated": len(nodes) >= max_nodes,
        "ok_count": len(nodes),
        "failed_count": failed_count,
        "errors": errors,
    }


def run(
    seeds: List[str],
    depth: int = 1,
    direction: str = "references",
    max_nodes: int = 50,
    max_per_node: int = 25,
    format: str = "json",
    top_n: int = 5,
    max_label_len: int = 40,
) -> Dict[str, Any]:
    """构建引用网络并导出。

    Args:
        seeds: 种子论文 ID 列表
        depth: 遍历深度（1-3）
        direction: references / citations / both
        max_nodes: 最大节点数
        max_per_node: 每节点最多扩展边数
        format: json / mermaid / dot / all
        top_n: 统计 top cited 数量
        max_label_len: 节点标签最大长度

    Returns:
        成功：{graph, truncated, ok_count, failed_count, ...stats} + 可选 mermaid/dot
        一个节点都没拿到：带 `error`（真实原因）+ `errors`（失败明细），引擎判 failed
        部分失败：带 `errors`（引擎判 partial → 前端 ⚠️ 而不是 ✅），图照常给下游用
        seeds 缺失/为空：带 `error`，**不发任何网络请求**，引擎判 failed

    `run()` 是公开 API，任何直接调它的调用方都绕过了 `_dispatch`。

    实测（2026-10-01，父会话复现）：改前 `run(seeds=[])` 返回一张空图 +
    `ok_count=0`，`workflows.engine._classify_result` 判 **ok** ——
    「必填参数没给」被当成成功；改后判 failed。

    ⚠️ 一条被实测推翻的旧说法，别再照抄：「引擎压根不经过 `_dispatch`」是**错的**。
    `router.register(SKILL_NAME, _dispatch, METADATA)` 里的 handler 就是
    `_dispatch`，所以走 `registry.call()` / workflow skill 步这条路
    **改前就已经能拦住**（实测：改前 handler=_dispatch 判 failed，
    handler=run 才判 ok）。把守卫下沉到 run() 是为了**堵住直连 run() 的调用方**，
    不是因为引擎绕过了 _dispatch。
    `_as_seeds` / `_RUN_KEYS` 定义在本文件后面的「注册函数」一节，
    模块级名字在调用时才解析，位置靠后不影响。
    """
    seeds = _as_seeds(seeds)
    if not seeds:
        return {"error": "citation_network 需要非空的 seeds 参数（必填，可传 list 或逗号分隔字符串）",
                "valid_params": list(_RUN_KEYS)}

    graph = build_network(
        seeds=seeds,
        depth=depth,
        direction=direction,
        max_nodes=max_nodes,
        max_per_node=max_per_node,
    )

    # 老形状（外部/mock 传入的 graph）没有 ok_count，按节点数兜底，
    # 别让"字段缺失"被误判成"全挂"
    ok_count = graph.get("ok_count")
    if ok_count is None:
        ok_count = len(graph.get("nodes", []))
    failed_count = graph.get("failed_count") or 0
    errors = graph.get("errors") or []
    total_failure = bool(failed_count or errors) and ok_count == 0

    result: Dict[str, Any] = {
        "graph": graph,
        "truncated": graph.get("truncated", False),
        "ok_count": ok_count,
        "failed_count": failed_count,
    }

    if total_failure:
        # 一张节点都没爬到 = 网络没建成，不是"图就是空的"。
        # 这里**不导出 mermaid/dot**：空图的 "graph LR" 既是废话，又是非空字符串，
        # 会被引擎的 _has_substantive_output 当成实质产出，把 failed 抬成 partial。
        result["error"] = ("citation_network 没能从 Semantic Scholar 取到任何论文节点："
                           + _fmt_failures(errors))
        result["errors"] = errors
        return result

    if failed_count:
        # 部分失败：图能用但不全。errors 落在引擎的 _ERROR_KEYS 里 →
        # 步骤判 partial（warning + 前端 ⚠️），节点本身照常给下游用。
        # 注意只放 errors、不放 error：error 语义是"这次没干成"。
        result["errors"] = errors

    if format in ("mermaid", "all"):
        result["mermaid"] = to_mermaid(graph, max_label_len)
    if format in ("dot", "all"):
        result["dot"] = to_dot(graph, max_label_len)

    stats = summarize(graph, top_n=top_n)
    result.update(stats)

    return result


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
_RUN_KEYS = (
    "seeds", "depth", "direction", "max_nodes", "max_per_node", "format",
    "top_n", "max_label_len",
)

METADATA = {
    "description": "以种子论文为起点构建引用网络，导出 json / mermaid / dot，并给出被引 top-N 与年份分布",
    "version": SKILL_VERSION,
    "inputs": {
        "seeds": {"type": "list[str] | str", "required": True,
                  "description": "种子论文 ID 列表；也接受逗号分隔字符串"},
        "depth": {"type": "int", "required": False, "default": 1, "description": "遍历深度（1-3）"},
        "direction": {"type": "str", "required": False, "default": "references",
                      "description": "references（被引文献）| citations（引用的）| both"},
        "max_nodes": {"type": "int", "required": False, "default": 50, "description": "最大节点数"},
        "max_per_node": {"type": "int", "required": False, "default": 25, "description": "每节点最多扩展边数"},
        "format": {"type": "str", "required": False, "default": "json",
                   "description": "json | mermaid | dot | all"},
        "top_n": {"type": "int", "required": False, "default": 5, "description": "统计 top cited 的数量"},
        "max_label_len": {"type": "int", "required": False, "default": 40, "description": "节点标签最大长度"},
    },
    "outputs": {"type": "dict", "description": "{graph, truncated, ok_count, failed_count, errors, top_cited, year_histogram, ...} + 可选 mermaid/dot；一个节点都没取到时带 error"},
    "notes": "经 Semantic Scholar API 取边，需要外网；seeds 缺失或为空时返回 error dict 而不是抛异常"
             "（校验在 run() 内，engine/registry 直连路径同样生效）；"
             "部分失败（failed_count > 0）时图照常返回并带 errors 供下游判断完整性；"
             "一个节点都没取到时返回 error（带真实原因），不会给你一张空图当成功结果",
}


def _as_seeds(value: Any) -> List[str]:
    """把单值 / 逗号分隔字符串规整成 list[str]。

    必须规整：seeds 若原样传字符串，build_network 会逐字符当论文 ID 去查。
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [s.strip() for s in value.split(",") if s.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(s).strip() for s in value if str(s).strip()]
    return [str(value)]


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：只做「白名单转发 + 异常兜底」。

    ⚠️ 必填校验（seeds 非空）在 run() 里，**不在这里**：引擎路径不经过
    `_dispatch`，守卫写在适配器上时 workflow 侧就绕过去了（见 run() 的说明）。
    """
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    # 缺 seeds 时显式传 None，让 run() 的守卫给出可读的 error，
    # 而不是 TypeError: run() missing 1 required positional argument
    args.setdefault("seeds", None)
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 网络超时/限流一律降级，不让 dispatch 冒泡
        return {"error": f"citation_network 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--seeds", nargs="+", required=True, help="种子论文 ID")
    ap.add_argument("--depth", type=int, default=1, help="遍历深度（1-3）")
    ap.add_argument(
        "--direction", default="references", choices=["references", "citations", "both"],
        help="references=引用, citations=被引, both=双向"
    )
    ap.add_argument("--max-nodes", dest="max_nodes", type=int, default=50)
    ap.add_argument("--max-per-node", dest="max_per_node", type=int, default=25)
    ap.add_argument("--format", default="json", choices=["json", "mermaid", "dot", "all"])
    ap.add_argument("--top-n", dest="top_n", type=int, default=5)
    ap.add_argument("--max-label-len", dest="max_label_len", type=int, default=40)
    ap.add_argument("--output", help="输出文件路径")
    args = ap.parse_args()

    result = run(
        seeds=args.seeds,
        depth=args.depth,
        direction=args.direction,
        max_nodes=args.max_nodes,
        max_per_node=args.max_per_node,
        format=args.format,
        top_n=args.top_n,
        max_label_len=args.max_label_len,
    )

    if result.get("error"):
        # 一次节点都没取到：退出码非 0，并且**不要**把这段 JSON 写进 --output。
        # 修复前这里会把一张空图的 "graph LR" 当 mermaid 存盘、退出码还是 0。
        print(json.dumps(result, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(1)

    if args.output:
        output_format = "mermaid" if args.output.endswith(".mmd") else "dot" if args.output.endswith(".dot") else "json"
        text = result.get(output_format, json.dumps(result, ensure_ascii=False, indent=2))
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"✅ 已保存到 {args.output}")
    else:
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result.get(args.format, ""))


if __name__ == "__main__":
    main()
