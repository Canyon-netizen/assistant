"""声明式工作台接口，由桌面应用显式注册。"""
from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.backend.multi_option_api import _local_browser as _multi_option_local_browser
from core.domain_evolution import DISCIPLINE_PRESETS, DomainEvolutionEngine, HarnessVersion

_LOG = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store"}
_VersionId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
_ProjectId = Annotated[str, StringConstraints(max_length=128)]
_PaperId = Annotated[str, StringConstraints(min_length=1, max_length=256)]


def _local_browser(request: Request) -> None:
    try:
        _multi_option_local_browser(request)
        if any(header in request.headers for header in ("x-forwarded-host", "x-forwarded-proto")):
            raise HTTPException(403)
    except HTTPException as exc:
        raise HTTPException(403, "领域工作台仅供本机同源页面使用") from exc


class _HarnessRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                # 先验证来源，避免跨源畸形请求在解析 body 时先得到 422。
                _local_browser(request)
                response = await handler(request)
            except RequestValidationError as exc:
                details = [{"loc": list(error["loc"])[:2 if error["type"] != "extra_forbidden" else 1],
                            "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
                response = JSONResponse({"detail": details}, status_code=422)
            except KeyError as exc:
                raise HTTPException(404, exc.args[0], headers=_NO_STORE) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc), headers=_NO_STORE) from exc
            except (OSError, sqlite3.Error) as exc:
                _LOG.warning("领域工作台存储不可用（%s）", type(exc).__name__)
                raise HTTPException(503, "领域工作台或论文库存储暂不可用", headers=_NO_STORE) from exc
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            response.headers.update(_NO_STORE)
            return response

        return handle


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Preset(_Body):
    project_id: _ProjectId = ""


class _Papers(_Preset):
    paper_ids: list[_PaperId] | None = Field(default=None, max_length=256)
    domain_hint: str = Field(default="", max_length=600)
    max_papers: int = Field(default=18, ge=1, le=50)
    incremental: bool = True
    auto_apply: bool = False


class _Instruction(_Preset):
    instruction: str = Field(min_length=1, max_length=4000)
    num_options: int = Field(default=1, ge=1, le=3)
    auto_apply: bool = False


class _Rollback(_Body):
    version_id: _VersionId | None = None


class _Feedback(_Rollback):
    item_type: Literal["redline", "blueprint"] | None = None
    item_id: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    status: Literal["pinned", "dismissed", "draft", "candidate"] | None = None
    inject_redlines_into_chat: bool | None = None

    @model_validator(mode="after")
    def one_operation(self):
        fields = (self.item_type, self.item_id, self.status)
        if self.inject_redlines_into_chat is None and all(field is not None for field in fields):
            return self
        if self.inject_redlines_into_chat is not None and all(field is None for field in fields):
            return self
        raise ValueError("请提供完整的条目反馈，或单独更新对话注入开关")


class _Checklist(_Body):
    version_id: _VersionId
    checked: bool


def register_domain_evolution_routes(
    app: FastAPI,
    *,
    engine: Optional[DomainEvolutionEngine] = None,
    unified_store=None,
) -> None:
    """注册版本生成、应用、回滚和反馈接口，并与统一 Harness 的 workspace 命名空间保持同步。"""
    router = APIRouter(prefix="/api/harness", tags=["领域工作台"], route_class=_HarnessRoute,
                       dependencies=[Depends(_local_browser)])

    sync_lock = threading.RLock()
    consistency_fault: dict[str, Any] = {"faulted": False}

    def get_engine() -> DomainEvolutionEngine:
        # 延迟建库，数据目录异常时返回可诊断的 HTTP 状态。
        return engine if engine is not None else DomainEvolutionEngine()

    def _active_id(service: DomainEvolutionEngine) -> Optional[str]:
        cur = service.store.get_active()
        return cur.version_id if cur is not None else None

    def _compensate_legacy(
        compensate_service: Optional[DomainEvolutionEngine],
        prev_version_id: Optional[str],
        expected_new_version_id: Optional[str],
    ) -> tuple[bool, str]:
        """带版本条件检查的旧库补偿回滚；若并发变更或回滚异常绝不谎报成功。"""
        if compensate_service is None:
            return False, "未提供旧库句柄，无法确认补偿"
        try:
            cur_id = _active_id(compensate_service)
            if cur_id != expected_new_version_id:
                return False, f"检测到并发版本变更（当前={cur_id}，预期={expected_new_version_id}），放弃覆盖式回滚"
            if prev_version_id:
                compensate_service.store.apply_version(prev_version_id)
                if _active_id(compensate_service) != prev_version_id:
                    return False, "旧库补偿后活动版本与预期不符"
            else:
                compensate_service.store.reset_to_factory()
                if _active_id(compensate_service) is not None:
                    return False, "旧库补偿恢复出厂态后仍有活动版本"
            return True, ""
        except Exception as exc:
            _LOG.warning("旧库补偿回滚失败（%s），双库进入一致性故障状态", type(exc).__name__)
            return False, f"{type(exc).__name__}: {exc}"

    def _raise_sync_error(
        *,
        base_msg: str,
        compensate_service: Optional[DomainEvolutionEngine],
        prev_version_id: Optional[str],
        expected_new_version_id: Optional[str],
        exc: Exception,
    ) -> None:
        comp_ok, comp_err = _compensate_legacy(compensate_service, prev_version_id, expected_new_version_id)
        if comp_ok:
            raise HTTPException(
                503,
                f"{base_msg}；旧库已通过版本条件校验回滚至上一状态",
                headers={**_NO_STORE, "X-Harness-Consistency": "compensated"},
            ) from exc
        consistency_fault.clear()
        consistency_fault.update({
            "faulted": True,
            "reason": comp_err,
            "prev_version_id": prev_version_id,
            "failed_version_id": expected_new_version_id,
            "sync_error": type(exc).__name__,
        })
        raise HTTPException(
            503,
            f"{base_msg}，且旧库补偿未完成（{comp_err}），双库处于一致性故障状态，请人工核验或重置",
            headers={**_NO_STORE, "X-Harness-Consistency": "consistency_fault"},
        ) from exc

    def _sync_unified_workspace(
        spec_dict: dict,
        title: str,
        *,
        compensate_service: Optional[DomainEvolutionEngine] = None,
        prev_version_id: Optional[str] = None,
        expected_new_version_id: Optional[str] = None,
    ) -> Optional[str]:
        target_store = unified_store
        if target_store is None and engine is None:
            try:
                from core.harness import get_unified_harness_store

                target_store = get_unified_harness_store()
            except Exception as exc:
                _raise_sync_error(
                    base_msg="Unified Harness 存储不可用",
                    compensate_service=compensate_service,
                    prev_version_id=prev_version_id,
                    expected_new_version_id=expected_new_version_id,
                    exc=exc,
                )
        if target_store is None:
            return None
        try:
            ver = target_store.sync_workspace_spec(spec_dict, title=title)
            consistency_fault.clear()
            consistency_fault["faulted"] = False
            return ver.get("version_id")
        except Exception as exc:
            _LOG.warning("同步领域工作台到统一 Harness 失败（%s），触发带条件检查的旧库补偿", type(exc).__name__)
            _raise_sync_error(
                base_msg="领域工作台变更未能同步至 Unified Harness",
                compensate_service=compensate_service,
                prev_version_id=prev_version_id,
                expected_new_version_id=expected_new_version_id,
                exc=exc,
            )

    def version_result(
        service: DomainEvolutionEngine,
        version: HarnessVersion,
        *,
        sync_title: str = "",
        prev_version_id: Optional[str] = None,
    ) -> dict:
        payload = {"status": "ok", "version": version.to_dict(),
                   "checklist_states": service.store.get_checklist_states(version.version_id)}
        if sync_title and version.status == "active":
            uid = _sync_unified_workspace(
                version.spec.to_dict(), sync_title,
                compensate_service=service,
                prev_version_id=prev_version_id,
                expected_new_version_id=version.version_id,
            )
            if uid:
                payload["unified_version_id"] = uid
        return payload

    @router.get("/presets")
    def presets():
        return {"status": "ok", "presets": list(DISCIPLINE_PRESETS.values())}

    @router.get("/active")
    def active(service: DomainEvolutionEngine = Depends(get_engine)):
        version = service.store.get_active()
        payload = {"status": "ok", "is_factory": version is None, "active": version.to_dict() if version else None,
                   "checklist_states": service.store.get_checklist_states(version.version_id) if version else {}}
        if consistency_fault.get("faulted"):
            payload["consistency_fault"] = dict(consistency_fault)
        return payload

    @router.get("/versions")
    def versions(limit: int = Query(30, ge=1, le=100), service: DomainEvolutionEngine = Depends(get_engine)):
        return {"status": "ok", "versions": [version.to_dict() for version in service.store.list_versions(limit)]}

    @router.post("/presets/{discipline}/apply")
    def apply_preset(discipline: str, body: _Preset | None = None,
                     service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            return version_result(service, service.apply_preset(discipline, body.project_id if body else ""),
                                  sync_title=f"同步学科模板：{discipline}", prev_version_id=prev_id)

    @router.post("/evolve/papers")
    def evolve_papers(body: _Papers | None = None, service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            version = service.evolve_from_papers(**(body or _Papers()).model_dump())
            return {**version_result(service, version, sync_title="同步论文自进化工作台", prev_version_id=prev_id),
                    "papers_used": version.diff_summary.get("papers_used", 0)}

    @router.post("/evolve/instruction")
    def evolve_instruction(body: _Instruction, service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            candidates = service.evolve_from_instruction(**body.model_dump())
            for cand in candidates:
                if cand.status == "active":
                    _sync_unified_workspace(
                        cand.spec.to_dict(), f"同步指令工作台：{cand.title}",
                        compensate_service=service,
                        prev_version_id=prev_id,
                        expected_new_version_id=cand.version_id,
                    )
            return {"status": "ok", "versions": [version.to_dict() for version in candidates]}

    @router.post("/versions/{version_id}/apply")
    def apply_version(version_id: _VersionId, service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            return version_result(service, service.store.apply_version(version_id),
                                  sync_title="同步应用工作台版本", prev_version_id=prev_id)

    @router.post("/rollback")
    def rollback(body: _Rollback | None = None, service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            return version_result(service, service.store.rollback(body.version_id if body else None),
                                  sync_title="同步回滚工作台版本", prev_version_id=prev_id)

    @router.post("/reset")
    def reset(service: DomainEvolutionEngine = Depends(get_engine)):
        with sync_lock:
            prev_id = _active_id(service)
            service.store.reset_to_factory()
            uid = _sync_unified_workspace(
                {}, "同步恢复出厂默认工作台",
                compensate_service=service,
                prev_version_id=prev_id,
                expected_new_version_id=None,
            )
            payload = {"status": "ok", "active": None, "is_factory": True, "checklist_states": {}}
            if uid:
                payload["unified_version_id"] = uid
            return payload

    @router.post("/feedback")
    def feedback(body: _Feedback, service: DomainEvolutionEngine = Depends(get_engine)):
        version_id = body.version_id
        if version_id is None:
            current = service.store.get_active()
            if current is None:
                raise HTTPException(404, "没有已激活的工作台")
            version_id = current.version_id
        if body.inject_redlines_into_chat is not None:
            version = service.store.set_inject_redlines(version_id, body.inject_redlines_into_chat)
        else:
            version = service.store.update_knowledge_item_status(version_id, body.item_type, body.item_id, body.status)
        return version_result(service, version)

    @router.post("/checklist/{item_id}")
    def checklist(item_id: _VersionId, body: _Checklist, service: DomainEvolutionEngine = Depends(get_engine)):
        states = service.store.set_checklist_item(body.version_id, item_id, body.checked)
        return {"status": "ok", "version_id": body.version_id, "item_id": item_id, "checked": states[item_id],
                "checklist_states": states}

    @router.get("/export-skill")
    def export_skill(version_id: _VersionId | None = None,
                     service: DomainEvolutionEngine = Depends(get_engine)):
        return {"status": "ok", **service.export_domain_skill_md(version_id)}

    app.include_router(router)
