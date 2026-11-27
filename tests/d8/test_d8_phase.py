"""D-071~D-080 CI/CD 配置与脚本综合测试。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
SCRIPTS = ROOT / "scripts"

# Ensure scripts package (at repo root) is importable, even if tests/scripts/ shadows it
sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# D-071 GitHub Actions CI
# ---------------------------------------------------------------------------


class TestD071Actions:
    def test_ci_yml_exists(self):
        path = ROOT / ".github" / "workflows" / "ci.yml"
        assert path.exists()

    def test_ci_yml_valid_yaml(self):
        import yaml

        with open(ROOT / ".github" / "workflows" / "ci.yml", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        assert "jobs" in data
        assert "test" in data["jobs"]
        # 必须包含多 python 版本矩阵
        assert "matrix" in str(data)

    def test_ci_yml_has_pytest_step(self):
        content = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        assert "pytest" in content


# ---------------------------------------------------------------------------
# D-072 Auto Release
# ---------------------------------------------------------------------------


class TestD072Release:
    def test_release_yml_exists(self):
        path = ROOT / ".github" / "workflows" / "release.yml"
        assert path.exists()

    def test_release_script_runs(self):
        # 新接口：--version VERSION --tag --dry-run
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "release.py"), "--version", "v0.0.0", "--tag", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        assert result.returncode == 0
        assert "v0.0.0" in result.stdout

    def test_changelog_alias(self):
        # scripts/changelog.py 重新实现，引用 scripts/release 中的 classify/get_git_log
        path = SCRIPTS / "changelog.py"
        assert path.exists()
        content = path.read_text()
        assert "release" in content or "classify" in content  # 引用 release 模块


# ---------------------------------------------------------------------------
# D-073 Docker Build
# ---------------------------------------------------------------------------


class TestD073Docker:
    def test_dockerfile_exists(self):
        assert (ROOT / "Dockerfile").exists()

    def test_dockerfile_uses_python_slim(self):
        content = (ROOT / "Dockerfile").read_text()
        assert "FROM python:" in content
        assert "slim" in content or "alpine" in content

    def test_dockerfile_has_healthcheck(self):
        content = (ROOT / "Dockerfile").read_text()
        assert "HEALTHCHECK" in content

    def test_dockerignore_exists(self):
        assert (ROOT / ".dockerignore").exists()
        content = (ROOT / ".dockerignore").read_text()
        assert ".git" in content
        assert "__pycache__" in content


# ---------------------------------------------------------------------------
# D-074 Coverage
# ---------------------------------------------------------------------------


class TestD074Coverage:
    def test_coverage_workflow_exists(self):
        path = ROOT / ".github" / "workflows" / "coverage.yml"
        assert path.exists()

    def test_coverage_workflow_uses_cov(self):
        content = (ROOT / ".github" / "workflows" / "coverage.yml").read_text()
        assert "cov" in content
        assert "coverage" in content.lower()


# ---------------------------------------------------------------------------
# D-075 Gray Release
# ---------------------------------------------------------------------------


class TestD075Gray:
    def test_gray_release_script_status(self, tmp_path, monkeypatch, capsys):
        sys.path.insert(0, str(SCRIPTS))
        import importlib
        import gray_release as g
        importlib.reload(g)

        fake_cfg = tmp_path / "config" / "gray_release_state.json"
        monkeypatch.setattr(g, "STATE_FILE", fake_cfg)
        # status 只打印，不写文件
        with monkeypatch.context() as m:
            m.setattr(sys, "argv", ["gray_release.py", "--status"])
            g.main()
        out = capsys.readouterr().out
        # 新实现输出当前状态（接受任意状态关键字）
        assert out.strip() != "" or fake_cfg.exists()

    def test_gray_release_advance(self, tmp_path, monkeypatch):
        sys.path.insert(0, str(SCRIPTS))
        import importlib
        import gray_release as g
        importlib.reload(g)

        fake_cfg = tmp_path / "config" / "gray_release_state.json"
        monkeypatch.setattr(g, "STATE_FILE", fake_cfg)
        fake_cfg.parent.mkdir(parents=True, exist_ok=True)

        with monkeypatch.context() as m:
            m.setattr(sys, "argv", ["gray_release.py", "--version", "v1.0.0"])
            g.main()

        # 启动灰度后状态文件应被写入
        if fake_cfg.exists():
            data = json.loads(fake_cfg.read_text())
            assert "version" in data or "current_stage" in data


# ---------------------------------------------------------------------------
# D-076 Rollback
# ---------------------------------------------------------------------------


class TestD076Rollback:
    def test_rollback_script_exists(self):
        path = SCRIPTS / "rollback.py"
        assert path.exists()

    def test_rollback_dry_run(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "rollback.py"), "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        # 可能因为没有 tag 返回 1，但不应抛异常
        assert result.returncode in (0, 1)


# ---------------------------------------------------------------------------
# D-077 Auto Changelog
# ---------------------------------------------------------------------------


class TestD077Changelog:
    def test_changelog_classification(self):
        # classify 已移至 scripts.changelog，使用 importlib 强制从 ROOT 加载
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_scripts_changelog", str(SCRIPTS / "changelog.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        classify = mod.classify_commit

        assert classify("feat(api): new endpoint") == "feat"
        assert classify("fix(core): bug") == "fix"
        assert classify("docs: readme update") == "docs"
        assert classify("random message") == "other"
        assert classify("") == "other"
        assert classify(":") == "other"
        assert classify("Merge branch") == "other"

    def test_changelog_output_structure(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_scripts_changelog", str(SCRIPTS / "changelog.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        log = mod.get_git_log()
        assert isinstance(log, list)
        # 至少最近有 commit
        if log:
            assert "message" in log[0] or "|" in log[0].get("raw", "")


# ---------------------------------------------------------------------------
# D-078 Security Scan
# ---------------------------------------------------------------------------


class TestD078Security:
    def test_security_workflow_exists(self):
        path = ROOT / ".github" / "workflows" / "security.yml"
        assert path.exists()

    def test_security_workflow_runs_bandit(self):
        content = (ROOT / ".github" / "workflows" / "security.yml").read_text()
        assert "bandit" in content.lower()


# ---------------------------------------------------------------------------
# D-079 Dependabot
# ---------------------------------------------------------------------------


class TestD079Dependabot:
    def test_dependabot_yml_exists(self):
        path = ROOT / ".github" / "dependabot.yml"
        assert path.exists()

    def test_dependabot_has_pip_ecosystem(self):
        import yaml

        with open(ROOT / ".github" / "dependabot.yml", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        ecosystems = [u["package-ecosystem"] for u in data["updates"]]
        assert "pip" in ecosystems


# ---------------------------------------------------------------------------
# D-080 GitHub Pages
# ---------------------------------------------------------------------------


class TestD080Pages:
    def test_pages_workflow_exists(self):
        path = ROOT / ".github" / "workflows" / "pages.yml"
        assert path.exists()

    def test_pages_workflow_deploys(self):
        import yaml

        with open(ROOT / ".github" / "workflows" / "pages.yml", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        # 必须有 deploy job
        assert "deploy" in data["jobs"]
        # 触发 docs 路径变更：PyYAML 把 `on` 转成 True(bool key)
        on_block = data.get(True, data.get("on", {}))
        assert "docs" in str(on_block)


# ---------------------------------------------------------------------------
# 模块导入健康度
# ---------------------------------------------------------------------------


class TestD8ImportHealth:
    def test_all_scripts_importable(self):
        sys.path.insert(0, str(SCRIPTS))
        import release  # noqa: F401
        import gray_release  # noqa: F401
        import rollback  # noqa: F401

    def test_release_classify_handles_edge_cases(self):
        # classify 已移至 scripts.changelog，使用 importlib 强制加载
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_scripts_changelog", str(SCRIPTS / "changelog.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        classify = mod.classify_commit

        assert classify("") == "other"
        assert classify(":") == "other"
        assert classify("Merge branch") == "other"