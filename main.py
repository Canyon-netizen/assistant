"""End-to-end demo：把 Skills + Memory + Agents + DPR Bridge 串起来。

跑法：
    python main.py                          # 默认：跑最小 pipeline（不调真实 LLM）
    python main.py --user "搜索 transformer 论文"   # 单轮 query
    python main.py --session                # 多轮 session 演示
    python main.py --ingest-dpr             # 把 dpr 论文灌进 memory
    python main.py --export-training        # 导出训练 JSONL
    python main.py --stats                  # 打印各组件统计
    python main.py --orchestrator           # 跑 orchestrator 完整 demo

设计目标：
- 让"框架长什么样"一目了然
- 默认不调真实 LLM → 离线可跑、CI 友好
- 接 LLM / DPR / Memory 都是可选开关
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 让脚本从项目根跑
sys.path.insert(0, str(Path(__file__).resolve().parent))

# 尝试导入 app 模块（pywebview / fastapi 可选）
try:
    from app.app import main as _app_main, main_dev as _app_dev
    _HAS_APP = True
    _APP_ERR = None
except ImportError as e:
    _HAS_APP = False
    _APP_ERR = str(e)


def _banner(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def build_registry():
    """加载 skill registry（4 个 P0 skill）。"""
    from skills.registry import SkillRegistry
    return SkillRegistry.from_dir("skills")


def build_memory(session_id: str = "demo", user_id: str = "demo_user"):
    """三层 MemoryManager。"""
    from memory.manager import MemoryManager
    return MemoryManager(
        root_dir="memory_store",
        session_id=session_id,
        user_id=user_id,
    )


def build_orchestrator(skip_llm: bool = True):
    """Orchestrator（默认 skip_llm 保证冒烟测试稳定）。"""
    from agents.orchestrator import Orchestrator
    from agents.gate import GatePolicy
    from agents.fact_checker import FactChecker
    return Orchestrator(
        gate_policy=GatePolicy(),
        fact_checker=FactChecker(),
    )


def cmd_single_query(query: str, use_llm: bool = False):
    """单轮 query：路由 → skill → 输出。"""
    _banner(f"单轮 query: {query!r}")

    reg = build_registry()
    print(f"✓ 已注册 {len(reg.list())} 个 skill: {[s.name for s in reg.list()]}")

    from skills.router import SkillRouter
    router = SkillRouter(registry=reg)
    plan = router.plan(query)
    print(f"✓ 路由 plan: {plan}")

    result = router.route(query)
    print(f"✓ 执行结果: status={result.get('status', 'n/a')}")
    out = result.get("result") or {}
    if isinstance(out, dict) and "papers" in out:
        print(f"  → 找到 {len(out['papers'])} 篇论文")
    else:
        print(f"  → {str(out)[:200]}")


def cmd_session(use_llm: bool = False):
    """多轮 session：模拟用户和 orchestrator 互动。"""
    _banner("多轮 session")

    mem = build_memory(session_id="demo_session")

    # 写入短期记忆：用户画像
    mem.short.set("user_profile", {"expertise": "ML PhD", "interests": ["LLM", "RL"]})
    print(f"✓ ShortTerm.user_profile: {mem.short.get('user_profile')}")

    # 第一轮：Orchestrator 跑 3 个 query
    queries = [
        "搜索 transformer 论文",
        "解析 https://arxiv.org/abs/1706.03762",
        "给最近看过的论文打 8.5 分",
    ]
    orch = build_orchestrator(skip_llm=not use_llm)
    event_count = 0
    for q in queries:
        print(f"\n  user: {q}")
        result = orch.run(user_request=q, skip_llm_agents=not use_llm)
        n_deliv = len(result.deliverables)
        print(f"  bot : delivered={n_deliv} | "
              f"gate_decisions={len(result.gate.decisions) if result.gate else 0} | "
              f"fact_issues={sum(len(fc.issues) for fc in result.fact_checks)} | "
              f"elapsed={result.elapsed_ms}ms")
        # 记录到 short-term
        mem.short.set(f"event_{event_count}", {"query": q, "delivered": n_deliv})
        event_count += 1

    print(f"\n✓ ShortTerm 共 {len(mem.short.snapshot()['data'])} 条")
    print(f"✓ MidTerm path: {mem.mid.root}")
    print(f"✓ LongTerm path: {mem.long.root}")


def cmd_ingest_dpr():
    """把 dpr 论文灌进 memory。"""
    _banner("DPR → Memory 灌数据")

    try:
        from bridge.dpr_bridge import DPRBridge
    except Exception as e:
        print(f"⚠️ DPRBridge 不可用: {e}")
        print("  → DPR 数据库不在项目里？检查 ../daily-paper-reader/")
        return

    try:
        dpr = DPRBridge()
    except Exception as e:
        print(f"⚠️ DPRBridge 初始化失败: {e}")
        return

    stats = dpr.stats()
    print(f"✓ DPR 数据: {stats}")

    mem = build_memory(session_id="dpr_ingest")
    try:
        n = dpr.ingest_into_memory(mem, limit=50)
    except Exception as e:
        print(f"⚠️ ingest_into_memory 失败: {e}")
        return
    print(f"✓ 已灌入 {n} 篇论文到 memory")

    paper = mem.short.get("last_paper_ingested")
    if paper:
        print(f"  示例: {paper.get('title', '?')[:80]}")


def cmd_export_training():
    """从 DPR 导出训练 JSONL。"""
    _banner("DPR → 训练 JSONL")

    try:
        from bridge.dpr_bridge import DPRBridge
    except Exception as e:
        print(f"⚠️ DPRBridge 不可用: {e}")
        return

    try:
        dpr = DPRBridge()
    except Exception as e:
        print(f"⚠️ DPRBridge 初始化失败: {e}")
        return

    out_dir = Path("training_data")
    out_dir.mkdir(exist_ok=True)
    try:
        paths = dpr.export_papers_to_training(out_dir=out_dir, ratios=(0.8, 0.1, 0.1))
    except Exception as e:
        print(f"⚠️ 导出失败: {e}")
        return
    print(f"✓ 已导出: {paths}")
    for p in paths:
        if p.exists():
            print(f"  {p.name}: {p.stat().st_size / 1024:.1f} KB")


def cmd_stats():
    """打印各组件统计。"""
    _banner("组件统计")

    reg = build_registry()
    skills = reg.list()
    print(f"Skills: {len(skills)} 个 → {[s.name for s in skills]}")

    mem = build_memory(session_id="stats")
    snap = mem.short.snapshot()
    print(f"Memory ShortTerm: {len(snap['data'])} 条")
    print(f"Memory MidTerm path: {mem.mid.root} | projects: {mem.mid.list_projects()}")
    print(f"Memory LongTerm path: {mem.long.root} | users: {mem.long.list_users()}")

    # DPR
    try:
        from bridge.dpr_bridge import DPRBridge
        dpr = DPRBridge()
        s = dpr.stats()
        print(f"DPR Bridge: papers={s.get('total_papers')} | "
              f"sessions={s.get('total_sessions')}")
    except Exception as e:
        print(f"DPR Bridge: ⚠️ {type(e).__name__}: {str(e)[:80]}")


def cmd_orchestrator_demo():
    """Orchestrator 跑一遍完整 pipeline（带 Gate + Fact-Checker）。"""
    _banner("Orchestrator Demo")

    orch = build_orchestrator(skip_llm=True)

    # 模拟一个 candidate 灌进 context（实际是从 skill 来）
    # 这里演示 skip_llm 模式：proposals 是空的，gate 也就没有 decisions
    result = orch.run(user_request="评分这篇 transformer 论文", skip_llm_agents=True)

    print(f"user_request: {result.user_request}")
    print(f"proposals   : {len(result.proposals)}")
    print(f"deliverables: {len(result.deliverables)}")
    print(f"fact_checks : {len(result.fact_checks)}")
    print(f"skipped     : {result.skipped_agents}")
    print(f"final_output: {result.final_output}")
    print(f"elapsed_ms  : {result.elapsed_ms}")

    # 直接演示 Gate + FactChecker（不依赖 proposals）
    from agents.gate import Gate, GatePolicy
    from agents.fact_checker import FactChecker
    gate = Gate(policy=GatePolicy())
    candidates = [
        {"id": "c1", "title": "Attention Is All You Need", "score": 9.5, "confidence": 0.9},
        {"id": "c2", "title": "Some weak paper", "score": 4.0, "confidence": 0.3},
    ]
    decisions = gate.decide(candidates)
    print(f"\nGate 决策:")
    # 把 title 从原 candidates 取
    title_by_id = {c["id"]: c.get("title", "?") for c in candidates}
    for d in decisions.decisions:
        title = title_by_id.get(d.candidate_id, "?")
        print(f"  {d.candidate_id} ({title[:30]}): {d.bucket} "
              f"(score={d.score}, reasons={d.reasons})")

    fc = FactChecker()
    fc_result = fc.check(
        text="Transformer [Vaswani et al., 2017] 用了 self-attention，"
             "见 https://arxiv.org/abs/1706.03762，性能比 RNN 好 0.5 BLEU。"
    )
    print(f"\nFact-Check: valid={fc_result.valid}, issues={len(fc_result.issues)}")
    for issue in fc_result.issues[:5]:
        print(f"  - {issue}")


def main():
    ap = argparse.ArgumentParser(description="Research Assistant end-to-end demo")
    ap.add_argument("--user", help="单轮 query（路由 → skill）")
    ap.add_argument("--session", action="store_true", help="跑多轮 session")
    ap.add_argument("--ingest-dpr", action="store_true", help="把 dpr 数据灌进 memory")
    ap.add_argument("--export-training", action="store_true", help="导出训练 JSONL")
    ap.add_argument("--orchestrator", action="store_true", help="跑 orchestrator 完整 demo")
    ap.add_argument("--stats", action="store_true", help="打印组件统计")
    ap.add_argument("--with-llm", action="store_true", help="启用真实 LLM（需要配置 .env）")
    ap.add_argument("--app", action="store_true", help="启动桌面 GUI app")
    ap.add_argument("--app-dev", action="store_true", help="启动 app 但只跑后端（不开窗）")
    args = ap.parse_args()

    # --app 或 --app-dev 模式
    if args.app or args.app_dev:
        if not _HAS_APP:
            print("⚠️ 缺 pywebview / fastapi：pip install 'pywebview[qt]' fastapi uvicorn")
            print(f"  错误详情: {_APP_ERR}")
            return
        if args.app:
            _app_main()
        else:
            _app_dev()
        return

    # 默认行为：什么 flag 都没给 → 跑 stats + orchestrator demo
    # 注意：--app / --app-dev 已在上面单独处理，这里只处理其他 flag
    if not any([args.user, args.session, args.ingest_dpr, args.export_training,
                args.orchestrator, args.stats]):
        cmd_stats()
        cmd_orchestrator_demo()
        return

    if args.stats:
        cmd_stats()
    if args.user:
        cmd_single_query(args.user, use_llm=args.with_llm)
    if args.session:
        cmd_session(use_llm=args.with_llm)
    if args.ingest_dpr:
        cmd_ingest_dpr()
    if args.export_training:
        cmd_export_training()
    if args.orchestrator:
        cmd_orchestrator_demo()


if __name__ == "__main__":
    main()