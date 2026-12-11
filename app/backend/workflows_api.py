"""C7 前端集成 — workflow list/run stub 端点。

业务在 workflows/ 包(C-061..C-070),这里只做 HTTP 暴露 + 降级。
"""
from __future__ import annotations

from app.backend.config import _SAFE_CLIENT_ERROR_MESSAGES, _safe_client_error

import asyncio
import hashlib
import inspect
import json
import logging
import sys
import time
import sqlite3
import uuid
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.runtime_relay_client import RelayBudgetLLMClient
from workflows.history import WORKFLOW_RESTART_INTERRUPTED

logger = logging.getLogger(__name__)
_WORKFLOW_LLM: ContextVar[RelayBudgetLLMClient | None] = ContextVar("workflow_llm", default=None)


def _templates_dir() -> Path:
    # workflows/templates/ 在项目根
    return Path(__file__).resolve().parents[2] / "workflows" / "templates"


def _load_library():
    """懒加载模板库,失败返回 None(让上层给降级响应)。"""
    from workflows.library import TemplateLibrary, WorkflowTemplate
    lib = TemplateLibrary()
    n = lib.load_from_directory(str(_templates_dir()))
    try:
        definitions, errors = _definition_store().scan()
        for spec, path in definitions:
            lib.register(WorkflowTemplate(name=spec['name'],
                description=spec.get('description', ''), category=spec.get('category', 'general'),
                tags=spec.get('tags', []), spec=spec, source_path=str(path)))
            n += 1
        lib.definition_status = {"state": "partial" if errors else "ok", "errors": errors}
    except OSError:
        lib.definition_status = {"state": "degraded", "errors": [{"reason": "本地工作流定义目录不可读"}]}
    return lib if n > 0 else None


def _definition_store():
    from workflows.definitions import DefinitionStore
    return DefinitionStore(builtins=_templates_dir())


def _engine():
    """尝试加载执行引擎,失败给 None。"""
    try:
        from workflows.engine import run_workflow
        return run_workflow
    except Exception:
        return None


def _registry():
    """给 skill 步骤用的注册表(core.contracts.RegistryLike)。

    ⚠ 之前这里什么都没接,于是内置模板的第一个 skill 步骤就
      `RuntimeError: skill 步骤需要 registry`,后面步骤全 pending ——
      引擎本身是好的,只是 HTTP 层没把依赖传进去。
    """
    try:
        from skills.router_registry import init_router_registry
        reg = init_router_registry()
        return reg if reg and reg.list_skills() else None
    except Exception as e:
        print(f"[workflow] registry 不可用: {type(e).__name__}: {e}",
              file=sys.stderr)
        return None


def _llm():
    """给 prompt 步骤用的 LLM 客户端(需要有 .chat)。

    复用对话那条路的 build_llm_client,所以工作流和聊天用**同一套**协议与
    配置;没有它时 prompt 步骤会回一句降级说明,而不是把整个 run 打成失败。
    """
    try:
        from app.backend.chat import build_llm_client
        client, _reason = build_llm_client()
        return client
    except Exception as e:
        print(f"[workflow] LLM 不可用: {type(e).__name__}: {e}", file=sys.stderr)
        return None


def _workflow_llm(*, role=None, budget_policy=None, handoff_context=None, on_event=None):
    from app.backend.chat import build_governed_llm_client

    client = _llm()
    if getattr(client, "degraded", False) is True:
        return client
    governed, _ = build_governed_llm_client(
        role=role, budget_policy=budget_policy, handoff_context=handoff_context,
        _base_client=client, _on_event=on_event,
    )
    return governed if governed is not None else _DegradableLLM("未配置可用的 LLM（provider/base_url/api_key）")


def _run_with_workflow_llm(runner, *args, llm, **kwargs):
    token = _WORKFLOW_LLM.set(llm if isinstance(llm, RelayBudgetLLMClient) else None)
    try:
        return runner(*args, llm=llm, **kwargs)
    finally:
        _WORKFLOW_LLM.reset(token)


def _install_llm_client_hook() -> None:
    """把设置界面里配的 LLM 注入给 skills（模块级，启动时一次）。

    为什么必须注入：桌面 app **从不设** LLM_BASE_URL / LLM_API_KEY /
    LLM_MODEL 这三个环境变量 —— 用户是在设置界面配的，存在 app 配置里。
    skills 里 `LLMClient()` 无参构造于是落到硬编码的
    api.openai.com + gpt-4o-mini，国内不可达。

    2026-10-01 真机实测：paper_deep_read 的 structured_review 稳定
    `URLError: timed out`，审稿人视角的 review 100% 拿不到。
    paper_review 的 `_default_llm()` 已改走 `get_default_client()`，
    这一步就是让它拿得到真客户端。

    两条注入各管一半：
      - **客户端工厂**：协议由 provider 决定（OpenAI 兼容 / Anthropic 原生），
        客户端自带协议，skill 不用知道连的是哪一家。
      - **连接参数**：给仍在用 `LLMClient()` 无参构造的调用点兜底。
        **provider=="anthropic" 时必须返回空** —— Anthropic 原生协议的
        路径（/v1/messages）和认证头（x-api-key）都与 OpenAI 兼容不同，
        喂给 LLMClient 只会换一种错。
    """
    try:
        from skills.router import set_default_client_factory, set_llm_params_provider
    except Exception as e:
        print(f"[workflow] LLM 注入不可用: {type(e).__name__}: {e}", file=sys.stderr)
        return

    def _client():
        # 每次现取：用户随时可能在设置里换模型/换 provider，
        # 缓存下来的 client 会拿着旧配置继续用（同 arxiv 改写钩子的理由）。
        try:
            if (active := _WORKFLOW_LLM.get()) is not None:
                return active
            from app.backend.chat import build_governed_llm_client
            client, _reason = build_governed_llm_client()
            return client
        except Exception:
            return None

    def _params() -> dict:
        try:
            from app.backend import config as cfg_mod
            llm = getattr(cfg_mod.config, "llm", None)
            if llm is None:
                return {}
            from core.cli_agents import is_cli_agent_provider

            provider = (getattr(llm, "provider", "") or "").lower()
            if provider == "anthropic" or is_cli_agent_provider(provider):
                return {}      # 见 docstring：协议不同，不能喂给 LLMClient
            base = str(getattr(llm, "llm_base_url", "") or "").strip()
            key = str(getattr(llm, "llm_api_key", "") or "").strip()
            model = str(getattr(llm, "llm_model", "") or "").strip()
            return {"base_url": base, "api_key": key, "model": model}
        except Exception:
            return {}

    set_default_client_factory(_client)
    set_llm_params_provider(_params)


def _install_arxiv_rewrite_hook() -> None:
    """把「中文检索式 → 英文」的 LLM 改写能力注入 arxiv_search。

    为什么放在 app 侧而不是 skill 里自己 import：见
    `skills/research/arxiv_search.py` 里 `set_rewrite_hook` 的注释 ——
    `skills/` 刻意不依赖 `app.*`，反向 import 会形成双向依赖。

    每次调用都现取 client（不缓存）：用户随时可能在设置里换模型/换 provider，
    缓存下来的 client 会拿着旧配置继续用。
    """
    from skills.research import arxiv_search

    def _rewrite(query: str) -> str:
        try:
            from app.backend.chat import build_governed_llm_client
        except Exception:
            return ""
        client = _WORKFLOW_LLM.get()
        if client is None:
            client, _reason = build_governed_llm_client()
        if client is None:
            return ""
        prompt = (
            "把下面这句中文的学术检索请求改写成 arXiv 能命中的英文检索式。\n"
            "要求：\n"
            "1. 只输出英文检索式本身，不要解释、不要引号、不要多余标点\n"
            "2. 保留全部技术概念，用 arXiv/学术界通用英文术语\n"
            "3. 不要加原句没有的限制条件\n\n"
            f"原句：{query}"
        )
        system = ("You translate Chinese research queries into arXiv search syntax. "
                  "Reply with the English query only.")
        chat_full = getattr(client, "chat_full", None)
        if callable(chat_full):
            kwargs = dict(system=system, user=prompt, temperature=0.0, thinking=False,
                          reasoning_effort="low", max_tokens=256)
            try:
                signature = inspect.signature(chat_full)
                if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
                    kwargs = {name: value for name, value in kwargs.items()
                              if name in signature.parameters
                              and signature.parameters[name].kind != inspect.Parameter.POSITIONAL_ONLY}
                signature.bind(**kwargs)
            except (TypeError, ValueError):
                chat_full = None
        try:
            if callable(chat_full):
                raw = chat_full(**kwargs)["text"]
            else:
                # 兼容只接收一条提示词的旧客户端。
                chat = getattr(client, "chat", None)
                if not callable(chat):
                    return ""
                try:
                    raw = chat(system=system, user=prompt, temperature=0.0)
                except TypeError:
                    raw = chat(prompt)
        except Exception:
            return ""
        out = str(raw or "").strip().strip("`").strip()
        # 明显的失败产物就别拿去搜了（省一次请求，也避免污染结果）
        if not out or len(out) > 300 or out.lower().startswith(("sorry", "i cannot", "无法")):
            return ""
        return out

    arxiv_search.set_rewrite_hook(_rewrite)


class _DegradableLLM:
    """LLM 不可用时的替身：让 prompt 步骤**降级**而不是整条流程失败。

    为什么不给 None：引擎对 `llm is None` 会抛 "prompt 步骤需要 llm"，
    整个 run 直接 error。科研场景里「总结这段话」失败不该让
    「检索到了 5 篇论文」的结果一起丢掉 —— 那部分是真干完的活。

    ⚠⚠ 2026-10-01 修正一个假绿灯（父会话实跑复现）：
      旧实现让 `chat()` 返回一段降级话术**当作模型输出**。引擎看到非空字符串
      → 步骤判 **ok**、run 判 **ok**、warning 为空，而那段话被
      `_save_step_output` 原样写进交付物文件 —— 用户的 `outline.md`
      里装的是「⚠️ 本步骤没有 LLM 可用，跳过总结」。
      整条 run 在界面上全绿，而真正的产出一步都没做。

      现在改成两条：
        ① `chat()` 返回空串 —— 不再伪造正文，杜绝它被落盘成交付物，
           或被下游 `${steps.x.result}` 当成综述骨架继续加工；
        ② `degraded = True` 暴露给引擎（鸭子类型协议，
           见 workflows/engine.py 里对 `getattr(llm, "degraded", False)`
           的说明），引擎据此把该步骤判为**失败并写明原因**。
      6 个真实模板的 prompt 步骤都写了 `on_error: skip`，
      所以它们会优雅降级成 skipped + run 落 partial，而不是假装成功。
    """

    #: 鸭子类型标记：引擎读到 True 就知道这次「产出」不是模型给的。
    degraded = True

    def __init__(self, reason: str):
        self._reason = reason

    def chat(self, *a, **kw) -> str:
        # 空串 = 没有产出。**不返回任何说明文字** ——
        # 引擎会把非空字符串当成模型输出，落盘成交付物、传给下游。
        # 要说「为什么没有 LLM」，那是 warning 的事，不是正文的事。
        return ""


def _hub():
    """给 bridge 步骤用的 MultiBridgeHub。

    没有配置任何推送平台时给一个**空 hub**（transports=[]），而不是 None：
    引擎对 `hub is None` 会抛 "bridge 步骤需要 hub"，整个 run 直接 error。

    ── 2026-10-01 修正过时说明 ──
    原文写的是「空 hub 的 broadcast 返回 {}，步骤能正常完成 —— 语义上也对：
    『这次没往外发』不等于『这一步失败』」。前半句成立，后半句是错的，
    而且正是它把假绿灯固化成了设计意图。

    引擎已经改成按**真实投递结果**判三态（见 workflows/engine.py 的
    _classify_bridge_delivery）：空 hub → status=skipped + 一句人能读懂的
    error，run.status 落到 partial。「没发出去」确实不等于「失败」，
    所以用 skipped 不用 failed；但它**绝不是 ok**。
    真机实测正是这里：literature_map 五步全 ok，而 notify 一条都没发出去。
    """
    try:
        from agents.bridge.channels import MultiBridgeHub
        return MultiBridgeHub()
    except Exception as e:
        print(f"[workflow] bridge 不可用: {type(e).__name__}: {e}", file=sys.stderr)
        return None


def _is_degradable(obj: Any) -> bool:
    """这个 llm 是不是 _DegradableLLM 替身（真 LLM 不可用时的降级件）。"""
    return isinstance(obj, _DegradableLLM)


def _workflow_run_flags(body: Dict[str, Any]) -> tuple[bool, bool, bool]:
    background = bool(body.get("async"))
    interactive_human = body.get("interactive_human", False)
    auto_approve = body.get("auto_approve", False)
    if not isinstance(interactive_human, bool):
        raise ValueError("interactive_human 须为布尔值")
    if not isinstance(auto_approve, bool):
        raise ValueError("auto_approve 须为布尔值")
    if interactive_human and (not background or auto_approve):
        raise ValueError("人工确认须用异步运行，且不能同时自动同意")
    return background, interactive_human, auto_approve


def _on_human_step(step_id: str, payload: Dict[str, Any]) -> bool:
    """human 步骤的确认回调。

    ⚠ 这里**默认拒绝**，而且要说清楚为什么：无头 HTTP 请求里没有真人，
      引擎同步执行、不会等 anybody 点按钮。偷偷替你点"同意"等于让
      一个"下载 PDF 并写入本地"的动作在没有确认的情况下发生。
      调用方可以在 body 里显式传 auto_approve=true 来覆盖（见端点）。
    """
    return False


# ═════════════ 进行中状态注册表（2026-10-07 新增）═════════════
#
# ## 为什么需要它
#
# `POST /api/workflows/{name}/run` 是**阻塞**的
# （`await asyncio.to_thread(...)`），而实测耗时：
#     repro_bench 默认配置（dry_run）  27.1s
#     benchmark_runner 真跑一格（20 道题） ≈ 600s
#
# ⇒ 前端在等整个响应时**没有任何东西可以看**。这一段空白正是
#   「用户以为卡死 → 重启 → 丢结果」与「假进度条」的共同来源。
#
# 内存只保留最近 50 条即时状态；重启后从事务化 SQLite 账本读取。
# 上次进程的未结束记录由启动恢复标为中断，读取历史不会重跑。
_RUN_PROGRESS: Dict[str, Dict[str, Any]] = {}
_RUN_ORDER: List[str] = []
_RUN_MAX = 50
_BUDGET_TELEMETRY_KEYS = ("budget_state", "relay_events", "active_provider", "active_model")


def _publish_budget(run_id: str, snapshot: dict) -> None:
    if (progress := _RUN_PROGRESS.get(run_id)) is not None:
        progress.update({key: snapshot[key] for key in _BUDGET_TELEMETRY_KEYS})


def _publish_progress(run_id: str, run) -> None:
    """把 `WorkflowRun` 的当前状态发布到注册表（引擎回调，绝不抛）。"""
    try:
        snap = {
            "run_id": run_id,
            "name": getattr(run, "name", ""),
            "status": getattr(run, "status", "running"),
            "started_at": getattr(run, "started_at", ""),
            "elapsed_ms": int((time.time() - _RUN_T0.get(run_id, time.time())) * 1000)
            if run_id in _RUN_T0 else 0,
            "steps": [
                {"id": s.id, "status": s.status, "elapsed_ms": s.elapsed_ms,
                 "error": (s.error or "")[:200],
                 "warning": (s.warning or "")[:200]}
                for s in getattr(run, "steps", [])
            ],
        }
        if callable(getattr(run, "summary", None)):
            live_elapsed = snap["elapsed_ms"]
            snap.update(run.summary())
            if snap["status"] in ("pending", "running"):
                snap["elapsed_ms"] = live_elapsed
            snap["run_id"] = run_id
        if run_id not in _RUN_PROGRESS:
            _RUN_ORDER.append(run_id)
        for key in ('task_context', 'task_request_hash', 'report_literature', *_BUDGET_TELEMETRY_KEYS):
            if key in _RUN_PROGRESS.get(run_id, {}):
                snap[key] = _RUN_PROGRESS[run_id][key]
        _RUN_PROGRESS[run_id] = snap
        while len(_RUN_ORDER) > _RUN_MAX:
            旧 = _RUN_ORDER.pop(0)
            _RUN_PROGRESS.pop(旧, None)
            _RUN_T0.pop(旧, None)
    except Exception as e:  # noqa: BLE001
        # 上报进度是辅助功能，它坏了不能变成「工作流跑不起来」
        logging.getLogger(__name__).warning("进度上报失败（忽略）: %s", e)


#: run_id -> 起始时间戳（算 elapsed_ms 用）
_RUN_T0: Dict[str, float] = {}

#: 后台(async)模式下的任务起点。与 _RUN_T0 分开是因为同步模式用完即弃，
#: 而后台任务在 run 响应**已经返回之后**还在跑。
_RUN_TASK_T0: Dict[str, float] = {}


_WORKFLOW_EXECUTION_FAILED = "请求处理失败，请稍后重试"
_WORKFLOW_INVALID_YAML = "工作流模板无法读取。请检查 YAML 格式。"
_PUBLIC_WORKFLOW_ERRORS = (
    _WORKFLOW_EXECUTION_FAILED,
    _WORKFLOW_INVALID_YAML,
    WORKFLOW_RESTART_INTERRUPTED,
    *_SAFE_CLIENT_ERROR_MESSAGES,
)


def _workflow_execution_error(exc: Exception) -> str:
    from yaml import YAMLError

    _safe_client_error(exc)
    return _WORKFLOW_INVALID_YAML if isinstance(exc, YAMLError) else _WORKFLOW_EXECUTION_FAILED


def _public_workflow_run(run: dict) -> dict:
    error = run.get("error")
    if error and error not in _PUBLIC_WORKFLOW_ERRORS:
        return {**run, "error": _WORKFLOW_EXECUTION_FAILED}
    return run


def _publish_error(run_id: str, error: str, history_status=None) -> None:
    """后台 run 崩了，把原因写进状态表 —— 不然前端会永远轮询到 `running`。

    ⚠ 绝对不能静默：那个 `asyncio.create_task` 的异常不会传到任何人，
    而前端正在按「status 变成非 running 就收工」的逻辑轮询。
    不发这一条 ⇒ 前端一直显示「运行中」⇒ 又一个假绿灯。
    """
    try:
        previous = _RUN_PROGRESS.get(run_id, {})
        _RUN_PROGRESS[run_id] = {**previous,
            "run_id": run_id,
            "name": previous.get("name", ""),
            "status": "failed",
            "started_at": previous.get("started_at", ""),
            "elapsed_ms": int((time.time() - _RUN_TASK_T0.get(
                run_id, _RUN_T0.get(run_id, time.time()))) * 1000),
            "steps": previous.get("steps", []),
            "error": error,
            "history_status": history_status or previous.get("history_status", {}),
        }
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("错误上报失败（忽略）: %s", e)


def _artifact_client_error(exc):
    """只映射已知的产物边界错误，路径来自配置而非异常正文。"""
    from core.paths import data_root

    if isinstance(exc, FileNotFoundError) and exc.args == ("产出文件不存在（可能被清理了）",):
        return "产出文件不存在（可能被清理了）"
    if isinstance(exc, ValueError):
        message = f"只能读 {(data_root() / 'workflow_runs').resolve()} 目录下的产出（越界拒绝）"
        if exc.args == (message,):
            return message
    return _safe_client_error(exc)


def register_workflow_routes(app) -> None:
    """注册 /api/workflows 系列路由(stub 层)。"""
    # 装配点：把 LLM 改写能力接进 arxiv_search、把设置里的 LLM 接给 skills
    # （都是模块级注入，启动时一次）。
    _install_arxiv_rewrite_hook()
    _install_llm_client_hook()

    @app.post("/api/workflows/definitions/canvas")
    async def convert_canvas(body: Dict[str, Any]):
        from fastapi import HTTPException
        from workflows.canvas import canvas_definition
        try:
            converted = canvas_definition(body.get("yaml"), body.get("spec"))
        except (ValueError, TypeError, RecursionError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        return {"status": "ok", **converted, "message": "画布定义已校验，尚未保存或执行"}

    @app.post("/api/workflows/definitions/validate")
    async def validate_definition(body: Dict[str, Any]):
        from fastapi import HTTPException
        from workflows.definitions import validate_source
        try:
            spec = validate_source(body.get("yaml"))
        except (ValueError, TypeError, RecursionError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        return {"status": "ok", "name": spec["name"], "node_count": len(spec["steps"]),
                "message": "定义校验通过，尚未执行节点；技能、模型和文件是否可用在运行时判断"}

    @app.get("/api/workflows/definitions/{name}")
    async def read_definition(name: str):
        from fastapi import HTTPException
        try:
            return {"status": "ok", "definition": _definition_store().read(name)}
        except FileNotFoundError as exc:
            raise HTTPException(404, "工作流定义不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "本地工作流定义无法读取") from exc

    @app.put("/api/workflows/definitions/{name}")
    async def save_definition(name: str, body: Dict[str, Any]):
        from fastapi import HTTPException
        from workflows.definitions import DefinitionConflict
        try:
            saved = await asyncio.to_thread(_definition_store().save, name, body.get("yaml"), body.get("revision"))
        except DefinitionConflict as exc:
            raise HTTPException(409, _safe_client_error(exc)) from exc
        except (ValueError, TypeError, RecursionError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "工作流保存失败，原定义未被替换；请检查本地磁盘和目录权限") from exc
        return {"status": "ok", "definition": saved}

    @app.get("/api/workflows")
    async def list_workflows(category: Optional[str] = None,
                             tag: Optional[str] = None):
        """列出内置工作流模板。

        失败返回 {"status":"degraded","workflows":[],"error":...},
        不让前端列表空白崩溃。
        """
        try:
            lib = _load_library()
            if lib is None:
                # 兜底: 至少给前端 2 个内置模板的硬编码列表,
                # 避免 templates 目录不存在时前端完全看不到内容。
                return {
                    "status": "ok",
                    "fallback": True,
                    "templates": _builtin_fallback(),
                }
            items = []
            for t in lib.list(category=category, tag=tag):
                d = t.to_dict()
                d["source"] = "custom" if t.source_path and Path(t.source_path).parent == _definition_store().root else "builtin"
                spec = t.spec or {}
                d["params"] = _extract_param_meta(spec.get("params") or {})
                d["steps"] = [
                    {"id": s.get("id"),
                     "type": s.get("type") or (
                         "skill" if "skill" in s else
                         "prompt" if "prompt" in s else
                         "human"),
                     "depends_on": s.get("depends_on") or []}
                    for s in spec.get("steps") or []
                ]
                d["node_count"] = len(d["steps"])
                items.append(d)
            return {"status": "ok", "templates": items,
                    "definition_status": getattr(lib, "definition_status", {"state": "ok", "errors": []})}
        except Exception as e:
            return {"status": "degraded", "templates": [], "error": _safe_client_error(e)}

    @app.post("/api/workflows/{name}/run")
    async def run_workflow_endpoint(name: str, body: Dict[str, Any]):
        """执行指定工作流。

        body = {"params": {...}, "run_id": "可选"}

        不阻塞其它请求: 用 asyncio.to_thread 包装同步执行引擎。
        返回运行结果概要(step 状态 + 错误),前端用它画进度条和日志。
        """
        body = body or {}
        params = body.get("params")
        from fastapi import HTTPException
        from app.backend.budget_relay_api import parse_budget_policy
        from workflows.history import (
            RunConflict, RunHistory, RunRecord, history_unavailable_reason, validate_run_id,
        )
        from workflows.control import register_run, release_run
        role = body.get("role")
        if "role" in body and role not in ("orchestrator", "sut"):
            raise HTTPException(422, "role 须为 orchestrator 或 sut")
        budget_policy = None
        if "budget_policy" in body:
            try:
                budget_policy = parse_budget_policy(body["budget_policy"])
            except ValueError as exc:
                detail = (
                    "budget_policy 日期字段须为有效的 ISO-8601 时间格式"
                    if "须为有效的 ISO-8601" in str(exc)
                    else "budget_policy 参数无效"
                )
                raise HTTPException(422, detail) from exc
        capture_values = body.get("capture_values", False)
        if not isinstance(capture_values, bool):
            raise HTTPException(422, "capture_values 须为布尔值")
        try:
            background, interactive_human, auto_approve = _workflow_run_flags(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        value_options = {"capture_values": True} if capture_values else {}
        try:
            run_id = validate_run_id(body.get("run_id") or uuid.uuid4().hex)
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        from app.backend import task_workflows
        from app.backend.paper_tasks import TaskSourceError
        try:
            task_digest = task_workflows.request_hash(
                name, {key: value for key, value in body.items() if key not in ("budget_policy", "role")},
            )
            if task_digest and (budget_policy is not None or role is not None):
                options = {"role": role, "budget_policy": asdict(budget_policy) if budget_policy else None}
                task_digest = hashlib.sha256((task_digest + json.dumps(options, sort_keys=True)).encode()).hexdigest()
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        if task_digest:
            try:
                previous = await asyncio.to_thread(RunHistory().get, run_id)
            except KeyError:
                pass
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, history_unavailable_reason(exc)) from exc
            else:
                try:
                    return task_workflows.receipt(previous, body['task_id'], task_digest)
                except RunConflict as exc:
                    raise HTTPException(409, _safe_client_error(exc)) from exc
        if run_id in _RUN_PROGRESS:
            raise HTTPException(409, "运行 ID 已存在，请使用新的运行 ID")
        # 找到模板 YAML 路径
        try:
            custom_path = _definition_store().execution_path(name)
        except (ValueError, TypeError, RecursionError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "本地工作流定义或运行版本不可读写") from exc
        tpl_path = custom_path or _templates_dir() / f"{name}.yaml"
        if not custom_path and not tpl_path.resolve().is_relative_to(_templates_dir().resolve()):
            raise HTTPException(422, "模板名称不能指向工作流目录之外")
        if not tpl_path.exists():
            # 兜底: 在 templates/ 里全局扫一遍匹配 name
            for p in _templates_dir().glob("*.yaml"):
                try:
                    import yaml
                    spec = yaml.safe_load(p.read_text(encoding="utf-8"))
                    if isinstance(spec, dict) and spec.get("name") == name:
                        tpl_path = p
                        break
                except Exception as _exc:
                    logger.debug("Skipped item after error in app/backend/workflows_api.py:525: %s", _exc)
                    continue
        if not tpl_path.exists():
            return {"status": "error",
                    "error": f"workflow '{name}' not found",
                    "run_id": run_id}

        # 先校验再登记运行，避免错误参数拿到 accepted 后才在后台静默失败。
        import yaml
        from workflows.parameters import ParameterError, resolve_parameters
        try:
            template = yaml.safe_load(tpl_path.read_text(encoding="utf-8"))
            declared = template.get("params") or {} if isinstance(template, dict) else {}
        except (OSError, UnicodeError, yaml.YAMLError):
            # 模板本身损坏仍走原有失败账本，由引擎记录原因并释放运行控制器。
            declared = {}
        try:
            params = resolve_parameters(declared, params)
        except ParameterError as exc:
            raise HTTPException(422, {"message": "工作流参数无效", "errors": exc.errors}) from exc

        from workflows.research_context import ResearchContextTooLarge

        task_context = None
        if task_digest:
            try:
                task_context = await asyncio.to_thread(task_workflows.context, body['task_id'])
            except KeyError as exc:
                raise HTTPException(404, '科研任务不存在') from exc
            except ResearchContextTooLarge as exc:
                raise HTTPException(503, str(exc)) from exc
            except (OSError, sqlite3.Error, TaskSourceError) as exc:
                raise HTTPException(503, "无法读取关联任务的来源或批准时方案。本次运行未开始。") from exc

        from workflows.report_materials import selected
        try:
            selected(name, task_context, body.get('report_literature', False))
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc

        # 参数有效才组装依赖；各依赖缺哪个就退化成哪个。
        registry = _registry()
        llm = _workflow_llm(
            role=role, budget_policy=budget_policy,
            handoff_context={"goal": f"完成工作流 {name}", "exact_next_action": "继续执行当前工作流步骤"},
            on_event=lambda snapshot: _publish_budget(run_id, snapshot),
        )
        hub = _hub()
        human_cb = (lambda *a, **k: True) if auto_approve else _on_human_step

        runner = _engine()
        if runner is None:
            return {"status": "degraded",
                    "error": "engine 不可用",
                    "run_id": run_id}

        try:
            try:
                binding = {'task_context':task_context,'task_request_hash':task_digest,'report_literature':body.get('report_literature',False)} if task_context else {}
                recorder = await asyncio.to_thread(RunHistory().start, name, str(tpl_path), run_id, **binding)
            except RunConflict as exc:
                if task_context:
                    try:
                        previous = await asyncio.to_thread(RunHistory().get, run_id)
                        return task_workflows.receipt(previous, body['task_id'], task_digest)
                    except RunConflict as mismatch:
                        raise HTTPException(409, _safe_client_error(mismatch)) from mismatch
                    except (OSError, sqlite3.Error, KeyError) as unreadable:
                        raise HTTPException(503, history_unavailable_reason(unreadable)) from unreadable
                raise HTTPException(409, _safe_client_error(exc)) from exc
            except (OSError, sqlite3.Error) as exc:
                reason = history_unavailable_reason(exc)
                if task_context:
                    raise HTTPException(503, reason) from exc
                recorder = RunRecord.unavailable(run_id, name, reason)
            try:
                run_control = register_run(run_id, interactive_human=True) if interactive_human else register_run(run_id)
            except ValueError as exc:
                recorder.update(error=_safe_client_error(exc))
                raise HTTPException(409, _safe_client_error(exc)) from exc
            _RUN_T0[run_id] = time.time()
            # 提交即有可查句柄；第一步耗时再长，也不会被轮询误报成「未知」。
            _RUN_PROGRESS[run_id] = {"run_id": run_id, "name": name,
                "status": "pending", "started_at": "", "steps": [], "elapsed_ms": 0,
                "history_status": recorder.status}
            if isinstance(llm, RelayBudgetLLMClient):
                _publish_budget(run_id, llm.snapshot())
            if task_context:
                _RUN_PROGRESS[run_id].update(task_context=task_context, task_request_hash=task_digest)
                if body.get('report_literature'):
                    _RUN_PROGRESS[run_id]['report_literature'] = True
            _RUN_ORDER.append(run_id)
            while len(_RUN_ORDER) > _RUN_MAX:
                old = _RUN_ORDER.pop(0)
                _RUN_PROGRESS.pop(old, None)
                _RUN_T0.pop(old, None)
            # ⚠⚠⚠ 2026-10-07 新增 `body["async"]=1`：**立即返回 run_id**，
            #   真正的执行放到后台线程。
            #
            # ## 为什么需要
            #   同步模式（默认，不传 async）下，**整个响应要等 run 结束才到**，
            #   前端拿不到 run_id ⇒ 没法查 `/api/workflows/runs/{id}` ⇒
            #   进度通道形同虚设。而实测耗时 27.1s ~ 600s。
            #
            #   ⇒ 前端自己生成 run_id 传进来（body.run_id），
            #     拿到 202 后立刻开始轮询。这是本地单进程应用，
            #     后台任务用 `asyncio.create_task` + `to_thread` 即可。
            #
            # ⚠ **默认仍是同步**：改默认会破坏现有调用方
            #   （chat.py 的 workflow 分支、workflow-client.js 的旧路径、
            #   大量测试）。这是**新增能力**不是替换。
            if background:
                # ⚠ 绝不能用裸的同步函数：那样又回到「阻塞事件循环」。
                async def _后台():
                    try:
                        run = await asyncio.to_thread(
                            _run_with_workflow_llm, runner, str(tpl_path), params,
                            registry=registry, llm=llm, hub=hub,
                            on_human_step=human_cb,
                            on_step=lambda r: _publish_progress(run_id, r),
                            run_id=run_id, recorder=recorder,
                            run_control=run_control,
                            **value_options,
                        )
                        recorder.update(run)
                        _publish_progress(run_id, run)
                    except Exception as _bg_err:  # noqa: BLE001
                        error = _workflow_execution_error(_bg_err)
                        recorder.update(error=error)
                        _publish_error(run_id, error, recorder.status)
                    finally:
                        release_run(run_control)
                        _RUN_TASK_T0.pop(run_id, None)
                        _RUN_T0.pop(run_id, None)
                _RUN_TASK_T0[run_id] = time.time()
                asyncio.create_task(_后台())
                return {"status": "accepted", "run_id": run_id,
                        "name": name,
                        "history_status": recorder.status,
                        **({'task_context':task_context,'replayed':False} if task_context else {}),
                        **({'report_literature':True} if body.get('report_literature') is True else {}),
                        "poll": f"/api/workflows/runs/{run_id}"}

            run = await asyncio.to_thread(
                _run_with_workflow_llm, runner, str(tpl_path), params,
                registry=registry, llm=llm, hub=hub, on_human_step=human_cb,
                # ⚠⚠⚠ 2026-10-07：把每步的进行中状态发布出去。
                #   没有它，前端在等这个**阻塞**响应时什么都看不到
                #   （实测 27.1s ~ 600s）。这是「假进度条」的替代方案 ——
                #   真的有东西可看了，就不必再编。
                on_step=lambda r: _publish_progress(run_id, r),
                run_id=run_id, recorder=recorder,
                run_control=run_control,
                **value_options,
            )
            release_run(run_control)
            recorder.update(run)
            # 降级信息**不能只看注入进去的对象**：LLM 客户端可能构造成功、
            # 但真正调用时连不上（实测：base_url 指向死端口，prompt 步骤
            # URLError）。只看对象的话会返回 degraded=None，
            # 等于告诉调用方"一切正常"，而总结那步压根没跑。
            # 所以同时看运行结果。
            summary = run.summary()
            # failed / skipped 是"没干成"；warning 是"干成了但附带了错误"
            # （如论文拿到了、BibTeX 写盘失败）。两者都得让前端知道，
            # 只看前两者会让部分成功被画成全绿。
            bad = [s for s in (summary.get("steps") or [])
                   if s.get("status") in ("failed", "skipped") or s.get("warning")]
            degraded = None
            if (registry is None or _is_degradable(llm) or hub is None
                    or auto_approve or bad):
                degraded = {
                    "registry": registry is None,
                    "llm": _is_degradable(llm),
                    "hub": hub is None,
                    "auto_approved_human_steps": auto_approve,
                    "unfinished_steps": [
                        {"id": s.get("id"), "status": s.get("status"),
                         "error": str(s.get("error") or "")[:200],
                         "warning": str(s.get("warning") or "")[:200]}
                        for s in bad
                    ],
                }
            # ⚠ 外层 status 原来**硬编码 "ok"**：哪怕 run.status 是 failed，
            #   响应里也写着 status:"ok"，调用方只看外层就还是绿的。
            #   这跟引擎那层是同一个病（"没看真实结果就报成功"），
            #   引擎修好了，这一层不跟上就等于白修。
            run_status = str(getattr(run, "status", "") or "ok")
            outer_status = run_status if run_status in ("failed", "partial", "interrupted") else "ok"
            return {
                "status": outer_status,
                "run_status": run_status,
                "run_id": run_id,
                "workflow": run.name,
                "result": summary,
                "elapsed_ms": run.elapsed_ms,
                "degraded": degraded,
            }
        except HTTPException:
            raise
        except Exception as e:
            if "run_control" in locals():
                release_run(run_control)
            error = _workflow_execution_error(e)
            if "recorder" in locals():
                recorder.update(error=error)
            _publish_error(run_id, error)
            return {"status": "error", "run_id": run_id, "error": error}

    @app.get("/api/workflows/output")
    async def read_workflow_output(path: str = ""):
        """读某个步骤落盘的产出（`workflows/engine.py` 写出来的 .md）。

        ## 为什么需要它

        引擎把产出路径放在 summary 的 `steps[].output_path` 里
        （engine.py:90-99 的 `output_path` 字段），而**前端从来不读它** ——
        实测 `js/workflow-client.js` 全文 `output_path` 出现 0 次。
        后果：跑一次 `paper_deep_read`，用户只看到一串步骤状态，
        真正的 `breakdown.md` 就躺在磁盘上，界面没有任何入口。
        本仓库实测有 99 份这样的产出（`memory_store/workflow_runs/`）。

        ## 路径必须做包含校验

        `path` 来自 query string，**等于给了调用方一个读任意文件的口子**
        （`/etc/passwd`、`.env`、用户论文全文……）。所以：
        只允许读 `data_root()/workflow_runs/` 目录下的**文件**。

        三道闸：
          1. **用户传进来的** `path` 必须是绝对路径（不是「解析后」——
             见下面那条死代码，2026-10-03 修）
          2. `resolve()` 后必须真的在 `workflow_runs` 目录**里面**
             （用 `is_relative_to` 而不是 `startswith`：后者挡不住
             `/…/workflow_runs_evil/x.md` 这种同前缀目录）
          3. 必须是普通文件，不给目录/设备/管道

        任何一道不过就返回 error 并**说清是哪一道**——静默 403 会让人
        以为是路径打错了。
        """
        from workflows.history import artifact_path
        try:
            target = artifact_path(path)
            if target.stat().st_size > 4 * 1024 * 1024:
                return {"status": "error", "error": "产物超过 4 MiB，请下载查看全文"}
            text = target.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError, RuntimeError) as exc:
            # ⚠⚠⚠ **这里不能掐中间，也不能按 200 截尾** —— 两版都试过，各错一半：
            #
            # 🔴 **第一版 `[:200]` 的事故**（2026-10-17，沙箱内实测）：
            # `data_root()` 展开成 `/private/var/folders/…/mcode-sandbox/
            # runtime-…/session-…/tmpXXXX/data/workflow_runs` = **183 字符**，
            # 整条消息 **205** 字符 ⇒ 截到 200 ⇒ 结尾「（越界拒绝）」完全消失
            # ⇒ `assert "越界拒绝" in r["error"]` 就此变红。
            # ⚖ 真实机 `data_root()` = 56 字符 ⇒ 消息 78 字符 ⇒ **永远绿**
            # ⇒ ⚠⚠ **一道只在长路径环境下才失败的判据**（CI / 容器里必红）。
            #
            # ⚖⚠ **第二版「掐中间」也不行 —— 它把 1 个失败换成 2 个**：
            # 本端点另有两条判据要 `str(data_root()/"workflow_runs") in r["error"]`
            # —— ⚠ **完整的、连续的**根目录路径；掐中间会把它劈成两半
            # ⇒ 「越界绝对路径被拒」转绿，
            #    「越界时必须说清根目录」「报出来的根目录与实际一致」**当场转红**。
            # ⚗ **教训**：改一处截断后必须跑**整个测试文件**，⛔ 不能只跑那一条
            #    —— 只跑单条会让我把「1 换 2」看成「修好了」。
            #
            # ⚖⇒ **真问题不是「怎么截」，是「200 这个上限比它要满足的契约还小」**：
            # ⚖    本端点 docstring 要求「说清是哪一道」，而三条拒绝里
            # ⚖    **有两条必须装下完整根目录**；⚠ 根目录长度**没有上限**
            # ⚖    （`PATH_MAX` = 1024，macOS 实测可达 1024+）。
            #
            # ✅ 修法：上限提到 1000（远低于 `PATH_MAX`），
            #    且真超了才掐中间 ⇒ **正常路径下一个字节都不动**。
            from app.backend.chat import _truncate_middle
            return {"status": "error",
                    "error": _truncate_middle(_artifact_client_error(exc), 1000)}
        return {
            "status": "ok",
            "path": str(target),
            "name": target.name,
            "bytes": len(text.encode("utf-8", errors="replace")),
            "content": text,
        }

    @app.get("/api/workflows/output/download")
    def download_workflow_output(path: str = ""):
        from fastapi import HTTPException
        from fastapi.responses import FileResponse
        from workflows.history import artifact_path
        try:
            target = artifact_path(path)
            return FileResponse(target, filename=target.name, media_type="application/octet-stream")
        except FileNotFoundError as exc:
            raise HTTPException(404, _safe_client_error(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, _safe_client_error(exc)) from exc

    @app.get("/api/workflows/runs")
    def workflow_runs(name: Optional[str] = None, status: Optional[str] = None, limit: int = 50, offset: int = 0):
        from fastapi import HTTPException
        from workflows.history import RunHistory, history_unavailable_reason
        try:
            store = RunHistory()
            data = store.list(name=name, status=status, limit=limit, offset=offset)
            data["runs"] = [_public_workflow_run(run) for run in data["runs"]]
            try:
                legacy, truncated = store.legacy_artifacts()
                legacy_status = {"state": "ok", "reason": ""}
            except (OSError, ValueError) as exc:
                legacy, truncated = [], False
                legacy_status = {"state": "unavailable", "reason": _safe_client_error(exc)}
            return {"status": "ok", **data, "legacy_artifacts": legacy,
                    "legacy_truncated": truncated, "legacy_status": legacy_status}
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(503, history_unavailable_reason(exc)) from exc

    @app.get("/api/workflows/runs/{run_id}")
    async def workflow_run_status(run_id: str):
        """查一条**进行中**工作流的实时状态。

        存在的理由：`POST /api/workflows/{name}/run` 是阻塞的
        （实测 27.1s ~ 600s），而响应要等 run 结束才到。
        没有这个端点，前端在等待期间**没有任何东西可看**
        —— 那正是「假进度条」的温床（2026-10-07 那笔已删掉那种）。

        返回 {status: "running"|..., steps: [{id,status,elapsed_ms,...}]}。
        ⚠ 查不到时返回 `{"status": "unknown", "reason": ...}` 而不是 404：
          前端要区分「这次运行不存在」（可能进程重启过）
          与「还没开始」—— 404 会被前端的通用错误分支吞成一句报错。
        """
        snap = _RUN_PROGRESS.get(run_id)
        if snap is None:
            from workflows.history import RunHistory, history_unavailable_reason
            try:
                snap = await asyncio.to_thread(RunHistory().get, run_id)
            except KeyError:
                return {"status": "unknown", "run_id": run_id, "reason": "没有这条运行记录"}
            except (OSError, sqlite3.Error) as exc:
                return {"status": "unavailable", "run_id": run_id,
                        "reason": history_unavailable_reason(exc)}
        # ⚠ 返回**拷贝**：调用方拿到的是快照，
        #   而引擎线程还在往同一个对象上写。
        from workflows.control import control_snapshot
        live = control_snapshot(run_id)
        result = _public_workflow_run(json.loads(json.dumps(snap)))
        if live and not live["finished"]:
            result.update(stop_requested=live["stop_requested"], current_step=live["current_step"])
            result["approval"] = live["approval"]
            if live["current_step"] and result["status"] == "pending":
                result["status"] = "running"
            for step in result.get("steps", []):
                if step["id"] == live["current_step"] and step["status"] == "pending":
                    step["status"] = "running"
        return result

    @app.post("/api/workflows/runs/{run_id}/approval")
    async def decide_workflow_approval(run_id: str, body: Dict[str, Any]):
        from fastapi import HTTPException
        from workflows.control import decide_approval, ApprovalConflict
        from workflows.history import validate_run_id
        try:
            validate_run_id(run_id)
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        if (type(body.get("approved")) is not bool or not isinstance(body.get("step_id"), str)
                or not body["step_id"] or not isinstance(body.get("request_id"), str)
                or not body["request_id"]):
            raise HTTPException(422, "确认须包含 step_id、request_id 和布尔 approved")
        try:
            decision = decide_approval(run_id, body["step_id"], body["request_id"], body["approved"])
        except ApprovalConflict as exc:
            _safe_client_error(exc)
            from workflows.control import control_snapshot
            snap = control_snapshot(run_id) or {}
            blocked_reason = (((snap.get("approval") or {}).get("preview") or {}).get("blocked_reason"))
            static_reasons = (
                "人工确认须绑定正在执行的交互节点",
                "approved 须为布尔值",
                "人工确认已改变或结束，请重新读取运行状态",
                "人工确认已过期，不能继续执行",
                "人工确认输入预览不可用，不能同意执行",
                "这条运行没有活动的人工确认；结束或重启后不能放行",
            )
            matched = next((msg for msg in static_reasons if exc.args == (msg,)), None)
            detail = (
                blocked_reason if body["approved"] and isinstance(blocked_reason, str) and blocked_reason
                else (matched or "人工确认状态已变更，请重新读取运行状态")
            )
            raise HTTPException(409, detail) from exc
        return {"status": "decision_received", "run_id": run_id, "decision": decision,
                "message": "确认决定已接收，请读取后续实际运行状态。"}

    @app.post("/api/workflows/runs/{run_id}/stop")
    async def stop_workflow_run(run_id: str):
        from fastapi import HTTPException
        from workflows.history import validate_run_id, TERMINAL
        from workflows.control import request_stop
        try:
            validate_run_id(run_id)
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        control = request_stop(run_id)
        if control is not None:
            return {"status": "stop_requested", "run_id": run_id,
                    "current_step": control["current_step"],
                    "message": "停止请求已接收；等待当前步骤返回后跳过剩余步骤，已完成产物保留。"}
        # 没有活动控制器时，不能声称已经停止那个仍在跑的线程。
        run = await workflow_run_status(run_id)
        if run["status"] in TERMINAL:
            return {"status": "already_finished", "run_id": run_id,
                    "run_status": run["status"], "message": "这次运行已经结束，结果保持原样。"}
        if run["status"] == "unknown":
            raise HTTPException(404, run["reason"])
        if run["status"] == "unavailable":
            raise HTTPException(503, run["reason"])
        raise HTTPException(409, "这条运行没有可用的停止控制器；请重新读取运行记录。")

    @app.get("/api/workflows/confirm")
    async def confirm_workflow_probe(plan_id: str = ""):
        """确认端点的存在性探针。

        没有它的话 `GET /api/workflows/confirm` 会被
        `/api/workflows/{name}` 接走，把 "confirm" 当成模板名，
        报 ``'confirm' not found`` —— 看起来像"模板不存在"，
        而真正原因是方法用错了。歧义会浪费排查时间。
        """
        from workflows.compose import pending_count
        return {"status": "ok", "pending": pending_count(),
                "usage": "POST /api/workflows/confirm "
                         '{plan_id, overrides}'}

    @app.post("/api/workflows/confirm")
    async def confirm_workflow(body: Dict[str, Any]):
        """确认一份挂起的工作流计划并执行。

        body = {"plan_id": "...", "overrides": {"max_results": 3}}
        如需人工步骤交互确认，可同时传 async=True、interactive_human=True。

        为什么需要这个端点：自动路由在低置信度时会把计划**挂起**
        （`workflows/compose.py::hold_plan`），发 workflow_hold 事件，
        **不执行**。用户在前端看到参数、改完点确认，才打到这里。

        三条语义（都在 compose 里实现，这里只做转接）：
          - plan_id 不存在/已过期 → error，**不执行**
          - 确认即消费，同一 plan_id 第二次调用必然失败（防重复花钱）
          - overrides 只接受计划里已声明的键
        """
        body = body or {}
        plan_id = str(body.get("plan_id") or "").strip()
        overrides = body.get("overrides")
        if overrides is None:
            overrides = {}
        if not plan_id:
            return {"status": "error", "error": "plan_id 不能为空"}
        if not isinstance(overrides, dict):
            return {"status": "error", "error": "overrides 必须是对象"}

        try:
            from workflows.compose import PlanRunConflict, confirm_plan
            from workflows.history import validate_run_id
        except Exception as exc:
            return {"status": "error", "error": _safe_client_error(exc)}

        requested_run_id = body.get("run_id")
        try:
            background, interactive_human, auto_approve = _workflow_run_flags(body)
            if requested_run_id is not None:
                validate_run_id(requested_run_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        try:
            plan = confirm_plan(plan_id, overrides, run_id=requested_run_id)
        except PlanRunConflict as exc:
            return {"status": "error", "error": str(exc)}
        if plan is None:
            return {"status": "error",
                    "error": "计划不存在或已过期（10 分钟内需确认）",
                    "hint": "请重新描述需求，让助手重新规划"}
        name = plan.get("template")
        if not name:
            return {"status": "error", "error": "计划里没有模板名"}

        run_id = plan.get("run_id") or requested_run_id or uuid.uuid4().hex
        # 复用 run 端点而不是自己再实现一遍引擎调用 ——
        # 模板路径解析、human 步骤策略、逐步状态汇总都在那边，
        # 复制一份迟早会和原端点漂移。
        result = await run_workflow_endpoint(name, {
            "params": plan.get("params") or {},
            "run_id": run_id,
            "auto_approve": auto_approve,
            "async": background,
            "interactive_human": interactive_human,
        })
        if isinstance(result, dict):
            result.setdefault("confirmed_from", plan_id)
        return result

    @app.get("/api/workflows/{name}")
    async def get_workflow(name: str):
        """单个 workflow 详情(参数 + 步骤列表)。"""
        lib = _load_library()
        if lib is None:
            return {"status": "degraded", "error": "模板库不可用"}
        t = lib.get(name)
        if t is None:
            return {"status": "error", "error": f"'{name}' not found"}
        d = t.to_dict()
        spec = t.spec or {}
        d["params"] = _extract_param_meta(spec.get("params") or {})
        d["steps"] = spec.get("steps") or []
        d["node_count"] = len(d["steps"])
        return {"status": "ok", "workflow": d}


def _extract_param_meta(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 YAML 里的 params schema 转成前端用的 list[dict]。

    YAML 格式:
        params:
          topic:
            default: "..."
            description: "..."
    """
    from workflows.parameters import parameter_metadata
    return parameter_metadata(raw)


def _builtin_fallback() -> List[Dict[str, Any]]:
    """templates/ 读不到时给前端兜底展示。"""
    return [
        {
            "name": "daily_paper_digest",
            "description": "每日论文摘要(检索 + 总结)",
            "category": "literature",
            "tags": ["arxiv", "summary"],
            "node_count": 2,
            "params": [
                {"name": "topic", "default": "machine learning",
                 "description": "检索主题", "type": "string"},
                {"name": "max_results", "default": 5,
                 "description": "最多取几篇", "type": "int"},
            ],
            "steps": [
                {"id": "search", "type": "skill", "depends_on": []},
                {"id": "summarize", "type": "prompt", "depends_on": ["search"]},
            ],
        },
        {
            "name": "paper_ingest",
            "description": "论文入库(搜索 → 下载 → 索引)",
            "category": "literature",
            "tags": ["arxiv", "ingest", "index"],
            "node_count": 3,
            "params": [
                {"name": "query", "default": "transformer",
                 "description": "检索关键词", "type": "string"},
            ],
            "steps": [
                {"id": "search", "type": "skill", "depends_on": []},
                {"id": "confirm", "type": "human", "depends_on": ["search"]},
                {"id": "index", "type": "prompt", "depends_on": ["confirm"]},
            ],
        },
    ]
