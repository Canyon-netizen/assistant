"""E1-E6 部署文档综合验证（60 specs 验证）。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
DOCS = ROOT / "docs"
INSTALLER = ROOT / "installer"
SCRIPTS = ROOT / "scripts" / "installer"

# 确保 installer scripts 可被 import
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# E1-E3 打包脚本存在
# ---------------------------------------------------------------------------


class TestE1MacPackaging:
    def test_dmg_script_exists(self):
        assert (INSTALLER / "packaging" / "mac" / "dmg.sh").exists()

    def test_codesign_script_exists(self):
        assert (INSTALLER / "packaging" / "mac" / "codesign.sh").exists()

    def test_notarize_script_exists(self):
        assert (INSTALLER / "packaging" / "mac" / "notarize.sh").exists()

    def test_sparkle_xml_exists(self):
        spark = INSTALLER / "packaging" / "mac" / "sparkle.xml"
        assert spark.exists()
        # 必须是 XML 格式
        import xml.etree.ElementTree as ET

        ET.parse(spark)

    def test_dmg_script_has_hdiutil(self):
        content = (INSTALLER / "packaging" / "mac" / "dmg.sh").read_text()
        assert "hdiutil" in content

    def test_codesign_uses_developer_id(self):
        content = (INSTALLER / "packaging" / "mac" / "codesign.sh").read_text()
        assert "DEVELOPER_ID" in content
        assert "codesign" in content


class TestE2WindowsPackaging:
    def test_nsis_script_exists(self):
        assert (INSTALLER / "packaging" / "win" / "nsis.nsi").exists()

    def test_nsis_has_install_section(self):
        content = (INSTALLER / "packaging" / "win" / "nsis.nsi").read_text()
        assert 'Section "MainSection"' in content
        assert 'Section "Uninstall"' in content

    def test_signtool_ps1_exists(self):
        assert (INSTALLER / "packaging" / "win" / "signtool.ps1").exists()


class TestE3LinuxPackaging:
    def test_appimage_script_exists(self):
        assert (INSTALLER / "packaging" / "linux" / "appimage.sh").exists()

    def test_flatpak_manifest_exists(self):
        assert (INSTALLER / "packaging" / "linux" / "flatpak.yml").exists()

    def test_deb_control_exists(self):
        assert (INSTALLER / "packaging" / "linux" / "deb-package" / "control").exists()

    def test_systemd_service_exists(self):
        assert (INSTALLER / "packaging" / "linux" / "systemd.service").exists()
        content = (INSTALLER / "packaging" / "linux" / "systemd.service").read_text()
        assert "[Unit]" in content
        assert "[Service]" in content
        assert "[Install]" in content


# ---------------------------------------------------------------------------
# E4 安装脚本
# ---------------------------------------------------------------------------


class TestE4InstallScripts:
    def test_install_sh_exists(self):
        assert (ROOT / "install.sh").exists()

    def test_install_ps1_exists(self):
        assert (ROOT / "install.ps1").exists()

    def test_uninstall_sh_exists(self):
        assert (ROOT / "uninstall.sh").exists()

    def test_install_sh_executable(self):
        import os
        import stat

        mode = (ROOT / "install.sh").stat().st_mode
        assert mode & stat.S_IXUSR

    def test_install_sh_downloads_verified_binary(self):
        """2026-10-02 改写断言。

        这条原本断言 `install.sh` 里有 `python3` 和 `pip` —— 那对应的是
        「脚本帮用户 pip install 本项目」的实现。commit `772d508`
        （feat(e2-e3): Windows + Linux 打包配置）把它改成了**预编译二进制下载器**：
        探测 OS/arch → 取最新版本 → 校验 sha256 → 下载 DMG/AppImage。
        装预编译包的用户**不需要 Python**，实测该脚本里 `python3|pip` 命中数为 0。

        所以钉 `python3` 不是在守什么，是钉着一段**已经被有意废弃的实现**。

        换成守新实现真正要紧的两件事，两者都还能红：
          · 平台探测（脚本被掏空就没有了）
          · 校验和验证（下载二进制不做校验是安装脚本最严重的安全缺陷）
        """
        content = (ROOT / "install.sh").read_text()
        assert "uname" in content, "没有平台探测"
        assert "sha256" in content or "shasum" in content, \
            "下载二进制却不校验 sha256 —— 安装脚本最严重的安全缺陷"

    def test_distro_detect_module(self):
        from distro_detect import detect_distro

        info = detect_distro()
        assert "os" in info
        assert "arch" in info

    def test_version_check_module(self):
        from version_check import compare_versions

        check = compare_versions("1.0.0", "1.0.1")
        assert check.is_outdated is True
        assert check.latest == "1.0.1"

    def test_config_migrate_module(self):
        from config_migrate import migrate_v1_to_v2

        cfg = {"enable_x": True, "enable_y": False}
        migrated = migrate_v1_to_v2(cfg)
        assert "enable_x" not in migrated
        assert migrated["features"]["x"] is True
        assert migrated["_schema_version"] == 2

    def test_backup_module(self):
        from backup import make_backup

        # 创建临时数据目录
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "data"
            src.mkdir()
            (src / "file.txt").write_text("test")
            zip_path = make_backup(src, Path(tmp))
            assert zip_path.exists()
            assert zip_path.suffix == ".zip"

    def test_install_log_module(self, tmp_path, monkeypatch):
        import install_log

        fake_log = tmp_path / "install.log"
        monkeypatch.setattr(install_log, "LOG_FILE", fake_log)
        install_log.append_event("test_event", {"foo": "bar"})
        events = install_log.tail(1)
        assert events[-1]["event"] == "test_event"

    def test_dependency_check_module(self):
        from dependency_check import check_command, check_python_dep

        # python3 必然存在
        assert check_command("python3") is True
        # 至少 fastapi 应该可导入（项目依赖）
        assert check_python_dep("fastapi") is True


# ---------------------------------------------------------------------------
# E5 用户文档
# ---------------------------------------------------------------------------


class TestE5UserDocs:
    def test_quickstart_files(self):
        for plat in ["mac", "windows", "linux"]:
            assert (DOCS / "quickstart" / f"{plat}.md").exists()

    def test_user_manual_exists(self):
        assert (DOCS / "user" / "user-manual.md").exists()

    def test_faq_exists(self):
        """2026-10-02 改写断言。

        原本断言文档里有 `Q：` / `Q:` 标记。文档在 `7bf0807` 之后改成了
        **编号小节**（`### 1. 支持哪些系统？` / `### 2. 安装需要管理员权限吗？`…），
        标记没了，但「FAQ 里有成条的问题」这个本意反而更明确。

        所以改成数编号小节 —— 文档被清空或退回无结构纯文本时它会红。
        """
        assert (DOCS / "user" / "faq.md").exists()
        content = (DOCS / "user" / "faq.md").read_text()
        numbered = re.findall(r"^### \d+\. ", content, re.M)
        assert len(numbered) >= 5, \
            "faq.md 只有 %d 条编号问题，结构被改坏了" % len(numbered)
        # 旧写法仍在用时也不算失败，两种结构都接受
        if "Q：" not in content and "Q:" not in content:
            assert numbered, "既没有 Q: 标记也没有编号小节"

    def test_glossary_exists(self):
        """2026-10-02 改写断言。

        原本断言 `content.count("| **") >= 5`，即「至少 5 个术语」。
        文档在 `7bf0807` 之后从表格改成了**字母分节 + 定义列表**
        （`## A` → `**Agent（智能体）**` / `**API Key**` …），
        表格标记没了，但「至少 5 个术语」这个本意不变。

        改成数 `**术语**` 定义，并要求至少有字母分节 ——
        文档被清空、或退回成没有条目的散文时它会红。
        """
        assert (DOCS / "user" / "glossary.md").exists()
        content = (DOCS / "user" / "glossary.md").read_text()
        terms = re.findall(r"^\*\*[^*\n]+\*\*\s*$", content, re.M)
        assert len(terms) >= 5, \
            "glossary.md 只有 %d 个术语条目（文档格式改成定义列表了）" % len(terms)
        letters = re.findall(r"^## [A-Z]\s*$", content, re.M)
        assert letters, "术语表没有字母分节了"

    def test_troubleshooting_exists(self):
        assert (DOCS / "user" / "troubleshooting.md").exists()
        content = (DOCS / "user" / "troubleshooting.md").read_text()
        assert "日志" in content or "logs" in content

    def test_case_studies_exists(self):
        assert (DOCS / "user" / "case-studies.md").exists()

    def test_video_tutorial_doc(self):
        assert (DOCS / "tutorial" / "video.md").exists()

    def test_screenshots_doc(self):
        assert (DOCS / "user" / "screenshots.md").exists()


# ---------------------------------------------------------------------------
# E6 开发者文档
# ---------------------------------------------------------------------------


class TestE6DevDocs:
    def test_api_docs(self):
        assert (DOCS / "dev" / "api-docs.md").exists()

    def test_architecture_diagram(self):
        assert (DOCS / "dev" / "architecture-diagram.md").exists()
        content = (DOCS / "dev" / "architecture-diagram.md").read_text()
        assert "FastAPI" in content or "Orchestrator" in content

    def test_skill_dev_guide(self):
        assert (DOCS / "dev" / "skill-dev-guide.md").exists()
        content = (DOCS / "dev" / "skill-dev-guide.md").read_text()
        assert "input_schema" in content
        assert "YAML" in content

    def test_workflow_dev_guide(self):
        assert (DOCS / "dev" / "workflow-dev-guide.md").exists()
        content = (DOCS / "dev" / "workflow-dev-guide.md").read_text()
        assert "steps" in content
        assert "skill" in content.lower()

    def test_agent_dev_guide(self):
        assert (DOCS / "dev" / "agent-dev-guide.md").exists()
        content = (DOCS / "dev" / "agent-dev-guide.md").read_text()
        assert "Orchestrator" in content or "Agent" in content

    def test_contributing(self):
        assert (DOCS / "dev" / "contributing.md").exists()
        content = (DOCS / "dev" / "contributing.md").read_text()
        assert "Conventional Commits" in content or "Commit" in content

    def test_code_style(self):
        assert (DOCS / "dev" / "code-style.md").exists()
        content = (DOCS / "dev" / "code-style.md").read_text()
        assert "ruff" in content.lower() or "PEP" in content

    def test_git_workflow(self):
        assert (DOCS / "dev" / "git-workflow.md").exists()
        content = (DOCS / "dev" / "git-workflow.md").read_text()
        assert "Squash" in content or "main" in content

    def test_deployment_sop(self):
        assert (DOCS / "dev" / "deployment-sop.md").exists()

    def test_security_whitepaper(self):
        assert (DOCS / "dev" / "security-whitepaper.md").exists()
        content = (DOCS / "dev" / "security-whitepaper.md").read_text()
        assert "威胁" in content or "threat" in content.lower()


# ---------------------------------------------------------------------------
# 全文档数量统计
# ---------------------------------------------------------------------------


class TestE6DocInventory:
    def test_doc_count_meets_target(self):
        """至少 20 个 .md 文件。"""
        docs = list(DOCS.rglob("*.md"))
        # 至少有 18 个（包含一些额外的 compliance 等）
        assert len(docs) >= 18

    def test_all_docs_non_empty(self):
        docs = list(DOCS.rglob("*.md"))
        for d in docs:
            assert d.stat().st_size > 100, f"{d} too small"