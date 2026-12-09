"""本机同源的配额指挥中心 API。"""
from __future__ import annotations

import math
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.backend.token_efficiency_api import _local
from core import harvester_planner, quota_harvester, paper_scoring
from core import quota_command_center as center
from core.quota import iterative_research as iter_research
from core.quota.schedule import (
    DEFAULT_NIGHTLY_WINDOW,
    MINIMAX_OFF_PEAK_WINDOW,
    resolve_active_hours,
    validate_nightly_window as _validate_nightly_window,
)

PoolId = Literal["minimax_5h", "codex_weekly", "antigravity_gemini", "antigravity_other"]
Priority = Literal["P0", "P1", "P2"]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Tokens = Annotated[int, Field(gt=0)]
Title = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
Details = Annotated[str, Field(max_length=4000)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _HarvesterProfileUpsert(_Input):
    name: Annotated[str, Field(min_length=1, max_length=100)] = None
    pool_id: PoolId | Literal["custom"] = None
    transport: Literal["cli_session", "http_anthropic", "http_openai"] = None
    cli_provider: Literal["", "minimax_code", "codex_cli", "claude_code"] = None
    base_url: Annotated[str, Field(max_length=2048)] = None
    api_key_source: Literal["none", "app_config", "env"] = None
    api_key_env: Annotated[str, Field(max_length=64)] = None
    model: Annotated[str, Field(max_length=200)] = None
    effort: Literal["low", "medium", "high"] = None
    pacing_mode: Literal["rolling_harvest", "pre_reset_flush", "budget_capped_idle", "dual_window_flush"] = None
    work_mode: Literal["auto", "project_only", "explore_only", "new_problem_first"] = None
    window_seconds: Annotated[int, Field(ge=300, le=2592000)] = None
    active_hours: Annotated[str, Field(max_length=5)] = None
    user_reserve_pct: Percent = None
    pre_reset_flush_minutes: Annotated[int, Field(ge=0, le=1440)] = None
    workers: Annotated[int, Field(ge=1, le=12)] = None
    cache_ttl_seconds: Annotated[int, Field(ge=30, le=3600)] = None
    max_units_per_run: Annotated[int, Field(ge=1, le=200)] = None
    max_tokens_per_window: Tokens | None = None
    yield_on_user_activity: bool = None
    yield_cooldown_seconds: Annotated[int, Field(ge=10, le=3600)] = None
    bundle_char_budget: Annotated[int, Field(ge=20000, le=950000)] = None
    enabled: bool = None
    notes: Annotated[str, Field(max_length=1000)] = None
    weekly_window_seconds: Annotated[int, Field(ge=3600, le=2592000)] = None
    weekly_max_tokens: Tokens | None = None
    weekly_reset_at: Annotated[str, Field(max_length=64)] = None
    weekly_flush_buffer_minutes: Annotated[int, Field(ge=0, le=1440)] = None
    allow_web_paper_search: bool = None
    session_mode: Literal["new_thread", "reuse_project_thread", "append_session"] = None
    target_session_id: Annotated[str, Field(pattern=r"^([A-Za-z0-9_-]{1,64})?$")] = None


class _HarvesterControl(_Input):
    action: Literal["preview_plan", "run_once", "start", "stop"]
    profile_id: str = "minimax_code"
    work_mode: Literal["auto", "project_only", "explore_only", "new_problem_first"] | None = None
    max_units: Annotated[int, Field(ge=1, le=200)] | None = None
    allow_explore: bool = True


class _PoolUpdate(_Input):
    mode: Literal["reserve", "granted", "flush"] = "reserve"
    user_reserve_pct: Percent = 0
    grant_budget_pct: Percent = 0
    grant_tokens: Tokens | None = None
    auto_flush_before_reset_min: Annotated[int, Field(ge=0, le=1440)] = 0
    manual_used_pct: Percent | None = None
    manual_reset_at: str | None = None
    notes: Details = ""

    @field_validator("manual_reset_at")
    @classmethod
    def validate_reset(cls, value):
        if value is not None and center._timestamp(value) is None:
            raise ValueError("manual_reset_at 须为带时区的 ISO-8601 时间")
        return value


class _Flush(_Input):
    note: Details = ""
    grant_tokens: Tokens | None = None
    auto_start_minimax: bool = False


class _CharterUpdate(_Input):
    allowed_project_ids: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)
    allow_codebase_audit: bool = True
    allow_four_part_backfill: bool = True
    allow_frontier_exploration: bool = True
    allow_ultra_dossiers: bool = False
    allow_iterative_research: bool = True
    allow_trending_web_radar: bool = True
    trending_concepts: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(default_factory=list)
    exploration_ratio_pct: Percent = 30
    redlines: list[Annotated[str, Field(min_length=1, max_length=4000)]] = Field(default_factory=list)
    custom_focus: Details = ""
    nightly_ingest_enabled: bool = True
    nightly_ingest_window: str = DEFAULT_NIGHTLY_WINDOW
    nightly_ingest_max_papers: Annotated[int, Field(ge=1, le=60)] = 24
    minimax_off_peak_only: bool = True
    minimax_active_hours: str = MINIMAX_OFF_PEAK_WINDOW

    @field_validator("nightly_ingest_window", "minimax_active_hours")
    @classmethod
    def validate_nightly_window(cls, value):
        return _validate_nightly_window(value)


class _TaskFields(_Input):
    tier: Literal["main", "explore"] = "main"
    description: Details = ""
    project_id: str = ""
    assigned_pool: Literal["auto"] | PoolId = "auto"
    priority: Priority = "P1"
    budget_tokens: Tokens | None = None
    status: Literal["queued", "running", "review", "done", "rejected"] = "queued"
    deliverable_path: str = ""
    result_summary: Details = ""
    source: Literal["manual", "audit_finding", "proposal"] = "manual"


class _TaskCreate(_TaskFields):
    title: Title


class _TaskUpdate(_TaskFields):
    title: Title = ""


class _AuditImport(_Input):
    limit: Annotated[int, Field(ge=1)] = 5
    severities: list[Priority | Literal["P3"]] = Field(default_factory=lambda: ["P0", "P1"])


class _ProposalCreate(_Input):
    title: Title
    source_pool: PoolId
    project_id: str = ""
    summary: Details = ""
    evidence_paths: list[str] = Field(default_factory=list)
    min_verification_cost: Details = ""
    expected_gain: Details = ""


class _ProposalUpdate(_Input):
    status: Literal["pending", "accepted", "deferred", "rejected"] = "pending"
    expected_status: Literal["pending", "accepted", "deferred", "rejected"] | None = None
    decision_note: Details = ""
    promote_to_task: bool = True


class _NightlyIngestRun(_Input):
    force: bool = True
    max_new_papers: Annotated[int, Field(ge=1, le=60)] | None = None


class _RubricDimension(_Input):
    key: str
    label: str
    weight: int | float
    criteria: str


class _RubricGrades(_Input):
    S: int | float
    A: int | float
    B: int | float


class _RubricJudge(_Input):
    id: str
    label: str
    provider: str
    model: str = ""
    weight: int | float = 1.0
    enabled: bool = True


class _PaperRubric(_Input):
    enabled: bool
    preset_id: str = "custom"
    min_ingest_score: int | float
    fallback_on_llm_error: bool
    batch_size: int
    model: str
    grade_thresholds: _RubricGrades
    dimensions: list[_RubricDimension]
    prompt_template: str
    custom_instructions: str
    judges: list[_RubricJudge] | None = None
    aggregation: str = "weighted_mean"
    min_judges_quorum: int = 1
    disagreement_threshold: int | float = 2.0


class _PaperRubricPreset(_Input):
    preset_id: str


class _DaemonControl(_Input):
    action: Literal["start", "stop"]
    cache_mode: Literal["max_yield", "ultra", "standard"] = "max_yield"
    workers: Annotated[int, Field(ge=1, le=12)] = center._MINIMAX_DEFAULT_WORKERS
    effort: Literal["low", "medium", "high"] = "low"
    restart: bool = False


def _local_browser(request: Request, response: Response) -> None:
    _local(request, response)


def _safe_error_value(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _safe_error_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_error_value(item) for item in value]
    if isinstance(value, ValueError):
        return str(value)
    return value


class _QuotaRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # 原始 JSON 中的 NaN/Infinity 仍须返回可序列化的 422。
                raise HTTPException(422, _safe_error_value(exc.errors())) from exc
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, "本机配额状态或 MiniMax 守护进程暂不可用。") from exc

        return handle


def _pool(state, pool_id):
    if pool_id not in center.POOL_IDS:
        raise HTTPException(404, "配额池不存在。")
    return state["pools"][pool_id]


def _record(records, record_id):
    for record in records:
        if record["id"] == record_id:
            return record
    raise HTTPException(404, "记录不存在。")


def _rubric_response(rubric):
    return dict(status="ok", rubric=rubric, presets=paper_scoring.RUBRIC_PRESETS,
                rendered_preview=paper_scoring.preview_prompt(rubric),
                available_providers=paper_scoring.available_judge_providers(),
                aggregation_methods=paper_scoring.AGGREGATION_METHODS)


def register_quota_command_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix="/api/quota-center", dependencies=[Depends(_local_browser)],
                       route_class=_QuotaRoute)

    @routes.get("/harvester/status")
    def harvester_status():
        return dict(status="ok", **quota_harvester.get_manager().status())

    @routes.put("/harvester/profiles/{profile_id}")
    def upsert_harvester_profile(profile_id: str, body: _HarvesterProfileUpsert):
        try:
            profile = quota_harvester.upsert_profile(profile_id, body.model_dump(exclude_unset=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return dict(status="ok", profile=profile)

    @routes.delete("/harvester/profiles/{profile_id}")
    def delete_harvester_profile(profile_id: str):
        try:
            removed = quota_harvester.delete_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not removed:
            raise HTTPException(404, "提供商档案不存在。")
        return dict(status="ok", deleted_id=profile_id)

    @routes.post("/harvester/control")
    def harvester_control(body: _HarvesterControl):
        try:
            options = dict(work_mode=body.work_mode, max_units=body.max_units, allow_explore=body.allow_explore)
            if body.action == "preview_plan":
                res = quota_harvester.run_harvest_once(body.profile_id, **options, dry_run=True)
            elif body.action == "run_once":
                res = quota_harvester.get_manager().start_once_async(body.profile_id, **options, respect_pacing=False)
            elif body.action == "start":
                res = quota_harvester.get_manager().start_continuous(body.profile_id, work_mode=body.work_mode)
            else:
                res = dict(stopped=quota_harvester.get_manager().stop(body.profile_id))
            return {**res, "status": "ok", "action": body.action, "profile_id": body.profile_id}
        except KeyError as exc:
            raise HTTPException(404, "提供商档案不存在。") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.get("/harvester/graveyard")
    def harvester_graveyard():
        return dict(status="ok", entries=harvester_planner.load_graveyard())

    @routes.post("/harvester/graveyard/clear")
    def clear_harvester_graveyard():
        return dict(status="ok", cleared=harvester_planner.clear_graveyard())

    @routes.get("/overview")
    def overview():
        telemetry = center.read_telemetry()
        try:
            center.sync_telemetry_to_relay_router(telemetry=telemetry)
        except Exception:
            pass
        with center.edit_state(minimax_live=telemetry["minimax_5h"]) as state:
            pass
        telemetry["minimax_5h"] = {
            **telemetry["minimax_5h"],
            **center.nightly_policy_fields(charter=state["charter"]),
            **center.minimax_schedule_fields(charter=state["charter"]),
        }
        pools = center.effective_pools(state, telemetry)
        return dict(status="ok", generated_at=center._now().isoformat(), pools=pools,
                    allocation_plan=center.compute_allocation_plan(state, pools=pools),
                    projects=center.list_active_projects(), charter=state["charter"],
                    tasks=[center.task_view(task) for task in state["tasks"]],
                    proposals=state["proposals"], knowledge_summary=center.read_knowledge_summary(),
                    project_progress=center.read_project_progress())

    @routes.put("/pools/{pool_id}")
    def update_pool(pool_id: str, body: _PoolUpdate):
        fields = body.model_dump(exclude_unset=True)
        mode = fields.pop("mode", None)
        with center.edit_state() as state:
            pool = _pool(state, pool_id)
            pool.update(fields)
            if mode == "flush" and pool["mode"] != "flush":
                center.authorize_flush(pool)
            elif mode in ("reserve", "granted"):
                center.restore_pool(pool)
                pool["mode"] = mode
        return dict(status="ok", pool=pool)

    @routes.post("/pools/{pool_id}/flush")
    def flush(pool_id: str, body: _Flush = _Flush()):
        projects = center.list_active_projects()
        with center.edit_state() as state:
            pool = _pool(state, pool_id)
            grant = {"grant_tokens": body.grant_tokens} if "grant_tokens" in body.model_fields_set else {}
            center.authorize_flush(pool, body.note, **grant)
            dispatch = center.build_flush_dispatch_plan(pool_id, state, projects)
        action = None
        if pool_id == "minimax_5h" and body.auto_start_minimax:
            if not center.minimax_autostart_in_scope(state):
                action = dict(status="blocked", message="守护进程的内置队列无法应用当前范围或预算限制。")
            else:
                try:
                    action = center.control_minimax_daemon("start")
                except OSError:
                    action = dict(status="error", message="MiniMax 守护进程启动失败。")
        return dict(status="ok", pool=pool, dispatch_plan=dispatch, minimax_action=action)

    @routes.post("/pools/{pool_id}/restore")
    def restore(pool_id: str):
        with center.edit_state() as state:
            pool = _pool(state, pool_id)
            center.restore_pool(pool)
        return dict(status="ok", pool=pool)

    @routes.put("/charter")
    def update_charter(body: _CharterUpdate):
        updates = body.model_dump(exclude_unset=True)
        with center.edit_state() as state:
            charter = state["charter"]
            charter.update(updates, updated_at=center._now().isoformat())
        if updates.keys() & {"minimax_off_peak_only", "minimax_active_hours"}:
            if (center._data_dir(None) / "harvester/profiles.json").is_file():
                try:
                    off_peak_only, active_hours = center._effective_minimax_active_policy(charter=charter)
                    quota_harvester.upsert_profile(
                        "minimax_code",
                        {"active_hours": resolve_active_hours(off_peak_only, active_hours)},
                    )
                except Exception:
                    pass
        return dict(status="ok", charter=charter)

    @routes.post("/tasks")
    def create_task(body: _TaskCreate):
        with center.edit_state() as state:
            task = center.add_task(state, **body.model_dump())
        return dict(status="ok", task=center.task_view(task))

    @routes.patch("/tasks/{task_id}")
    def update_task(task_id: str, body: _TaskUpdate):
        with center.edit_state() as state:
            task = _record(state["tasks"], task_id)
            task.update(body.model_dump(exclude_unset=True), updated_at=center._now().isoformat())
        return dict(status="ok", task=center.task_view(task))

    @routes.delete("/tasks/{task_id}")
    def delete_task(task_id: str):
        with center.edit_state() as state:
            state["tasks"].remove(_record(state["tasks"], task_id))
        return dict(status="ok", deleted_id=task_id)

    @routes.post("/tasks/import-audit-top")
    def import_audit_top(body: _AuditImport = _AuditImport()):
        findings = center.read_audit_findings(body.severities, body.limit)
        with center.edit_state() as state:
            imported, skipped = center.import_audit_findings(state, findings, body.limit)
        return dict(status="ok", imported=imported, skipped=skipped)

    @routes.get("/proposals")
    def list_proposals():
        return dict(status="ok", proposals=center.load_state()["proposals"])

    @routes.post("/proposals")
    def create_proposal(body: _ProposalCreate):
        with center.edit_state() as state:
            proposal = center.add_proposal(state, **body.model_dump())
        return dict(status="ok", proposal=proposal)

    @routes.patch("/proposals/{proposal_id}")
    def update_proposal(proposal_id: str, body: _ProposalUpdate):
        with center.edit_state() as state:
            proposal = _record(state["proposals"], proposal_id)
            if body.expected_status is not None and proposal["status"] != body.expected_status:
                raise HTTPException(409, "提案状态已变化，请刷新后再审批。")
            task = center.decide_proposal(state, proposal, promote_to_task=body.promote_to_task,
                                          **body.model_dump(exclude_unset=True, exclude={"promote_to_task", "expected_status"}))
        if proposal["status"] in ("accepted", "rejected", "deferred"):
            try:
                harvester_planner.record_graveyard_entry(
                    title=proposal["title"], summary=proposal.get("summary", ""),
                    verdict=proposal["status"], reason=proposal.get("decision_note", ""),
                    project_id=proposal.get("project_id", ""), source_pool=proposal.get("source_pool", ""))
            except Exception:
                pass
        return dict(status="ok", proposal=proposal, promoted_task=center.task_view(task) if task else None)

    @routes.post("/nightly-ingest/run")
    def run_nightly_ingest(body: _NightlyIngestRun = _NightlyIngestRun()):
        return center.trigger_nightly_ingest(force=body.force, max_new_papers=body.max_new_papers)

    @routes.get("/paper-rubric")
    def get_paper_rubric():
        return _rubric_response(paper_scoring.load_rubric())

    @routes.put("/paper-rubric")
    def put_paper_rubric(body: _PaperRubric):
        try:
            return _rubric_response(paper_scoring.save_rubric(body.model_dump(exclude_none=True)))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.post("/paper-rubric/preset")
    def apply_paper_rubric_preset(body: _PaperRubricPreset):
        try:
            return _rubric_response(paper_scoring.apply_preset(body.preset_id))
        except KeyError as exc:
            raise HTTPException(404, "论文评分预设不存在。") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.post("/paper-rubric/preview")
    def preview_paper_rubric(body: _PaperRubric):
        try:
            validated = paper_scoring.validate_rubric(body.model_dump(exclude_none=True))
            return dict(status="ok", rendered_preview=paper_scoring.preview_prompt(validated))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.post("/minimax/control")
    def control(body: _DaemonControl):
        return center.control_minimax_daemon(**body.model_dump())

    @routes.get("/iterative-directions")
    def get_iterative_directions():
        out_dir, _ = center._minimax_state()
        data_dir = center._data_dir(None)
        policy = iter_research.read_charter_iterative_policy(data_dir, out_dir)
        state = iter_research.load_directions_state(out_dir)
        radar = iter_research.load_trending_radar(out_dir)
        return dict(
            status="ok",
            out_dir=str(out_dir),
            policy=policy,
            directions=state.get("directions", []),
            updated_at=state.get("updated_at"),
            trending_radar=radar,
        )

    @routes.post("/iterative-directions")
    def update_iterative_directions(body: dict):
        out_dir, _ = center._minimax_state()
        data_dir = center._data_dir(None)
        action = str(body.get("action") or "upsert").strip()
        if action == "concepts":
            concepts = iter_research.set_trending_concepts(data_dir, list(body.get("trending_concepts") or []))
            return dict(status="ok", trending_concepts=concepts)
        if action == "status":
            dir_id = str(body.get("id") or "").strip()
            new_status = str(body.get("status") or "").strip()
            note = str(body.get("note") or "")
            try:
                updated = iter_research.update_direction_status(out_dir, dir_id, new_status, note)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if updated is None:
                raise HTTPException(404, "未找到对应研究方向。")
            return dict(status="ok", direction=updated)
        if action == "upsert":
            if not str(body.get("title") or "").strip() and not str(body.get("id") or "").strip():
                raise HTTPException(422, "方向标题或 id 不能为空。")
            entry = iter_research.upsert_direction(out_dir, body)
            return dict(status="ok", direction=entry)
        raise HTTPException(422, f"不支持的操作: {action}")

    app.include_router(routes)
