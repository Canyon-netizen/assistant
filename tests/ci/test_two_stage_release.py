"""两段式发布的离线行为与权限契约。"""

from pathlib import Path

import pytest

from scripts import ci_publish_draft_release as publish
from scripts.ci_release_gate import DRAFT_CANDIDATE_NOTE

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[2]
NAMES = ["ResearchAssistant-1.2.0.dmg", "ResearchAssistant-1.2.0-windows-x64.msi",
         "AssistantSetup.exe", "assistant-1.2.0-x86_64.tar.gz"]


class Client:
    def __init__(self):
        self.release = {"id": 42, "tag_name": "v1.2.0", "draft": True,
                        "body": DRAFT_CANDIDATE_NOTE + "# Changes\n\n| 产物表 |\n",
                        "assets": [{"name": n, "size": 10} for n in NAMES]}
        self.calls = []
        self.status = 200

    def paginate_list(self, path):
        self.calls.append(("GET", path))
        return [self.release] if self.release else []

    def request_json(self, method, path, payload):
        self.calls.append((method, path, payload))
        return self.status, {"html_url": "https://example.test/release"}, {}


def test_promote():
    client = Client()
    result = publish.promote_draft_release(client, "owner/repo", "v1.2.0")
    assert client.calls == [
        ("GET", "/repos/owner/repo/releases?per_page=100"),
        ("PATCH", "/repos/owner/repo/releases/42", {
            "draft": False, "prerelease": False, "make_latest": "true",
            "body": "# Changes\n\n| 产物表 |\n",
        }),
    ]
    assert result == {"tag": "v1.2.0", "release_id": 42,
                      "html_url": "https://example.test/release",
                      "platforms": publish.classify_release_assets(client.release["assets"])["platforms"]}


def test_fallback_assets():
    result = publish.classify_release_assets([
        {"name": n, "size": "12"} for n in
        ["ResearchAssistant-macos-app.tar.gz", "AssistantSetup.EXE", "Assistant.AppImage"]
    ])
    assert result["missing_platforms"] == []
    assert result["platforms"]["macos"] == ["ResearchAssistant-macos-app.tar.gz"]
    assert result["platforms"]["linux"] == ["Assistant.AppImage"]


def test_nexus_promotion_waits_for_native_windows_and_sha256():
    tag = 'v2.2.0'
    client = Client()
    client.release['tag_name'] = tag
    packages = [
        'Nexus-2.2.0-mac-arm64.dmg',
        'Nexus-2.2.0-linux-x86_64.AppImage',
        'AssistantSetup.exe',
    ]
    client.release['assets'] = [{'name': name, 'size': 10} for name in packages]
    with pytest.raises(publish.GitHubApiError, match='windows'):
        publish.promote_draft_release(client, 'owner/repo', tag)
    client.release['assets'].append({'name': 'Nexus-2.2.0-windows-x64.exe', 'size': 10})
    with pytest.raises(publish.GitHubApiError, match='SHA256SUMS'):
        publish.promote_draft_release(client, 'owner/repo', tag)
    client.release['assets'].append({'name': 'SHA256SUMS.txt', 'size': 10})
    assert publish.promote_draft_release(client, 'owner/repo', tag)['tag'] == tag
    assert [call[0] for call in client.calls].count('PATCH') == 1


@pytest.mark.parametrize("tag", ["", "1.2.0", "v01.2.0", "v1.2.0-rc1", "v1.2.0\n", "v1.2.0/evil"])
def test_invalid_tag(tag):
    client = Client()
    with pytest.raises(publish.GitHubApiError):
        publish.promote_draft_release(client, "owner/repo", tag)
    assert client.calls == []


@pytest.mark.parametrize("mode", ["absent", "published", "macos", "windows", "linux", "zip", "empty"])
def test_refuses_incomplete_or_non_draft(mode):
    client = Client()
    if mode == "absent":
        client.release = None
    elif mode == "published":
        client.release["draft"] = False
    elif mode == "empty":
        for a in client.release["assets"]:
            a["size"] = 0
    else:
        platform = "windows" if mode == "zip" else mode
        classified = publish.classify_release_assets(client.release["assets"])
        client.release["assets"] = [a for a in client.release["assets"]
                                    if a["name"] not in classified["platforms"][platform]]
        if mode == "zip":
            client.release["assets"].append({"name": "windows-portable.zip", "size": 20})
    with pytest.raises(publish.GitHubApiError):
        publish.promote_draft_release(client, "owner/repo", "v1.2.0")
    assert all(c[0] != "PATCH" for c in client.calls)


def test_ignores_invalid_assets():
    assert publish.classify_release_assets([
        None, "a.dmg", {}, {"name": 3}, {"name": "", "size": 1},
        {"name": "a.dmg", "size": "bad"}, {"name": "a.exe", "size": -1},
    ])["missing_platforms"] == ["macos", "windows", "linux"]


@pytest.mark.parametrize("body,expected", [
    (DRAFT_CANDIDATE_NOTE + "\n# Changes", "# Changes"),
    ("> [!NOTE]\n> Draft 待实机测试候选版\n> 测试后发布\n\n# Changes", "# Changes"),
    ("> [!NOTE]\n> 其他提示\n\n正文", "> [!NOTE]\n> 其他提示\n\n正文"),
    ("# Changes\n正文", "# Changes\n正文"), ("", ""),
])
def test_strip_banner(body, expected):
    assert publish.strip_draft_candidate_banner(body) == expected


ENV = {"GITHUB_REPOSITORY": "owner/repo", "INPUT_TAG": "v1.2.0", "GITHUB_TOKEN": "token"}


def test_run_success():
    assert publish.run_from_env(ENV, Client()) == 0


@pytest.mark.parametrize("key", list(ENV))
def test_missing_env(key):
    client = Client()
    assert publish.run_from_env({k: v for k, v in ENV.items() if k != key}, client) == 1
    assert client.calls == []


@pytest.mark.parametrize("status", [401, 403, 422, 500])
def test_api_failure(status):
    client = Client()
    client.status = status
    assert publish.run_from_env(ENV, client) == 1


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def test_publish_contract():
    wf = workflow("publish-draft-release.yml")
    assert wf["permissions"] == {}
    assert wf["concurrency"]["cancel-in-progress"] is False
    job = wf["jobs"]["promote-draft-to-latest"]
    assert job["permissions"] == {"contents": "write"}
    checkout, run = job["steps"]
    assert checkout["uses"] == "actions/checkout@v7"
    assert checkout["with"] == {"ref": "${{ github.event.repository.default_branch }}",
                                "persist-credentials": False}
    assert run["run"] == "python3 -m scripts.ci_publish_draft_release"
    assert run["env"]["INPUT_TAG"] == "${{ inputs.tag }}"
    assert all("${{" not in s.get("run", "") for s in job["steps"])


def test_build_contract():
    wf = workflow("build-test-installers.yml")
    assert wf["permissions"] == {"contents": "read"}
    inputs = wf.get("on", wf.get(True))["workflow_dispatch"]["inputs"]
    assert inputs["ref"]["default"] == "dev"
    assert inputs["platforms"]["options"] == ["all", "macos", "windows", "linux"]
    plan = wf["jobs"]["plan"]
    assert plan["outputs"]["matrix"] == "${{ steps.select.outputs.matrix }}"
    assert all("${{" not in s.get("run", "") for s in plan["steps"])
    plan_run = plan["steps"][0]["run"]
    for token in ("macos-latest", "windows-latest", "ubuntu-latest"):
        assert token in plan_run
    job = wf["jobs"]["build"]
    assert job["needs"] == "plan"
    assert "matrix." not in str(job.get("if", ""))
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"] == "${{ fromJson(needs.plan.outputs.matrix) }}"
    checkout = job["steps"][0]
    assert checkout["with"] == {"ref": "${{ inputs.ref || 'dev' }}", "fetch-depth": 0,
                                "persist-credentials": False}
    for step in job["steps"]:
        run = step.get("run", "")
        assert "${{ inputs." not in run and "${{ github.event." not in run
        assert "gh-release" not in step.get("uses", "")
        assert "git tag" not in run and "gh release" not in run
    macos_run = next(step["run"] for step in job["steps"]
                     if step.get("name") == "Build and verify the macOS Electron DMG")
    assert macos_run.index("hdiutil attach") < macos_run.index(
        'python scripts/write_source_manifest.py --check-electron "$mount/Nexus.app"'
    ) < macos_run.index("export NEXUS_PACKAGED_RECOVERY_BINARY")
    upload = job["steps"][-1]
    assert upload["uses"] == "actions/upload-artifact@v7"
    assert upload["if"] == "${{ !cancelled() }}"
    assert upload["with"]["retention-days"] == 14
    assert upload["with"]["if-no-files-found"] == "warn"
    assert set(upload["with"]["path"].splitlines()) == {
        "dist/Nexus-*-mac-arm64.dmg",
        "dist/Nexus-*-windows-x64.exe",
        "dist/Nexus-*-linux-*.AppImage",
        "dist/Nexus-*-linux-*.tar.gz",
        "validation/",
    }
    manifest = next(step for step in job["steps"] if step.get("name") == "Record candidate commit and SHA-256")
    assert manifest["if"] == "always() && !cancelled()"
    assert "if len(candidates) != 1:" in manifest["run"]
    assert "candidate.json" in manifest["run"] and "SHA256SUMS" in manifest["run"]


def test_no_process_or_urlopen():
    source = (ROOT / "scripts/ci_publish_draft_release.py").read_text()
    assert "subprocess" not in source and "urlopen" not in source
