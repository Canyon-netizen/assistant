"""遥测与训练池的单元测试（G-010 / G-011）。

用环境变量把两个目录指向临时路径，避免污染 ~/.assistant。
"""
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# 在 import 前把目录指到临时位置
_TMP = tempfile.mkdtemp(prefix="assistant_test_")
os.environ["TELEMETRY_DIR"] = os.path.join(_TMP, "telemetry")
os.environ["TRAINING_POOL_DIR"] = os.path.join(_TMP, "pool")

from telemetry.collector import TelemetryCollector  # noqa: E402
from training.pool import add_sample, export_all, from_feedback, from_skill_outcome, stats  # noqa: E402


# ────────── telemetry ──────────

def test_telemetry_default_off():
    tel = TelemetryCollector()
    assert tel.enabled is False
    tel.record("chat_turn", latency_ms=100)          # 未同意 → 静默丢弃
    events = Path(os.environ["TELEMETRY_DIR"]) / "events.jsonl"
    assert not events.exists()


def test_telemetry_records_when_enabled():
    tel = TelemetryCollector()
    tel.set_enabled(True)
    tel.record("skill_call", skill="arxiv_search", skill_ok=True,
               latency_ms=200, content="SECRET MESSAGE", file_path="/Users/x/secret.pdf")
    events = Path(os.environ["TELEMETRY_DIR"]) / "events.jsonl"
    assert events.exists()
    row = json.loads(events.read_text().strip().split("\n")[-1])
    assert row["skill"] == "arxiv_search"
    # 白名单外字段被丢弃
    assert "content" not in row and "file_path" not in row
    tel.set_enabled(False)


def test_telemetry_delete_all():
    tel = TelemetryCollector()
    tel.set_enabled(True)
    tel.record("chat_turn", latency_ms=1)
    assert tel.delete_all() >= 1
    tel.set_enabled(False)


# ────────── training pool ──────────

def test_pool_requires_consent():
    """未同意遥测时入池被拒。"""
    from telemetry.collector import TEL
    TEL.set_enabled(False)
    ok = add_sample("sft_positive", [{"role": "user", "content": "q"},
                                     {"role": "assistant", "content": "a"}])
    assert ok is False


def test_pool_add_and_dedupe():
    from telemetry.collector import TEL
    TEL.set_enabled(True)
    msgs = [{"role": "user", "content": "问题1"}, {"role": "assistant", "content": "回答1"}]
    assert from_feedback(msgs, "like") is True
    assert from_feedback(msgs, "like") is False      # 去重
    s = stats()
    assert s.get("sft_positive", 0) >= 1


def test_pool_skill_fix_golden_sample():
    from telemetry.collector import TEL
    TEL.set_enabled(True)
    ok = from_skill_outcome("pdf_parser", {"path": "a.pdf"}, "错误输出",
                            ok=False, fixed_output="修复后的输出")
    assert ok is True
    assert stats().get("skill_fix", 0) >= 1


def test_pool_export(tmp_path=None):
    import tempfile
    dest = tempfile.mkdtemp(prefix="pool_export_")
    n = export_all(dest)
    assert n >= 1


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
