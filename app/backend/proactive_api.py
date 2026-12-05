"""C8 产品路由：真实日报/周报、论文扫描结果与用户任务。

保留既有模块入口供 server 组装；聚合数据与持久化由各领域服务负责。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error


def register_proactive_routes(app) -> None:
    from app.backend.research_reports import register_report_routes
    from app.backend.tasks import register_task_routes
    from app.backend.paper_subscriptions import register_subscription_routes
    from app.backend.paper_scans import register_scan_routes
    from app.backend.paper_reading import register_reading_routes

    register_task_routes(app)
    register_report_routes(app)
    register_subscription_routes(app)
    register_scan_routes(app)
    register_reading_routes(app)

    @app.get("/api/proactive/paper-alerts")
    async def get_paper_alerts():
        """最近一次每日论文扫描的结果（真数据）。

        ⚠⚠ 2026-10-06 换掉了原来的实现。原来这里返回
        `_fallback_papers()` / `_STATE["paper_feed"]` —— 五条**硬编码 demo
        论文**（`proactive_api.py:112-151` 的 candidates）加上一个写死的
        订阅 `("default", ["retrieval","rag"], ["Lewis"])`，`status` 还报 `ok`。
        用户在界面上看到的是「命中 2 条订阅关键词」和两篇看起来很真的论文，
        **而他从来没有订阅过任何东西**。

        假论文比没有论文更糟：它让用户以为「这个系统在帮我盯着」，
        于是他不会去订自己真正关心的方向。

        现在读 `app.backend.daily_papers` 的真实扫描结果。
        没扫过 / 没订阅 / 扫失败，三种情况各有各的说法，
        **`alerts` 永远只装真扫到的论文**。
        """
        try:
            from app.backend.daily_papers import alerts_payload
            from app.backend.paper_reading import ReadingStore
            from starlette.concurrency import run_in_threadpool
            return await run_in_threadpool(lambda: ReadingStore().overlay(alerts_payload()))
        except Exception as e:      # noqa: BLE001
            # 报「读不到」而不是回落到假数据 ——
            # 回落的那一刻，界面就又开始说谎了。
            return {
                "status": "error",
                "reason": _safe_client_error(e),
                "alerts": [], "subscriptions": [], "source": None,
            }
