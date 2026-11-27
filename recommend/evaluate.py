"""按 DECISIONS 第 6 条预登记计算读数；级别直接作 nDCG 增益。"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from contextlib import closing
from datetime import date
from functools import partial
from hashlib import sha256
from pathlib import Path

from db.arxiv_source import base_arxiv_id

from .rank import direction_of
from .recall import merge_lanes
from .state import get_run, open_state


METRICS = ("recall@50", "ndcg@10", "recall@pool", "rank_recall@10", "rank_ndcg@10")


def _file_source(path):
    path = Path(path)
    return {"file": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}


def load_qrels(path):
    qrels = {}
    directions = []
    with Path(path).open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        if not {"day", "direction", "paper_id", "grade"} <= set(reader.fieldnames or []):
            raise ValueError("qrels 缺少 day/direction/paper_id/grade 列")
        for row in reader:
            raw_day = row["day"]
            try:
                if re.fullmatch(r"[0-9]{8}", raw_day):
                    raw_day = f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:]}"
                elif not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_day):
                    raise ValueError("日期格式无效")
                day = date.fromisoformat(raw_day).isoformat()
            except (TypeError, ValueError) as exc:
                raise ValueError(f"金标第 {reader.line_num} 行日期无效：{row['day']!r}，"
                                 "须为 YYYYMMDD 或 YYYY-MM-DD") from exc
            grade = int(row["grade"])
            if grade not in (0, 1, 2):
                raise ValueError("金标级别须为 0、1 或 2")
            direction = row["direction"]
            if direction not in directions:
                directions.append(direction)
            grades = qrels.setdefault((day, direction), {})
            paper_id = base_arxiv_id(row["paper_id"])
            if paper_id in grades:
                raise ValueError(f"金标重复：{day} / {direction} / {paper_id}")
            grades[paper_id] = grade
    return qrels, directions


def _base_ids(ids):
    return list(dict.fromkeys(base_arxiv_id(paper_id) for paper_id in ids))


def recall_at(ids, grades, k):
    relevant = {paper_id for paper_id, grade in grades.items() if grade >= 1}
    if not relevant:
        return None
    return len(set(_base_ids(ids)[:k]) & relevant) / len(relevant)


def ndcg_at(ids, grades, k):
    ideal = sorted((grade for grade in grades.values() if grade >= 1), reverse=True)[:k]
    if not ideal:
        return None
    dcg = sum(grades.get(paper_id, 0) / math.log2(rank + 2)
              for rank, paper_id in enumerate(_base_ids(ids)[:k]))
    idcg = sum(grade / math.log2(rank + 2) for rank, grade in enumerate(ideal))
    return dcg / idcg


def _rank_score(scores, paper_id):
    return -float(scores[paper_id].get("score", 0))


def _selected(record):
    selection = record["selection_json"]
    if "result" in selection:
        return selection["result"]["papers"]
    profiles = record["config_json"]["profiles"]
    return [{**paper, "sub": direction_of(paper.get("matched_query_tag"), profiles)}
            for paper in selection.get("deep_dive", []) + selection.get("quick_skim", [])]


def _run_source(record, state_path, qrels_source):
    return {"run_id": record["run_id"], "day": record["day"], "state_file": str(state_path),
            "qrels": qrels_source, "pool_files": record["config_json"].get("pool_pages", []),
            "pool_ids_sha256": record["pool_json"].get("ids_sha256")}


def _units(record, directions, qrels, source):
    profiles = record["config_json"]["profiles"]
    recalled = record["recall_json"]
    scores = record["scores_json"].get("scores", {})
    candidates = recalled.get("candidates", [])
    units = []
    for direction in directions:
        lanes = {}
        for profile in profiles:
            if profile["tag"] == direction:
                lanes.update({lane["lane_id"]: recalled.get("lanes", {}).get(lane["lane_id"], [])
                              for lane in profile["lanes"]})
        # 无保底、无 200 截断，只对该方向所有 lane 做完整 RRF。
        ranking = merge_lanes(lanes, guaranteed_per_lane=0,
                              limit=sum(len(ids) for ids in lanes.values()))
        ranked = [paper_id for paper_id in candidates if paper_id in scores and
                  direction_of(scores[paper_id].get("matched_query_tag"), profiles) == direction]
        ranked = sorted(ranked, key=partial(_rank_score, scores))  # 稳定排序保留合池次序。
        grades = qrels.get((record["day"], direction), {})
        metrics = {"recall@50": recall_at(ranking, grades, 50), "ndcg@10": ndcg_at(ranking, grades, 10),
                   "recall@pool": recall_at(candidates, grades, len(candidates)),
                   "rank_recall@10": recall_at(ranked, grades, 10), "rank_ndcg@10": ndcg_at(ranked, grades, 10)}
        units.append({"day": record["day"], "direction": direction, "metrics": metrics,
                      "relevant_count": sum(grade >= 1 for grade in grades.values()),
                      "recall_ranking": ranking, "rank_ranking": ranked, "source": source})
    return units


def _mean_metrics(units):
    means = {}
    for metric in METRICS:
        values = [unit["metrics"][metric] for unit in units if unit["metrics"][metric] is not None]
        means[metric] = sum(values) / len(values) if values else None
    return {"metrics": means, "units": len(units),
            "null_units": sum(unit["relevant_count"] == 0 for unit in units),
            "source": [{**unit["source"], "direction": unit["direction"]} for unit in units]}


def _selection_metrics(record, qrels, source):
    selected = _selected(record)
    selected_ids = set(_base_ids([paper["id"] for paper in selected]))
    relevant = sum(qrels.get((record["day"], paper.get("sub")), {}).get(base_arxiv_id(paper["id"]), 0) >= 1
                   for paper in selected)
    grade2 = {paper_id for (day, direction), grades in qrels.items() if day == record["day"]
              for paper_id, grade in grades.items() if grade == 2}
    return {"day": record["day"], "selected_count": len(selected), "relevant_count": relevant,
            "precision@selected": relevant / len(selected) if selected else None,
            "grade2_count": len(grade2), "grade2_selected": len(grade2 & selected_ids),
            "recall_grade2@selected": len(grade2 & selected_ids) / len(grade2) if grade2 else None,
            "source": source}


def _load_d_archives(paths):
    ids = set()
    sources = []
    for path in paths:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        ids.update(base_arxiv_id(item["id"]) for item in payload.get("deep_dive", []) + payload.get("quick_skim", []))
        sources.append(_file_source(path))
    return ids, sources


def _d_overlap(records, qrels, archive_paths, sources):
    d_ids, d_sources = _load_d_archives(archive_paths)
    days = []
    all_pool = set()
    for record, source in zip(records, sources):
        pool_ids = set(_base_ids(record["pool_json"].get("paper_ids", [])))
        all_pool.update(pool_ids)
        d_in_pool = pool_ids & d_ids
        a_ids = set(_base_ids([paper["id"] for paper in _selected(record)]))
        relevant = {paper_id for (day, direction), grades in qrels.items() if day == record["day"]
                    for paper_id, grade in grades.items() if grade >= 1}
        days.append({"day": record["day"], "d_in_pool": len(d_in_pool), "a_selected_d": len(d_in_pool & a_ids),
                     "d_relevant_count": len(d_in_pool & relevant),
                     "d_relevant_fraction": len(d_in_pool & relevant) / len(d_in_pool) if d_in_pool else None,
                     "source": {**source, "d_archives": d_sources}})
    total_in = sum(day["d_in_pool"] for day in days)
    total_relevant = sum(day["d_relevant_count"] for day in days)
    return {"days": days, "total": {"d_in_pool": total_in,
            "a_selected_d": sum(day["a_selected_d"] for day in days), "d_relevant_count": total_relevant,
            "d_relevant_fraction": total_relevant / total_in if total_in else None,
            "d_outside_all_pools": len(d_ids - all_pool),
            "source": {"runs": sources, "d_archives": d_sources}}}


def _audit_order(item):
    return sha256(item["paper_id"].encode("utf-8")).hexdigest(), item["paper_id"]


def _note_audit(conn, records, state_path):
    candidates = {}
    for record in records:
        for paper in _selected(record):
            paper_id = paper["id"].removeprefix("arxiv:")
            rows = conn.execute("SELECT id,paper_id,content,provenance_json FROM paper_notes WHERE kind='four-part' "
                                "AND json_extract(provenance_json,'$.run_id')=? ORDER BY id DESC", (record["run_id"],))
            for note_id, stored_id, content, provenance in rows:
                if stored_id.removeprefix("arxiv:") != paper_id:
                    continue
                candidate = candidates.setdefault(stored_id, {"paper_id": stored_id, "title": paper["title"],
                                                               "four_part": json.loads(content), "sources": []})
                candidate["sources"].append({"run_id": record["run_id"], "state_file": str(state_path),
                                              "table": "paper_notes", "note_id": note_id,
                                              "provenance": json.loads(provenance)})
                break
    return sorted(candidates.values(), key=_audit_order)[:10]


def evaluate(qrels_path, data_dir, run_ids, *, d_archives=()) -> dict:
    qrels_source = _file_source(qrels_path)
    qrels, directions = load_qrels(qrels_path)
    state_path = Path(data_dir).expanduser().resolve() / "assistant_state.db"
    with closing(open_state(state_path)) as conn:
        records = [get_run(conn, run_id) for run_id in run_ids]
        if any(record is None for record in records):
            raise ValueError("有运行编号不存在")
        if len({record["day"] for record in records}) != len(records):
            raise ValueError("同一提交日只能指定一次运行，避免重复计算单位")
        sources = [_run_source(record, state_path, qrels_source) for record in records]
        units = [unit for record, source in zip(records, sources) for unit in _units(record, directions, qrels, source)]
        selected = [_selection_metrics(record, qrels, source) for record, source in zip(records, sources)]
        tokens = {name: {} for name in ("rank", "four-part", "deep-dive", "merge")}
        for record in records:
            for name, counts in record["tokens_json"].items():
                for key, value in counts.items():
                    tokens.setdefault(name, {})[key] = tokens.setdefault(name, {}).get(key, 0) + value
        selection_mean = {}
        for metric in ("precision@selected", "recall_grade2@selected"):
            values = [day[metric] for day in selected if day[metric] is not None]
            selection_mean[metric] = sum(values) / len(values) if values else None
        return {"units": units, "mean": _mean_metrics(units),
                "supplement_without_game_ai": {"label": "补充：去掉 game ai", **_mean_metrics(
                    [unit for unit in units if unit["direction"] != "game ai"])},
                "selection": {"days": selected, "mean": selection_mean, "source": sources},
                "d_overlap": _d_overlap(records, qrels, d_archives, sources),
                "note_audit": _note_audit(conn, records, state_path),
                "tokens": {"runs": [{"run_id": record["run_id"], "counts": record["tokens_json"], "source": source}
                                     for record, source in zip(records, sources)], "total": tokens, "source": sources},
                "notes": ["精排按模型判定的单一方向评测，会漏计同时相关但被分给其他方向的论文。",
                          "仅三天、一个标注人、一次运行；这些读数是观察，不做显著性检验。",
                          "usage_estimated 的事件未保存估算 token 数，token 合计仅累加已报告用量。"]}


def cli(argv=None):
    parser = argparse.ArgumentParser(description="每日推荐的预登记评测读数")
    parser.add_argument("--qrels", required=True, type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--runs", required=True, nargs="+")
    parser.add_argument("--d-archives", nargs="*", default=[], type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    result = evaluate(args.qrels, args.data_dir, args.runs, d_archives=args.d_archives)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    cli()
