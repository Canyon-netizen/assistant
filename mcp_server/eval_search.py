"""用人工金标评测 MCP 论文检索；直接调用检索器，不写检索日志。"""
from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import json
import math
import sys
from pathlib import Path


class RetrieverAdapter:
    """复用服务的检索设置，一次构造、多次查询。"""

    def __init__(self, db_path):
        from indexer.search import PaperRetriever

        self.retriever = PaperRetriever(db_path=str(Path(db_path).resolve()))

    def __call__(self, query, k):
        hits = self.retriever.retrieve(
            query, top_k=k, use_vector=False, max_per_paper=1)
        return [hit["paper_id"] for hit in hits]


def _input_error(path, line, reason):
    return ValueError(f"{path} 第 {line} 行：{reason}")


def _read_tsv(path, columns):
    """严格检查列数并保留行号；双引号是普通字符。"""
    rows = []
    line = 1
    try:
        with Path(path).open("r", encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)
            if next(reader, None) != list(columns):
                raise _input_error(path, 1, f"表头必须为 {'、'.join(columns)}，顺序也须一致")
            for line, values in enumerate(reader, 2):
                if len(values) != len(columns):
                    raise _input_error(path, line, f"列数应为 {len(columns)}，实际为 {len(values)}")
                row = dict(zip(columns, values))
                for name, value in row.items():
                    if not value.strip():
                        raise _input_error(path, line, f"{name} 不能为空")
                row["_line"] = line
                rows.append(row)
    except UnicodeError as exc:
        raise _input_error(path, line, "无法按 UTF-8 解码") from exc
    except OSError as exc:
        raise _input_error(path, line, f"无法读取文件：{exc}") from exc
    return rows


def load_inputs(queries_path, qrels_path, split_path, splits):
    """先校验全部输入，再检查被选查询是否有相关判断。"""
    queries = _read_tsv(queries_path, ("query_id", "need_id", "lang", "query"))
    judgments = _read_tsv(qrels_path, ("need_id", "paper_id", "grade"))
    assignments = _read_tsv(split_path, ("need_id", "split"))
    seen = set()
    for query in queries:
        line = query["_line"]
        if query["lang"] not in ("en", "zh"):
            raise _input_error(queries_path, line, "lang 只能是 en 或 zh")
        if query["query_id"] in seen:
            raise _input_error(queries_path, line, f"query_id 重复：{query['query_id']}")
        seen.add(query["query_id"])
    qrels = {}
    for row in judgments:
        line = row["_line"]
        if row["grade"] not in ("1", "2"):
            raise _input_error(qrels_path, line, "grade 只能是 1 或 2")
        relevant = qrels.setdefault(row["need_id"], {})
        if row["paper_id"] in relevant:
            raise _input_error(qrels_path, line,
                               f"重复判断：need_id={row['need_id']}、paper_id={row['paper_id']}")
        relevant[row["paper_id"]] = int(row["grade"])
    split_by_need = {}
    for row in assignments:
        line = row["_line"]
        if row["split"] not in ("dev", "holdout"):
            raise _input_error(split_path, line, "split 只能是 dev 或 holdout")
        if row["need_id"] in split_by_need:
            raise _input_error(split_path, line, f"need_id 重复：{row['need_id']}")
        split_by_need[row["need_id"]] = row["split"]
    selected = []
    for query in queries:
        need_id = query["need_id"]
        if need_id not in split_by_need:
            raise _input_error(queries_path, query["_line"],
                               f"need_id={need_id} 在 {split_path} 中找不到")
        if split_by_need[need_id] in splits:
            if not qrels.get(need_id):
                raise _input_error(queries_path, query["_line"],
                                   f"需求 {need_id} 在 {qrels_path} 中没有相关论文")
            selected.append({name: query[name] for name in ("query_id", "need_id", "lang", "query")})
    return selected, qrels


def dcg(grades):
    """第一个位置为 1；缺少的名次等价于等级为 0。"""
    return sum((2 ** grade - 1) / math.log2(rank + 1)
               for rank, grade in enumerate(grades, 1))


def _means(rows):
    """空组不伪造零分，JSON 用 null、终端用破折号。"""
    count = len(rows)
    return {"count": count,
            "recall_at_k": sum(row["recall_at_k"] for row in rows) / count if count else None,
            "ndcg_at_k": sum(row["ndcg_at_k"] for row in rows) / count if count else None}


def _difference(en, zh):
    return {"recall_at_k": zh["recall_at_k"] - en["recall_at_k"],
            "ndcg_at_k": zh["ndcg_at_k"] - en["ndcg_at_k"]}


def summarize(rows):
    """查询级宏平均；配对时先在需求内求各语言均值，再对需求求均值。"""
    by_lang = {lang: _means([row for row in rows if row["lang"] == lang])
               for lang in ("en", "zh")}
    by_need = {}
    for row in rows:
        by_need.setdefault(row["need_id"], []).append(row)
    pairs = []
    for need_id, group in by_need.items():
        en = _means([row for row in group if row["lang"] == "en"])
        zh = _means([row for row in group if row["lang"] == "zh"])
        if en["count"] and zh["count"]:
            pairs.append({"need_id": need_id, "en": en, "zh": zh,
                          "zh_minus_en": _difference(en, zh)})
    paired_en = _means([pair["en"] for pair in pairs])
    paired_zh = _means([pair["zh"] for pair in pairs])
    delta = _difference(paired_en, paired_zh) if pairs else {
        "recall_at_k": None, "ndcg_at_k": None}
    return {"by_lang": by_lang, "overall": _means(rows),
            "paired": {"need_count": len(pairs), "en": paired_en, "zh": paired_zh,
                       "zh_minus_en": delta, "by_need": pairs}}


def evaluate(queries, qrels, retrieve_fn, k):
    """qrels 为 {need_id: {paper_id: grade}}；去重后截断，不补发检索。"""
    if type(k) is not int or k < 1:
        raise ValueError("k 必须是正整数")
    rows = []
    for query in queries:
        relevant = {paper_id: grade for paper_id, grade in qrels.get(query["need_id"], {}).items()
                    if grade >= 1}
        if not relevant:
            raise ValueError(f"需求 {query['need_id']} 没有相关论文")
        paper_ids = list(dict.fromkeys(retrieve_fn(query["query"], k)))[:k]
        grades = [relevant.get(paper_id, 0) for paper_id in paper_ids]
        hits = sum(grade >= 1 for grade in grades)
        recall = hits / len(relevant)
        ideal_grades = sorted(relevant.values(), reverse=True)[:k]
        idcg = dcg(ideal_grades)
        actual_dcg = dcg(grades)
        ndcg = actual_dcg / idcg
        rows.append({"query_id": query["query_id"], "need_id": query["need_id"],
                     "lang": query["lang"], "query": query["query"],
                     "recall_at_k": recall, "ndcg_at_k": ndcg,
                     "hits": hits, "relevant_count": len(relevant),
                     "paper_ids": paper_ids, "grades": grades,
                     "dcg": actual_dcg, "idcg": idcg})
    return {"queries": rows, "summary": summarize(rows)}


def sha256_file(path):
    """流式读取大库，不把库文件载入内存。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def wal_state(db_path):
    """只观察 WAL；不存在时无摘要，空文件仍记录实际摘要。"""
    path = Path(str(Path(db_path).resolve()) + "-wal")
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return {"exists": False, "size": 0, "sha256": None}
    return {"exists": True, "size": size, "sha256": sha256_file(path)}


def _number(value):
    return "—" if value is None else f"{value:.3f}"


def print_table(report, stream):
    k = report["k"]
    print(f"查询ID\t语言\trecall@{k}\tnDCG@{k}\t命中数/相关数", file=stream)
    for row in report["queries"]:
        print(f"{row['query_id']}\t{row['lang']}\t{row['recall_at_k']:.3f}\t"
              f"{row['ndcg_at_k']:.3f}\t{row['hits']}/{row['relevant_count']}", file=stream)
    summary = report["summary"]
    for lang, row in summary["by_lang"].items():
        print(f"均值\t{lang}\t{_number(row['recall_at_k'])}\t"
              f"{_number(row['ndcg_at_k'])}\t查询数={row['count']}", file=stream)
    row = summary["overall"]
    print(f"全部均值\t—\t{_number(row['recall_at_k'])}\t"
          f"{_number(row['ndcg_at_k'])}\t查询数={row['count']}", file=stream)
    paired = summary["paired"]
    for label, key in (("配对英文", "en"), ("配对中文", "zh"), ("配对差值(zh − en)", "zh_minus_en")):
        row = paired[key]
        print(f"{label}\t—\t{_number(row['recall_at_k'])}\t"
              f"{_number(row['ndcg_at_k'])}\t需求数={paired['need_count']}", file=stream)


def _check_output(out, inputs):
    """输出不得覆盖输入或论文库，包括符号链接及硬链接别名。"""
    if out is None:
        return
    target = Path(out).resolve()
    for path in inputs:
        source = Path(path).resolve()
        if target == source or (target.exists() and target.samefile(source)):
            raise ValueError(f"--out 不得覆盖输入文件或论文库：{path}")


def main(argv=None, retrieve_fn=None):
    parser = argparse.ArgumentParser(description="用人工金标评测 MCP 论文检索（只读）")
    parser.add_argument("--papers-db", required=True)
    parser.add_argument("--queries", required=True)
    parser.add_argument("--qrels", required=True)
    parser.add_argument("--split", required=True)
    parser.add_argument("--splits", default="dev")
    parser.add_argument("--allow-holdout", action="store_true")
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("k 必须是正整数")
    splits = list(dict.fromkeys(part.strip() for part in args.splits.split(",")))
    if any(part not in ("dev", "holdout") for part in splits):
        parser.error("--splits 只能是 dev、holdout，多个值用逗号分隔")
    if "holdout" in splits and not args.allow_holdout:
        parser.error("留出集是封存的，不能随手跑；评测 holdout 必须显式加 --allow-holdout")
    try:
        paths = {"queries": args.queries, "qrels": args.qrels,
                 "split": args.split, "papers_db": args.papers_db}
        _check_output(args.out, paths.values())
        queries, qrels = load_inputs(args.queries, args.qrels, args.split, splits)
        files = {name: {"path": str(Path(path).resolve()), "sha256": sha256_file(path)}
                 for name, path in paths.items()}
        before = files["papers_db"]["sha256"]
        wal_before = wal_state(args.papers_db)
        owns_retriever = retrieve_fn is None
        if owns_retriever:
            retrieve_fn = RetrieverAdapter(args.papers_db)
        try:
            result = evaluate(queries, qrels, retrieve_fn, args.k)
        finally:
            if owns_retriever:
                # 释放默认检索器和残留连接，让 SQLite 完成关闭时的 WAL 回写。
                retrieve_fn = None
                gc.collect()
        after = sha256_file(args.papers_db)
        wal_after = wal_state(args.papers_db)
        wal_changed = (wal_after["exists"] and wal_after["size"] > 0
                       and (not wal_before["exists"]
                            or wal_after["sha256"] != wal_before["sha256"]))
        if wal_changed:
            parser.exit(3, f"错误：论文库 {args.papers_db} 在评测时被改了，"
                        "WAL 里有没合并的写入；本次结果不输出。\n")
        if before != after:
            parser.exit(3, f"错误：论文库 {args.papers_db} 在评测时被改了，sha256 前后不一致；"
                        "本次结果不输出。\n")
        files["papers_db"].update(sha256_before=before, sha256_after=after,
                                 wal_before=wal_before, wal_after=wal_after)
        report = {"k": args.k, "splits": splits,
                  "retrieval_settings": {"use_vector": False, "max_per_paper": 1},
                  "files": files, "database_unchanged": before == after and not wal_changed, **result}
        serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            with Path(args.out).open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(serialized + "\n")
            print_table(report, sys.stdout)
        else:
            # stdout 保持为完整 JSON，小表仍在终端显示。
            print(serialized)
            print_table(report, sys.stderr)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return report


if __name__ == "__main__":
    main()
