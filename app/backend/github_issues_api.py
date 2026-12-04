"""仅供本机同源页面的 Issue API；由应用入口显式注册。"""
from typing import Literal
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from app.backend.token_efficiency_api import _local
from core.github_issues import get_issue_reporter_status, submit_github_issue


class _IssueRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    title: str
    description: str
    category: Literal['bug', 'feature', 'ux', 'question'] = 'bug'
    source: str = 'desktop'
    steps_to_reproduce: str = ''
    expected_behavior: str = ''
    extra_context: str = ''
    include_diagnostics: bool = True


def _safe(call, **kwargs):
    try:
        return call(**kwargs)
    except ValueError:
        raise HTTPException(422, 'Issue 参数无效。', headers={'Cache-Control': 'no-store'}) from None
    except OSError:
        raise HTTPException(503, '本机 Issue 记录暂时不可用。', headers={'Cache-Control': 'no-store'}) from None


class _NoStoreRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            try:
                response = await handler(request)
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), 'Cache-Control': 'no-store'}
                raise
            except RequestValidationError:
                # 校验错误不回显用户提交的原文，避免把凭证写入响应。
                from fastapi.responses import JSONResponse
                response = JSONResponse(status_code=422, content={'detail': 'Issue 参数无效。'})
            response.headers['Cache-Control'] = 'no-store'
            return response
        return protected


def register_github_issues_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix='/api/github-issues', dependencies=[Depends(_local)], route_class=_NoStoreRoute)

    @routes.get('/status')
    def status(source: str = 'desktop'):
        return {'status': 'ok', **_safe(get_issue_reporter_status, source=source)}

    @routes.post('')
    def submit(body: _IssueRequest):
        return _safe(submit_github_issue, **body.model_dump())

    app.include_router(routes)
