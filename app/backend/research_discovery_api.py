"""本机同源的科研发现、快照历史与一键建课题接口。"""
from __future__ import annotations

from contextlib import closing, contextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from app.backend.latex_audit_api import _local_browser
from app.backend.paper_matrix_api import _errors
from app.backend.research_projects import ProjectConflict, identifier
from core.paths import data_path
from core.pull_state import current_db_path
from mcp_server.state import connect_state
from reading import idea_validator, seed_to_project
from reading.discovery import databases

_API = "/api/discovery"
_PRIVATE = {"Cache-Control": "no-store"}


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SeedRequest(DiscoveryRequest):
    paper_id: StrictStr | None = None
    arxiv_id: StrictStr | None = None
    title: StrictStr | None = None
    max_related: StrictInt = Field(12, ge=1, le=50)
    auto_ingest: StrictBool = False
    fetch_fulltext: StrictBool = False
    use_llm: StrictBool = True


class IdeaRequest(DiscoveryRequest):
    idea: StrictStr
    project_id: StrictStr | None = None
    target_venue: StrictStr = ""
    compute_budget: StrictStr = ""
    constraints: StrictStr = ""
    max_prior_art: StrictInt = Field(12, ge=1, le=50)
    online_search: StrictBool = True
    use_llm: StrictBool = True

    @field_validator("project_id")
    @classmethod
    def validate_project_id(cls, value):
        return identifier(value) if value is not None else None


class BuildRequest(DiscoveryRequest):
    project_title: StrictStr = ""
    objective: StrictStr = ""
    activate_direction: StrictBool = False


class SeedBuild(BuildRequest):
    direction_index: StrictInt = Field(0, ge=0, le=3)
    paper_ids: list[StrictStr] | None = None
    auto_ingest_missing: StrictBool = False


class IdeaBuild(BuildRequest):
    auto_ingest_missing: StrictBool = True


@contextmanager
def _discovery_errors():
    with _errors():
        try:
            yield
        except ProjectConflict as exc:
            raise HTTPException(409, str(exc)) from exc


def _state_path():
    return data_path("assistant_state.db")


def _register_history(app, path, history):
    @app.get(path, dependencies=[Depends(_local_browser)])
    def list_reports(response: Response, limit: int = Query(20, ge=1, le=100)) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            return {"items": history.list(state, limit)}

    @app.get(path + "/{snapshot_id}", dependencies=[Depends(_local_browser)])
    def get_report(snapshot_id: str, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            return history.get(state, snapshot_id)


def register_research_discovery_routes(app: FastAPI) -> None:
    local = [Depends(_local_browser)]
    _register_history(app, _API + "/seed-expansions", seed_to_project.HISTORY)
    _register_history(app, _API + "/idea-validations", idea_validator.HISTORY)

    @app.post(_API + "/seed-expand", dependencies=local)
    def seed_expand(body: SeedRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest) as (conn, state):
            return seed_to_project.analyze_seed_paper(conn, state, **body.model_dump())

    @app.post(_API + "/seed-expansions/{expansion_id}/build-project", dependencies=local)
    def build_seed(expansion_id: str, response: Response, body: SeedBuild | None = None) -> dict:
        response.headers.update(_PRIVATE)
        body = body or SeedBuild()
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest_missing) as (conn, state):
            return seed_to_project.create_project_from_expansion(conn, state, expansion_id=expansion_id, **body.model_dump())

    @app.post(_API + "/idea-validate", dependencies=local)
    def idea_validate(body: IdeaRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), databases(current_db_path(), _state_path()) as (conn, state):
            return idea_validator.validate_idea(conn, state, **body.model_dump())

    @app.post(_API + "/idea-validations/{validation_id}/build-project", dependencies=local)
    def build_idea(validation_id: str, response: Response, body: IdeaBuild | None = None) -> dict:
        response.headers.update(_PRIVATE)
        body = body or IdeaBuild()
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest_missing) as (conn, state):
            return idea_validator.promote_idea_to_project(conn, state, validation_id=validation_id, **body.model_dump())
