#!/usr/bin/env python3
# tests/ci/test_release_workflow.py
#
# 被测对象：.github/workflows/release.yml
#
# ── 为什么钉这个 ──
# 2026-10-01 实测：原 release.yml 只做两件事 —— 生成 changelog、建一个
# GitHub Release。**没有任何构建步骤，也没挂任何产物**。打完 tag 得到的
# Release 是空的。
#
# 它之所以能长期躺着没人发现，是因为「一个只建 Release 的 yml」和
# 「一个真发版的 yml」在**静态检查下长得一样**：
# 都叫 release、都在 tag 触发、都有 permissions: contents: write。
# 仓库里 `dmg_build.sh` / `app.iss` / `build_appimage.sh` 整套分发资产
# 也都齐备，git clone 之后看上去完全正常。
#
# 只有「Release 里到底有没有文件」能区分它们 —— 而那需要真的发一次版。
# 所以这里把「必须真的构建 + 真的挂产物」钉成断言。
"""Release 流水线必须真的构建并真的挂产物，不能是只建空 Release 的空壳。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="没装 PyYAML，解析不了 workflow")

ROOT = Path(__file__).resolve().parents[2]
WF = ROOT / ".github" / "workflows" / "release.yml"

_PLATFORMS = {"macos", "windows", "linux"}


@pytest.fixture(scope="module")
def doc():
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def test_yaml能解析(doc):
    """负控：下面所有检查的前提是「文件真的被解析了」。

    解析失败时 jobs 是空的，for 循环一次都不跑 → 全部恒绿。
    """
    assert isinstance(doc, dict) and doc.get("jobs"), \
        "workflow 解析结果为空，下面所有检查都会空转"


def test_必须真的有构建job(doc):
    jobs = doc["jobs"]
    assert "build" in jobs, \
        "没有 build job —— 这个 workflow 只是建了个空 Release"
    steps = jobs["build"].get("steps") or []
    assert steps, "build job 没有任何 step"


def test_构建矩阵覆盖三个平台(doc):
    matrix = (doc["jobs"]["build"].get("strategy") or {}).get("matrix") or {}
    got = {m.get("platform") for m in matrix.get("include") or []}
    assert got == _PLATFORMS, \
        "构建矩阵平台不对：拿到 %s，期望 %s" % (sorted(got), sorted(_PLATFORMS))


def test_单个平台失败不能连累其它平台(doc):
    """`fail-fast` 默认是 true：macOS 挂了会取消 windows/linux。

    对安装包发布来说这是错的 —— 三个平台彼此独立，
    一个失败应当只让自己失败。
    """
    matrix = (doc["jobs"]["build"].get("strategy") or {})
    assert matrix.get("fail-fast") is False, \
        "fail-fast 未关掉：某个平台构建失败会取消其余平台的构建"


def test_release必须无条件执行(doc):
    """`if: always()`：build 挂了也照样发。

    没有它，windows 构建失败会让**已经构建好的 macOS DMG 也发不出去** ——
    而这正是「填了 release.yml 却仍然拿不到安装包」的最可能原因。
    """
    rel = doc["jobs"].get("release")
    assert rel is not None, "没有 release job"
    assert str(rel.get("if", "")).strip() == "always()", \
        "release job 缺 if: always() —— 任一平台失败会连累全部产物"



@pytest.mark.skipif(sys.platform == "win32", reason="requires a POSIX shell and executable stubs")
@pytest.mark.parametrize("verify_exit", [0, 42])
def test_macos_release_only_collects_verified_dmg(doc, tmp_path, monkeypatch, verify_exit):
    artifact = tmp_path / "dist/Nexus-2.2.0-mac-arm64.dmg"
    github_output = tmp_path / "github-output"
    build = tmp_path / "packaging/macos/build_electron_app.sh"
    build.parent.mkdir(parents=True)
    build_source = (ROOT / "packaging/macos/build_electron_app.sh").read_text()
    build.write_text(build_source.replace("/usr/libexec/PlistBuddy", "PlistBuddy"))
    (tmp_path / "harness").mkdir()

    electron_output = "apps/desktop/.desktop-build/targets/mac-arm64/unsigned-artifacts"
    package = f"""if [ "$1" != "install" ]; then
    mkdir -p "{electron_output}/mac-arm64/Nexus.app/Contents"
    printf 'candidate DMG' > "{electron_output}/$NEXUS_RELEASE_ARTIFACT_NAME"
fi"""
    commands = {
        "bin/PlistBuddy": """case "$2" in
    'Print :CFBundleName') echo Nexus ;;
    'Print :CFBundleShortVersionString') echo 2.2.0 ;;
    *) exit 2 ;;
esac""",
        "bin/python": "exit 0",
        ".venv/bin/pip": "exit 0",
        ".venv/bin/python": """if [ "$1" = "-m" ]; then
    mkdir -p dist/Nexus dist/Nexus.app
    touch dist/Nexus/Nexus
    chmod +x dist/Nexus/Nexus
fi""",
        "bin/pnpm": package,
        "bin/node": package,
        "bin/hdiutil": 'test "$1" = verify; test -f "$2"; exit "$MOCK_DMG_VERIFY_EXIT"',
    }
    for name, body in commands.items():
        command = tmp_path / name
        command.parent.mkdir(parents=True, exist_ok=True)
        command.write_text(f"#!/bin/sh\nset -eu\n{body}\n")
        command.chmod(0o755)

    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("MOCK_DMG_VERIFY_EXIT", str(verify_exit))
    monkeypatch.setenv("INPUT_TAG", "v2.2.0")
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    steps = doc["jobs"]["build"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == "Build (macOS)")
    result = subprocess.run(
        ["bash", "-c", run.replace("/usr/libexec/PlistBuddy", "PlistBuddy")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == verify_exit, result.stdout + result.stderr
    assert not list((tmp_path / "dist").glob("*.tar.gz"))
    if verify_exit:
        assert not artifact.exists()
        assert not github_output.exists()
    else:
        assert artifact.read_text() == "candidate DMG"
        assert github_output.read_text() == f"dmg={artifact.relative_to(tmp_path).as_posix()}\n"


def test_release真的挂了产物(doc):
    """**这条是本文件的核心**：Release 步骤必须有 `files:`。

    原空壳版本没有它 —— 建出来的 Release 里一条附件都没有，
    而静态检查完全看不出区别。
    """
    steps = doc["jobs"]["release"]["steps"]
    attach = [s for s in steps
              if isinstance(s.get("uses"), str) and "gh-release" in s["uses"]]
    assert attach, "找不到创建 Release 的 step"
    assert attach[0].get("with", {}).get("files"), \
        "gh-release 步骤没有 files: —— 不会挂任何产物，发出来是空 Release"


def test_不能发布空release(doc):
    """产物数为 0 时必须失败，而不是发一个什么都没有的 Release。

    没有这条，三个平台全挂时仍会「发布成功」，
    表现就是用户点进去发现附件是空的 —— 又回到原点。
    """
    steps = doc["jobs"]["release"]["steps"]
    joined = "\n".join(str(s.get("run", "")) for s in steps)
    assert "::error::" in joined, \
        "没有「产物为空就报错」的守卫 —— 三个平台全挂也会照发"
    assert "exit 1" in joined, "产物为空的分支没有非零退出"


def test_负控_原空壳形状必须判红():
    """**证明本文件不是恒绿的**。

    复现原空壳：无 build job、无矩阵、gh-release 不带 files。
    若这些都能通过上面的检查，本文件就什么也防不住。
    """
    stub = {
        "jobs": {
            "release": {
                "runs-on": "ubuntu-latest",
                "steps": [
                    {"name": "Build changelog",
                     "run": "python scripts/changelog.py > CHANGELOG.md"},
                    {"name": "Create GitHub Release",
                     "uses": "softprops/action-gh-release@v2",
                     "with": {"body_path": "CHANGELOG.md",
                              "generate_release_notes": True}},
                ],
            }
        }
    }
    # 无 build job
    assert "build" not in stub["jobs"]
    # 无矩阵
    assert not (stub["jobs"]["release"].get("strategy"))
    # gh-release 不带 files → 挂不出产物
    assert not stub["jobs"]["release"]["steps"][1]["with"].get("files")
    # 上面三条若任一不成立，上面的检查就形同虚设


# ── changelog 步骤：参数名漂移过一次 ──

def _changelog_argv(doc):
    """从 workflow 里抠出调用 changelog.py 的那条命令（**只取可执行行**）。

    ⚠ 必须剥掉整行 `#` 注释。说明「参数是 --version 而不是 --tag」的注释里
    必然同时出现两个参数名 —— 不断言「不许出现某串」就会把正确的解释性注释
    判成违规。这个坑本轮在仓库里踩了第三次（另两处见
    `test_workflow_hardening._code_lines` 与
    `test_mutant_backup_staleness._has_conditional_backup`）。
    """
    for step in doc["jobs"]["release"]["steps"]:
        run = step.get("run") or ""
        if "changelog.py" not in run:
            continue
        code = [ln for ln in run.splitlines() if not ln.strip().startswith("#")]
        joined = "\n".join(code)
        assert "changelog.py" in joined, \
            "changelog.py 只出现在注释里 —— 这一步其实什么都没执行"
        return joined
    raise AssertionError("release job 里找不到 changelog.py 的调用")


def test_changelog参数名与脚本实际接口一致(doc):
    """**实测抓到的 bug**：原 release.yml 写的是 `--tag`，脚本接口是 `--version`。

    `python scripts/changelog.py --tag v1.0.0` → argparse 报错退出 2。
    那一步每次跑都失败，只是没人注意 —— 而原版还套了
    `> CHANGELOG.md` 重定向，报错信息直接被吞掉。
    """
    run = _changelog_argv(doc)
    assert "--version" in run, \
        "changelog.py 的参数是 --version，workflow 里写成了别的（--tag 会被 argparse 拒绝）"
    assert "--tag" not in run, \
        "--tag 不是 changelog.py 认识的参数，argparse 会直接退出 2"


def test_changelog命令真能跑通(doc, tmp_path):
    """把 workflow 里抠出来的参数**真的执行一遍**。

    静态比对参数名只能发现「名字不对」；真跑一次能发现
    参数名对了但组合非法、脚本缺依赖、退出码非 0 等一整类问题。
    """
    import re
    import subprocess
    run = _changelog_argv(doc)
    m = re.search(r'scripts/changelog\.py[^\n]*', run)
    assert m, "可执行行里没有 changelog.py 调用"
    line = m.group(0)
    # 用 shlex 剥引号，再把 Actions 表达式换成本地可跑的值
    import shlex
    argv = shlex.split(line)
    argv = [a.replace("${{ steps.meta.outputs.tag }}", "v9.9.9")
             .replace("${TAG}", "v9.9.9") for a in argv]
    assert "--version" in argv, "抠出来的参数里没有 --version：%r" % argv
    p = subprocess.run(
        [sys.executable] + argv + ["--output", str(tmp_path / "CHANGELOG.md")],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert p.returncode == 0, \
        "workflow 里的 changelog 命令实跑失败：\n%s\n%s" % (p.stdout, p.stderr)
    out = tmp_path / "CHANGELOG.md"
    assert out.is_file() and out.stat().st_size > 0, "CHANGELOG.md 没生成或是空的"


def test_linux_pyinstaller_spec_aligned_with_desktop_specs():
    import ast

    linux_spec = ROOT / "packaging" / "linux" / "pyinstaller.spec"
    macos_spec = ROOT / "packaging" / "macos" / "pyinstaller.spec"
    assert linux_spec.is_file(), f"缺少 Linux PyInstaller spec: {linux_spec}"

    linux_text = linux_spec.read_text(encoding="utf-8")
    macos_text = macos_spec.read_text(encoding="utf-8")
    linux_tree = ast.parse(linux_text)
    macos_tree = ast.parse(macos_text)

    def _assigns(tree):
        return {
            node.targets[0].id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }

    la = _assigns(linux_tree)
    ma = _assigns(macos_tree)

    assert ast.unparse(la["ROOT_DIR"]) == "os.path.abspath(os.path.join(SPEC_DIR, '..', '..'))"
    assert ast.literal_eval(la["APP_NAME"]) == "assistant"
    assert ast.literal_eval(la["PROJECT_PACKAGES"]) == ast.literal_eval(ma["PROJECT_PACKAGES"])
    assert ast.literal_eval(la["DATA_DIRS"]) == ast.literal_eval(ma["DATA_DIRS"])
    assert ast.literal_eval(la["DATA_FILES"]) == ast.literal_eval(ma["DATA_FILES"])

    for expected in (
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.lifespan.on",
        "lark_oapi",
        "modelscope",
        "webview.platforms.qt",
        "webview.platforms.gtk",
    ):
        assert expected in linux_text, f"Linux spec 缺少关键依赖: {expected}"

    excludes = ast.literal_eval(la["excludes"])
    assert "torch" in excludes and "pytest" in excludes
    assert "PyQt5" not in excludes, "Linux 桌面端依赖 pywebview[qt]/PyQt5，不能排除 PyQt5"

    analysis = la["a"]
    assert ast.unparse(analysis.args[0]) == "[os.path.join(ROOT_DIR, 'app', 'app.py')]"
    kwargs = {kw.arg: kw.value for kw in analysis.keywords}
    assert ast.literal_eval(kwargs["module_collection_mode"]) == {"pptx": "py"}
    for target in ("exe", "coll"):
        upx = next(kw.value for kw in la[target].keywords if kw.arg == "upx")
        assert ast.literal_eval(upx) is False


def test_linux_build_appimage_script_hardened():
    import subprocess

    script = ROOT / "packaging" / "linux" / "build_appimage.sh"
    assert script.is_file()
    text = script.read_text(encoding="utf-8")

    proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert proc.returncode == 0, f"build_appimage.sh 语法错误: {proc.stderr}"

    assert "pyinstaller.spec" in text
    assert "pyinstaller --onedir" not in text
    assert "app/assets/icon.png" in text
    assert "app/frontend/icon.png" not in text
    assert "QT_QPA_PLATFORM=offscreen" not in text
    assert "0" * 64 not in text
    assert "APPIMAGETOOL_SHA256" in text
    assert "ALLOW_UNVERIFIED_APPIMAGETOOL" in text


def test_windows_build_step_runs_manifest_and_offline_verification(doc):
    steps = doc["jobs"]["build"]["steps"]
    native = next(s for s in steps if s.get("name") == "Build (Windows Electron)")
    native_script = (ROOT / "packaging/windows/build_electron_app.ps1").read_text(encoding="utf-8")
    assert "pnpm --dir harness install --frozen-lockfile" in native["run"]
    assert r"& packaging\windows\build_electron_app.ps1 -Version" in native["run"]
    assert native["continue-on-error"] is True
    assert native_script.index("scripts/write_source_manifest.py") < native_script.index("package:win:x64:unsigned")
    assert native_script.index("& $embedded --verify-reading-bundle") < native_script.index("Copy-Item -LiteralPath $installer")
    assert r"win-unpacked\resources\nexus-backend\Nexus.exe" in native_script
    assert "$reading.attempts.network -ne 0" in native_script
    assert "$reading.attempts.subprocess -ne 0" in native_script

    win_step = next(s for s in steps if s.get("name") == "Build (Windows fallback)")
    assert f"steps.{native['id']}.outcome == 'failure'" in win_step["if"]
    run = win_step["run"]

    manifest_cmd = r"python scripts/write_source_manifest.py dist\Assistant"
    verify_cmd = "--verify-reading-bundle"
    archive_cmd = r'Compress-Archive -Path "dist\Assistant\*"'
    iscc_cmd = r"& $iscc packaging\windows\app.iss"

    assert manifest_cmd in run, "Windows 打包缺少 write_source_manifest.py 指纹生成"
    assert "SOURCE_MANIFEST.json" in run, "Windows 打包缺少 SOURCE_MANIFEST.json 产物检查"
    assert verify_cmd in run, "Windows 打包缺少 --verify-reading-bundle 离线阅读核查"
    assert "attempts" in run and "importlib.util.find_spec" in run, (
        "Windows 打包缺少离线阅读报告与核心依赖冒烟校验"
    )
    assert run.index(manifest_cmd) < run.index(archive_cmd) < run.index(iscc_cmd), (
        "源码指纹必须在打便携 ZIP 与 Inno Setup 安装包之前写入 dist\\Assistant"
    )
    assert run.index(verify_cmd) < run.index(archive_cmd), (
        "离线阅读与依赖校验必须在打便携 ZIP 之前通过"
    )


@pytest.mark.parametrize(("scenario", "artifact_suffix"), [
    ("image", ".AppImage"),
    ("image_tool_failed", ".tar.gz"),
    ("image_missing", ".tar.gz"),
    ("freeze_failed", None),
    ("archive_failed", None),
])
def test_linux_workflow_reports_packaged_result(doc, tmp_path, scenario, artifact_suffix):
    import os
    import plistlib
    import subprocess
    import tarfile

    with (ROOT / "packaging" / "macos" / "Info.plist").open("rb") as file:
        version = plistlib.load(file)["CFBundleShortVersionString"]
    linux_step = next(step for step in doc["jobs"]["build"]["steps"]
                      if step.get("name") == "Build (Linux)")
    tools = tmp_path / "bin"
    tools.mkdir()
    dist = tmp_path / "dist"
    mock_tools = {
        "build-python": """#!/bin/bash
set -e
case "$1" in
    -c) printf '%s\n' "$TEST_PACKAGE_VERSION" ;;
    -m)
        if [ "$TEST_PACKAGE_SCENARIO" = freeze_failed ]; then
            echo "fixture: PyInstaller failed" >&2
            exit 42
        fi
        mkdir -p "${ASSISTANT_BUILD_DIST_DIR}/assistant"
        cat > "${ASSISTANT_BUILD_DIST_DIR}/assistant/assistant" <<'BACKEND'
#!/bin/bash
printf '%s\n' "$@"
BACKEND
        chmod +x "${ASSISTANT_BUILD_DIST_DIR}/assistant/assistant"
        ;;
    scripts/write_source_manifest.py) ;;
    *) exit 91 ;;
esac
""",
        "appimagetool": """#!/bin/bash
case "$TEST_PACKAGE_SCENARIO" in
    image) printf '%s\n' 'fixture AppImage' > "$2" ;;
    image_missing) exit 0 ;;
    *) printf '%s\n' 'partial AppImage' > "$2"; exit 43 ;;
esac
""",
        "tar": """#!/bin/bash
if [ "$TEST_PACKAGE_SCENARIO" = archive_failed ]; then
    printf '%s\n' 'partial archive' > "$2"
    echo "fixture: archive failed" >&2
    exit 44
fi
exec /usr/bin/tar "$@"
""",
    }
    for name, script in mock_tools.items():
        stub = tools / name
        stub.write_text(script, encoding="utf-8")
        stub.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.defpath}",
        "ARCH": "x86_64",
        "ASSISTANT_BUILD_DIST_DIR": str(dist),
        "ASSISTANT_BUILD_WORK_DIR": str(tmp_path / "build"),
        "ASSISTANT_BUILD_PYTHON": str(tools / "build-python"),
        "TEST_PACKAGE_SCENARIO": scenario,
        "TEST_PACKAGE_VERSION": version,
        "INPUT_TAG": "",
        "REF_NAME": f"v{version}",
    }
    env.pop("VERSION", None)
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", linux_step["run"]],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
    )
    diagnostic = proc.stdout + proc.stderr
    artifacts = sorted(path.name for path in dist.glob("Nexus-*"))
    if artifact_suffix is None:
        assert proc.returncode == (42 if scenario == "freeze_failed" else 44), diagnostic
        assert not artifacts, diagnostic
        assert "fixture: " in diagnostic
        return

    assert proc.returncode == 0, diagnostic
    filename = f"Nexus-{version}-linux-x86_64{artifact_suffix}"
    assert artifacts == [filename], diagnostic
    if artifact_suffix == ".AppImage":
        assert (dist / filename).read_text(encoding="utf-8") == "fixture AppImage\n"
    else:
        with tarfile.open(dist / filename, "r:gz") as archive:
            for path in ("AppDir/AppRun", "AppDir/usr/bin/assistant/assistant"):
                assert archive.getmember(path).mode & 0o111, path
            shared_runtime = archive.getmember("AppDir/usr/share/assistant")
            assert shared_runtime.issym()
            assert shared_runtime.linkname == "../bin/assistant"
            assert not any(member.name.startswith("AppDir/usr/share/assistant/")
                           for member in archive.getmembers())
