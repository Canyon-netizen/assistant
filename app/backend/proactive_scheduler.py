"""app.backend.proactive_scheduler — C8 主动能力定时调度器。

后台 asyncio task，定期检查：
- IdleDetector: 用户是否长时间无活动
- TaskReminder: 是否有到期任务
- PaperAlert: 订阅者是否有新论文匹配
- Blog: 已启用的博客源是否需要刷新

提醒通过 MultiBridgeHub.broadcast() 推送，博客扫描刷新已订阅内容。
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import TYPE_CHECKING, Any, Coroutine, Dict, List, Optional

# ⚠⚠ 2026-10-22 补：这几个名字是**懒加载**的（`_get_idle_detector()` 里才 import）
#   ⇒ 注解里写 `Optional["IdleDetector"]` 时，**模块作用域里没有那个名字**
#   ⇒ ⇒ `typing.get_type_hints()` 会在这个模块上**炸**
#   ⇒ ⇒ 用 `TYPE_CHECKING` 块声明：**运行期不 import**（懒加载的语义不变）
#   ⇒ ⇒ 而**类型检查器与工具**看得见这个名字。
if TYPE_CHECKING:  # pragma: no cover
    from agents.proactive import IdleDetector, PaperAlert, Task, TaskReminder

import logging

logger = logging.getLogger(__name__)

# 环境变量控制
_SCHEDULER_ENABLED = os.environ.get("C8_SCHEDULER_ENABLED", "1") != "0"
_CHECK_INTERVAL = 60  # 秒
_BLOG_SCAN_INTERVAL_SECONDS = 12 * 3600


# ────────────────────────── C8 模块单例（懒加载） ──────────────────────────

_idle_detector: Optional["IdleDetector"] = None
_task_reminder: Optional["TaskReminder"] = None
_paper_alert: Optional["PaperAlert"] = None
_bridge_hub: Optional[Any] = None

# 用于 PaperAlert 的模拟论文数据
# ⚠ **测试专用**。生产代码零调用点（只有 test_c8_scheduler.py 直接赋值），
#   所以它**永远不是生产的数据来源**。真实来源见 `_maybe_run_daily_papers()`。
#   保留它是为了让「匹配到就广播」这条判据仍能注入确定性的输入 ——
#   判据钉的是机制（匹配⇒广播），不是数据从哪来。
_simulated_papers: List[Dict[str, Any]] = []

# 真实扫到、**还没推送过**的论文（由 `_feed_paper_alert` 填充）。
_scanned_papers: List[Dict[str, Any]] = []

# 已经推送过的论文 id。
# ⚠ 没有它，主循环每 60 秒会把同一篇论文重播一遍 —— 一天 1440 次。
#   这不是假设：真实扫描只在每天跑一次，而广播循环是 60 秒一轮，
#   只要队列不清空就会一直重播（原来没暴露，只因为生产恒空）。
_announced_ids: set = set()

# 进程内的每日扫描去重。跨进程的幂等由 daily_papers 落盘的 date 负责；
# 这一道是为了**不每 60 秒去读一次盘**，不是为了替代它。
_last_daily_scan_date: Optional[str] = None
_daily_scan_in_flight = False
_paper_retry_counts: Dict[str, int] = {}
_last_daily_blog_scan_ts: Optional[float] = None


async def _wait_for_worker(work: Coroutine[Any, Any, Any], *, timeout: float) -> None:
    """等待调度工作线程的回执，并传播关服取消。"""
    worker = asyncio.create_task(work)
    try:
        # Python 3.10/3.11 的 wait_for 可能吞掉与子任务完成同时到达的取消。
        done, _ = await asyncio.wait((worker,), timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        worker.result()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


async def _maybe_run_daily_papers() -> None:
    """每天只受理一次后台任务；循环不等待扫描的网络或模型。"""
    global _last_daily_scan_date, _daily_scan_in_flight
    today = time.strftime("%Y-%m-%d", time.localtime())
    if _last_daily_scan_date == today or _daily_scan_in_flight:
        return
    _daily_scan_in_flight = True
    try:
        from app.backend.paper_scans import ScanService
        # 预算只约束本地受理。网络/模型在任务线程里，协作式预算由服务负责。
        await _wait_for_worker(
            asyncio.to_thread(
                ScanService().start, request_id=uuid.uuid4().hex, force=False,
                analyze=True, source="automatic",
            ),
            timeout=10.0,
        )
        _last_daily_scan_date = today
    except Exception as e:
        logger.warning("每日论文扫描受理失败: %s: %s", type(e).__name__, e)

    finally:
        _daily_scan_in_flight = False


async def _maybe_run_daily_blogs() -> None:
    """每 12 小时检查一次，在线程内刷新过期博客源。"""
    global _last_daily_blog_scan_ts
    now = time.monotonic()
    if (_last_daily_blog_scan_ts is not None
            and now - _last_daily_blog_scan_ts < _BLOG_SCAN_INTERVAL_SECONDS):
        return
    _last_daily_blog_scan_ts = now
    try:
        from app.backend.blog_api import scan_blogs_if_stale

        await _wait_for_worker(asyncio.to_thread(scan_blogs_if_stale, min_interval_hours=12.0), timeout=45.0)
    except Exception as exc:
        logger.warning("定时博客扫描失败: %s: %s", type(exc).__name__, exc)


async def _maybe_run_scheduled_tasks() -> None:
    """在工作线程内执行到期的自定义定时任务。"""
    if os.environ.get("CUSTOM_SCHEDULES_ENABLED", "1") == "0":
        return
    try:
        from core import scheduled_tasks

        await _wait_for_worker(asyncio.to_thread(scheduled_tasks.run_due_jobs), timeout=180.0)
    except Exception as exc:
        logger.warning("自定义定时任务执行失败: %s", type(exc).__name__)


async def _maybe_tick_quota_harvester() -> None:
    """推进配额自治任务，失败时保留调度循环。"""
    if os.environ.get("QUOTA_HARVESTER_ENABLED", "1") == "0":
        return
    try:
        from core import quota_harvester

        await _wait_for_worker(asyncio.to_thread(quota_harvester.get_manager().tick_scheduled), timeout=15.0)
    except Exception as exc:
        logger.warning("配额自治推进调度失败: %s", exc)


def _get_idle_detector() -> "IdleDetector":
    global _idle_detector
    if _idle_detector is None:
        from agents.proactive import IdleDetector

        # 从配置读取阈值，默认 5 分钟
        threshold = 300.0
        try:
            from app.backend import config

            threshold = getattr(config.config.general, "idle_threshold_seconds", 300.0)
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)
        _idle_detector = IdleDetector(threshold_seconds=threshold)
    return _idle_detector


def _get_task_reminder() -> "TaskReminder":
    global _task_reminder
    if _task_reminder is None:
        from agents.proactive import TaskReminder

        _task_reminder = TaskReminder()
    return _task_reminder


def _get_paper_alert() -> "PaperAlert":
    global _paper_alert
    if _paper_alert is None:
        from agents.proactive import PaperAlert

        _paper_alert = PaperAlert()
    return _paper_alert


def _get_bridge_hub():
    global _bridge_hub
    if _bridge_hub is None:
        from agents.bridge.channels import MultiBridgeHub

        # 尝试从 app context 获取已初始化的 hub
        try:
            from core.app import get_app_context

            ctx = get_app_context()
            if ctx and hasattr(ctx, "bridge_hub"):
                _bridge_hub = ctx.bridge_hub
                return _bridge_hub
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)

        # 否则创建空 hub（不会真正发送）
        _bridge_hub = MultiBridgeHub(transports=[])
    return _bridge_hub


# ────────────────────────── 通知构建 ──────────────────────────


def _build_idle_message(idle_seconds: float) -> Dict[str, Any]:
    return {
        "type": "idle_alert",
        "title": "用户闲置提醒",
        "body": f"您已闲置 {int(idle_seconds)} 秒，是否需要休息一下？",
        "idle_seconds": idle_seconds,
    }


def _build_task_message(task: "Task") -> Dict[str, Any]:
    return {
        "type": "task_reminder",
        "title": "任务到期提醒",
        "body": f"任务「{task.name}」已到期",
        "task_name": task.name,
    }


def _build_paper_message(user: str, paper: Dict[str, Any], matches: List[str]) -> Dict[str, Any]:
    return {
        "type": "paper_alert",
        "title": "论文推送",
        "body": f"您订阅的论文「{paper.get('title', 'Unknown')}」有新匹配: {', '.join(matches)}",
        "paper": paper,
        "matches": matches,
    }


def _build_scanned_paper_message(paper: Dict[str, Any]) -> Dict[str, Any]:
    """真实扫描到的论文 → 推送载荷。

    分析结论（`paper["analysis"]`）挂在载荷里。**没有分析时载荷照样成立**，
    只是 `analysis` 为 None —— 论文是真的，说「分析了」才是假的。
    """
    title = str(paper.get("title") or "Unknown")
    analysis = paper.get("analysis") or None
    sub = paper.get("sub") or ""
    head = "订阅「%s」新论文" % sub if sub else "新论文"
    if isinstance(analysis, dict):
        note = str(analysis.get("note") or "").strip()
        rel = str(analysis.get("relevance") or "").strip()
        body = "【%s】%s" % (rel, note) if rel and note else (note or rel)
        if not body:
            body = "（模型没有给出结论）"
    else:
        body = "（本篇未做模型分析：没有可用的 LLM 客户端或分析降级）"
    return {
        "type": "paper_alert",
        "title": head,
        "body": "%s —— %s" % (title, body),
        "paper": paper,
        "matches": [],
        "source": "arxiv_daily",
    }


def _paper_key(paper: Dict[str, Any]) -> str:
    """论文的稳定标识。去重靠它，所以不能空。"""
    return str(paper.get("id") or paper.get("url") or "").strip()


def _feed_paper_alert(result: Dict[str, Any]) -> None:
    """把扫描结果里的论文放进待推送队列（按 id 去重）。

    ⚠ 签名里**没有** `daily_papers` 也没有 `logger` 参数：
      函数体只用 `result`，日志走模块级 `logger`。
      第一版多传了一个没用的模块参数，收尾时又漏删一行旧调用
      （`...(daily_papers, result, logger)`）⇒ 每天那次扫描
      **每次都抛 TypeError**（`takes 2 positional arguments but 3 were given`），
      而扫描结果已落盘、端点读得到 ⇒ 界面上一切正常，
      **只有日志里有一行红**。本项目最该消灭的那类失效。
      ⇒ 判据必须**真调**这条路径，不能只测 `_feed_paper_alert` 本身。

    ⚠ 刻意**不**在这里过一遍 `PaperAlert.check_paper`：
    `arxiv_daily` 取回的论文**已经**是按订阅关键词/分类筛过的，
    再匹配一次是白做功；而且生产里 `PaperAlert._subscriptions` 恒空
    （`grep '.subscribe('` 在 app/ skills/ agents/ workflows/ 里零命中），
    过一遍必然得到零条 —— 那正是「论文真的扫到了，却一条都不推」。
    """
    global _scanned_papers

    if not isinstance(result, dict):
        return
    papers = result.get("papers")
    if not isinstance(papers, list) or not papers:
        return

    added = 0
    for p in papers:
        if not isinstance(p, dict):
            continue
        key = _paper_key(p)
        # 没有稳定 id 的条目**不推**：拿标题当 key 会把同一篇的两条记录
        # 当成两篇推两次，而这种条目本来也不该出现在扫描结果里。
        if not key or key in _announced_ids:
            continue
        _announced_ids.add(key)
        _scanned_papers.append(p)
        added += 1
    if added:
        logger.info("每日论文：%d 篇新入队（已推送过 %d 篇）",
                    added, len(_announced_ids))


def _pop_announced_papers() -> List[Dict[str, Any]]:
    """取走待推送的论文并清空队列（推过就不会再推第二次）。"""
    global _scanned_papers
    out, _scanned_papers = _scanned_papers, []
    return out


def _requeue_failed_paper(paper: Dict[str, Any], max_retries: int = 3) -> bool:
    """失败论文最多重新入队三次；保留去重标记，避免重新扫描绕过上限。"""
    key = _paper_key(paper)
    if not key:
        return False
    retries = _paper_retry_counts.get(key, 0)
    if retries >= max_retries:
        logger.warning("论文推送达到重试上限，放弃: %s", key)
        return False
    _paper_retry_counts[key] = retries + 1
    if not any(_paper_key(item) == key for item in _scanned_papers):
        _scanned_papers.append(paper)
    return True


# ────────────────────────── 核心调度循环 ──────────────────────────


async def run_c8_scheduler():
    """C8 主动能力调度主循环。"""
    if not _SCHEDULER_ENABLED:
        logger.info("C8 scheduler disabled by C8_SCHEDULER_ENABLED=0")
        return

    logger.info("C8 scheduler started (interval=%ds)", _CHECK_INTERVAL)

    from agents.bridge.channels import BridgeMessage, MessageType

    idle_detector = _get_idle_detector()
    task_reminder = _get_task_reminder()
    paper_alert = _get_paper_alert()
    bridge_hub = _get_bridge_hub()

    while True:
        try:
            # 0. 每日论文扫描（**每天一次**，不是每 60 秒一次）
            #    原来这里没有这一项：论文源从来没接过
            #    （原第 181 行注释自认「生产环境应有外部论文源」，
            #      而它遍历的 `_simulated_papers` 注释写着「测试用」、
            #      生产代码零调用点 ⇒ 恒空 ⇒ PaperAlert 永远不会触发）。
            await _maybe_run_daily_papers()
            await _maybe_run_daily_blogs()
            await _maybe_run_scheduled_tasks()
            await _maybe_tick_quota_harvester()

            # 1. 检查 IdleDetector
            if idle_detector.is_idle():
                idle_seconds = idle_detector.idle_duration()
                logger.info("IdleDetector triggered: idle_seconds=%.1f", idle_seconds)
                msg = _build_idle_message(idle_seconds)
                bridge_msg = BridgeMessage(
                    id=str(uuid.uuid4()),
                    source="c8_scheduler",
                    target="user",
                    type=MessageType.NOTIFICATION,
                    content=msg,
                )
                try:
                    await bridge_hub.broadcast(bridge_msg)
                except Exception as e:
                    logger.warning("Failed to broadcast idle message: %s", e)

            # 2. 检查 TaskReminder
            due_tasks = task_reminder.get_due()
            for task in due_tasks:
                logger.info("TaskReminder triggered: task=%s", task.name)
                msg = _build_task_message(task)
                bridge_msg = BridgeMessage(
                    id=str(uuid.uuid4()),
                    source="c8_scheduler",
                    target="user",
                    type=MessageType.NOTIFICATION,
                    content=msg,
                )
                try:
                    await bridge_hub.broadcast(bridge_msg)
                    task_reminder.mark_reminded(task)
                except Exception as e:
                    logger.warning("Failed to broadcast task message: %s", e)

            # 3a. **真实**每日扫描到的新论文（生产路径）
            #     arxiv_daily 已经按订阅筛过一遍，这里直接推，不再匹配。
            for paper in _pop_announced_papers():
                msg = _build_scanned_paper_message(paper)
                bridge_msg = BridgeMessage(
                    id=str(uuid.uuid4()),
                    source="c8_scheduler",
                    target="user",
                    type=MessageType.NOTIFICATION,
                    content=msg,
                )
                try:
                    await bridge_hub.broadcast(bridge_msg)
                except Exception as e:
                    logger.warning("Failed to broadcast scanned paper: %s", e)
                    _requeue_failed_paper(paper)
                else:
                    _paper_retry_counts.pop(_paper_key(paper), None)

            # 3b. PaperAlert 关键词匹配（`_simulated_papers` 驱动）
            #     ⚠ `_simulated_papers` 生产恒空 —— 真数据走 3a。
            for paper in _simulated_papers:
                # 假设有一个订阅用户列表
                for user in paper_alert._subscriptions.keys():
                    matches = paper_alert.check_paper(user, paper)
                    if matches:
                        logger.info("PaperAlert triggered: user=%s, paper=%s, matches=%s",
                                    user, paper.get("title"), matches)
                        msg = _build_paper_message(user, paper, matches)
                        bridge_msg = BridgeMessage(
                            id=str(uuid.uuid4()),
                            source="c8_scheduler",
                            target=user,
                            type=MessageType.NOTIFICATION,
                            content=msg,
                        )
                        try:
                            await bridge_hub.broadcast(bridge_msg)
                        except Exception as e:
                            logger.warning("Failed to broadcast paper message: %s", e)

        except asyncio.CancelledError:
            logger.info("C8 scheduler cancelled")
            break
        except Exception as e:
            logger.exception("C8 scheduler error: %s", e)

        await asyncio.sleep(_CHECK_INTERVAL)

    logger.info("C8 scheduler stopped")


# ────────────────────────── 外部接口（用于测试） ──────────────────────────


def reset_c8_singletons():
    """重置所有单例（测试用）。"""
    global _idle_detector, _task_reminder, _paper_alert, _bridge_hub
    global _simulated_papers, _scanned_papers, _announced_ids
    global _last_daily_scan_date, _last_daily_blog_scan_ts, _daily_scan_in_flight
    _idle_detector = None
    _task_reminder = None
    _paper_alert = None
    _bridge_hub = None
    _simulated_papers = []
    # 每日扫描的新状态也要清，否则判据之间互相污染：
    # `_announced_ids` 残留会让后一条用例的论文被当成「已推过」而静默消失。
    _scanned_papers = []
    _announced_ids = set()
    _last_daily_scan_date = None
    _daily_scan_in_flight = False
    _paper_retry_counts.clear()
    _last_daily_blog_scan_ts = None


def get_idle_detector() -> "IdleDetector":
    """获取 IdleDetector 实例（测试用）。"""
    return _get_idle_detector()


def get_task_reminder() -> "TaskReminder":
    """获取 TaskReminder 实例（测试用）。"""
    return _get_task_reminder()


def get_paper_alert() -> "PaperAlert":
    """获取 PaperAlert 实例（测试用）。"""
    return _get_paper_alert()


def add_simulated_paper(paper: Dict[str, Any]):
    """添加模拟论文（测试用）。"""
    _simulated_papers.append(paper)


def get_simulated_papers() -> List[Dict[str, Any]]:
    """获取模拟论文列表（测试用）。"""
    return _simulated_papers
