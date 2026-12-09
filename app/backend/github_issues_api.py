"""仅供本机同源页面的 Issue API；由应用入口显式注册。"""
from threading import Lock
from time import monotonic
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from app.backend.token_efficiency_api import _local
from core.github_issues import PreparedIssue, get_issue_reporter_status, prepare_github_issue, submit_github_issue, submit_prepared_issue

_Category = Literal['bug', 'feature', 'ux', 'question']
_REVIEW_LIMIT = 32
_REVIEW_TTL_SECONDS = 600


class _IssueRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    title: str
    description: str
    category: _Category = 'bug'
    source: str = 'desktop'
    steps_to_reproduce: str = ''
    expected_behavior: str = ''
    extra_context: str = ''
    include_diagnostics: bool = True


class _IssuePreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    title: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=4, max_length=8000)
    category: _Category = 'bug'
    include_diagnostics: bool = False


class _IssueConfirmation(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    review_id: str = Field(pattern=r'^[a-f0-9]{32}$')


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
    reviews: dict[str, tuple[float, PreparedIssue | dict | None]] = {}
    review_lock = Lock()

    def prune_reviews(now: float) -> None:
        for review_id in [key for key, (expires, _) in reviews.items() if expires <= now]:
            del reviews[review_id]

    @routes.get('/status')
    def status(source: str = 'desktop'):
        return {'status': 'ok', **_safe(get_issue_reporter_status, source=source)}

    @routes.post('')
    def submit(body: _IssueRequest):
        return _safe(submit_github_issue, **body.model_dump())

    @routes.post('/preview')
    def preview(body: _IssuePreviewRequest):
        draft = _safe(prepare_github_issue, **body.model_dump())
        review_id = uuid4().hex
        with review_lock:
            now = monotonic()
            prune_reviews(now)
            if len(reviews) >= _REVIEW_LIMIT:
                raise HTTPException(429, '待确认预览过多。请稍后再试。')
            reviews[review_id] = (now + _REVIEW_TTL_SECONDS, draft)
        return dict(review_id=review_id, repo=draft.repo, title=draft.title, body=draft.body)

    @routes.post('/confirm')
    def confirm(body: _IssueConfirmation):
        with review_lock:
            now = monotonic()
            prune_reviews(now)
            if body.review_id not in reviews:
                raise HTTPException(409, '预览已过期，请重新生成预览。')
            _, draft = reviews[body.review_id]
            if draft is None:
                raise HTTPException(409, '提交已开始。请先在 GitHub 检查结果。')
            if isinstance(draft, dict):
                return draft
            reviews[body.review_id] = (now + _REVIEW_TTL_SECONDS, None)
        result = _safe(submit_prepared_issue, issue=draft)
        with review_lock:
            reviews[body.review_id] = (monotonic() + _REVIEW_TTL_SECONDS, result)
        return result

    app.include_router(routes)
