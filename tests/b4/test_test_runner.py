"""Tests for test_runner skill.

## ⚠⚠ 2026-10-23：**不许拿本仓根当目标**（一条会让 CI 挂掉的判据）

原来这条用例是：

    result = test_runner.run(target=".", auto_detect=True)

⚖ `target="."` 就是**本仓根** ⇒ ⇒ `skills/code/test_runner.py` 会**再起一个 pytest**
⇒ ⇒ 子 pytest 收集到 **16,829 条**判据 ⇒ ⇒ 其中**又包含这条用例**
⇒ ⇒ 再起一个 ⇒ ⇒ **指数级展开**。

⚖⚠ **症状长得像「这条用例很慢」**，而真因是**自递归**。
⚖⚠⚠ **在 CI 里它一定会炸**：CI 装了 `requirements-dev.txt` ⇒ **`pytest` 一定在 PATH 上**
⇒ ⇒ 子进程**起得来** ⇒ ⇒ 那时这条用例会把 CI 的 `make test` 拖死
⇒ ⇒ 而本地若**没有**把 `.venv/bin` 放进 PATH，`pytest` 命令**找不到**
⇒ ⇒ `FileNotFoundError` 被接住 ⇒ ⇒ **0.7 秒就过**
⇒ ⇒ **本地绿、CI 挂**，而且没有任何一条判据守着这件事。

⇒ 现在：① 目标换成 **tmp 树**（与同目录 `test_code_metrics.py` 2026-10-02 的修法一致）；
② 另加两条判据，把**产品侧**的两个性质钉住：
「两次调用都必须带同一个 target」与「自递归必须被掐断」。
"""
import pytest
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.code import test_runner


class TestTestRunner:
    def test_test_runner_nonexistent_target(self):
        """Test with non-existent target."""
        result = test_runner.run(target="/tmp/does_not_exist_12345")
        assert "success" in result

    def test_test_runner_with_pytest(self):
        """Test with pytest tool."""
        result = test_runner.run(target="/tmp", tool="pytest")
        assert "success" in result

    def test_test_runner_with_vitest(self):
        """Test with vitest tool."""
        result = test_runner.run(target="/tmp", tool="vitest")
        assert "success" in result

    def test_test_runner_auto_detect(self, tmp_path):
        """⚠⚠ **2026-10-23**：目标必须是 **tmp 树**，不许是本仓根。

        ⚖ 原来拿 `target="."` ⇒ ⇒ 子 pytest 在**仓根**上收集 **16,829 条**判据
        ⇒ ⇒ 其中又包含本用例 ⇒ ⇒ **指数级展开**（见模块 docstring）。
        """
        (tmp_path / "test_sample.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8")
        result = test_runner.run(target=str(tmp_path), auto_detect=True)
        assert "success" in result

    def test_detect_framework(self):
        """Test framework detection."""
        # Should default to pytest
        framework = test_runner._detect_test_framework("/tmp/test.py")
        assert framework == "pytest"

    def test_invalid_tool(self):
        """Test with invalid tool."""
        result = test_runner.run(target="/tmp", tool="nonexistent")
        assert result["success"] is False

    def test_register(self):
        """Test register function."""
        registration = test_runner.register()
        assert registration["name"] == "test_runner"
        assert registration["version"] == "1.0.0"


# ── 产品侧的性质：目标必须带全、递归必须掐断 ────────────────────────


def _假跑(记录):
    """假装跑了一次 subprocess，只把 argv 记下来。"""

    def 跑(cmd, **kw):
        记录.append(list(cmd))
        return subprocess.CompletedProcess(
            args=list(cmd), returncode=0,
            stdout="tests/test_x.py::test_a PASSED\n1 passed in 0.01s\n",
            stderr="")

    return 跑


def test_两次调用都必须带同一个target(monkeypatch, tmp_path):
    """🔴 **产品缺陷（2026-10-23 实测修）**：第二次调用**没带 target**。

    ⚖ 原来第二次（取 JSON 报告）写的是：

        json_cmd = ["pytest", "--json-report", "--json-report-file=/dev/stdout"]
        subprocess.run(json_cmd + (options or []), cwd=os.getcwd())

    ⚖⚠ **没带 target ⇒ pytest 按当前目录跑**
    ⇒ ⇒ `run(target="某个目录")` 也会**顺手把当前目录整跑一遍**
    ⇒ ⇒ 在本仓里 = **16,829 条**判据。
    ⇒ ⇒ 本条钉住：**两次调用的 argv 里都必须有那个 target**。
    """
    记录 = []
    monkeypatch.setattr(test_runner.subprocess, "run", _假跑(记录))
    test_runner.run(target=str(tmp_path), tool="pytest")

    assert len(记录) >= 2, "只起了一次进程 ⇒ 这次调用没走到取 JSON 报告那步：%r" % 记录
    for cmd in 记录:
        assert str(tmp_path) in cmd, (
            "这次调用**没带 target** ⇒ pytest 会按**当前目录**跑（= 整仓）：\n  %r"
            % cmd)


def test_自递归必须被掐断(monkeypatch, tmp_path):
    """🔴 **自递归必须封顶**（2026-10-23 实测加）。

    ⚖ 本 skill 会**再起一个 pytest**；若目标里又包含本仓的判据
    ⇒ ⇒ 子 pytest 会再起一个 ⇒ ⇒ **指数级展开**。

    ⚖⇒ ⇒ 子进程带一个标记（`CHILD_MARKER`），
    **已经身处子进程时就不许再起一层** ⇒ ⇒ 递归深度**封顶 1**。
    ⚖ 最坏情况从「无穷展开」变成「跑一遍全仓」。
    """
    monkeypatch.setenv(test_runner.CHILD_MARKER, "1")
    记录 = []
    monkeypatch.setattr(test_runner.subprocess, "run", _假跑(记录))
    result = test_runner.run(target=str(tmp_path), tool="pytest")

    assert result.get("success") is False, (
        "已经在子进程里了还照跑 ⇒ ⇒ 递归没有封顶：%r" % result)
    assert 记录 == [], "已经在子进程里了还起了进程 ⇒ ⇒ 递归没有封顶：%r" % 记录


def test_正常调用不受标记影响(monkeypatch, tmp_path):
    """⚖ **反向那一半**：没有标记时**必须照跑**。

    ⚖⚠ 这一条比上一条更重要：光有「会拒绝」的判据，会把
    「永远拒绝、什么都不跑」也判成绿 ⇒ ⇒ 必须钉住「正常时照跑」。
    """
    monkeypatch.delenv(test_runner.CHILD_MARKER, raising=False)
    记录 = []
    monkeypatch.setattr(test_runner.subprocess, "run", _假跑(记录))
    result = test_runner.run(target=str(tmp_path), tool="pytest")

    assert 记录, "没有标记时**一次进程都没起** ⇒ ⇒ 这条技能已经不能用了"
    assert result.get("success") is True, result
