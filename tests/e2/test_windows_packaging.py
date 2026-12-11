# Windows Packaging E2E Tests
# Tests for Windows packaging scripts and configurations
# Run: pytest packaging/windows/tests/e2/test_windows_packaging.py -v

import ast
import os
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from typing import Optional

import pytest
from PIL import Image

# Project root (tests/e2/test_windows_packaging.py -> project root)
PACKAGING_WINDOWS = Path(__file__).resolve().parents[2] / "packaging" / "windows"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSETS = PROJECT_ROOT / "app" / "assets"


@pytest.fixture
def make_icon(tmp_path):
    def generate(suffix, source=ASSETS / "icon.svg"):
        out = tmp_path / f"icon{suffix}"
        subprocess.run(
            [sys.executable, "scripts/make_icon.py", str(source), str(out)],
            cwd=PROJECT_ROOT, check=True, capture_output=True, timeout=30,
        )
        return out.read_bytes()

    return generate


def test_icon_png_master_has_transparent_canvas():
    master = (ASSETS / "icon.png").read_bytes()
    assert master.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(master)) as image:
        assert (image.size, image.mode) == ((1024, 1024), "RGBA")
        assert image.getpixel((0, 0))[3] == 0


@pytest.mark.parametrize("checked_in", [False, True], ids=["generated", "asset"])
def test_make_icon_generates_valid_windows_ico(make_icon, checked_in):
    data = (ASSETS / "icon.ico").read_bytes() if checked_in else make_icon(".ico")
    sizes = (16, 32, 48, 64, 128, 256)
    assert data[:4] == b"\x00\x00\x01\x00"
    count, = struct.unpack_from("<H", data, 4)
    assert count == len(sizes)
    next_offset = 6 + count * 16
    for index, size in enumerate(sizes):
        width, height, _, _, planes, depth, length, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + index * 16
        )
        assert (width or 256, height or 256, planes, depth) == (size, size, 1, 32)
        assert offset == next_offset
        png = data[offset:offset + length]
        assert len(png) == length
        assert png[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
        assert struct.unpack_from(">II", png, 16) == (size, size)
        with Image.open(BytesIO(png)) as image:
            assert image.mode == "RGBA"
            if size == 256:
                alpha = image.getchannel("A")
                assert alpha.getpixel((0, 0)) == 0
                # 824px 的实色区域裁切后居中，每侧约留 10px。
                assert alpha.point(lambda value: 255 if value >= 128 else 0).getbbox() == (
                    10, 10, 246, 246
                )
        next_offset += length
    assert next_offset == len(data)


def test_make_icon_generates_valid_macos_icns(make_icon):
    data = make_icon(".icns")
    assert data == make_icon(".icns", ASSETS / "icon.png")
    assert struct.unpack_from(">4sI", data) == (b"icns", len(data))
    chunks = [(b"ic11", 32), (b"ic12", 64), (b"ic07", 128), (b"ic13", 256),
              (b"ic08", 256), (b"ic14", 512), (b"ic09", 512), (b"ic10", 1024)]
    offset = 8
    for expected_tag, size in chunks:
        tag, length = struct.unpack_from(">4sI", data, offset)
        assert tag == expected_tag
        png = data[offset + 8:offset + length]
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack_from(">II", png, 16) == (size, size)
        with Image.open(BytesIO(png)) as image:
            assert image.mode == "RGBA"
            assert image.getpixel((0, 0))[3] == 0
            if size == 1024:
                with Image.open(ASSETS / "icon.png") as master:
                    assert image.tobytes() == master.tobytes()
        offset += length
    assert offset == len(data)


@pytest.mark.parametrize("placeholder", [False, True], ids=["absent", "placeholder"])
def test_make_icon_falls_back_to_transparent_svg(make_icon, tmp_path, placeholder):
    svg = tmp_path / "vector.svg"
    svg.write_bytes((ASSETS / "icon.svg").read_bytes())
    if placeholder:
        svg.with_suffix(".png").write_text("placeholder", encoding="utf-8")

    data = make_icon(".icns", svg)
    tag, length = struct.unpack_from(">4sI", data, 8)
    assert tag == b"ic11"
    with Image.open(BytesIO(data[16:8 + length])) as image:
        assert image.mode == "RGBA"
        assert image.getpixel((0, 0))[3] == 0
        red, green, blue, alpha = image.getpixel((image.width // 2, image.height // 2))
        assert alpha == 255 and red > green > blue and blue < 150


def test_requirements_app_has_no_non_pypi_png2icons():
    content = (PROJECT_ROOT / "requirements-app.txt").read_text(encoding="utf-8")
    active = {line.split("#", 1)[0].strip() for line in content.splitlines()}
    assert not any(re.match(r"png2icons\b", line, re.I) for line in active)
    assert {line for line in active if line.lower().startswith(("pywebview", "pyqt5"))} == {
        'pywebview>=4.4.0; sys_platform != "linux"',
        'pywebview[qt]>=4.4.0; sys_platform == "linux"',
        'PyQt5>=5.15.0; sys_platform == "linux"',
    }


def test_release_workflow_builds_and_collects_installers():
    yaml = pytest.importorskip("yaml")
    workflow = PROJECT_ROOT / ".github" / "workflows" / "release.yml"
    steps = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    steps_by_name = {step.get("name"): step for step in steps}

    macos = steps_by_name["Build (macOS)"]
    macos_upload = steps_by_name["Collect verified macOS installer"]
    assert macos_upload["if"] == f"matrix.platform == 'macos' && steps.{macos['id']}.outcome == 'success'"
    assert macos_upload["with"]["path"] == "${{ steps." + macos["id"] + ".outputs.dmg }}"
    assert macos_upload["with"]["if-no-files-found"] == "error"

    windows_native = steps_by_name["Build (Windows Electron)"]
    assert r"& packaging\windows\build_electron_app.ps1 -Version" in windows_native["run"]
    windows_fallback = steps_by_name["Build (Windows fallback)"]
    assert f"steps.{windows_native['id']}.outcome == 'failure'" in windows_fallback["if"]
    windows = windows_fallback["run"]
    commands = [
        '$ErrorActionPreference = "Stop"',
        "python scripts/make_icon.py app/assets/icon.svg packaging/windows/icon.ico",
        r"& packaging\windows\build_app.ps1 -Clean",
        r'Test-Path "dist\Assistant\Assistant.exe"',
        r'Compress-Archive -Path "dist\Assistant\*" -DestinationPath '
        r'"dist\ResearchAssistant-windows-x64-portable.zip"',
        "choco install innosetup --yes --no-progress",
        r"& $iscc packaging\windows\app.iss",
        r'Test-Path "dist\AssistantSetup.exe"',
        r"& packaging\windows\build_msi.ps1",
        r'dist\ResearchAssistant-*-windows-x64.msi',
    ]
    positions = [windows.index(command) for command in commands]
    assert positions == sorted(positions)
    assert windows.count(r"\Inno Setup 6\ISCC.exe") == 2
    assert "$LASTEXITCODE -ne 0" in windows[positions[-4]:positions[-3]]
    assert "$LASTEXITCODE -ne 0" in windows[positions[-2]:positions[-1]]

    upload = steps_by_name["Collect artifacts"]
    assert upload["if"] == "${{ !cancelled() && matrix.platform != 'macos' }}"
    assert set(upload["with"]["path"].split()) >= {
        "dist/*.exe", "dist/*.msi", "dist/*.AppImage", "dist/*.tar.gz", "dist/*.zip",
    }


class TestPyInstallerSpec:
    """Test PyInstaller spec file."""

    @pytest.fixture
    def spec_content(self) -> str:
        spec_path = PACKAGING_WINDOWS / "pyinstaller.spec"
        assert spec_path.exists(), f"pyinstaller.spec not found at {spec_path}"
        return spec_path.read_text(encoding="utf-8")

    def test_pyinstaller_spec_valid(self, spec_content: str) -> None:
        """Parse the .spec file, check required fields."""
        # Check for required PyInstaller components
        assert "Analysis(" in spec_content, "Missing Analysis() call"
        assert "PYZ(" in spec_content, "Missing PYZ() call"
        assert "EXE(" in spec_content, "Missing EXE() call"
        assert "COLLECT(" in spec_content, "Missing COLLECT() call"

        # Check for required variables
        assert "APP_NAME" in spec_content, "Missing APP_NAME variable"
        assert "APP_VERSION" in spec_content, "Missing APP_VERSION variable"

        # Check for basic Python syntax (no f-strings in spec that would break)
        # Try to parse as Python (should be valid Python code)
        # Note: .spec files are Python-like but may have some variations
        # We check for basic structural elements instead
        assert "hidden_imports" in spec_content, "Missing hidden_imports"
        assert "datas" in spec_content, "Missing datas"

    def test_pyinstaller_spec_hidden_imports(self, spec_content: str) -> None:
        """Check key hidden imports exist and unused SDKs are excluded."""
        tree = ast.parse(spec_content)
        assignments = {
            node.targets[0].id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }
        hidden_imports = set(ast.literal_eval(assignments["hidden_imports"]))
        # Also include PROJECT_PACKAGES collected dynamically in the loop
        project_packages = set(ast.literal_eval(assignments["PROJECT_PACKAGES"]))
        all_hidden = hidden_imports | project_packages

        required_imports = [
            "uvicorn.protocols.http.auto",
            "uvicorn.protocols.http.httptools_impl",
            "uvicorn.protocols.websockets.auto",
            "uvicorn.protocols.websockets.websockets_sansio_impl",
            "pydantic",
            "httpx",
            "app",
            "core",
            "skills",
            "memory",
            "agents",
            # Windows-specific
            "webview.platforms.edgechromium",
            "webview.platforms.winforms",
            "clr",
            "pythonnet",
            "winreg",
        ]
        missing = [imp for imp in required_imports if imp not in all_hidden]
        assert not missing, f"Missing required hidden imports: {missing}"
        assert "anthropic" not in all_hidden, "Unused SDK 'anthropic' should not be in hidden_imports"

        excludes = set(ast.literal_eval(assignments["excludes"]))
        redundant_sdks = {"anthropic", "openai", "google", "cohere", "tiktoken", "transformers"}
        missing_excludes = redundant_sdks - excludes
        assert not missing_excludes, f"Redundant SDKs missing from excludes: {sorted(missing_excludes)}"
        for required_win_dep in ("webview", "pythonnet", "clr", "pydantic", "httpx", "uvicorn", "fastapi"):
            assert required_win_dep not in excludes, f"Windows runtime dep must not be excluded: {required_win_dep}"

    def test_pyinstaller_spec_root_entry_and_no_collect_all_bug(self, spec_content):
        tree = ast.parse(spec_content)
        assignments = {node.targets[0].id: node.value for node in tree.body
                       if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
        assert ast.unparse(assignments["SPEC_DIR"]) == "os.path.dirname(os.path.abspath(SPEC))"
        assert ast.unparse(assignments["ROOT_DIR"]) == (
            "os.path.abspath(os.path.join(SPEC_DIR, '..', '..'))"
        )
        analysis = assignments["a"]
        assert ast.unparse(analysis.func) == "Analysis"
        assert ast.unparse(analysis.args[0]) == "[os.path.join(ROOT_DIR, 'app', 'app.py')]"
        config = {keyword.arg: keyword.value for keyword in analysis.keywords}
        assert ast.literal_eval(config["module_collection_mode"]) == {"pptx": "py"}
        assert not any(isinstance(node, ast.Call) and ast.unparse(node.func).endswith("collect_all")
                       for node in ast.walk(tree))
        for target in ("exe", "coll"):
            upx = next(keyword.value for keyword in assignments[target].keywords
                       if keyword.arg == "upx")
            assert ast.literal_eval(upx) is False


class TestBuildScripts:
    """Test PowerShell build scripts."""

    def test_build_script_syntax(self) -> None:
        """Parse PowerShell build_app.ps1, no obvious syntax errors."""
        build_ps1 = PACKAGING_WINDOWS / "build_app.ps1"
        assert build_ps1.exists(), f"build_app.ps1 not found at {build_ps1}"

        content = build_ps1.read_text(encoding="utf-8")

        # Check for basic PowerShell structure
        assert "param(" in content, "Missing param() block"
        assert "function" in content, "Missing function definitions"

        # Check for common syntax issues: unmatched brackets
        open_braces = content.count("{")
        close_braces = content.count("}")
        assert open_braces == close_braces, f"Unmatched braces: {{ {open_braces} vs }} {close_braces}"

        open_parens = content.count("(")
        close_parens = content.count(")")
        assert open_parens == close_parens, f"Unmatched parentheses: ( {open_parens} vs ) {close_parens}"

    def test_build_ps1_valid_spec_invocation(self):
        content = (PACKAGING_WINDOWS / "build_app.ps1").read_text(encoding="utf-8")
        assert re.search(r"^\s*(?:\$result = & )?python -m PyInstaller --version\b", content, re.M)
        assert re.search(r"^\s*python -m PyInstaller @pyArgs\b", content, re.M)
        assert not re.search(r'--(?:onedir|windowed|specpath)\b', content)
        args = re.search(r"(?ms)^\$pyArgs\s*=\s*@\((.*?)^\)", content)
        assert args and '"--noconfirm"' in args[1] and "$SPEC_FILE" in args[1]
        assert re.findall(r"(?mi)^\s*\$PROJECT_ROOT\s*=\s*(.+)$", content) == [
            r'(Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path'
        ]
        assert re.search(r"Push-Location \$PROJECT_ROOT\s+try \{", content)
        assert re.search(r"finally \{\s+Pop-Location\b", content)
        assert re.search(r"^\s*python \$iconScript \$iconSource \$icon\b", content, re.M)

    def test_firewall_script_syntax(self) -> None:
        """Parse firewall.ps1, no obvious syntax errors."""
        firewall_ps1 = PACKAGING_WINDOWS / "firewall.ps1"
        assert firewall_ps1.exists(), f"firewall.ps1 not found at {firewall_ps1}"

        content = firewall_ps1.read_text(encoding="utf-8")

        # Check for basic PowerShell structure
        assert "param(" in content, "Missing param() block"
        assert "function" in content, "Missing function definitions"

        # Check for required functions
        assert "Test-Admin" in content or "function Test-Admin" in content, "Missing Test-Admin function"
        assert "Add-FirewallRule" in content or "function Add-FirewallRule" in content, "Missing Add-FirewallRule function"
        assert "Remove-FirewallRule" in content or "function Remove-FirewallRule" in content, "Missing Remove-FirewallRule function"

        # Check for balanced braces
        open_braces = content.count("{")
        close_braces = content.count("}")
        assert open_braces == close_braces, f"Unmatched braces in firewall.ps1"


class TestInnoSetup:
    """Test Inno Setup installer script."""

    def test_iss_syntax(self) -> None:
        """Parse .iss file, check required NSIS/Inno Setup sections."""
        iss_path = PACKAGING_WINDOWS / "app.iss"
        assert iss_path.exists(), f"app.iss not found at {iss_path}"

        content = iss_path.read_text(encoding="utf-8")

        # Check for required Inno Setup sections
        required_sections = [
            "[Setup]",
            "[Languages]",
            "[Files]",
            "[Icons]",
            "[Registry]",
        ]

        for section in required_sections:
            assert section in content, f"Missing required section: {section}"

        # Check for required Setup variables
        assert "AppName" in content, "Missing AppName"
        assert "AppVersion" in content, "Missing AppVersion"
        assert "AppId" in content, "Missing AppId"

        # Check for basic syntax (balanced brackets)
        # Note: .iss files use {} for constants like {app}, {cm:...}
        # We just check that brackets are present (not strictly balanced due to Inno Setup syntax)
        assert "{" in content, "No brackets found in .iss file"

    def test_iss_guards_optional_signtool_and_chinese_isl(self):
        content = (PACKAGING_WINDOWS / "app.iss").read_text(encoding="utf-8")
        assert re.search(r"(?m)^#ifdef cert_thumb\nSignTool=.*\n#endif$", content)
        assert ('#if FileExists(AddBackslash(SourcePath) + "icon.ico")\n'
                'SetupIconFile=icon.ico\n#endif') in content
        guard = r'#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")'
        blocks = re.findall(rf"(?ms)^{re.escape(guard)}\n(.*?)^#endif$", content)
        guarded_lines = [line for block in blocks for line in block.splitlines()]
        chinese_lines = [line for line in content.splitlines()
                         if line.startswith(('Name: "chinesesimplified"', "chinesesimplified."))]
        assert len(chinese_lines) == 3
        assert guarded_lines == chinese_lines
        assert 'Name: "english"; MessagesFile: "compiler:Default.isl"' in content
        defined = set(re.findall(r"(?m)^#define\s+(\w+)", content))
        assert set(re.findall(r"\{#(\w+)\}", content)) <= defined | {"cert_thumb"}
        assert not re.search(r"(?mi)^Unicode\s*=", content)


class TestSignTool:
    """Test signing scripts."""

    def test_signtool_script_syntax(self) -> None:
        """Parse signtool.ps1 or check for signtool usage in build script."""
        # Check if signtool.ps1 exists
        signtool_ps1 = PACKAGING_WINDOWS / "signtool.ps1"

        if signtool_ps1.exists():
            # If it exists, check syntax
            content = signtool_ps1.read_text(encoding="utf-8")
            assert "param(" in content, "Missing param() block"
            # Check balanced braces
            open_braces = content.count("{")
            close_braces = content.count("}")
            assert open_braces == close_braces, f"Unmatched braces in signtool.ps1"
        else:
            # Check if signtool is referenced in build script
            build_ps1 = PACKAGING_WINDOWS / "build_app.ps1"
            if build_ps1.exists():
                build_content = build_ps1.read_text(encoding="utf-8")
                # Just verify build script exists and has some content
                assert len(build_content) > 100, "build_app.ps1 is too short or empty"
            pytest.skip("signtool.ps1 not found - signing is optional")


class TestRegistryAutostart:
    """Test registry/autostart Python module."""

    def test_registry_autostart_module(self) -> None:
        """Import the Python module, check functions exist."""
        # Look for registry/autostart module in packaging/windows or project
        possible_paths = [
            PACKAGING_WINDOWS / "registry_autostart.py",
            PROJECT_ROOT / "packaging" / "windows" / "registry_autostart.py",
            PROJECT_ROOT / "packaging" / "windows" / "scripts" / "registry_autostart.py",
        ]

        found = None
        for path in possible_paths:
            if path.exists():
                found = path
                break

        if found is None:
            # Check if there's a module in the project for this
            # Try to find any registry-related Python file
            project_registry = list(PROJECT_ROOT.glob("**/registry*.py"))
            if project_registry:
                # Check if it has Windows autostart functions
                for reg_file in project_registry:
                    try:
                        content = reg_file.read_text(encoding="utf-8")
                        # Check for autostart/registry functions
                        if "autostart" in content.lower() or "winreg" in content:
                            found = reg_file
                            break
                    except Exception:
                        continue

        if found is None:
            pytest.skip("registry_autostart.py module not found - autostart is optional")

        # Parse and check for required functions
        content = found.read_text(encoding="utf-8")

        # Try to parse as Python
        try:
            tree = ast.parse(content)
            # Look for function definitions
            functions = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]

            # Check for expected functions (flexible naming)
            has_register = any("register" in f.lower() for f in functions)
            has_unregister = any("unregister" in f.lower() for f in functions)
            has_enable = any("enable" in f.lower() for f in functions)
            has_disable = any("disable" in f.lower() for f in functions)

            assert has_register or has_enable, "Missing register/enable function for autostart"
            assert has_unregister or has_disable, "Missing unregister/disable function for autostart"

        except SyntaxError as e:
            pytest.fail(f"Syntax error in {found}: {e}")


class TestAppcast:
    """Test Squirrel appcast XML."""

    def test_appcast_xml_valid(self) -> None:
        """Parse XML, check required elements."""
        # Look for appcast.xml in RELEASES folder
        appcast_path = PACKAGING_WINDOWS / "RELEASES" / "squirrel_appcast.xml"

        if not appcast_path.exists():
            pytest.skip("squirrel_appcast.xml not found")

        # Parse XML
        try:
            tree = ET.parse(appcast_path)
            root = tree.getroot()
        except ET.ParseError as e:
            pytest.fail(f"Invalid XML in appcast: {e}")

        # Check for required elements
        # RSS should have channel with items
        assert root.tag == "rss", "Root element should be rss"
        assert root.find("channel") is not None, "Missing channel element"

        channel = root.find("channel")
        items = channel.findall("item")
        assert len(items) > 0, "No items found in appcast"

        # Check first item has required elements
        first_item = items[0]
        assert first_item.find("title") is not None, "Item missing title"
        assert first_item.find("pubDate") is not None, "Item missing pubDate"

        # Check for sparkle namespace elements
        # Note: Namespaced elements need namespace handling
        # Check for enclosure (for download URL)
        enclosure = first_item.find("enclosure")
        assert enclosure is not None, "Item missing enclosure element"

        # Check enclosure has required attributes
        assert "url" in enclosure.attrib, "enclosure missing url attribute"
        assert "type" in enclosure.attrib, "enclosure missing type attribute"

        # Check for version (sparkle:version)
        # Handle namespace
        version_elem = first_item.find(".//{http://www.andymatuschak.org/xml-namespaces/sparkle}version")
        assert version_elem is not None, "Item missing sparkle:version element"


# Entry point for running tests
if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestDistDirConsistency:
    """产物目录必须三处一致，且等于 CI 收集产物的那个 `dist/`。

    2026-10-02 实测踩到的缺陷：`build_app.ps1` 写的是
    `$DIST_DIR = Join-Path $PSScriptRoot "dist"` → `packaging\\windows\\dist`，
    而另外两处指向仓库根：
      · `app.iss:26`  `OutputDir=..\\..\\dist`
      · `app.iss:57`  `Source: "..\\..\\dist\\Assistant\\*.*"`
    `release.yml` 收集产物用的也是 `path: dist/*.exe / dist/*.msi / …`。
    于是产物落在 `packaging\\windows\\dist` 时 **CI 根本收不到**，
    app.iss 也会去一个不存在的目录里找构建。

    这三处写在三个文件里、语法各不相同（PowerShell / Inno / YAML），
    没有编译器能替你发现它们不一致 —— 只能静态钉住。
    """

    @pytest.fixture
    def build_ps1(self) -> str:
        return (PACKAGING_WINDOWS / "build_app.ps1").read_text(encoding="utf-8")

    @pytest.fixture
    def iss(self) -> str:
        return (PACKAGING_WINDOWS / "app.iss").read_text(encoding="utf-8")

    def test_build脚本不再输出到packaging_win_dist(self, build_ps1: str) -> None:
        assert '$DIST_DIR    = Join-Path $PSScriptRoot "dist"' not in build_ps1, (
            "build_app.ps1 又把产物写回 packaging\\windows\\dist 了 —— "
            "CI 的 `dist/*.exe` 收不到，app.iss 也去 <repo>\\dist 找")
        assert re.search(r'\$DIST_DIR\s*=\s*Join-Path \$PROJECT_ROOT "dist"',
                         build_ps1), (
            "DIST_DIR 应当由 $PROJECT_ROOT 推导（= 仓库根），"
            "让三个平台输出到同一个 dist/")

    def test_仓库根是往上一级再一级(self, build_ps1: str) -> None:
        """$PSScriptRoot 是 packaging\\windows，仓库根要 `..\\..`。"""
        m = re.search(r'\$PROJECT_ROOT\s*=\s*.*?Join-Path \$PSScriptRoot\s+"([^"]+)"',
                      build_ps1)
        assert m, "找不到 $PROJECT_ROOT 的定义"
        rel = m.group(1).replace("\\", "/").rstrip("/")
        assert rel == "../..", (
            "从 packaging/windows 到仓库根应当是 `..\\..`，实际是 `%s`" % rel)

    def test_iss的输出与取源都落在仓库根dist(self, iss: str) -> None:
        out = re.search(r"^OutputDir\s*=\s*(.+)$", iss, re.M)
        assert out, "app.iss 缺 OutputDir"
        assert out.group(1).strip().replace("\\", "/") == "../../dist", out.group(1)

        srcs = re.findall(r'^Source:\s*"([^"]+)"', iss, re.M)
        assert srcs, "app.iss 没有 Source 行"
        for s in srcs:
            norm = s.replace("\\", "/")
            assert norm.startswith("../../dist/"), (
                "Source 指向 %s —— Inno Setup 相对 app.iss 所在目录解析，"
                "应落到仓库根的 dist/" % s)

    def test_ci收集的就是那个dist(self, iss: str) -> None:
        """上面三处对上了，还得保证 CI 收的确实是同一个目录。"""
        wf = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8")
        # `path: |` 是 YAML 块标量 —— 列表在下一行起、每行缩进。
        # 漏掉 `|` 会一个都匹配不到（写这条时先踩了一次）。
        block = re.search(r"path:\s*\|[ \t]*\n((?:\s+dist/[^\n]*\n)+)", wf)
        assert block, "release.yml 的 upload-artifact 里找不到 dist/ 列表"
        entries = {x.strip() for x in block.group(1).strip().splitlines()}
        assert "dist/*.exe" in entries, (
            "CI 没收 dist/*.exe —— Windows 产物即使构建成功也不会被上传：%s"
            % entries)
        assert not any("packaging" in e for e in entries), entries

    def test_产物目录名三处一致(self, build_ps1: str, iss: str) -> None:
        """PyInstaller 产出的目录名 == app.iss Source 里引用的那个。

        `pyinstaller.spec` 的 APP_NAME 决定目录名；`app.iss` 写死了
        `dist\\Assistant`，`build_app.ps1` 也有一份 `$APP_NAME` 用来打印提示。
        三份各写一个字面量，改一处忘另一处 → 装出来是空程序。
        """
        spec = (PACKAGING_WINDOWS / "pyinstaller.spec").read_text(encoding="utf-8")
        spec_name = re.search(r'^APP_NAME\s*=\s*"([^"]+)"', spec, re.M)
        assert spec_name, "pyinstaller.spec 里找不到 APP_NAME"
        name = spec_name.group(1)

        ps_name = re.search(r'^\$APP_NAME\s*=\s*"([^"]+)"', build_ps1, re.M)
        assert ps_name, "build_app.ps1 里找不到 $APP_NAME"
        assert ps_name.group(1) == name, (
            "build_app.ps1 的 $APP_NAME=%r 与 pyinstaller.spec 的 %r 不一致"
            % (ps_name.group(1), name))

        for s in re.findall(r'^Source:\s*"\.\./\.\./dist/([^/\\]+)/', iss, re.M):
            assert s == name, (
                "app.iss 从 dist\\%s 取源，而 PyInstaller 产出的是 dist\\%s"
                % (s, name))


class TestWindowsMsiPackaging:
    """Validate WiX v5 MSI installer definition, build script, and CI integration."""

    WIX_NS = {"wix": "http://wixtoolset.org/schemas/v4/wxs"}

    def test_installer_wxs_valid_xml_and_wix_v5_contract(self) -> None:
        import xml.etree.ElementTree as ET

        wxs_path = PACKAGING_WINDOWS / "installer.wxs"
        assert wxs_path.is_file(), f"Missing WiX definition: {wxs_path}"
        root = ET.fromstring(wxs_path.read_text(encoding="utf-8"))
        assert root.tag == "{http://wixtoolset.org/schemas/v4/wxs}Wix"

        pkg = root.find("wix:Package", self.WIX_NS)
        assert pkg is not None, "Missing <Package> element"
        assert pkg.attrib.get("Name") == "Research Assistant"
        assert pkg.attrib.get("Scope") == "perUserOrMachine"
        assert pkg.attrib.get("Version") == "$(var.Version)"
        assert re.fullmatch(
            r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
            pkg.attrib.get("UpgradeCode", ""),
        ), "UpgradeCode must be a valid GUID"

        major = pkg.find("wix:MajorUpgrade", self.WIX_NS)
        assert major is not None, "Missing <MajorUpgrade>"

        media = pkg.find("wix:MediaTemplate", self.WIX_NS)
        assert media is not None and media.attrib.get("EmbedCab") == "yes"

        files = root.findall(".//wix:Files", self.WIX_NS)
        assert any(el.attrib.get("Include") == r"$(var.SourceDir)\**" for el in files)

        shortcuts = root.findall(".//wix:Shortcut", self.WIX_NS)
        assert len(shortcuts) >= 2, "Expected Start Menu and Desktop shortcuts"
        for sc in shortcuts:
            assert sc.attrib.get("Target") == "[INSTALLFOLDER]Assistant.exe"

        props = {p.attrib.get("Id"): p.attrib.get("Value") for p in pkg.findall("wix:Property", self.WIX_NS)}
        assert props.get("ARPPRODUCTICON") == "AppIcon.ico"

    def test_build_msi_script_uses_wix_v5_and_matches_dist_layout(self) -> None:
        script_path = PACKAGING_WINDOWS / "build_msi.ps1"
        assert script_path.is_file(), f"Missing MSI build script: {script_path}"
        content = script_path.read_text(encoding="utf-8")
        assert "installer.wxs" in content
        assert "dist\\Assistant" in content
        assert "Assistant.exe" in content
        assert "dotnet tool install --global wix" in content
        assert "-arch x64" in content
        assert "ResearchAssistant-$Version-windows-x64.msi" in content

    def test_release_workflow_collects_msi(self) -> None:
        wf = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        block = re.search(r"path:\s*\|[ \t]*\n((?:\s+dist/[^\n]*\n)+)", wf)
        assert block is not None
        entries = {x.strip() for x in block.group(1).strip().splitlines()}
        assert "dist/*.msi" in entries, f"release.yml must upload dist/*.msi, got: {entries}"
