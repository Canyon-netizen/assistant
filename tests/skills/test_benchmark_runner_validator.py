#!/usr/bin/env python3
# tests/skills/test_benchmark_runner_validator.py
#
# 为什么钉：2026-10-01 实测，metrics 写成
#   metrics: [{name: bleu, higher_is_better: true}]
# 这种**带参数的常见写法**时，validate_config 里的
# `m not in VALID_METRICS` 抛 `TypeError: unhashable type: 'dict'` ——
# 校验器自己崩在待校验对象上。
#
# validator 的职责恰恰是对坏输入**返回**错误。抛异常的话，调用方
# （run / CLI / 工作流步骤）拿不到那条本该给出的可读报错，
# 用户看到的是一段与配置无关的 TypeError 栈。
"""配置校验器对坏输入必须返回错误，不能崩。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research.benchmark_runner import VALID_METRICS, run  # noqa: E402


def _write(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return str(p)


def test_dict格式的metrics_不能把校验器搞崩(tmp_path):
    """2026-10-01 实测崩溃的那一份配置。"""
    p = _write(tmp_path, "dict.yaml",
               "models:\n  - id: base\n    cmd: 'echo'\n"
               "tasks:\n  - name: t\n"
               "metrics:\n  - name: bleu\n    higher_is_better: true\n")
    r = run(config=p, validate_only=True)      # 崩了就是 bug
    assert r["valid"] is False
    assert any("metrics 必须是字符串列表" in e for e in r["errors"]), r["errors"]


def test_报错要说清可选值(tmp_path):
    p = _write(tmp_path, "d.yaml",
               "models:\n  - id: base\n    cmd: 'echo'\n"
               "tasks:\n  - name: t\n"
               "metrics:\n  - name: bleu\n")
    r = run(config=p, validate_only=True)
    joined = " ".join(r["errors"])
    assert "accuracy" in joined, "必须把可选指标列出来"
    # 也要说明「带参数的写法暂不支持」—— 用户会以为自己写对了
    assert "higher_is_better" in joined


def test_未知指标仍然是可读的报错(tmp_path):
    p = _write(tmp_path, "u.yaml",
               "models:\n  - id: base\n    cmd: 'echo'\n"
               "tasks:\n  - name: t\n"
               "metrics:\n  - perplexity\n")
    r = run(config=p, validate_only=True)
    assert r["valid"] is False
    assert any("未知 metrics" in e for e in r["errors"])


def test_bleu不在白名单里_这件事要说清(tmp_path):
    """用户最可能用的指标偏偏不在白名单。不说清楚他会一直试。"""
    assert "bleu" not in VALID_METRICS, "若已加入白名单，请更新本用例"
    p = _write(tmp_path, "b.yaml",
               "models:\n  - id: base\n    cmd: 'echo'\n"
               "tasks:\n  - name: t\n"
               "metrics:\n  - bleu\n")
    r = run(config=p, validate_only=True)
    joined = " ".join(r["errors"])
    assert "bleu" in joined and "accuracy" in joined


@pytest.mark.parametrize("body", [
    "",
    "just a string",
    "models: 123\ntasks: 456\nmetrics: 789\n",
    "models:\n  - notadict\ntasks:\n  - name: t\nmetrics:\n  - accuracy\n",
])
def test_各种坏配置都不能崩(tmp_path, body):
    p = _write(tmp_path, "bad.yaml", body)
    r = run(config=p, validate_only=True)      # 只关心不抛异常
    assert "valid" in r and isinstance(r["errors"], list)
