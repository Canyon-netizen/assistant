"""离线 wheel 与实际计算指标的 Git 夹具；不下载、不依赖包构建工具。"""
import base64
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path


def make_project(root: Path, *, git=False):
    root.mkdir(parents=True, exist_ok=True)
    wheels = root / "wheels"; wheels.mkdir()
    files = {
        "repro_fixture_lib/__init__.py": b"def accuracy():\n    labels = [0, 1] * 5\n    predictions = [0, 1] * 4 + [1, 1]\n    return sum(a == b for a, b in zip(labels, predictions)) / len(labels)\n",
        "repro_fixture_lib-0.0.1.dist-info/METADATA": b"Metadata-Version: 2.1\nName: repro-fixture-lib\nVersion: 0.0.1\n",
        "repro_fixture_lib-0.0.1.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: offline-fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    records = [f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')},{len(data)}"
               for name, data in files.items()]
    record = "repro_fixture_lib-0.0.1.dist-info/RECORD"
    files[record] = ("\n".join(records + [record + ",,"]) + "\n").encode()
    with zipfile.ZipFile(wheels / "repro_fixture_lib-0.0.1-py3-none-any.whl", "w") as wheel:
        for name, data in files.items(): wheel.writestr(name, data)
    (root / "requirements.txt").write_text("--no-index\n--find-links wheels\nrepro-fixture-lib==0.0.1\n")
    (root / "README.md").write_text("离线合成分类实验，计算 9/10；不是真实论文。", encoding="utf-8")
    (root / "experiment.py").write_text('''import json, os, sys, subprocess
from pathlib import Path
import repro_fixture_lib
path = Path("execution.json")
count = json.loads(path.read_text())["count"] + 1 if path.exists() else 1
path.write_text(json.dumps({"count": count, "prefix": sys.prefix, "base_prefix": sys.base_prefix,
    "executable": sys.executable, "dependency": repro_fixture_lib.__file__,
    "virtual_env": os.environ.get("VIRTUAL_ENV"), "python_version": sys.version.split()[0],
    "python3_prefix": subprocess.check_output(["python3", "-c", "import sys; print(sys.prefix)"], text=True).strip(),
    "pip_version": subprocess.check_output(["pip", "--version"], text=True).strip()}))
print("RESEARCH_METRICS: " + json.dumps({"schema_version": 1,
 "conditions": {"dataset": "synthetic-v1", "split": "test", "seed": 42},
 "metrics": [{"name": "accuracy", "unit": "fraction", "value": repro_fixture_lib.accuracy()}]}))
''')
    if git:
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "离线实验夹具"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=10)
    return root


def make_reference(path: Path):
    path.write_text(json.dumps({"schema_version": 1,
        "conditions": {"dataset": "synthetic-v1", "split": "test", "seed": 42},
        "metrics": [{"name": "accuracy", "unit": "fraction", "value": 0.9,
                     "atol": 0, "rtol": 0, "source": "合成实验参照，非论文"}]}))
    return path
