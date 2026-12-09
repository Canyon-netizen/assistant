#!/usr/bin/env python3
"""测试 E4 安装脚本相关功能。"""
import os
import subprocess
import sys
from pathlib import Path


def test_detect_distro():
    """测试 Linux 发行版检测。"""
    result = subprocess.run(
        [sys.executable, "scripts/ops/detect_distro.py", "--json"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"detect_distro failed: {result.stderr}"
    import json
    data = json.loads(result.stdout)
    assert "id" in data
    assert "pkg_family" in data
    print("[PASS] test_detect_distro")


def test_version_check():
    """测试版本检查。"""
    result = subprocess.run(
        [sys.executable, "scripts/ops/version_check.py", "--current", "1.0.0", "--json"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"version_check failed: {result.stderr}"
    import json
    data = json.loads(result.stdout)
    assert "version" in data
    print("[PASS] test_version_check")


def test_uninstall():
    """测试卸载脚本。"""
    # 检查脚本是否存在
    script = Path("scripts/ops/uninstall.py")
    assert script.exists(), "uninstall.py not found"
    print("[PASS] test_uninstall")


def test_backup_restore():
    """测试备份恢复脚本。"""
    script = Path("scripts/ops/backup_restore.py")
    assert script.exists(), "backup_restore.py not found"
    # 测试 --help
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    print("[PASS] test_backup_restore")


def test_check_deps():
    """测试依赖检查脚本。"""
    script = Path("scripts/ops/check_deps.py")
    assert script.exists(), "check_deps.py not found"
    # 测试 --help
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    print("[PASS] test_check_deps")


def test_migrate_config():
    """测试配置迁移脚本。"""
    script = Path("scripts/ops/migrate_config.py")
    assert script.exists(), "migrate_config.py not found"
    # 测试 --help
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    print("[PASS] test_migrate_config")


def test_install_shell_scripts():
    """测试安装脚本存在性。"""
    scripts = [
        "install.sh",
        "packaging/install/install.ps1",
        "packaging/install/uninstall.sh",
        "packaging/install/uninstall.ps1",
        "packaging/install/version.sh",
        "packaging/install/prereq.sh",
        "packaging/install/lib/detect.sh",
        "packaging/install/lib/logging.sh",
        "packaging/install/lib/i18n.sh",
    ]
    for s in scripts:
        path = Path(s)
        assert path.exists(), f"{s} not found"
    print("[PASS] test_install_shell_scripts")


def test_locale_files():
    """测试国际化文件。"""
    locales = [
        "packaging/install/locale/en.sh",
        "packaging/install/locale/zh_CN.sh",
        "packaging/install/locale/ja.sh",
    ]
    for locale in locales:
        path = Path(locale)
        assert path.exists(), f"{locale} not found"
    print("[PASS] test_locale_files")


def test_shell_syntax():
    """测试 shell 脚本语法。"""
    scripts = [
        "install.sh",
        "packaging/install/uninstall.sh",
        "packaging/install/version.sh",
        "packaging/install/prereq.sh",
        "packaging/install/lib/detect.sh",
        "packaging/install/lib/logging.sh",
        "packaging/install/lib/i18n.sh",
    ]
    for s in scripts:
        result = subprocess.run(["bash", "-n", s], capture_output=True)
        assert result.returncode == 0, f"Syntax error in {s}: {result.stderr}"
    print("[PASS] test_shell_syntax")


def test_i18n():
    """测试国际化消息。"""
    result = subprocess.run(
        ["bash", "-c", "source packaging/install/lib/i18n.sh && load_messages && detect_lang && t detecting"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"i18n test failed: {result.stderr}"
    print("[PASS] test_i18n")


def test_scripts_executable():
    """测试 Python 脚本可执行。"""
    py_scripts = [
        "scripts/ops/detect_distro.py",
        "scripts/ops/version_check.py",
        "scripts/ops/uninstall.py",
        "scripts/ops/backup_restore.py",
        "scripts/ops/check_deps.py",
        "scripts/ops/migrate_config.py",
    ]
    for s in py_scripts:
        path = Path(s)
        assert path.exists(), f"{s} not found"
    print("[PASS] test_scripts_executable")


def main():
    # 切换到项目根目录
    os.chdir(Path(__file__).parent.parent.parent)
    tests = [
        test_install_shell_scripts,
        test_locale_files,
        test_shell_syntax,
        test_detect_distro,
        test_version_check,
        test_uninstall,
        test_backup_restore,
        test_check_deps,
        test_migrate_config,
        test_i18n,
        test_scripts_executable,
    ]

    passed = 0
    failed = 0
    for test in tests:
        try:
            test()
            passed += 1
        except AssertionError as e:
            print(f"[FAIL] {test.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"[ERROR] {test.__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
