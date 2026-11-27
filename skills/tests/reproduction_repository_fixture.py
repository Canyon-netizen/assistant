"""有两版真实提交的本地仓库，两个版本算出的数值相同，来源须单独核对。"""
import subprocess
from pathlib import Path


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, stderr=subprocess.PIPE).strip()


def source_repository(root: Path):
    root.mkdir(parents=True)
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q", str(root)], check=True, capture_output=True)
    (root / "README.md").write_text("仅用于仓库来源与版本验收的标准库合成实验。")
    (root / "settings.txt").write_text("seed=42")
    commits = []
    for version in ("v1", "v2"):
        (root / "experiment.py").write_text('''import json
from pathlib import Path
path = Path("execution.json")
count = json.loads(path.read_text())["count"] + 1 if path.exists() else 1
path.write_text(json.dumps({"count": count, "version": VERSION}))
labels = [0, 1] * 5
predictions = [0, 1] * 4 + [1, 1]
accuracy = sum(a == b for a, b in zip(labels, predictions)) / len(labels)
print("RESEARCH_METRICS: " + json.dumps({"schema_version": 1,
 "conditions": {"dataset": "synthetic-v1", "split": "test", "seed": 42},
 "metrics": [{"name": "accuracy", "unit": "fraction", "value": accuracy}]}))
'''.replace("VERSION", repr(version)))
        git(root, "add", ".")
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", version)
        commits.append(git(root, "rev-parse", "HEAD"))
    git(root, "branch", "legacy", commits[0]); git(root, "tag", "v1", commits[0])
    return root, commits


def clone(source, target):
    subprocess.run(["git", "clone", "-q", str(source), str(target)], check=True, capture_output=True)
    return target
