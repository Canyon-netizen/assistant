"""外网 URL 不能借回环代理绕过 Python 测试的网络闸门。"""
import urllib.error
import urllib.request

import pytest
import conftest as gate


@pytest.mark.parametrize("target", [
    "https://api.openai.com/v1/chat/completions",
    urllib.request.Request("https://external.invalid/v1", data=b"private-input"),
])
def test_remote_target_is_rejected_before_proxy_or_transport(monkeypatch, target):
    seen = []
    monkeypatch.setattr(gate, "_ALLOW_EXTERNAL", False)
    monkeypatch.setattr(gate, "_real_urlopen", lambda *a, **kw: seen.append(a))
    with pytest.raises(urllib.error.URLError, match="测试里禁止访问外网目标"):
        gate._guarded_urlopen(target)
    assert seen == []


@pytest.mark.parametrize("target", ["http://127.0.0.1:7860/health", "http://localhost:7860/health", "file:///fixture.pdf"])
def test_local_and_file_targets_reach_existing_transport(monkeypatch, target):
    seen = []
    def transport(url, **kwargs):
        seen.append((url, kwargs))
        return "LOCAL_FIXTURE"
    monkeypatch.setattr(gate, "_ALLOW_EXTERNAL", False)
    monkeypatch.setattr(gate, "_real_urlopen", transport)
    assert gate._guarded_urlopen(target, timeout=3) == "LOCAL_FIXTURE"
    assert seen == [(target, {"timeout": 3})]


def test_explicit_network_run_keeps_existing_escape_hatch(monkeypatch):
    seen = []
    monkeypatch.setattr(gate, "_ALLOW_EXTERNAL", True)
    monkeypatch.setattr(gate, "_real_urlopen", lambda url: seen.append(url) or "EXPLICIT_FIXTURE")
    assert gate._guarded_urlopen("https://external.invalid") == "EXPLICIT_FIXTURE"
    assert seen == ["https://external.invalid"]
