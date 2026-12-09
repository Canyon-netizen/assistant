"""版本同步与自动发布的离线契约。"""
import base64
import plistlib
import shutil

import pytest

from scripts.release import bump_version as b
from scripts import ci_auto_release_on_bump as m
from scripts.ci_pr_auto_approve_merge import GitHubApiError

SHA = 'a' * 64
REPO = 'owner/repo'


def test_repository_consistency():
    assert b.check_version_consistency() == []


@pytest.mark.parametrize('dry_run', [True, False])
def test_bump(tmp_path, dry_run):
    cur_ver, cur_build = b.read_current_version()
    major, minor, _ = map(int, cur_ver.split('.'))
    target_version = f'{major}.{minor + 1}.0'
    expected_build = b.compute_build_number(target_version, cur_build)
    originals = {}
    for relative in b._patterns(target_version, expected_build):
        source, target = b.ROOT / relative, tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        originals[relative] = target.read_bytes()
    result = b.bump_version(target_version, root=tmp_path, dry_run=dry_run)
    assert len(result['files']) == 5
    assert b.check_version_consistency(tmp_path) == []
    if dry_run:
        assert all((tmp_path / p).read_bytes() == data for p, data in originals.items())
    else:
        assert b.read_current_version(tmp_path) == (target_version, expected_build)
        assert all((tmp_path / p).read_bytes() != data for p, data in originals.items())
        import re
        assert re.findall(rb'<!--.*?-->', originals['packaging/macos/Info.plist'], re.S) == re.findall(
            rb'<!--.*?-->', (tmp_path / 'packaging/macos/Info.plist').read_bytes(), re.S)


@pytest.mark.parametrize('version', ['01.2.0', '1.2', 'v1.2.0', '1.2.0-beta', '1.2.0\n'])
def test_invalid_version(version):
    with pytest.raises(ValueError):
        b.bump_version(version, dry_run=True)


@pytest.mark.parametrize('version,previous,expected', [
    ('1.1.3', None, '113'), ('1.1.4', '113', '114'), ('1.2.0', '114', '120'),
    ('2.0.0', '120', '200'), ('1.10.0', '199', '11000'),
    ('1.2.0', '11000', '11001'), ('1.1.3', '113', '10103')])
def test_build(version, previous, expected):
    assert b.compute_build_number(version, previous) == expected


class Client:
    def __init__(self, version, tags, status=201, dispatch_status=204, sha=SHA):
        self.calls = []
        self.tags = tags
        content = base64.b64encode(plistlib.dumps({'CFBundleShortVersionString': version})).decode()
        self.responses = [(200, {'object': {'sha': sha}}, {}),
                          (200, {'content': content}, {}), (status, {}, {}), (dispatch_status, None, {})]

    def request_json(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        return self.responses.pop(0)

    def paginate_list(self, path):
        assert path == f'/repos/{REPO}/tags?per_page=100'
        return [{'name': name} for name in self.tags]


@pytest.mark.parametrize('version,tags,status,outcome', [
    ('1.1.3', ['v1.1.3'], 201, 'skipped'), ('1.1.2', ['v1.1.3'], 201, 'skipped'),
    ('1.2.0', ['v1.1.3'], 201, 'triggered'), ('1.2.0', [], 201, 'triggered'),
    ('1.2.0', ['nightly', 'v1.0-beta', 'v01.9.0'], 201, 'triggered'),
    ('1.2.0', [], 422, 'already_tagged')])
def test_release(version, tags, status, outcome):
    client = Client(version, tags, status)
    assert m.maybe_trigger_release_for_main(client, REPO)[0] == outcome
    assert client.calls[1][1].endswith('?ref=' + SHA)
    posts = [c for c in client.calls if c[0] == 'POST']
    assert len(posts) == {'skipped': 0, 'triggered': 2, 'already_tagged': 1}[outcome]
    if posts:
        assert posts[0] == ('POST', f'/repos/{REPO}/git/refs', {'ref': f'refs/tags/v{version}', 'sha': SHA})
    if outcome == 'triggered':
        assert posts[1] == ('POST', f'/repos/{REPO}/actions/workflows/release.yml/dispatches',
                            {'ref': 'main', 'inputs': {'tag': f'v{version}'}})


@pytest.mark.parametrize('sha', ['a' * 40, SHA])
def test_sha(sha):
    assert m.maybe_trigger_release_for_main(Client('1.2.0', [], sha=sha), REPO)[0] == 'triggered'


def test_failures():
    for client in [Client('01.2.0', []), Client('1.2.0', [], sha='a' * 41),
                   Client('1.2.0', [], status=403), Client('1.2.0', [], dispatch_status=403)]:
        with pytest.raises(GitHubApiError):
            m.maybe_trigger_release_for_main(client, REPO)


def test_environment():
    env = dict(GITHUB_REPOSITORY=REPO, GITHUB_TOKEN='test')
    assert m.run_from_env(env, Client('1.2.0', [])) == 0
    for key in env:
        assert m.run_from_env({**env, key: ''}, Client('1.2.0', [])) == 1
    assert m.run_from_env({**env, 'TARGET_BASE_BRANCH': 'bad branch'}, Client('1.2.0', [])) == 1


def test_workflow():
    yaml = pytest.importorskip('yaml')
    doc = yaml.safe_load((b.ROOT / '.github/workflows/auto-release-on-version-bump.yml').read_text())
    assert doc['name'] == 'Auto Release on Version Bump'
    assert doc.get('on', doc.get(True)) == {'push': {'branches': ['main']}, 'workflow_dispatch': {}}
    assert doc['permissions'] == {}
    assert doc['concurrency'] == {'group': 'auto-release-on-version-bump', 'cancel-in-progress': False}
    job, = doc['jobs'].values()
    assert job['permissions'] == {'contents': 'write', 'actions': 'write'}
    checkout, run = job['steps']
    assert checkout == {'uses': 'actions/checkout@v7', 'with': {
        'ref': '${{ github.event.repository.default_branch }}', 'persist-credentials': False}}
    assert run['run'] == 'python3 -m scripts.ci_auto_release_on_bump'
    assert '${{' not in run['run']
    for rel in ('scripts/release/bump_version.py', 'scripts/ci_auto_release_on_bump.py'):
        text = (b.ROOT / rel).read_text()
        assert 'subprocess' not in text and 'urlopen' not in text
