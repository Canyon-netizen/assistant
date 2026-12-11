"""
E1 macOS 安装文档的一致性测试
================================

`packaging/macos/INSTALL.md` 里写了一批硬事实（架构 arm64、签名 ad-hoc、
最低系统版本、应用版本、bundle id）。文档最容易出的问题就是**和产物漂移**：
改一次 spec 或重建一次 .app，文档就开始说假话，而没有任何测试会红。

所以这里把文档的每条断言都拿回**真实产物**和**源 Info.plist** 去对。

⚠️ 本文件不测「这个 .app 好不好用」——那要真机跑。本文件只测
「文档说的和产物实际是的一致」。
"""

import plistlib
import re
import subprocess
import os
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent


def _plist_value(key):
    with (PROJECT_ROOT / "packaging/macos/Info.plist").open("rb") as stream:
        return plistlib.load(stream)[key]


PACKAGING_DIR = PROJECT_ROOT / "packaging" / "macos"
INSTALL_MD = PACKAGING_DIR / "INSTALL.md"
SOURCE_PLIST = PACKAGING_DIR / "Info.plist"
DEFAULT_APP = Path(os.environ.get("ASSISTANT_RELEASE_APP_PATH") or PROJECT_ROOT / "dist" / f"{_plist_value('CFBundleName')}.app")


def _read_install_md() -> str:
    assert INSTALL_MD.exists(), f"安装文档不存在: {INSTALL_MD}"
    return INSTALL_MD.read_text(encoding="utf-8")


def _documented_minimum_version() -> str:
    requirement = re.search(r"^\| 最低系统 \| macOS (\d+(?:\.\d+)*)\b", _read_install_md(), re.MULTILINE)
    assert requirement is not None, "安装表中缺少 macOS 最低版本"
    return requirement.group(1)


def _source_plist() -> dict:
    with open(SOURCE_PLIST, "rb") as f:
        return plistlib.load(f)


class TestInstallDocExists:
    """文档本身在不在、是不是有实质内容"""

    def test_install_md_exists(self):
        assert INSTALL_MD.exists(), f"缺少 {INSTALL_MD}"

    def test_install_md_not_placeholder(self):
        text = _read_install_md()
        assert len(text) > 800, "安装文档太短，像是占位符"
        for must in ("已损坏", "xattr", "Apple Silicon", "arm64"):
            assert must in text, f"安装文档里没有提到「{must}」"


def test_download_page_matches_documented_minimum_version():
    minimum = _documented_minimum_version()
    site = PROJECT_ROOT / "website"
    fallback = (site / "index.html").read_text(encoding="utf-8")
    localized = (site / "i18n.js").read_text(encoding="utf-8")
    assert re.findall(r'data-i18n="download\.macSpec">[^<]*macOS ([\d.]+)\+', fallback) == [minimum]
    assert re.findall(r'macSpec: "[^"]*macOS ([\d.]+)\+', localized) == [minimum, minimum]

class TestDocClaimsMatchSourcePlist:
    """文档里引用源 Info.plist 的值必须与源一致"""

    def test_bundle_id_matches(self):
        src = _source_plist()
        text = _read_install_md()
        assert str(src["CFBundleIdentifier"]) in text, (
            "文档里的 bundle id 与源 Info.plist 不一致："
            f"{src['CFBundleIdentifier']}"
        )

    def test_short_version_matches(self):
        src = _source_plist()
        text = _read_install_md()
        assert str(src["CFBundleShortVersionString"]) in text, (
            "文档里的版本号与源 Info.plist 不一致："
            f"{src['CFBundleShortVersionString']}"
        )


class TestDocClaimsMatchBuiltArtifact:
    """文档里对产物的断言必须与真实 .app 一致（没构建过就跳过）"""

    @pytest.fixture(autouse=True)
    def _require_artifact(self):
        if not DEFAULT_APP.exists():
            if os.environ.get("ASSISTANT_RELEASE_APP_PATH"):
                pytest.fail(f"指定产物不存在: {DEFAULT_APP}")
            pytest.skip(f"没有构建产物 {DEFAULT_APP}，跳过产物一致性校验")

    def _built_plist(self) -> dict:
        with open(DEFAULT_APP / "Contents" / "Info.plist", "rb") as f:
            return plistlib.load(f)

    def test_built_app_has_the_documented_version(self):
        """产物的版本号必须与源一致 —— 这一条正是当初静默 bug 的受害者"""
        src = _source_plist()
        built = self._built_plist()
        assert built.get("CFBundleShortVersionString") == src.get("CFBundleShortVersionString"), (
            f"产物版本 {built.get('CFBundleShortVersionString')} != "
            f"源 {src.get('CFBundleShortVersionString')}；"
            "这正是 info_plist 传路径导致 merge 被跳过时的症状"
        )

    def test_built_app_has_the_documented_min_version(self):
        built = self._built_plist()
        assert built.get("LSMinimumSystemVersion") == _documented_minimum_version()

    def test_built_app_arch_is_arm64_and_doc_says_so(self):
        exe = DEFAULT_APP / "Contents" / "MacOS" / _plist_value("CFBundleExecutable")
        out = subprocess.run(
            ["lipo", "-archs", str(exe)], capture_output=True, text=True
        )
        archs = out.stdout.strip()
        assert archs, f"lipo 没输出（rc={out.returncode}）：{out.stderr}"
        # 文档如实写着「只有 arm64」。若哪天支持了 universal2，这里要跟着改文档。
        assert "arm64" in archs, f"产物架构变了：{archs}（文档仍写 arm64）"
        assert re.search(r"\*\*arm64", _read_install_md()), (
            "产物含 arm64，但文档没有如实标注架构"
        )

    def test_built_app_is_adhoc_and_doc_says_so(self):
        """未签名是事实，文档必须如实写出来，而不是让人以为装上就能用"""
        out = subprocess.run(
            ["codesign", "-dv", str(DEFAULT_APP)],
            capture_output=True, text=True,
        )
        assert "Signature=adhoc" in (out.stderr + out.stdout), (
            "产物签名类型变了，文档里关于 ad-hoc 的说明需要更新：\n"
            + (out.stderr + out.stdout)
        )
        assert "ad-hoc" in _read_install_md() or "ad-hoc 自签名" in _read_install_md(), (
            "文档必须如实说明当前是未签名构建"
        )


class TestInstallDocIsActionable:
    """文档给的命令要真的能跑（至少语法上）"""

    def test_referenced_checker_script_exists(self):
        """文档让用户跑 scripts/release/check_release_artifact.py，它必须存在"""
        checker = PROJECT_ROOT / "scripts" / "release" / "check_release_artifact.py"
        assert checker.exists(), f"文档引用了不存在的脚本: {checker}"
        assert "scripts/release/check_release_artifact.py" in _read_install_md()

    def test_referenced_build_script_exists(self):
        assert (PACKAGING_DIR / "build_app.sh").exists()
        assert "build_app.sh" in _read_install_md()

    def test_xattr_guidance_mentions_drag_to_applications_first(self):
        """参考项目踩过的坑：必须先拖进 /Applications，在下载目录里执行无效

        ⚠️ 判据要盯住**那条指引本身**，不能只判「文档里出现过『应用程序』」——
        第一版就是这么写的，结果把指引整句删掉它照样绿：表格、xattr 命令、
        代码注释里到处都是「Applications/应用程序」。
        词出现了 ≠ 那条排障指引还在。
        """
        text = _read_install_md()
        # 那条指引的实质：先拖过去，下载目录里执行无效
        assert re.search(r"必须先拖(过去|进)", text), (
            "文档必须写明「必须先拖进应用程序」——"
            "在下载目录里执行 xattr 是无效的，这是最容易白忙一场的地方"
        )
        assert re.search(r"下载目录", text), (
            "文档必须说清为什么下载目录里不行（xattr 对着 /Applications 里的那份才有用）"
        )
        assert "xattr -cr" in text
        # 命令跑完不会自动打开 —— 参考项目专门提了，用户极容易误判为没生效
        assert re.search(r"不会自动(打开|启动)", text), (
            "文档必须说明 xattr 执行完不会自动打开、弹窗也不会自己消失"
        )
        assert re.search(r"xattr -l", text), (
            "文档必须给出确认隔离属性已清除的验证命令（xattr -l 无输出）"
        )
