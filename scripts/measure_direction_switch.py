"""只读、离线比较 FIELD_RULES 与课题方向；退出码 0 表示测量完成，3 表示输入错误。

pool-db 的全部论文是固定评测池，day 仅按金标分组，不按发表日期猜池成员。
金标覆盖按 (day, direction, paper_id) 微平均；缺池论文仍计入分母。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from itertools import zip_longest
from pathlib import Path

from app.backend import library
from core.research_rank import mention_directions, research_focus_queries
from db.arxiv_pull import queries_from_directions, queries_from_library
from db.arxiv_source import base_arxiv_id
from recommend.evaluate import load_qrels


@contextmanager
def rank_mode(mode):
    """仅临时切换本进程的来源，异常时也还原，不落盘。"""
    previous = os.environ.get("RESEARCH_RANK_SOURCE")
    os.environ["RESEARCH_RANK_SOURCE"] = mode
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("RESEARCH_RANK_SOURCE", None)
        else:
            os.environ["RESEARCH_RANK_SOURCE"] = previous


def open_readonly(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")  # 同一个库的两套名次使用同一份读快照。
    return conn


def load_profiles(path):
    body = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise ValueError("方向 JSON 须为对象")
    profiles = body.get("directions", body.get("profiles"))
    if not isinstance(profiles, list):
        raise ValueError("方向 JSON 须含 directions 或 profiles 列表")
    result, tags, lane_ids = [], set(), set()
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("方向须为对象")
        tag = profile.get("tag")
        if not isinstance(tag, str) or not tag.strip():
            raise ValueError("方向 tag 须为非空文本")
        tag = tag.strip()
        if "/" in tag or tag in tags:
            raise ValueError("方向 tag 须为非空且不重复的名称，不得含 /")
        tags.add(tag)
        lanes = profile.get("lanes")
        if not isinstance(lanes, list) or not lanes:
            raise ValueError(f"方向 {tag} 缺少 lanes")
        normalized = []
        for index, lane in enumerate(lanes, 1):
            if not isinstance(lane, dict):
                raise ValueError(f"方向 {tag} 的 lane 须为对象")
            query = lane.get("query_en")
            lane_id = lane.get("lane_id", f"{tag}/k{index}")
            if not isinstance(query, str) or not query.strip():
                raise ValueError(f"方向 {tag} 的 query_en 须为非空文本")
            if not isinstance(lane_id, str) or not lane_id.strip() or lane_id in lane_ids:
                raise ValueError("lane_id 须为非空且全局唯一的文本")
            lane_ids.add(lane_id)
            normalized.append(dict(lane, lane_id=lane_id))
        categories = profile.get("categories", [])
        if not isinstance(categories, list) or any(not isinstance(c, str) for c in categories):
            raise ValueError(f"方向 {tag} 的 categories 须为文本列表")
        result.append(dict(profile, tag=tag, lanes=normalized, categories=categories))
    return result


def load_served(path):
    served = json.loads(Path(path).read_text(encoding="utf-8")) if path else []
    if not isinstance(served, list) or any(not isinstance(label, str) for label in served):
        raise ValueError("served JSON 须为标签文本列表")
    return served


def query_sources(profiles):
    sources = {}
    for mode in ("fields", "projects"):
        with rank_mode(mode):
            sources[mode] = research_focus_queries(profiles=profiles)
    if any(not words for words in sources["projects"].values()):
        raise ValueError("方向检索式去掉字段前缀和 AND/OR 后没有词")
    return sources


def coverage_counts(hits, grades, grade):
    relevant = {pid for pid, value in grades.items() if value == grade}
    covered = len(hits & relevant)
    return {"covered": covered, "total": len(relevant),
            "rate": covered / len(relevant) if relevant else None}


def measure_coverage(rows, qrels, profiles, sources):
    pool = {base_arxiv_id(row["id"]) for row in rows}
    if not pool:
        raise ValueError("评测池没有论文")
    if "" in pool:
        raise ValueError("评测池存在空论文 id")
    lanes_by_tag = {p["tag"]: {lane["lane_id"] for lane in p["lanes"]} for p in profiles}
    report = {}
    for mode, queries in sources.items():
        # 与生产同一规则：标题、摘要分别共现，绝不拼接或自行解释布尔式。
        mentions = {}
        for row in rows:
            pid = base_arxiv_id(row["id"])
            found = mention_directions(row["title"], row["abstract"], queries)
            mentions.setdefault(pid, set()).update(found)
        union = {pid for pid, hits in mentions.items() if hits}
        units, covered, total = [], 0, 0
        for (day, tag), grades in sorted(qrels.items()):
            if mode == "fields" or not profiles:
                hits = union
            else:
                lane_ids = lanes_by_tag.get(tag, set())
                hits = {pid for pid, found in mentions.items() if found & lane_ids}
            grade2 = coverage_counts(hits, grades, 2)
            covered += grade2["covered"]
            total += grade2["total"]
            units.append({"day": day, "direction": tag, "pool_size": len(pool),
                          "matched": len(hits), "hit_rate": len(hits) / len(pool),
                          "grade2": grade2, "grade1": coverage_counts(hits, grades, 1)})
        report[mode] = {"mode": "fields" if mode == "fields" or not profiles else "projects",
                        "units": units, "pool_size": len(pool), "matched": len(union),
                        "hit_rate": len(union) / len(pool),
                        "grade2": {"covered": covered, "total": total,
                                   "rate": covered / total if total else None}}
    return report


def average_ranks(values):
    """Spearman 对同分取平均秩；只在共同有名次的论文集合内重排。"""
    positions = {}
    for index, value in enumerate(sorted(values), 1):
        positions.setdefault(value, []).append(index)
    means = {value: sum(indices) / len(indices) for value, indices in positions.items()}
    return [means[value] for value in values]


def spearman(old, new):
    common = sorted(set(old) & set(new))
    if len(common) < 2:
        return None
    left = average_ranks([old[pid] for pid in common])
    right = average_ranks([new[pid] for pid in common])
    mean_left, mean_right = sum(left) / len(left), sum(right) / len(right)
    covariance = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right))
    variance_left = sum((a - mean_left) ** 2 for a in left)
    variance_right = sum((b - mean_right) ** 2 for b in right)
    denominator = math.sqrt(variance_left * variance_right)
    return covariance / denominator if denominator else None


def top_overlap(old, new, k):
    # 小库两边都不足 k 时按较长列表计；一边丢失名次不会被短分母掩盖。
    denominator = min(k, max(len(old), len(new)))
    common = len(set(old[:k]) & set(new[:k]))
    return {"common": common, "denominator": denominator,
            "rate": common / denominator if denominator else None}


def compare_rankings(rows, old, new):
    orders, scores = {}, {}
    for mode, bundle in (("fields", old), ("projects", new)):
        ranks = bundle["ranks"]
        ordered = library._research_slice(rows, ranks, len(rows), 0)
        orders[mode] = [str(row["id"]) for row in ordered
                        if ranks[str(row["id"])]["rank"] is not None]
        scores[mode] = {pid: ranks[pid]["total"] for pid in orders[mode]}
    old_ids, new_ids = set(scores["fields"]), set(scores["projects"])
    return {"top20": top_overlap(orders["fields"], orders["projects"], 20),
            "top50": top_overlap(orders["fields"], orders["projects"], 50),
            "spearman": spearman(scores["fields"], scores["projects"]),
            "common_ranked": len(old_ids & new_ids),
            "old_only": len(old_ids - new_ids), "new_only": len(new_ids - old_ids),
            "ranked": {"fields": len(old_ids), "projects": len(new_ids)},
            "sources": {"fields": old["source"], "projects": new["source"]}}


def measure_rank_db(conn, profiles):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(papers)")}
    if not {"id", "meta_json"} <= cols:
        raise ValueError("排名库 papers 缺少 id/meta_json 列")
    # 复用 sort=research 的 SQL 初始序，保证同分时的 top-k 也与产品一致。
    order = library._order_by("research", cols, False)
    rows = conn.execute(f"SELECT p.* FROM papers p ORDER BY {order}").fetchall()
    bundles = {}
    for mode in ("fields", "projects"):
        with rank_mode(mode):
            bundles[mode] = library._research_bundle(conn, rows, profiles=profiles)
    return compare_rankings(rows, bundles["fields"], bundles["projects"])


def stop_triggers(coverage, rankings):
    triggers = []
    for item in rankings:
        overlap = item["top20"]["rate"]
        if overlap is not None and overlap < 0.5:
            triggers.append({"rule": 1, "rank_db": item["rank_db"], "top20_overlap": overlap})
    old, new = coverage["fields"], coverage["projects"]
    old_rate, new_rate = old["grade2"]["rate"], new["grade2"]["rate"]
    if old_rate is not None and new_rate is not None:
        drop = old_rate - new_rate
        if drop > 0.10 or math.isclose(drop, 0.10, rel_tol=0, abs_tol=1e-12):
            triggers.append({"rule": 2, "old_coverage": old_rate, "new_coverage": new_rate})
    if new["hit_rate"] > 2 * old["hit_rate"]:
        triggers.append({"rule": 3, "old_hit_rate": old["hit_rate"], "new_hit_rate": new["hit_rate"]})
    return triggers


def measure(args):
    profiles = load_profiles(args.directions_json)
    served = load_served(args.served)
    qrels, _directions = load_qrels(args.qrels)
    if not qrels or any(not isinstance(tag, str) or not tag.strip() or any(not pid for pid in grades)
                        for (_day, tag), grades in qrels.items()):
        raise ValueError("金标须为非空，且 direction/paper_id 不得为空")
    sources = query_sources(profiles)
    with closing(open_readonly(args.pool_db)) as conn:
        rows = conn.execute("SELECT id,title,abstract FROM papers").fetchall()
        coverage = measure_coverage(rows, qrels, profiles, sources)
    rankings, rotation = [], None
    for path in args.rank_db:
        with closing(open_readonly(path)) as conn:
            rankings.append(dict(measure_rank_db(conn, profiles), rank_db=str(path)))
            if rotation is None:
                rotation = {"rank_db": str(path), "served": served,
                            "fields": queries_from_library(conn, recently_served=served),
                            "projects": queries_from_directions(profiles, recently_served=served)}
    triggers = stop_triggers(coverage, rankings)
    return {"pool_db": str(args.pool_db), "coverage": coverage, "rankings": rankings,
            "rotation": rotation, "triggers": triggers, "verdict": "stop" if triggers else "pass",
            "definitions": {
                "pool": "pool-db 全部论文；day 仅按金标分组，不猜每日池成员",
                "grade2": "按 (day, direction, paper_id) 微平均；缺池论文仍计入 total",
                "fields_coverage": "FIELD_RULES 整个来源并集，无方向对应",
                "projects_coverage": "按 tag 对应金标方向，任一 lane 命中即覆盖；无方向时回退 fields",
                "hit_rate": "整个来源并集命中篇数 / 全池去重篇数",
                "top_overlap": "共同篇数 / min(k, 两边有名次篇数的较大值)；两边为空时 null",
                "spearman": "共同有名次的论文内按分数取平均秩，再算 Pearson；不足两篇或常量时 null",
                "thresholds": "1: 任一 top20 < 0.5；2: 旧减新金标2级覆盖率 >= 0.10（以上含等号）；3: 新命中率 > 2倍旧值",
            }}


def print_summary(report):
    print("方向来源切换测量（只读、离线）")
    for mode, item in report["coverage"].items():
        gold = item["grade2"]
        print(f"{mode}：命中 {item['matched']}/{item['pool_size']} "
              f"({item['hit_rate']:.2%})；金标2级覆盖 {gold['covered']}/{gold['total']}")
    for item in report["rankings"]:
        print(f"排名库 {item['rank_db']}：top20={item['top20']['rate']}，"
              f"top50={item['top50']['rate']}，Spearman={item['spearman']}；"
              f"有名次={item['ranked']}，旧有新无={item['old_only']}，新有旧无={item['new_only']}")
    print(f"夜间轮转（库 {report['rotation']['rank_db']}，同一份已服务标签）：")
    old = report["rotation"]["fields"]["subscription"]["keywords"]
    new = report["rotation"]["projects"]["subscription"]["keywords"]
    for left, right in zip_longest(old, new, fillvalue=""):
        print(f"  fields: {left} | projects: {right}")
    print(f"判定：{report['verdict']}；触发项：{json.dumps(report['triggers'], ensure_ascii=False)}")


def validate_output(args):
    if not args.out:
        return
    output = Path(args.out).resolve()
    inputs = [args.pool_db, *args.rank_db, args.qrels, args.directions_json]
    if args.served:
        inputs.append(args.served)
    protected = [Path(path).resolve() for path in inputs]
    for path in (args.pool_db, *args.rank_db):
        protected.extend(Path(str(Path(path).resolve()) + suffix) for suffix in ("-wal", "-shm", "-journal"))
    for path in protected:
        if output == path or (output.exists() and path.exists() and output.samefile(path)):
            raise ValueError("--out 不得覆盖输入文件或 SQLite 附属文件")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool-db", required=True)
    parser.add_argument("--rank-db", action="append", required=True)
    parser.add_argument("--qrels", required=True)
    parser.add_argument("--directions-json", required=True)
    parser.add_argument("--served")
    parser.add_argument("--out")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        validate_output(args)
        report = measure(args)
        encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            with Path(args.out).open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded + "\n")
        print_summary(report)
        if not args.out:
            print(encoded)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        print(f"输入错误：{exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
