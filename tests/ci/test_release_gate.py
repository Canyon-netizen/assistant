"""发布门禁的离线行为与工作流契约。"""

import hashlib
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from scripts import ci_release_gate as gate

ROOT = Path(__file__).resolve().parents[2]


def put(root, platform, name, data=b"package"):
    path = root / gate.ARTIFACT_DIR_NAMES[platform] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def packages(root):
    for platform, name in zip(gate.PLATFORMS, ("app.dmg", "app.msi", "app.tar.gz")):
        put(root, platform, name)


@pytest.mark.parametrize(
    "missing,build_result", [(None, "success"), ("linux", "success"), (None, "failure")]
)
def test_completeness(tmp_path, missing, build_result):
    packages(tmp_path)
    if missing:
        (tmp_path / gate.ARTIFACT_DIR_NAMES[missing] / "app.tar.gz").unlink()
    report = gate.evaluate_release_artifacts(tmp_path, build_result=build_result)
    complete = missing is None and build_result == "success"
    assert report["is_complete"] is complete
    assert report["draft"] is True
    assert report["make_latest"] == "false"
    assert report["missing_platforms"] == ([missing] if missing else [])
    assert report["total_files"] == (2 if missing else 3)
    assert report["build_result"] == build_result


def test_portable_zip_is_not_windows_installer(tmp_path):
    packages(tmp_path)
    (tmp_path / gate.ARTIFACT_DIR_NAMES["windows"] / "app.msi").unlink()
    put(tmp_path, "windows", "portable.zip")
    report = gate.evaluate_release_artifacts(tmp_path)
    assert report["missing_platforms"] == ["windows"]
    assert report["draft"] is True
    assert report["total_files"] == 3


def test_nexus_release_requires_native_packages_and_hashes_every_payload(tmp_path):
    tag = 'v2.2.0'
    packages(tmp_path)
    assert gate.evaluate_release_artifacts(tmp_path, tag=tag)['missing_platforms'] == list(gate.PLATFORMS)
    files = [put(tmp_path, platform, names[-1], f'{platform} asset'.encode())
             for platform, names in gate.native_artifact_names(tag).items()]
    reports = gate.evaluate_release_artifacts(tmp_path, tag=tag)
    assert reports['is_complete']
    manifest = gate.write_artifact_checksums(tmp_path)
    assert manifest.name == gate.SHA256SUMS_NAME
    lines = manifest.read_text().splitlines()
    assert len(lines) == 6
    for path in files:
        assert f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}' in lines
    put(tmp_path, 'linux', files[0].name)
    with pytest.raises(ValueError, match='duplicate release asset name'):
        gate.write_artifact_checksums(tmp_path)


@pytest.mark.parametrize(
    "platform,name", [("macos", "app.tar.gz"), ("windows", "setup.exe"), ("linux", "app.AppImage")]
)
def test_alternate_suffixes_and_nested_files(tmp_path, platform, name):
    put(tmp_path, platform, "nested/" + name)
    report = gate.evaluate_release_artifacts(tmp_path)
    assert report["platforms"][platform] == {
        "ok": True, "files": [{"name": "nested/" + name, "size": 7}]
    }


def test_empty_and_hidden_files_ignored(tmp_path):
    for platform in gate.PLATFORMS:
        for name, data in (("empty.tar.gz", b""), (".hidden.tar.gz", b"x"), (".cache/app.tar.gz", b"x")):
            put(tmp_path, platform, name, data)
    report = gate.evaluate_release_artifacts(tmp_path)
    assert report["total_files"] == 0
    assert report["missing_platforms"] == list(gate.PLATFORMS)
    assert report["is_complete"] is False


def test_empty_release_fails(tmp_path, capsys):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("original", encoding="utf-8")
    output = tmp_path / "outputs"
    assert gate.run_from_env({
        "ARTIFACTS_DIR": str(tmp_path / "absent"),
        "GITHUB_OUTPUT": str(output), "CHANGELOG_PATH": str(changelog),
    }) == 1
    assert "::error::三个平台都没产出任何文件" in capsys.readouterr().out
    assert "total_files=0\n" in output.read_text()
    assert changelog.read_text() == "original"


@pytest.mark.parametrize("complete", [True, False])
def test_env_outputs_and_changelog(tmp_path, complete):
    artifacts = tmp_path / "artifacts"
    packages(artifacts)
    if not complete:
        (artifacts / gate.ARTIFACT_DIR_NAMES["linux"] / "app.tar.gz").unlink()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Changes\n\nExisting notes\n", encoding="utf-8")
    output = tmp_path / "outputs"
    output.write_text("existing=value\n", encoding="utf-8")
    assert gate.run_from_env({
        "ARTIFACTS_DIR": str(artifacts), "BUILD_RESULT": "success",
        "RELEASE_TAG": "v1.2.3", "CHANGELOG_PATH": str(changelog),
        "GITHUB_OUTPUT": str(output),
    }) == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values == {
        "existing": "value", "total_files": "3" if complete else "2",
        "is_complete": str(complete).lower(), "draft": "true",
        "make_latest": "false", "missing_platforms": "" if complete else "linux",
    }
    text = changelog.read_text()
    assert "Existing notes" in text and "v1.2.3" in text
    assert "app.dmg (7 bytes)" in text and "app.msi (7 bytes)" in text
    assert "✅" in text
    if complete:
        assert text.startswith("> [!NOTE]") and "WARNING" not in text
        assert "Draft" in text and "Publish Draft Release" in text
        assert "app.tar.gz" in text
    else:
        assert text.startswith("> [!WARNING]")
        assert "Draft" in text and "Latest" in text and "❌" in text


def test_failure_warning_with_all_packages(tmp_path):
    packages(tmp_path)
    text = gate.render_release_summary_markdown(
        gate.evaluate_release_artifacts(tmp_path, build_result="failure")
    )
    assert text.startswith("> [!WARNING]")
    assert "failure" in text and "Draft" in text


def test_missing_changelog_is_allowed(tmp_path):
    put(tmp_path, "windows", "portable.zip")
    assert gate.run_from_env({
        "ARTIFACTS_DIR": str(tmp_path), "CHANGELOG_PATH": str(tmp_path / "absent.md"),
    }) == 0
    assert not (tmp_path / "absent.md").exists()


def test_workflow_contract():
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    for job in (jobs["build"], jobs["release"]):
        checkout = next(s for s in job["steps"] if s.get("uses") == "actions/checkout@v7")
        assert checkout["with"]["ref"] == "${{ github.event_name == 'workflow_dispatch' && inputs.tag || github.ref }}"
        assert checkout["with"]["fetch-depth"] == 0
        for step in job["steps"]:
            assert "${{ github.event.inputs." not in step.get("run", "")
            assert "${{ inputs." not in step.get("run", "")
    steps = jobs["release"]["steps"]
    download = next(s for s in steps if "download-artifact@" in s.get("uses", ""))
    assert download["with"]["merge-multiple"] is False
    publish = next(s for s in steps if "gh-release@" in s.get("uses", ""))
    assert publish["with"]["draft"] == "${{ steps.gate.outputs.draft == 'true' }}"
    assert publish["with"]["make_latest"] == "${{ steps.gate.outputs.make_latest }}"
    check = next(s for s in steps if s.get("id") == "gate")
    assert "python3 -m scripts.ci_release_gate" in check["run"]
    assert check["env"] == {
        "ARTIFACTS_DIR": "artifacts", "BUILD_RESULT": "${{ needs.build.result }}",
        "RELEASE_TAG": "${{ steps.meta.outputs.tag }}", "CHANGELOG_PATH": "CHANGELOG.md",
    }
    enforce = next(s for s in steps if s.get("name") == "Enforce 3-platform completeness")
    assert enforce["if"] == "steps.gate.outputs.is_complete != 'true'"
    assert "::error::" in enforce["run"] and "exit 1" in enforce["run"]
    changelog = next(s for s in steps if s.get("name") == "Build changelog")
    assert steps.index(changelog) < steps.index(check) < steps.index(publish) < steps.index(enforce)
    resolve = next(s for s in steps if s.get("name") == "Resolve tag")
    assert r"^v[0-9]+\.[0-9]+\.[0-9]+$" in resolve["run"]
    assert "::error::" in resolve["run"] and "exit 1" in resolve["run"]


def test_gate_uses_no_process_or_network():
    source = (ROOT / "scripts/ci_release_gate.py").read_text()
    assert "import subprocess" not in source
    assert "urlopen" not in source
