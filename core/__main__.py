"""core.__main__ — CLI 入口。

用法:
    python3 -m core status    # 显示状态
    python3 -m core health    # 健康检查
    python3 -m core diag      # 诊断信息
"""
import sys
from typing import Optional


def cmd_status(args: Optional[list] = None) -> int:
    """显示系统状态。"""
    from core import build_context

    ctx = build_context()
    health = ctx.health()

    print("=== 系统状态 ===")
    print(f"初始化: {'是' if health.get('initialized') else '否'}")
    print(f"LLM 启用: {'是' if health.get('llm_enabled') else '否'}")

    if "skills" in health:
        print(f"Skills 数量: {health['skills']}")

    if "retriever" in health:
        print(f"检索器: {health['retriever']}")

    if health.get("degradation"):
        deg = health["degradation"]
        print(f"降级模式: {deg.get('mode', 'unknown')}")

    return 0


def cmd_health(args: Optional[list] = None) -> int:
    """健康检查。"""
    from core.health import get_health_summary

    result = get_health_summary()

    print("=== 健康检查 ===")
    print(f"状态: {result['status']}")

    for name, comp in result.get("components", {}).items():
        status_icon = {
            "healthy": "✓",
            "degraded": "⚠",
            "unhealthy": "✗",
            "unknown": "?",
        }.get(comp.get("status", "unknown"), "?")

        print(f"  {status_icon} {name}: {comp.get('status', 'unknown')}")
        if comp.get("message"):
            print(f"      {comp['message']}")

    return 0 if result["status"] == "healthy" else 1


def cmd_diag(args: Optional[list] = None) -> int:
    """诊断信息。"""
    from core.diagnostics import collect_diagnostics, format_diagnostics_for_display

    data = collect_diagnostics()
    print(format_diagnostics_for_display(data))

    # 可选导出
    if args and "--export" in args:
        from core.diagnostics import export_diagnostics
        path = export_diagnostics()
        print(f"\n完整诊断已导出到: {path}")

    return 0


def main() -> int:
    """CLI 主入口。"""
    if len(sys.argv) < 2:
        print("用法:")
        print("  python3 -m core status    # 显示状态")
        print("  python3 -m core health    # 健康检查")
        print("  python3 -m core diag     # 诊断信息")
        return 1

    cmd = sys.argv[1]
    args = sys.argv[2:]

    commands = {
        "status": cmd_status,
        "health": cmd_health,
        "diag": cmd_diag,
    }

    if cmd not in commands:
        print(f"未知命令: {cmd}")
        return 1

    return commands[cmd](args)


if __name__ == "__main__":
    sys.exit(main())
