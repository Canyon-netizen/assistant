"""CLI 无绑定执行适配器与跨 CLI 任务迁移 REST 接口。"""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from app.backend.security import require_local_origin, validate_agent_workdir
from core.custom_cli import CUSTOM_CLI_PRESETS
from core.execution import (
    IsolationProfile,
    MigrationConflictError,
    MigrationError,
    MigrationIntegrityError,
    MigrationLeaseError,
    TaskExecutionCoordinator,
    TaskMigrationStore,
    get_executor_registry,
)

_COORD_LOCK = threading.Lock()
_COORDINATOR: Optional[TaskExecutionCoordinator] = None


def _default_direct_llm_factory():
    """把后端已配置的 HTTP LLM 客户端注入 core.execution（反向依赖由后端单向注入）。"""
    from app.backend.chat import build_llm_client

    client, _reason = build_llm_client()
    return client


def get_task_coordinator(
    *,
    store: Optional[TaskMigrationStore] = None,
    registry=None,
) -> TaskExecutionCoordinator:
    global _COORDINATOR
    if store is not None or registry is not None:
        reg = registry or get_executor_registry()
        return TaskExecutionCoordinator(reg, store or TaskMigrationStore())
    with _COORD_LOCK:
        if _COORDINATOR is None:
            reg = get_executor_registry()
            reg.set_direct_llm_factory(_default_direct_llm_factory)
            st = TaskMigrationStore()
            st.recover_interrupted_leases()
            try:
                from core.harness import get_unified_harness_store

                harness_store = get_unified_harness_store()
            except Exception as exc:
                # 生产协调器初始化 Unified Harness 失败必须 fail-closed 拒绝服务，绝不降级为无策略放行
                raise RuntimeError(f"Unified Harness 初始化失败，拒绝启动无策略执行协调器：{type(exc).__name__}") from exc
            _COORDINATOR = TaskExecutionCoordinator(reg, st, harness_store=harness_store)
        return _COORDINATOR


class RegisterCustomCLIRequest(BaseModel):
    executor_id: str = Field(..., min_length=8, max_length=80, description="必须以 custom: 开头，例如 custom:gemini_cli")
    cli_binary: str = Field(..., min_length=1, max_length=300)
    cli_args: List[str] = Field(default_factory=list, max_length=32)
    label: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=240)
    cli_input_mode: Literal["stdin", "arg"] = "stdin"
    cli_output_mode: Literal["text", "jsonl"] = "text"
    fs_boundary: Literal["none", "readonly_tools", "workdir_sandbox", "container"] = "none"
    network_boundary: Literal["unrestricted", "restricted", "none"] = "unrestricted"
    enforcement: Literal["os_sandbox", "cli_flags", "in_process_tools", "none"] = "none"
    replace: bool = True


class StartTaskRequest(BaseModel):
    executor_id: str = Field(..., min_length=1, max_length=80)
    goal: str = Field(..., min_length=1, max_length=16000)
    workdir: Optional[str] = None
    allow_write: bool = False
    model: str = Field(default="", max_length=120)
    system_prompt: str = Field(default="", max_length=8000)
    timeout: float = Field(default=240.0, ge=5.0, le=900.0)
    idempotency_key: str = Field(default="", max_length=128)
    active_skills: List[Dict[str, Any]] = Field(default_factory=list)
    active_workflows: List[Dict[str, Any]] = Field(default_factory=list)
    decisions: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    plan_steps: List[str] = Field(default_factory=list)
    background: bool = True


class CheckpointRequest(BaseModel):
    target_executor: str = ""
    stage: str = ""
    decisions: Optional[List[str]] = None
    constraints: Optional[List[str]] = None
    plan_steps: Optional[List[str]] = None
    exact_next_action: str = ""
    artifact_paths: Optional[List[str]] = None
    include_untracked: Optional[List[str]] = None
    verification_state: Optional[Dict[str, Any]] = None
    secret_refs: Optional[List[str]] = None


class MigrateTaskRequest(BaseModel):
    target_executor: str = Field(..., min_length=1, max_length=80)
    extra_instruction: str = Field(default="", max_length=4000)
    allow_write: Optional[bool] = None
    model: str = Field(default="", max_length=120)
    timeout: float = Field(default=240.0, ge=5.0, le=900.0)
    require_isolation: bool = False
    restore_to_workdir: Optional[str] = None
    require_git_equivalence: bool = False
    require_isolated_handoff: bool = False
    include_untracked: Optional[List[str]] = None
    artifact_paths: Optional[List[str]] = None
    wait_stop_timeout: float = Field(default=10.0, ge=0.5, le=60.0)
    background: bool = True


class ImportBundleRequest(BaseModel):
    bundle: Dict[str, Any]
    target_workdir: str = Field(..., min_length=1, max_length=1024)
    restore_files: bool = False
    allow_overwrite: bool = False
    require_git_equivalence: bool = False


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, MigrationLeaseError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, MigrationConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, MigrationIntegrityError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (MigrationError, ValueError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="执行迁移服务异常")


def register_task_migration_routes(
    app: FastAPI,
    *,
    coordinator: Optional[TaskExecutionCoordinator] = None,
) -> None:
    router = APIRouter(prefix="/api/execution", tags=["执行与跨CLI迁移"])

    def coord() -> TaskExecutionCoordinator:
        if coordinator is not None:
            return coordinator
        try:
            return get_task_coordinator()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.get("/adapters")
    async def list_adapters(probe: bool = Query(True)) -> Dict[str, Any]:
        c = coord()
        caps = [item.to_dict() for item in c.registry.list_capabilities()]
        probes: Dict[str, Dict[str, Any]] = {}
        if probe:
            statuses = await asyncio.to_thread(c.registry.probe_all, 3.0)
            probes = {st.executor_id: st.to_dict() for st in statuses}
        items = []
        for cap in caps:
            eid = cap["executor_id"]
            items.append({**cap, "probe": probes.get(eid)})
        return {
            "status": "ok",
            "zero_cli_capable": any(cap["kind"] == "api" for cap in caps),
            "adapters": items,
            "custom_presets": CUSTOM_CLI_PRESETS,
        }

    @router.post("/adapters/custom", dependencies=[Depends(require_local_origin)])
    async def register_custom_adapter(body: RegisterCustomCLIRequest) -> Dict[str, Any]:
        c = coord()
        try:
            iso = IsolationProfile(
                fs_boundary=body.fs_boundary,
                network_boundary=body.network_boundary,
                process_boundary="process_group",
                enforcement=body.enforcement,
            )
            adapter = c.registry.register_custom_cli(
                body.executor_id,
                body.cli_binary,
                body.cli_args,
                label=body.label,
                description=body.description,
                cli_input_mode=body.cli_input_mode,
                cli_output_mode=body.cli_output_mode,
                isolation=iso,
                replace=body.replace,
            )
            probe = await asyncio.to_thread(adapter.probe, 3.0)
        except Exception as exc:
            raise _http_error(exc) from exc
        caps_dict = adapter.capabilities().to_dict()
        return {
            "status": "ok",
            "adapter": {**caps_dict, "probe": probe.to_dict()},
            "enforced_isolation": caps_dict["isolation"],
            "declared_isolation": caps_dict.get("declared_isolation"),
            "isolation_notice": "自定义 CLI 启动器未封装 OS 沙箱，强制隔离恒为 none；自报隔离字段仅作说明，不参与安全授权判定。",
        }

    @router.delete("/adapters/custom/{executor_id:path}", dependencies=[Depends(require_local_origin)])
    async def unregister_custom_adapter(executor_id: str) -> Dict[str, Any]:
        if not executor_id.startswith("custom:"):
            raise HTTPException(status_code=422, detail="仅支持注销 custom: 开头的自定义执行器")
        removed = coord().registry.unregister(executor_id)
        if removed is None:
            raise HTTPException(status_code=404, detail="自定义执行器不存在")
        return {"status": "ok", "removed": executor_id}

    @router.get("/tasks")
    async def list_tasks(limit: int = Query(50, ge=1, le=200), status: Optional[str] = None) -> Dict[str, Any]:
        tasks = coord().store.list_tasks(limit=limit, status=status)
        return {"status": "ok", "tasks": tasks, "count": len(tasks)}

    @router.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> Dict[str, Any]:
        c = coord()
        task = c.store.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        envelopes = c.store.list_envelopes(task_id=task_id, limit=20)
        return {"status": "ok", "task": task, "envelopes": envelopes}

    @router.post("/tasks", dependencies=[Depends(require_local_origin)])
    async def start_task(body: StartTaskRequest) -> Dict[str, Any]:
        c = coord()
        validated = validate_agent_workdir(body.workdir)
        workdir = str(validated) if validated is not None else str(Path.cwd().resolve())
        try:
            task = await asyncio.to_thread(
                c.start_task,
                body.executor_id,
                body.goal,
                workdir,
                allow_write=body.allow_write,
                model=body.model,
                system_prompt=body.system_prompt,
                timeout=body.timeout,
                idempotency_key=body.idempotency_key,
                active_skills=body.active_skills,
                active_workflows=body.active_workflows,
                decisions=body.decisions,
                constraints=body.constraints,
                plan_steps=body.plan_steps,
                background=body.background,
            )
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "task": task}

    @router.post("/tasks/{task_id}/stop", dependencies=[Depends(require_local_origin)])
    async def stop_task(task_id: str, wait_timeout: float = Query(10.0, ge=0.5, le=60.0)) -> Dict[str, Any]:
        try:
            task = await asyncio.to_thread(coord().stop_task, task_id, wait_timeout=wait_timeout)
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "task": task}

    @router.post("/tasks/{task_id}/checkpoint", dependencies=[Depends(require_local_origin)])
    async def checkpoint_task(task_id: str, body: CheckpointRequest | None = None) -> Dict[str, Any]:
        payload = body or CheckpointRequest()
        try:
            env = await asyncio.to_thread(
                coord().create_checkpoint,
                task_id,
                target_executor=payload.target_executor,
                stage=payload.stage,
                decisions=payload.decisions,
                constraints=payload.constraints,
                plan_steps=payload.plan_steps,
                exact_next_action=payload.exact_next_action,
                artifact_paths=payload.artifact_paths,
                include_untracked=payload.include_untracked,
                verification_state=payload.verification_state,
                secret_refs=payload.secret_refs,
            )
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "envelope": env.to_dict()}

    @router.post("/tasks/{task_id}/acknowledge-recovery", dependencies=[Depends(require_local_origin)])
    async def acknowledge_task_recovery(task_id: str, note: str = Query(default="", max_length=400)) -> Dict[str, Any]:
        try:
            task = await asyncio.to_thread(coord().acknowledge_recovery, task_id, note=note)
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "task": task}

    @router.post("/tasks/{task_id}/migrate", dependencies=[Depends(require_local_origin)])
    async def migrate_task(task_id: str, body: MigrateTaskRequest) -> Dict[str, Any]:
        restore_dir = None
        if body.restore_to_workdir:
            validated = validate_agent_workdir(body.restore_to_workdir)
            restore_dir = str(validated) if validated is not None else None
        try:
            task = await asyncio.to_thread(
                coord().migrate_task,
                task_id,
                body.target_executor,
                extra_instruction=body.extra_instruction,
                allow_write=body.allow_write,
                model=body.model,
                timeout=body.timeout,
                require_isolation=body.require_isolation,
                restore_to_workdir=restore_dir,
                require_git_equivalence=body.require_git_equivalence,
                require_isolated_handoff=body.require_isolated_handoff,
                include_untracked=body.include_untracked,
                artifact_paths=body.artifact_paths,
                wait_stop_timeout=body.wait_stop_timeout,
                background=body.background,
            )
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "task": task}

    @router.get("/tasks/{task_id}/export")
    async def export_task_bundle(task_id: str, envelope_id: Optional[str] = None) -> Dict[str, Any]:
        try:
            bundle = await asyncio.to_thread(coord().export_bundle, task_id, envelope_id=envelope_id)
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "bundle": bundle}

    @router.post("/envelopes/import", dependencies=[Depends(require_local_origin)])
    async def import_task_bundle(body: ImportBundleRequest) -> Dict[str, Any]:
        validated = validate_agent_workdir(body.target_workdir)
        if validated is None:
            raise HTTPException(status_code=422, detail="目标工作区路径不能为空")
        target_dir = str(validated)
        try:
            task = await asyncio.to_thread(
                coord().import_bundle,
                body.bundle,
                target_workdir=target_dir,
                restore_files=body.restore_files,
                allow_overwrite=body.allow_overwrite,
                require_git_equivalence=body.require_git_equivalence,
            )
        except Exception as exc:
            raise _http_error(exc) from exc
        return {"status": "ok", "task": task}

    app.include_router(router)
