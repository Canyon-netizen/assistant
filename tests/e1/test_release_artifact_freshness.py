"""Check the Python backend source manifest shipped inside the Electron macOS app."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.write_source_manifest import check_electron_manifest, write_manifest

ROOT = Path(__file__).resolve().parents[2]
EMBEDDED_BACKEND = Path("Contents/Resources/nexus-backend")
BACKEND_MANIFEST = Path("Contents/Resources/SOURCE_MANIFEST.json")


@pytest.fixture
def electron_artifact(tmp_path):
    project = tmp_path / "project"
    spec = project / "packaging/macos/pyinstaller.spec"
    spec.parent.mkdir(parents=True)
    spec.write_text(
        'PROJECT_PACKAGES = ["app"]\n'
        'DATA_DIRS = ["prompts"]\n'
        'DATA_FILES = []\n'
        '_DROP_DIRS = {"__pycache__"}\n'
        '_DROP_SUFFIX = (".pyc",)\n'
        '_DROP_FILES = set()\n',
        encoding="utf-8",
    )
    (project / "app").mkdir()
    (project / "app/server.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "app/obsolete.py").write_text("VALUE = 0\n", encoding="utf-8")
    (project / "prompts").mkdir()
    (project / "prompts/reading.yaml").write_text("version: 1\n", encoding="utf-8")

    onedir = tmp_path / "dist/Nexus"
    onedir.mkdir(parents=True)
    (onedir / "Nexus").write_bytes(b"fixture backend executable")
    write_manifest(onedir, project)
    app = tmp_path / "installer/Nexus.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/MacOS/Nexus").write_bytes(b"fixture Electron executable")
    shutil.copytree(onedir, app / EMBEDDED_BACKEND)
    return project, app


def test_fresh_embedded_manifest_passes(electron_artifact):
    project, app = electron_artifact
    shipped = json.loads((app / EMBEDDED_BACKEND / BACKEND_MANIFEST).read_text(encoding="utf-8"))
    payloads = {
        "app/server.py": b"VALUE = 1\n",
        "app/obsolete.py": b"VALUE = 0\n",
        "prompts/reading.yaml": b"version: 1\n",
    }
    assert shipped == {name: sha256(data).hexdigest() for name, data in payloads.items()}
    assert check_electron_manifest(app, project) == []


def test_old_top_level_manifest_does_not_pass(electron_artifact):
    project, app = electron_artifact
    path = app / EMBEDDED_BACKEND / BACKEND_MANIFEST
    path.replace(app / BACKEND_MANIFEST)

    problems = check_electron_manifest(app, project)
    assert problems == [f"嵌入后端缺少源码指纹：{path}"]


def test_nonexistent_electron_app_does_not_pass(electron_artifact):
    project, app = electron_artifact

    missing = app.with_name("Missing.app")
    problems = check_electron_manifest(missing, project)
    assert problems == [f"嵌入后端缺少源码指纹：{missing / EMBEDDED_BACKEND / BACKEND_MANIFEST}"]


@pytest.mark.parametrize("payload", [b"{", b"\xff", b"[]", b"{}", b'{"app/server.py": "invalid"}'])
def test_invalid_embedded_manifest_fails(electron_artifact, payload):
    project, app = electron_artifact
    (app / EMBEDDED_BACKEND / BACKEND_MANIFEST).write_bytes(payload)

    problems = check_electron_manifest(app, project)
    assert len(problems) == 1
    assert BACKEND_MANIFEST.name in problems[0]
    assert "源码指纹" in problems[0]


def test_stale_embedded_manifest_fails_at_the_command_line(electron_artifact):
    project, app = electron_artifact
    script = project / "scripts/write_source_manifest.py"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "scripts/write_source_manifest.py", script)
    command = [sys.executable, str(script), "--check-electron", str(app)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    fresh = subprocess.run(command, capture_output=True, encoding="utf-8", env=env, timeout=30)
    assert fresh.returncode == 0, fresh.stderr

    (project / "app/server.py").write_text("VALUE = 2\n", encoding="utf-8")
    (project / "app/new_module.py").write_text("VALUE = 3\n", encoding="utf-8")
    (project / "app/obsolete.py").unlink()

    stale = subprocess.run(command, capture_output=True, encoding="utf-8", env=env, timeout=30)
    assert stale.returncode == 1
    assert "源码已修改：app/server.py" in stale.stderr
    assert "包内清单缺少源码：app/new_module.py" in stale.stderr
    assert "包内清单仍包含已移除的源码：app/obsolete.py" in stale.stderr


def test_electron_build_checks_embedded_sources_before_copying_the_app():
    script = (ROOT / "packaging/macos/build_electron_app.sh").read_text(encoding="utf-8")
    assert script.index('scripts/write_source_manifest.py" --check-electron "${BUILT_APP}"') < script.index(
        'cp -R "${BUILT_APP}" "dist/${APP_NAME}.app"'
    )


def test_built_electron_app_matches_current_backend_sources():
    override = os.environ.get("ASSISTANT_RELEASE_APP_PATH")
    app = Path(override) if override else ROOT / "dist/Nexus.app"
    if override is None and not app.exists():
        pytest.skip("没有实际的 Electron 应用包")
    assert not (problems := check_electron_manifest(app, ROOT)), "\n".join(problems[:30])
