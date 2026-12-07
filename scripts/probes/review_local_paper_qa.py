#!/usr/bin/env python3
"""导出或核对论文答案审核包；不调用生成/判分模型，不上传资料。"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--review', type=Path, help='已填写的审核模板；省略时全为未评')
    parser.add_argument('--out', type=Path, required=True, help='尚不存在的新私有目录')
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from scripts.probes.evaluate_local_paper_qa import read_cases
    from benchmarks.paper_qa_review import build_review_template, build_review_report, write_review_package
    try:
        cases = read_cases(args.cases)
        results = json.loads(args.results.read_text())
        metadata = json.loads(args.metadata.read_text())
        template = build_review_template(cases, results, metadata)
        review = json.loads(args.review.read_text()) if args.review else template
        report = build_review_report(cases, results, metadata, review)
        args.out.mkdir(parents=True, exist_ok=False)
        args.out.chmod(0o700)
        write_review_package(args.out, template, report)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        # 不输出原始解析器异常，避免把本地论文、路径或凭证带入终端日志。
        parser.exit(2, '审核未完成：' + type(exc).__name__ + '；检查题集、原文指纹、结果绑定和核对记录。\n')
    print(json.dumps({'normal_scoped': report['normal_scoped'],
        'fulltext_diagnostic': report['fulltext_diagnostic'], 'overall_understanding_score': None},
        ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
