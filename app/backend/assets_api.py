"""Skill & Workflow 资产导入、提取、验证、三态激活与跨 CLI 导出接口。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.backend.security import require_local_origin
from core.paths import data_root
from core.assets import (
    AssetConflictError,
    AssetSecurityError,
    AssetStore,
    AssetValidationError,
    discover_local_cli_skills,
    export_skill,
    export_workflow,
    extract_skill_from_messages,
    extract_skill_from_task_envelope,
    extract_workflow_from_messages,
    extract_workflow_from_task_envelope,
    preview_import_content,
    preview_import_file,
    write_exported_files,
)
from core.assets.archives import export_skill_archive, preview_skill_archive
from core.assets.schema import MAX_SKILL_FILES_BYTES

_STORE_LOCK = threading.Lock()
_STORE: Optional[AssetStore] = None


def get_asset_store(store: Optional[AssetStore] = None) -> AssetStore:
    global _STORE
    if store is not None:
        return store
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = AssetStore()
        return _STORE


def _registered_skill_names() -> set[str]:
    try:
        from skills.router_registry import init_router_registry

        return set(init_router_registry().list_skills())
    except Exception:
        return set()


def _default_cli_scan_roots() -> List[Path]:
    project_root = Path(__file__).resolve().parents[2]
    home = Path.home()
    return [
        home / ".claude" / "skills",
        home / ".codex" / "skills",
        home / ".gemini" / "config" / "skills",
        home / ".gemini" / "config" / "plugins",
        project_root / ".agents" / "skills",
        project_root / "agent_skills",
    ]


def _default_export_roots(target_dir: Path, files: List[Dict[str, Any]], exports_root: Path) -> List[Path]:
    home = Path.home()
    project_root = Path(__file__).resolve().parents[2]
    cli_roots = [home / name for name in (".claude", ".codex", ".gemini", ".agents")]
    project_skills = [project_root / ".agents" / "skills", project_root / "agent_skills"]

    # 保留 CLI 配置目录作为安全遍历的起点，以便检查子目录符号链接并创建缺失的 skills 目录。
    scopes = [(root / "skills", root) for root in cli_roots]
    scopes.append((home / ".gemini" / "config" / "skills", home / ".gemini"))
    scopes.extend((root, root) for root in [*project_skills, exports_root])
    scopes += [(root.resolve() / directory.relative_to(root), root) for directory, root in scopes]

    allowed = []
    for entry in files:
        destination = target_dir / entry["relpath"]
        root = next(
            (root for directory, root in scopes
             if destination != directory and destination.is_relative_to(directory)),
            None,
        )
        if root is None:
            raise AssetSecurityError("路径超出允许目录")
        allowed.append(root)
    return list(dict.fromkeys(allowed))


class PreviewImportRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=524288)
    kind: Literal["auto", "skill", "workflow"] = "auto"
    filename: str = Field(default="", max_length=240)
    source_origin: str = Field(default="paste", max_length=240)
    allow_lossy_conversion: bool = False


class CommitImportRequest(PreviewImportRequest):
    conflict_policy: Literal["reject", "rename", "overwrite", "skip"] = "reject"
    auto_validate: bool = True


class ImportLocalFileRequest(BaseModel):
    file_path: str = Field(..., min_length=1, max_length=1024)
    kind: Literal["auto", "skill", "workflow"] = "auto"
    allow_lossy_conversion: bool = False
    commit: bool = False
    conflict_policy: Literal["reject", "rename", "overwrite", "skip"] = "reject"


class ExtractFromSessionRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    kind: Literal["skill", "workflow"] = "skill"
    name: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=400)
    commit: bool = False
    conflict_policy: Literal["reject", "rename", "overwrite", "skip"] = "rename"


class ExtractFromTaskRequest(BaseModel):
    task_id: str = Field(..., min_length=1, max_length=128)
    kind: Literal["skill", "workflow"] = "skill"
    name: str = Field(default="", max_length=80)
    commit: bool = False
    conflict_policy: Literal["reject", "rename", "overwrite", "skip"] = "rename"


class ValidateAssetRequest(BaseModel):
    sample_params: Optional[Dict[str, Any]] = None


class ActivationRequest(BaseModel):
    enabled: Optional[bool] = None
    authorized: Optional[bool] = None
    confirm_authorization: bool = False


class UpdateAssetRequest(BaseModel):
    patch: Dict[str, Any] = Field(default_factory=dict)


class ExportWriteRequest(BaseModel):
    target: str = Field(default="skill_md", max_length=64)
    target_dir: Optional[str] = Field(default=None, max_length=1024)
    overwrite: bool = False


def _http_err(exc: Exception) -> HTTPException:
    if isinstance(exc, (AssetConflictError, FileExistsError)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, AssetSecurityError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (AssetValidationError, ValueError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="资产管理服务异常")


# 生产只读试跑严格白名单：显式限定允许调用的无副作用技能及安全参数集合，严禁任何写盘参数或越权文件读取通过
_READONLY_DRY_RUN_SKILL_ALLOWLIST: Dict[str, Dict[str, Any]] = {
    "bibtex_manager": {
        "allowed_args": {"input", "inputs", "dedupe", "merge", "key_style"},
        "forbidden_args": {"output", "rewrite_tex", "output_path", "write"},
        "bib_path_args": {"input", "inputs"},
    },
    "citation_check": {
        "allowed_args": {"text", "abstract", "body", "strict"},
        "forbidden_args": {"output", "output_path", "file_path", "path"},
    },
    "paper_review": {
        "allowed_args": {"review_json", "action"},
        "forbidden_args": {"output", "output_path", "file_path", "path"},
    },
    "paper_evidence_audit": {
        "allowed_args": {"text", "title", "basis"},
        "forbidden_args": {"output", "output_path", "file_path", "path"},
    },
    "sympy_solve": {
        "allowed_args": {"equation", "variables", "numeric"},
        "forbidden_args": {"output"},
    },
    "json_format": {
        "allowed_args": {"data", "action", "indent", "sort_keys", "convert_to"},
        "forbidden_args": {"output", "output_path", "file_path", "path"},
    },
    "yaml_format": {
        "allowed_args": {"data", "action", "indent", "sort_keys", "convert_to"},
        "forbidden_args": {"output", "output_path", "file_path", "path"},
    },
    "regex_test": {
        "allowed_args": {"pattern", "test_string", "flags", "replace", "split"},
        "forbidden_args": {"output"},
    },
    "unit_convert": {
        "allowed_args": {"value", "from_unit", "to_unit", "precision", "expression", "target_expression", "allow_approx"},
        "forbidden_args": {"output"},
    },
    "markdown_render": {
        "allowed_args": {"markdown_text", "engine", "extensions", "output_format"},
        "forbidden_args": {"output", "output_path", "file_path"},
    },
}


def _validate_readonly_bib_paths(bound_params: Dict[str, Any], path_keys: set[str]) -> Optional[str]:
    for key in path_keys:
        val = bound_params.get(key)
        if val is None:
            continue
        items = [val] if isinstance(val, str) else (list(val) if isinstance(val, list) else [])
        for raw_p in items:
            p = Path(str(raw_p)).expanduser()
            if p.suffix.lower() != ".bib":
                return f"只读试跑参数 {key} 仅允许读取 .bib 文件，已拒绝：{p.name}"
            if p.is_symlink():
                return f"只读试跑参数 {key} 禁止符号链接文件：{p.name}"
    return None


def _production_readonly_step_runner(step: Dict[str, Any], bound_params: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """生产受限只读试跑执行器：仅允许白名单内只读技能且按参数白名单拦截任何写盘参数。"""
    step_type = step.get("type", "skill" if "skill" in step else "prompt")
    if step_type != "skill" and "skill" not in step:
        rendered = str(bound_params.get("prompt") or step.get("prompt") or "").strip()
        if not rendered:
            return {"ok": False, "error": "渲染后的 prompt 为空", "execution_mode": "template_render_validation"}
        return {"ok": True, "output": rendered, "execution_mode": "template_render_validation"}
    skill_name = str(step.get("skill") or "").strip()
    if not skill_name:
        return {"ok": False, "error": "步骤缺少 skill 名称", "execution_mode": "real_skill_execution"}
    spec = _READONLY_DRY_RUN_SKILL_ALLOWLIST.get(skill_name)
    if spec is None:
        return {
            "ok": False,
            "error": f"技能 {skill_name} 不在只读试跑安全白名单中，拒绝在试跑阶段执行未验证副作用的技能",
            "execution_mode": "real_skill_execution",
        }
    forbidden_hit = [k for k in bound_params if k in spec["forbidden_args"]]
    if forbidden_hit:
        return {
            "ok": False,
            "error": f"技能 {skill_name} 含禁止的写盘/副作用参数（{', '.join(sorted(forbidden_hit))}），只读试跑已拒绝",
            "execution_mode": "real_skill_execution",
        }
    disallowed_args = [k for k in bound_params if k not in spec["allowed_args"]]
    if disallowed_args:
        return {
            "ok": False,
            "error": f"技能 {skill_name} 含未在只读参数白名单声明的参数（{', '.join(sorted(disallowed_args))}），已拒绝",
            "execution_mode": "real_skill_execution",
        }
    if spec.get("bib_path_args"):
        path_err = _validate_readonly_bib_paths(bound_params, spec["bib_path_args"])
        if path_err:
            return {"ok": False, "error": path_err, "execution_mode": "real_skill_execution"}
    try:
        from skills.router_registry import init_router_registry

        registry = init_router_registry()
        if registry.get(skill_name) is None:
            return {"ok": False, "error": f"运行时技能路由未注册 {skill_name}", "execution_mode": "real_skill_execution"}
        raw = registry.call(skill_name, **bound_params)
        if isinstance(raw, dict):
            if raw.get("ok") is False or raw.get("error"):
                return {
                    "ok": False,
                    "error": str(raw.get("error") or "技能执行返回 ok=False"),
                    "execution_mode": "real_skill_execution",
                }
        out_text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
        if not out_text.strip():
            return {"ok": False, "error": f"技能 {skill_name} 执行返回空输出", "execution_mode": "real_skill_execution"}
        return {"ok": True, "output": out_text[:4000], "execution_mode": "real_skill_execution"}
    except Exception as exc:
        return {"ok": False, "error": f"技能 {skill_name} 真实试跑失败：{type(exc).__name__}: {exc}", "execution_mode": "real_skill_execution"}


def register_assets_routes(
    app: FastAPI,
    *,
    store: Optional[AssetStore] = None,
    allowed_scan_roots: Optional[List[Path]] = None,
    session_loader=None,
    task_envelope_loader=None,
    dry_run_step_runner=None,
) -> None:
    router = APIRouter(prefix="/api/assets", tags=["技能与工作流资产"])

    def get_store() -> AssetStore:
        return get_asset_store(store)

    def scan_roots() -> List[Path]:
        return list(allowed_scan_roots) if allowed_scan_roots is not None else _default_cli_scan_roots()

    def _load_session_messages(session_id: str) -> List[Dict[str, Any]]:
        if callable(session_loader):
            return list(session_loader(session_id))
        from app.backend.session import get_store as get_session_store

        session = get_session_store().load(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="对话会话不存在")
        return list(session.get("messages") or [])

    def _load_task_envelope(task_id: str) -> Dict[str, Any]:
        if callable(task_envelope_loader):
            return dict(task_envelope_loader(task_id))
        from app.backend.task_migration_api import get_task_coordinator

        coord = get_task_coordinator()
        task = coord.store.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="执行任务不存在")
        bundle = coord.export_bundle(task_id)
        return dict(bundle["envelope"])

    @router.get("/list")
    async def list_assets(
        kind: Optional[Literal["skill", "workflow"]] = Query(None),
        enabled_only: bool = Query(False),
        authorized_only: bool = Query(False),
    ) -> Dict[str, Any]:
        items = await asyncio.to_thread(
            get_store().list_assets, kind, enabled_only=enabled_only, authorized_only=authorized_only
        )
        return {"status": "ok", "assets": items, "count": len(items)}

    @router.get("/discover/local-cli")
    async def discover_local_cli() -> Dict[str, Any]:
        roots = [r for r in scan_roots() if r.exists()]
        found = await asyncio.to_thread(discover_local_cli_skills, roots)
        return {
            "status": "ok",
            "roots": [str(r) for r in roots],
            "items": found,
            "count": len(found),
        }

    @router.get("/research-tools")
    async def research_tools() -> Dict[str, Any]:
        from core.assets.research_tools import list_research_tools

        return {"status": "ok", "items": await asyncio.to_thread(list_research_tools)}

    @router.get("/clawsgo-skills")
    async def clawsgo_skills() -> Dict[str, Any]:
        from core.assets.clawsgo_local import workflow_catalog

        return {"status": "ok", **await asyncio.to_thread(workflow_catalog)}

    @router.post("/import/skill-archive", dependencies=[Depends(require_local_origin)])
    async def import_skill_archive(
        request: Request,
        selection: str = Query("", max_length=240),
        expected_hash: str = Query("", max_length=64),
        conflict_policy: Literal["reject", "rename", "overwrite", "skip"] = Query("reject"),
    ) -> Dict[str, Any]:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_SKILL_FILES_BYTES:
                raise HTTPException(413, "技能 ZIP 超过 256 KiB")
            data.extend(chunk)
        try:
            previews = await asyncio.to_thread(preview_skill_archive, bytes(data))
            if not selection:
                return {"status": "ok", "items": [
                    {"selection": path, "asset_id": preview.asset.asset_id,
                     "name": preview.asset.name, "description": preview.asset.description,
                     "body": preview.asset.body if preview.can_commit else "",
                     "files": sorted(preview.asset.files), "can_commit": preview.can_commit,
                     "warnings": preview.warnings, "secret_findings": preview.secret_findings,
                     "hash": preview.asset.content_sha256}
                    for path, preview in previews.items()
                ]}
            preview = previews.get(selection)
            if preview is None or preview.asset.content_sha256 != expected_hash:
                raise AssetConflictError("技能包已变更，请重新预览")
            result = await asyncio.to_thread(get_store().commit_preview, preview, conflict_policy=conflict_policy)
            return {"status": "ok", **result}
        except Exception as exc:
            raise _http_err(exc) from exc

    @router.get("/skill/{asset_id}/archive", dependencies=[Depends(require_local_origin)])
    async def download_skill_archive(asset_id: str):
        try:
            asset = await asyncio.to_thread(get_store().get, "skill", asset_id)
            archive = await asyncio.to_thread(export_skill_archive, asset) if asset is not None else None
        except Exception as exc:
            raise _http_err(exc) from exc
        if asset is None or archive is None:
            raise HTTPException(404, "技能不存在")
        safe_filename = re.sub(r"[^A-Za-z0-9._-]", "_", asset.asset_id) or "skill"
        return Response(
            archive,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{safe_filename}.zip"'},
        )

    @router.post("/import/preview", dependencies=[Depends(require_local_origin)])
    async def import_preview(body: PreviewImportRequest) -> Dict[str, Any]:
        try:
            preview = await asyncio.to_thread(
                preview_import_content,
                body.content,
                kind=body.kind,
                filename=body.filename,
                source_origin=body.source_origin,
                allow_lossy_conversion=body.allow_lossy_conversion,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "preview": preview.to_dict()}

    @router.post("/import/commit", dependencies=[Depends(require_local_origin)])
    async def import_commit(body: CommitImportRequest) -> Dict[str, Any]:
        try:
            preview = await asyncio.to_thread(
                preview_import_content,
                body.content,
                kind=body.kind,
                filename=body.filename,
                source_origin=body.source_origin,
                allow_lossy_conversion=body.allow_lossy_conversion,
            )
            skills = _registered_skill_names() if preview.asset.kind == "workflow" else None
            result = await asyncio.to_thread(
                get_store().commit_preview,
                preview,
                conflict_policy=body.conflict_policy,
                auto_validate=body.auto_validate,
                registered_skills=skills,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", **result}

    @router.post("/import/local-file", dependencies=[Depends(require_local_origin)])
    async def import_local_file(body: ImportLocalFileRequest) -> Dict[str, Any]:
        roots = [r for r in scan_roots() if r.exists()]
        if not roots:
            raise HTTPException(status_code=404, detail="未检测到可读的本机 CLI 技能目录")
        try:
            preview = await asyncio.to_thread(
                preview_import_file,
                body.file_path,
                allowed_roots=roots,
                kind=body.kind,
                allow_lossy_conversion=body.allow_lossy_conversion,
            )
            if not body.commit:
                return {"status": "ok", "preview": preview.to_dict()}
            skills = _registered_skill_names() if preview.asset.kind == "workflow" else None
            result = await asyncio.to_thread(
                get_store().commit_preview,
                preview,
                conflict_policy=body.conflict_policy,
                auto_validate=True,
                registered_skills=skills,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "preview": preview.to_dict(), **result}

    @router.post("/extract/session", dependencies=[Depends(require_local_origin)])
    async def extract_from_session(body: ExtractFromSessionRequest) -> Dict[str, Any]:
        messages = await asyncio.to_thread(_load_session_messages, body.session_id)
        try:
            if body.kind == "skill":
                preview = await asyncio.to_thread(
                    extract_skill_from_messages,
                    messages,
                    name=body.name or f"session-{body.session_id[:8]}",
                    description=body.description,
                    source_origin=f"chat_session:{body.session_id}",
                )
            else:
                skills = _registered_skill_names()
                preview = await asyncio.to_thread(
                    extract_workflow_from_messages,
                    messages,
                    name=body.name or f"wf-{body.session_id[:8]}",
                    description=body.description,
                    registered_skills=skills,
                    source_origin=f"chat_session:{body.session_id}",
                )
            if not body.commit:
                return {"status": "ok", "preview": preview.to_dict()}
            skills = _registered_skill_names() if preview.asset.kind == "workflow" else None
            committed = await asyncio.to_thread(
                get_store().commit_preview,
                preview,
                conflict_policy=body.conflict_policy,
                auto_validate=True,
                registered_skills=skills,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "preview": preview.to_dict(), **committed}

    @router.post("/extract/task", dependencies=[Depends(require_local_origin)])
    async def extract_from_task(body: ExtractFromTaskRequest) -> Dict[str, Any]:
        envelope = await asyncio.to_thread(_load_task_envelope, body.task_id)
        try:
            if body.kind == "skill":
                preview = await asyncio.to_thread(
                    extract_skill_from_task_envelope,
                    envelope,
                    name=body.name or f"task-{body.task_id[:8]}",
                )
            else:
                skills = _registered_skill_names()
                preview = await asyncio.to_thread(
                    extract_workflow_from_task_envelope,
                    envelope,
                    name=body.name or f"wf-task-{body.task_id[:8]}",
                    registered_skills=skills,
                )
            if not body.commit:
                return {"status": "ok", "preview": preview.to_dict()}
            skills = _registered_skill_names() if preview.asset.kind == "workflow" else None
            committed = await asyncio.to_thread(
                get_store().commit_preview,
                preview,
                conflict_policy=body.conflict_policy,
                auto_validate=True,
                registered_skills=skills,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "preview": preview.to_dict(), **committed}

    @router.get("/{kind}/{asset_id}")
    async def get_asset(kind: Literal["skill", "workflow"], asset_id: str) -> Dict[str, Any]:
        try:
            asset = await asyncio.to_thread(get_store().get, kind, asset_id)
            if asset is None:
                raise HTTPException(status_code=404, detail="资产不存在")
            revisions = await asyncio.to_thread(get_store().list_revisions, kind, asset_id)
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "asset": asdict(asset), "revisions": revisions}

    @router.post("/{kind}/{asset_id}/validate", dependencies=[Depends(require_local_origin)])
    async def validate_asset(
        kind: Literal["skill", "workflow"], asset_id: str, body: ValidateAssetRequest | None = None
    ) -> Dict[str, Any]:
        try:
            skills = _registered_skill_names() if kind == "workflow" else None
            runner = dry_run_step_runner if callable(dry_run_step_runner) else _production_readonly_step_runner
            asset = await asyncio.to_thread(
                get_store().validate_and_dry_run,
                kind,
                asset_id,
                sample_params=(body.sample_params if body else None),
                registered_skills=skills,
                step_runner=runner,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "asset": asdict(asset)}

    @router.post("/{kind}/{asset_id}/publish", dependencies=[Depends(require_local_origin)])
    async def publish_asset(kind: Literal["skill", "workflow"], asset_id: str) -> Dict[str, Any]:
        try:
            asset = await asyncio.to_thread(get_store().publish, kind, asset_id)
            # 若发布的是 Workflow，同时可按需同步到用户自定义工作流定义目录供引擎直接运行
            workflow_synced = False
            if kind == "workflow":
                try:
                    from workflows.definitions import DefinitionStore

                    def_store = DefinitionStore()
                    existing = None
                    try:
                        existing = def_store.read(asset.asset_id)
                    except OSError:
                        existing = None
                    if existing is None or existing.get("editable"):
                        def_store.save(
                            asset.asset_id,
                            asset.body,
                            expected_revision=existing["revision"] if existing else None,
                        )
                        workflow_synced = True
                except Exception:
                    workflow_synced = False
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "asset": asdict(asset), "workflow_synced": workflow_synced}

    @router.post("/{kind}/{asset_id}/activation", dependencies=[Depends(require_local_origin)])
    async def activate_asset(
        kind: Literal["skill", "workflow"], asset_id: str, body: ActivationRequest
    ) -> Dict[str, Any]:
        try:
            asset = await asyncio.to_thread(
                get_store().set_activation,
                kind,
                asset_id,
                enabled=body.enabled,
                authorized=body.authorized,
                confirm_authorization=body.confirm_authorization,
            )
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "asset": asdict(asset)}

    @router.patch("/{kind}/{asset_id}", dependencies=[Depends(require_local_origin)])
    async def update_asset(
        kind: Literal["skill", "workflow"], asset_id: str, body: UpdateAssetRequest
    ) -> Dict[str, Any]:
        try:
            asset = await asyncio.to_thread(get_store().update_asset, kind, asset_id, body.patch)
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "asset": asdict(asset)}

    @router.delete("/{kind}/{asset_id}", dependencies=[Depends(require_local_origin)])
    async def delete_asset(kind: Literal["skill", "workflow"], asset_id: str) -> Dict[str, Any]:
        try:
            deleted = await asyncio.to_thread(get_store().delete, kind, asset_id)
        except Exception as exc:
            raise _http_err(exc) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="资产不存在")
        return {"status": "ok", "deleted": asset_id}

    @router.post("/{kind}/{asset_id}/export", dependencies=[Depends(require_local_origin)])
    async def export_asset(
        kind: Literal["skill", "workflow"], asset_id: str, body: ExportWriteRequest | None = None
    ) -> Dict[str, Any]:
        req = body or ExportWriteRequest(target="skill_md" if kind == "skill" else "nexus_yaml")
        try:
            asset = await asyncio.to_thread(get_store().get, kind, asset_id)
            if asset is None:
                raise HTTPException(status_code=404, detail="资产不存在")
            bundle = (
                export_skill(asset, target=req.target)
                if kind == "skill"
                else export_workflow(asset, target=req.target)
            )
            written_paths: List[str] = []
            if req.target_dir:
                exports_root = Path(os.path.abspath(data_root() / "exports"))
                candidate_dir = Path(os.path.abspath(Path(req.target_dir).expanduser()))
                allowed = (
                    list(allowed_scan_roots) if allowed_scan_roots is not None
                    else _default_export_roots(candidate_dir, bundle["files"], exports_root)
                )
                if candidate_dir.is_relative_to(exports_root) or candidate_dir.is_relative_to(exports_root.resolve()):
                    exports_root.mkdir(parents=True, exist_ok=True)
                written_paths = await asyncio.to_thread(
                    write_exported_files,
                    bundle,
                    req.target_dir,
                    allowed_roots=allowed,
                    overwrite=req.overwrite,
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_err(exc) from exc
        return {"status": "ok", "export": bundle, "written_paths": written_paths}

    app.include_router(router)
