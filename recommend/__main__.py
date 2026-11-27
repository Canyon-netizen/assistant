"""推荐与补笔记命令行；密钥只用于构造客户端。"""
from __future__ import annotations

import argparse
import json
from contextlib import closing
from datetime import date
from pathlib import Path

from skills.router import LLMClient

from .pipeline import run_day, supplement_notes
from .state import get_run, open_state


def _model_arguments(parser):
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--budget-tokens", required=True, type=int)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument("--deep-dive-limit", type=int)


def _save_output(data_dir, result):
    path = data_dir / "recommend_runs" / (result["recommend_run_id"] + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return path


def cli(argv=None) -> None:
    parser = argparse.ArgumentParser(description="每日论文推荐与补笔记")
    commands = parser.add_subparsers(dest="command", required=True)
    daily = commands.add_parser("run")
    _model_arguments(daily)
    daily.add_argument("--day", required=True, type=date.fromisoformat)
    daily.add_argument("--pool-pages", nargs="+", type=Path)
    daily.add_argument("--refresh-pool", action="store_true")
    daily.add_argument("--no-notes", action="store_true")
    supplement = commands.add_parser("notes")
    _model_arguments(supplement)
    supplement.add_argument("--run", required=True, dest="run_id")
    args = parser.parse_args(argv)
    args.data_dir = args.data_dir.expanduser().resolve()
    if args.budget_tokens < 0 or (args.deep_dive_limit is not None and args.deep_dive_limit < 0):
        parser.error("预算和精读篇数不能为负数")
    key = args.api_key_file.read_text(encoding="utf-8").strip()
    if not key:
        parser.error("密钥文件为空")
    client = LLMClient(base_url=args.base_url, api_key=key, model=args.model)
    if args.command == "run":
        result = run_day(args.day, data_dir=args.data_dir, client=client, budget_tokens=args.budget_tokens,
                         notes=not args.no_notes, deep_dive_limit=args.deep_dive_limit,
                         pool_pages=args.pool_pages, refresh_pool=args.refresh_pool)
    else:
        result = supplement_notes(args.run_id, data_dir=args.data_dir, client=client,
                                  budget_tokens=args.budget_tokens, deep_dive_limit=args.deep_dive_limit)
    _save_output(args.data_dir, result)
    with closing(open_state(args.data_dir / "assistant_state.db")) as conn:
        record = get_run(conn, result["recommend_run_id"])
    selected = record["selection_json"]
    tokens = sum(item["tokens_in"] + item["tokens_out"] for item in record["tokens_json"].values())
    estimated = sum(item["usage_estimated"] for item in record["tokens_json"].values())
    print(f"状态：{record['status']}；池 {len(record['pool_json'].get('paper_ids', []))} 篇；"
          f"合池 {len(record['recall_json'].get('candidates', []))} 篇；"
          f"打分 {len(record['scores_json'].get('scores', {}))} 篇；"
          f"精读 {len(selected.get('deep_dive', []))} 篇；速览 {len(selected.get('quick_skim', []))} 篇；"
          f"token 合计 {tokens}（另有 {estimated} 次用量估算）；run_id={record['run_id']}")


if __name__ == "__main__":
    cli()
