"""app.backend.monitor — 运行监控（A-051 ~ A-060）。

一个进程内单例，集中收：
- 运行日志环（A-051 级别过滤 / A-057 导出）
- 请求延迟统计（A-052：count / p50 / p95 / 错误率 + 最近请求）
- LLM 调用统计（A-053：次数 / 错误数 / 平均耗时）
- skill 调用统计（A-054：按名字聚合）
- 错误聚合（A-055：按 类型+消息 分组，计数 + 最近一次）
- 告警（A-056：对统计值过阈值生成提示）
- 健康检查（A-058：llm / ollama / 磁盘 / 内存）
- 持久化（A-059：计数落 memory_store/monitor.json，启动时读回）

设计原则：所有 record_* 方法都不抛异常、都是 O(1) 摊销；
静默失败（监控坏了不能拖垮主流程）。
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from core.file_io import atomic_json_write
from core.paths import data_root
from core.runtime_relay_client import redact_relay_secrets
import logging
logger = logging.getLogger(__name__)

_URL_CREDENTIALS_RE = re.compile(r"(?<=://)[^:\s/@]+:[^\s/@]+(?=@)")
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[-_]?key|token|access[-_]?token|secret|password|passwd|auth|key)=)([^&\s#]+)",
    re.IGNORECASE,
)


def _redact_monitor_text(value: Any) -> str:
    """统一脱敏监控日志、错误聚合与导出文本中的凭据和敏感查询参数。"""
    text = redact_relay_secrets(str(value or ""))
    text = _URL_CREDENTIALS_RE.sub("[REDACTED]", text)
    text = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", text)
    return text

APP_ROOT = Path(__file__).resolve().parents[2]
MONITOR_FILE = data_root() / "monitor.json"

LOG_RING = 1000
REQ_RING = 500
ERR_RING = 200

# 日志级别排序（过滤用）
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _percentile(sorted_values: List[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    k = int(round((len(sorted_values) - 1) * pct))
    return sorted_values[max(0, min(k, len(sorted_values) - 1))]


def _ollama_check(st) -> Dict[str, Any]:
    """`OllamaStatus` ⇒ 健康面板那一行。**纯函数**，判据直接喂三种形状。

    `installed=True, running=False` 有**两种**成因，字段上分不开，
    只能靠 `error`：

        · daemon 真的没起                   → 处方是 `ollama serve`（对的）
        · `ollama --version` 超时/二进制坏   → 处方完全不是重启（照做只会越错越乱）

    `app/installer/ollama.py::check_status()` 在 `ollama --version` 失败时
    置 `st.error` 后**直接 return**，此时正是 `installed=True, running=False`。

    ⚠ 2026-10-03 修：原来这段**丢掉 `st.error`**，于是「探不了」被写成
    「未运行」—— 而 `ollama serve` 对一个坏二进制毫无帮助，越照做越错。
    与 `app/frontend/js/model-manager.js` 是同一根因的**第二个消费端**。

    抽成纯函数的理由：内联在 `Monitor.health()` 里时，判据只能对源码做
    正则匹配，而这段的错误恰恰「看起来对」（`ok=False` 无论如何都对，
    只有 `detail` 撒谎）。
    """
    if getattr(st, "error", None):
        return {"ok": False, "detail": f"探测失败：{st.error}"}
    installed = bool(getattr(st, "installed", False))
    version = getattr(st, "version", None)
    return {
        "ok": bool(installed and getattr(st, "running", False)),
        "detail": (f"v{version}" if version else
                   ("未运行" if installed else "未安装")),
    }


# 建议文案集中放在这里，便于判据按**性质**（而不是措辞）检查。
#
# ⚠ 2026-10-04 改过一次措辞：第一版写的是「点『重新探测』」——
#   **全仓根本没有这个控件**（`grep -rn 重新探测 app/frontend/` 只命中一句
#   代码注释），而且 monitor 面板**打开时每 2 秒自动重试**
#   （`monitor-panel.js:51` 的 `_mpTimer`）。所以那句话既把人指到不存在的
#   按钮，又暗示了一个**根本不需要**的动作 ——
#   「把人指到不存在的命令/控件」正是本项目反复治的那族缺陷，
#   这次是我自己新造的。
#   判据：`test_探测面板的补救文案不许指向不存在的控件`。
_SUGGEST_CLEANUP = " 清出空间后重新打开本面板即可复查（打开时会自动重测）。"
_SUGGEST_PATH = " 改完权限后重新打开本面板即可复查（打开时会自动重测）。"


def _friendly_check_error(check: str, e: BaseException) -> str:
    """把一次健康检查的异常变成**一句人话**，并说清下一步。

    ## 为什么要抽（2026-10-03）

    本文件三个 except 分支原来都是 `str(e)[:100]`，而**同一个函数里
    成功分支是人话**（`剩余 463.5 GB`、`未安装`）。
    ⇒ 前端 `monitor-panel.js:83` 把 `detail` 原样渲进健康条，
      那一小格会突然变成：

        [Errno 13] Permission denied: /Users/zhourui/code/assistant

    **实测**（本轮真跑出来的，不是推测）：
        OSError(28, 'No space left on device')  → [Errno 28] No space left on device
        OSError(13, 'Permission denied')        → [Errno 13] Permission denied: /Users/zhourui/code/assistant
        OSError(2,  'No such file or directory') → [Errno 2] No such file or directory: /Users/zhourui/code/assistant
    后两条**都带用户家目录**。

    ⚠ **更正本函数 docstring 的第一版说法**：第一版写的是
      「同项目 `app/backend/llm.py:236-242` 早就有一份正确写法（人话
      message + suggestion），本函数是对齐它」。**那句话站不住** ——
      236-242 只是 `URLError` 那一支，而**紧挨着的 :244-250 当时
      仍然是 `"message": str(e)`**。2026-10-04 由子 agent 指出、父会话
      复现确认，那一支已改成调用本函数。
      ⇒ 「对齐已有写法」这句话当时是不成立的；本函数确实是第一份。
      教训见提交 `ecfdc5f` 之后的更正提交。

    ## 为什么不直接用 `str(e)`

    · `OSError` 的 str 必带**触发路径**（实测如上）—— 那不是用户该看的；
    · 同一个 errno 在不同 check 上含义不同（`Errno 28` 在磁盘上
      是「满了」，在别处可能是别的事）。
    ⇒ 按 check 分别说，而不是按异常类型说。

    ## 认不出来的 check 也不交出 str(e)

    那必带路径。只留**类型名** —— 够定位是哪一类问题，且不含用户信息。
    """
    name = type(e).__name__
    text = str(e)
    if check == "disk":
        if "No space left" in text or getattr(e, "errno", None) == 28:
            return "磁盘满了。" + _SUGGEST_CLEANUP
        if isinstance(e, PermissionError) or getattr(e, "errno", None) == 13:
            # ⚠ 这里**故意不写**「不是磁盘满了」这类否定。
            #   用户从没说自己磁盘满了，那句话只对见过旧缺陷的人有意义；
            #   而它会在文案里留下「满」这个字，让「这两件事必须说成两句话」
            #   这条判据无法按字面判断。errno 分支本身已经把话说准了。
            return ("无权读取应用所在目录。检查该目录权限，"
                    "或把它挪到当前账户可读的位置。" + _SUGGEST_PATH)
        return "读不到磁盘剩余空间（%s）—— 路径不可访问或不是挂载点。" % name
    if check == "ollama":
        return "查不到 Ollama 状态（%s）。可先在设置里确认服务地址。" % name
    if check == "llm":
        # ⚠ 这一支的补救文案会同时出现在 **monitor 面板**与**设置面板**
        #   （`llm.py` 的云端探测也走这里），所以只能写两边都成立的动作。
        #   设置面板里真实存在的按钮是「测试当前填写」（`settings.js:940`）。
        return "读不到模型服务状态（%s）。可在设置里点「测试当前填写」再试一次。" % name
    return "检查 %s 时出错（%s）" % (check, name)


class Monitor:
    """进程内监控单例。"""

    def __init__(self) -> None:
        self.start_ts = time.time()
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()

        self._log_id = 0
        self.logs: Deque[Dict[str, Any]] = deque(maxlen=LOG_RING)
        self.requests: Deque[Dict[str, Any]] = deque(maxlen=REQ_RING)
        self.errors: Deque[Dict[str, Any]] = deque(maxlen=ERR_RING)

        # 计数（持久化）
        self.counters: Dict[str, int] = {
            "requests_total": 0,
            "requests_error": 0,
            "llm_calls": 0,
            "llm_errors": 0,
            "llm_cancelled": 0,
            "skill_calls": 0,
        }
        self.llm_elapsed_total = 0.0
        self.skill_stats: Dict[str, Dict[str, Any]] = {}
        self._load()

    # ── 持久化（A-059） ──

    def _load(self) -> None:
        try:
            if MONITOR_FILE.exists():
                data = json.loads(MONITOR_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.counters.update(data.get("counters") or {})
                    self.llm_elapsed_total = float(data.get("llm_elapsed_total") or 0)
                    self.skill_stats = data.get("skill_stats") or {}
        except Exception as e:
            print(f"[monitor] 读取统计失败（从零开始）: {e}")

    def _save(self) -> None:
        try:
            with self._lock:
                payload = {
                    "counters": dict(self.counters),
                    "llm_elapsed_total": round(self.llm_elapsed_total, 1),
                    "skill_stats": copy.deepcopy(self.skill_stats),
                    "saved_at": _now_iso(),
                }
            with self._save_lock:
                atomic_json_write(MONITOR_FILE, payload)
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:202: %s", _exc)

    # ── 日志（A-051） ──

    def log(self, level: str, message: str, **extra: Any) -> None:
        try:
            level = (level or "INFO").upper()
            clean_msg = _redact_monitor_text(message)[:500]
            clean_extra = ({k: _redact_monitor_text(v)[:200] for k, v in extra.items()}
                           if extra else None)
            with self._lock:
                self._log_id += 1
                entry = {
                    "id": self._log_id,
                    "ts": _now_iso(),
                    "level": level if level in LEVELS else "INFO",
                    "message": clean_msg,
                }
                if clean_extra:
                    entry["extra"] = clean_extra
                self.logs.append(entry)
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:221: %s", _exc)

    def get_logs(self, level: str = "", limit: int = 200, since_id: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self.logs)
        if level:
            want = {l.strip().upper() for l in level.split(",") if l.strip()}
            # 过滤 = 显示不低于所选最低级的？不 —— 明确列出要看的级别
            items = [x for x in items if x["level"] in want]
        if since_id:
            items = [x for x in items if x["id"] > since_id]
        return items[-limit:]

    # ── 请求（A-052） ──

    def record_request(self, method: str, path: str, status: int, elapsed_ms: float) -> None:
        try:
            with self._lock:
                self.counters["requests_total"] += 1
                if status >= 500:
                    self.counters["requests_error"] += 1
                self.requests.append({
                    "ts": _now_iso(),
                    "method": method,
                    "path": path[:200],
                    "status": status,
                    "ms": round(elapsed_ms, 1),
                })
                # 每 25 个请求落一次盘（A-059 的轻量去抖）
                if self.counters["requests_total"] % 25 == 0:
                    self._save()
            if status >= 400:
                self.log("WARN" if status < 500 else "ERROR",
                         f"{method} {path} → {status}（{elapsed_ms:.0f}ms）")
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:256: %s", _exc)

    def request_stats(self) -> Dict[str, Any]:
        with self._lock:
            reqs = [r["ms"] for r in self.requests]
            recent = list(self.requests)[-30:]
            total = self.counters["requests_total"]
            err = self.counters["requests_error"]
        reqs_sorted = sorted(reqs)
        return {
            "total": total,
            "error": err,
            "error_rate": round(err / total * 100, 1) if total else 0.0,
            "window_size": len(reqs),
            "p50_ms": round(_percentile(reqs_sorted, 0.5), 1),
            "p95_ms": round(_percentile(reqs_sorted, 0.95), 1),
            "recent": recent,
        }

    # ── LLM（A-053） ──

    def record_llm_call(self, model: str, elapsed_ms: float, ok: bool, error: str = "") -> None:
        try:
            with self._lock:
                self.counters["llm_calls"] += 1
                if error == "cancelled":
                    self.counters["llm_cancelled"] += 1
                elif not ok:
                    self.counters["llm_errors"] += 1
                self.llm_elapsed_total += elapsed_ms
            if error == "cancelled":
                self.log("INFO", "LLM 生成由调用方停止，未观测到完整回复")
            elif ok:
                self.log("INFO", f"LLM 调用 {model or '(未配置)'} 完成（{elapsed_ms:.0f}ms）")
            else:
                safe_error = _redact_monitor_text(error or "调用失败")
                self.log("ERROR", f"LLM 调用失败：{safe_error[:200]}")
                self.record_error("LLMError", safe_error, context=model)
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:294: %s", _exc)

    def llm_stats(self) -> Dict[str, Any]:
        with self._lock:
            calls = self.counters["llm_calls"]
            errs = self.counters["llm_errors"]
            total_ms = self.llm_elapsed_total
            cancelled = self.counters["llm_cancelled"]
        return {
            "calls": calls,
            "errors": errs,
            "cancelled": cancelled,
            "error_rate": round(errs / calls * 100, 1) if calls else 0.0,
            "avg_ms": round(total_ms / calls, 0) if calls else 0,
        }

    # ── Skill（A-054） ──

    def record_skill_call(self, name: str, ok: bool, elapsed_ms: float = 0.0) -> None:
        try:
            with self._lock:
                self.counters["skill_calls"] += 1
                s = self.skill_stats.setdefault(name or "(未命名)", {"calls": 0, "errors": 0, "total_ms": 0.0})
                s["calls"] += 1
                if not ok:
                    s["errors"] += 1
                s["total_ms"] += elapsed_ms
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:322: %s", _exc)

    def skill_stats_view(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = [(k, dict(v)) for k, v in self.skill_stats.items()]
        out = []
        for name, s in items:
            out.append({
                "name": name,
                "calls": s["calls"],
                "errors": s["errors"],
                "avg_ms": round(s["total_ms"] / s["calls"], 0) if s["calls"] else 0,
            })
        out.sort(key=lambda x: -x["calls"])
        return out[:30]

    # ── 错误聚合（A-055） ──

    def record_error(self, type_: str, message: str, context: str = "") -> None:
        try:
            key_msg = _redact_monitor_text(message)[:160]
            clean_context = _redact_monitor_text(context)[:120]
            with self._lock:
                # 已存在同组 → 计数 +1
                for e in self.errors:
                    if e["type"] == type_ and e["message"] == key_msg:
                        e["count"] += 1
                        e["last_ts"] = _now_iso()
                        if clean_context:
                            e["context"] = clean_context
                        break
                else:
                    self.errors.append({
                        "type": str(type_)[:80],
                        "message": key_msg,
                        "count": 1,
                        "first_ts": _now_iso(),
                        "last_ts": _now_iso(),
                        "context": clean_context,
                    })
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/monitor.py:362: %s", _exc)

    def errors_view(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = [dict(e) for e in self.errors]
        items.sort(key=lambda x: x["last_ts"], reverse=True)
        return items

    # ── 告警（A-056） ──

    def alerts(self) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        req = self.request_stats()
        llm = self.llm_stats()

        if req["total"] >= 20 and req["error_rate"] >= 10:
            out.append({"level": "error", "text": f"请求错误率 {req['error_rate']}%（最近 {req['window_size']} 次窗口）"})
        if req["p95_ms"] >= 3000:
            out.append({"level": "warn", "text": f"请求 P95 延迟 {req['p95_ms']}ms，界面可能发卡"})
        if llm["calls"] >= 3 and llm["error_rate"] >= 50:
            out.append({"level": "error", "text": f"LLM 调用失败率 {llm['error_rate']}%——检查模型是否在运行"})
        errs = self.errors_view()
        if errs and errs[0]["count"] >= 10:
            out.append({"level": "warn", "text": f"错误「{errs[0]['type']}」已出现 {errs[0]['count']} 次"})
        return out

    # ── 健康（A-058） ──

    def health(self) -> Dict[str, Any]:
        checks: Dict[str, Any] = {}

        # LLM 通道
        #
        # ⚠ 2026-10-03 修：原来这里判的是 `llm_status()["available"]`，
        # 而那个值当时来自「客户端**能不能构造出来**」——
        # `LLMClient(base_url=…, model=…)` 的构造不碰网络，端口是死的照样成功。
        # 实测结果（本机没装 ollama）同一份 JSON 里自己打自己的脸：
        #     {"llm": {"ok": true,  "detail": "MiniMax-M3"},
        #      "ollama": {"ok": false, "detail": "未安装"}}
        # 而 /api/llm/status 同时报「Connection refused」。
        # ⇒ 改读**真实探测缓存**（前端 15 秒轮询已经把它热好了）。
        # 没有新鲜缓存时说「未探测」，不拿「构造成功」冒充「能用」。
        try:
            from app.backend.chat import llm_status
            st = llm_status()
            reachable = st.get('reachable')
            checks['llm'] = {
                'ok': reachable is True,
                'state': 'ok' if reachable is True else 'unprobed' if reachable is None else 'unreachable',
                'detail': st.get('reason') or '生成尚未验证',
                'provider': st.get('provider'), 'model': st.get('model'),
                'checked_at': st.get('checked_at'),
            }
        except Exception as e:
            # 改之前是 detail: str(e)[:100] —— 同一个函数里成功分支是人话
            # （「剩余 463.5 GB」「未安装」），只有失败分支突然变成
            # 「[Errno 13] Permission denied: /Users/<家目录>」，并泄出家目录。
            checks["llm"] = {"ok": False, "state": "error",
                             "detail": _friendly_check_error("llm", e)}

        # ollama 进程
        try:
            from app.installer.ollama import check_status
            checks["ollama"] = _ollama_check(check_status())
        except Exception as e:
            # 同上：改之前是 detail: str(e)[:100]
            checks["ollama"] = {"ok": False,
                                 "detail": _friendly_check_error("ollama", e)}

        # 磁盘（memory_store 所在分区）
        try:
            import shutil
            usage = shutil.disk_usage(str(APP_ROOT))
            free_gb = usage.free / (1024 ** 3)
            checks["disk"] = {
                "ok": free_gb >= 2,
                "detail": f"剩余 {free_gb:.1f} GB",
            }
        except Exception as e:
            # 同上：改之前是 detail: str(e)[:100]
            checks["disk"] = {"ok": False,
                               "detail": _friendly_check_error("disk", e)}

        return {"ok": all(c["ok"] for c in checks.values()), "checks": checks}

    # ── 总览（A-060 面板一次拉全） ──

    def overview(self) -> Dict[str, Any]:
        return {
            "uptime_s": int(time.time() - self.start_ts),
            "requests": self.request_stats(),
            "llm": self.llm_stats(),
            "skills": self.skill_stats_view(),
            "llm_calls_total": self.counters["llm_calls"],
            "skill_calls_total": self.counters["skill_calls"],
            "alerts": self.alerts(),
            "health": self.health(),
            "error_groups": len(self.errors),
        }

    def export_logs_text(self) -> str:
        """A-057：全部日志导出为文本。"""
        with self._lock:
            items = list(self.logs)
        lines = [f"# Research Assistant 运行日志 导出 {_now_iso()}（共 {len(items)} 条）", ""]
        for x in items:
            extra = ""
            if x.get("extra"):
                extra = " " + _redact_monitor_text(json.dumps(x["extra"], ensure_ascii=False))
            lines.append(f"[{x['ts']}] [{x['level']}] {_redact_monitor_text(x['message'])}{extra}")
        return "\n".join(lines)


# ── 单例 ──

_monitor: Optional[Monitor] = None


def get_monitor() -> Monitor:
    global _monitor
    if _monitor is None:
        _monitor = Monitor()
    return _monitor


# ── FastAPI 集成 ──


def register_monitor_routes(app) -> None:
    """挂监控中间件 + 路由。

    中间件记录所有 /api 与 /chat 请求的延迟；静态文件不记（噪音）。
    """
    from fastapi import Depends
    from fastapi.responses import JSONResponse
    from starlette.middleware.base import BaseHTTPMiddleware
    from app.backend.security import require_local_origin

    mon = get_monitor()

    class MonitorMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            path = request.url.path
            if path.startswith("/static") or path.startswith("/ws"):
                return await call_next(request)
            t0 = time.time()
            try:
                resp = await call_next(request)
                status = resp.status_code
            except Exception as e:
                mon.record_error(type(e).__name__, _redact_monitor_text(e),
                                 context=f"{request.method} {_redact_monitor_text(path)}")
                mon.record_request(request.method, path, 500, (time.time() - t0) * 1000)
                raise
            mon.record_request(request.method, path, status, (time.time() - t0) * 1000)
            return resp

    app.add_middleware(MonitorMiddleware)

    @app.get("/api/monitor/overview")
    async def monitor_overview():
        return await asyncio.to_thread(mon.overview)

    @app.get("/api/monitor/logs")
    async def monitor_logs(level: str = "", limit: int = 200, since_id: int = 0):
        return {"logs": mon.get_logs(level=level, limit=limit, since_id=since_id),
                "latest_id": mon._log_id}

    @app.get("/api/monitor/errors")
    async def monitor_errors():
        return {"errors": mon.errors_view()}

    @app.get("/api/monitor/export/logs", dependencies=[Depends(require_local_origin)])
    async def monitor_export_logs():
        content = await asyncio.to_thread(mon.export_logs_text)
        return JSONResponse(
            {"status": "ok", "filename": f"assistant-logs-{time.strftime('%Y%m%d-%H%M')}.txt",
             "content": content},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/monitor/health")
    async def monitor_health():
        return await asyncio.to_thread(mon.health)

    @app.post("/api/monitor/save", dependencies=[Depends(require_local_origin)])
    async def monitor_save():
        await asyncio.to_thread(mon._save)
        return {"status": "ok"}
