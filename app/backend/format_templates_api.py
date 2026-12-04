"""本机同源格式化模板接口。"""
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StrictStr
from app.backend.token_efficiency_api import _local
from app.backend.quota_command_api import _safe_error_value
from core import format_templates as templates


class _Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: StrictStr


class _Route(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def handle(request):
            try:
                return await handler(request)
            except KeyError as exc:
                raise HTTPException(404, "格式化模板不存在。") from exc
            except (ValueError, RequestValidationError) as exc:
                raise HTTPException(422, _safe_error_value("格式化模板参数无效。")) from exc
            except OSError as exc:
                raise HTTPException(503, "本机模板配置暂不可用。") from exc
        return handle


def register_format_templates_routes(app: FastAPI):
    routes = APIRouter(prefix="/api/format-templates", dependencies=[Depends(_local)], route_class=_Route)
    def result(template_id, template):
        return dict(status="ok", template=template, preview=templates.preview_template(template_id)["markdown"])
    @routes.get("")
    def list_all():
        return dict(status="ok", templates=templates.list_templates())
    @routes.get("/{template_id}")
    def get(template_id: str):
        return result(template_id, templates.get_template(template_id))
    @routes.put("/{template_id}")
    def update(template_id: str, body: dict):
        return result(template_id, templates.update_template(template_id, body))
    @routes.post("/{template_id}/preset")
    def preset(template_id: str, body: _Preset):
        return result(template_id, templates.apply_preset(template_id, body.preset_id))
    @routes.post("/{template_id}/reset")
    def reset(template_id: str):
        return result(template_id, templates.reset_template(template_id))
    @routes.post("/{template_id}/preview")
    def preview(template_id: str, body: dict | None = None):
        pv = templates.preview_template(template_id, body)
        return dict(status="ok", markdown=pv["markdown"], template=pv["template"])
    app.include_router(routes)
