"""策略必须原样约束命令行；凭证只通过环境变量引用。"""
import pytest

from executors.codex import ALWAYS_DISABLED, OUTBOUND_FEATURES, codex_command


@pytest.mark.parametrize("sandbox", ["read-only", "workspace-write"])
@pytest.mark.parametrize("web_search,outbound", [(False, False), (True, False), (False, True), (True, True)])
@pytest.mark.parametrize("mcp_url", [None, "http://127.0.0.1:8765/mcp"])
def test_commands(tmp_path, monkeypatch, sandbox, web_search, outbound, mcp_url):
    token = "private-token-never-in-command"
    monkeypatch.setenv("RA_MCP_TOKEN", token)
    policy = dict(sandbox=sandbox, web_search=web_search, outbound=outbound, untrusted_input=False)
    command = codex_command(tmp_path, policy, mcp_url=mcp_url, effort="high", codex_bin="custom-codex")
    assert command[:13] == [
        "custom-codex", "exec", "--json", "--color", "never", "--ephemeral", "--skip-git-repo-check",
        "-s", sandbox, "-C", str(tmp_path), "-c", 'model_reasoning_effort="high"']
    disabled = [command[index + 1] for index, item in enumerate(command[:-1]) if item == "--disable"]
    assert disabled == ([] if outbound else list(OUTBOUND_FEATURES)) + list(ALWAYS_DISABLED)
    assert ('web_search="disabled"' in command) is (not web_search)
    config = [command[index + 1] for index, item in enumerate(command[:-1]) if item == "-c"]
    if mcp_url:
        assert f'mcp_servers.research_assistant.url="{mcp_url}"' in config
        assert 'mcp_servers.research_assistant.bearer_token_env_var="RA_MCP_TOKEN"' in config
    else:
        assert not any(item.startswith("mcp_servers.") for item in config)
    assert command[-1] == "-" and token not in " ".join(command)
    assert "--ignore-user-config" not in command


@pytest.mark.parametrize("web_search,outbound", [(True, False), (False, True), (True, True)])
def test_reject_untrusted_external_access(tmp_path, web_search, outbound):
    with pytest.raises(ValueError, match="不可信"):
        codex_command(tmp_path, dict(sandbox="read-only", web_search=web_search,
                                     outbound=outbound, untrusted_input=True))


def test_untrusted_offline_policy(tmp_path):
    command = codex_command(tmp_path, dict(sandbox="read-only", web_search=False,
                                          outbound=False, untrusted_input=True))
    assert 'model_reasoning_effort="medium"' in command
    assert "multi_agent" in command
