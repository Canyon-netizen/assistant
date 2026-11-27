"""Codex 命令行；访问令牌只由环境变量提供。"""
from pathlib import Path

from router.records import check_policy

OUTBOUND_FEATURES = ("apps", "plugins", "browser_use", "browser_use_external", "in_app_browser", "computer_use")
ALWAYS_DISABLED = ("multi_agent",)


def codex_command(workdir: Path, policy: dict, *, mcp_url: str | None = None,
                  effort: str = "medium", codex_bin: str = "codex") -> list[str]:
    """保留用户配置里的 Windows 沙箱设置，按本次策略关闭额外通道。"""
    check_policy(policy)
    command = [codex_bin, "exec", "--json", "--color", "never", "--ephemeral", "--skip-git-repo-check",
               "-s", policy["sandbox"], "-C", str(workdir), "-c", f'model_reasoning_effort="{effort}"']
    if mcp_url is not None:
        command += ["-c", f'mcp_servers.research_assistant.url="{mcp_url}"',
                    "-c", 'mcp_servers.research_assistant.bearer_token_env_var="RA_MCP_TOKEN"']
    if not policy["web_search"]:
        command += ["-c", 'web_search="disabled"']
    if not policy["outbound"]:
        for feature in OUTBOUND_FEATURES:
            command += ["--disable", feature]
    for feature in ALWAYS_DISABLED:
        command += ["--disable", feature]
    return command + ["-"]
