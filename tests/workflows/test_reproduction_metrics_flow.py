"""原始复现模板串真实 git/实验命令/数字核对，不借模型制造数字。"""
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from skills.registry import SkillRegistry
from workflows.engine import run_workflow
from workflows.history import RunHistory

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "workflows/templates/repro_bench.yaml"


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    repository = tmp_path / "source"; repository.mkdir()
    (repository / "README.md").write_text("仅使用 Python 标准库的合成分类实验夹具。")
    # 实际计算 9/10，输出声明条件与本次测量；没有网络、下载或安装。
    (repository / "experiment.py").write_text('''import json
labels = [0, 1] * 5
predictions = [0, 1] * 4 + [1, 1]
accuracy = sum(a == b for a, b in zip(labels, predictions)) / len(labels)
print("RESEARCH_METRICS: " + json.dumps({"schema_version": 1,
 "conditions": {"dataset": "synthetic-v1", "split": "test", "seed": 42},
 "metrics": [{"name": "accuracy", "unit": "fraction", "value": accuracy}]}))
''')
    for arguments in (["init", "-q"], ["add", "README.md", "experiment.py"],
            ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"]):
        subprocess.run(["git", *arguments], cwd=repository, check=True, capture_output=True, timeout=10)
    reference = {"schema_version": 1, "conditions": {"dataset": "synthetic-v1", "split": "test", "seed": 42},
        "metrics": [{"name": "accuracy", "unit": "fraction", "value": 0.9, "atol": 0,
                     "rtol": 0, "source": "合成实验参照，非论文"}]}
    path = tmp_path / "reference.json"; path.write_text(json.dumps(reference))
    params = {"repo_url": str(repository), "workdir": str(tmp_path / "clone"),
              "run_command": shlex.quote(sys.executable) + " experiment.py", "dry_run": "false",
              "repro_venv": "false", "reference_metrics": str(path)}
    return params, reference, path


@pytest.mark.parametrize("case,expected", [("same", "verified"), ("deviation", "deviation"),
    ("condition", "unverified"), ("dry_run", "unverified"), ("no_reference", "unverified")])
def test_original_template_keeps_numeric_artifact_without_llm(experiment, case, expected):
    params, reference, path = experiment
    if case == "deviation": reference["metrics"][0]["value"] = 0.95
    if case == "condition": reference["conditions"]["split"] = "train"
    if case == "dry_run": params["dry_run"] = "true"
    if case == "no_reference": params["reference_metrics"] = ""
    path.write_text(json.dumps(reference))
    run = run_workflow(str(TEMPLATE), params, registry=SkillRegistry.from_dir(ROOT / "skills"), llm=None)
    check = run.step("metrics_check")
    assert check.result["status"] == expected
    assert Path(check.output_path).is_file() and "复现指标核对" in Path(check.output_path).read_text()
    assert run.step("report").status == "skipped" and not run.step("report").output_path
    assert run.status == "partial"  # 缺候选仓库、benchmark、模型报告，不能称全任务完成。
    if case == "same":
        assert check.status == "ok" and check.accept == "passed" and not check.warning
        assert check.result["rows"][0]["delta"] == "0.0"
        assert run.step("run_repro").result["metrics_capture"]["data"]["metrics"][0]["value"] == 0.9
    else:
        assert check.status == "ok" and check.warning and check.accept == "failed"
    # 账本只存验收与产物引用；重新读不丢核对表，也不复制输入和完整结果。
    saved = RunHistory().get(run.run_id)
    persisted = next(s for s in saved["steps"] if s["id"] == "metrics_check")
    assert persisted["output_path"] == check.output_path and persisted["status"] == check.status
    assert str(path) not in json.dumps(saved) and "RESEARCH_METRICS:" not in json.dumps(saved)


def test_model_report_receives_computed_comparison(experiment):
    params, _, _ = experiment
    class Model:
        def __init__(self): self.inputs = []
        def chat(self, *args, **kwargs):
            self.inputs.append(kwargs.get("user", args[-1] if args else ""))
            return "## 1. 实际执行\n" + "合成夹具实际运行；只核对显式参照，其他研究证据仍缺。" * 80
    model = Model()
    run_workflow(str(TEMPLATE), params, registry=SkillRegistry.from_dir(ROOT / "skills"), llm=model)
    assert len(model.inputs) == 1
    prompt = str(model.inputs[0])
    assert '"status": "verified"' in prompt and '"delta": "0.0"' in prompt
    assert "确定性指标核对" in prompt and "不得从日志猜数" in prompt
