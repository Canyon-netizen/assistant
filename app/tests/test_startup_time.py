"""app/tests/test_startup_time.py — 启动耗时测试。

测量 import app.backend.server 的耗时和各模块导入时间。
"""
import sys
import time
from pathlib import Path

# 添加项目根到 sys.path
APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


def measure_import_time(module_name: str) -> tuple[float, bool]:
    """测量单个模块的导入时间。

    Returns:
        (import_time_ms, success)
    """
    start = time.perf_counter()
    try:
        __import__(module_name)
        elapsed = (time.perf_counter() - start) * 1000
        return elapsed, True
    except Exception as e:
        elapsed = (time.perf_counter() - start) * 1000
        print(f"  [FAIL] {module_name}: {e}")
        return elapsed, False


def main():
    print("=" * 60)
    print("启动耗时分析")
    print("=" * 60)

    # 1. 测量 server.py 整体导入
    print("\n[1] 测量 server.py 整体导入...")
    start = time.perf_counter()
    try:
        import app.backend.server
        total_ms = (time.perf_counter() - start) * 1000
        print(f"  总耗时: {total_ms:.1f}ms")
    except Exception as e:
        total_ms = (time.perf_counter() - start) * 1000
        print(f"  总耗时: {total_ms:.1f}ms (失败: {e})")
        return

    # 2. 逐个测量关键模块导入
    print("\n[2] 测量各模块导入耗时...")

    modules = [
        # 核心模块
        "app.backend.config",
        "app.backend.health",
        "app.backend.llm",
        "app.backend.logging",
        "app.backend.profile",
        "app.backend.update",
        "app.backend.session",
        "app.backend.chat",
        "app.backend.export",
        "app.backend.favorite",
        "app.backend.feedback",
        "app.backend.installer",
        "app.backend.monitor",
        "app.backend.onboarding",
        "app.backend.designer",
        # skills & agents
        "skills.router_registry",
        "memory.manager",
        "core.app",
        # 额外模块
        "telemetry.skill_monitor",
    ]

    results = []
    for mod in modules:
        ms, ok = measure_import_time(mod)
        results.append((mod, ms, ok))

    # 3. 输出 Top 10 最慢
    print("\n[3] Top 10 最慢模块:")
    results.sort(key=lambda x: x[1], reverse=True)
    for i, (mod, ms, ok) in enumerate(results[:10], 1):
        status = "✓" if ok else "✗"
        print(f"  {i:2d}. [{status}] {mod}: {ms:.1f}ms")

    # 4. 统计
    success_count = sum(1 for _, _, ok in results if ok)
    total_count = len(results)
    print(f"\n[4] 统计: {success_count}/{total_count} 模块导入成功")

    # 5. 输出 Python 导入时间（如果可用）
    print("\n[5] 使用 python -X importtime 可获得更详细的分析")
    print("    python -X importtime -c 'import app.backend.server' 2>&1 | head -30")


if __name__ == "__main__":
    main()
