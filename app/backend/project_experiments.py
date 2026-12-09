"""Project pilot cards drafted from saved, evidence-qualified topic assessments."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.backend.research_projects import ProjectConflict, ProjectStorageError, ProjectStore, identifier
from app.backend.security import require_local_origin
from mcp_server.state import connect_state
from reading import topic_explorer

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1400)]
Id = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{32}$')]
_SCHEMA = """CREATE TABLE IF NOT EXISTS project_experiments (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, exploration_id TEXT NOT NULL,
    state TEXT NOT NULL, revision INTEGER NOT NULL, protocol TEXT NOT NULL,
    evidence TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)"""


class ExperimentProtocol(BaseModel):
    model_config = ConfigDict(extra='forbid')

    question: Text
    hypothesis: Text
    data_and_split: Text
    baseline_and_controls: Text
    primary_metric: Text
    budget: Text
    advance: Text
    stop: Text
    inconclusive: Text
    steps: list[Text] = Field(min_length=2, max_length=5)
    follow_up: Text
    data_version: str = Field(default='', max_length=300)
    code_version: str = Field(default='', max_length=300)
    baseline_command: str = Field(default='', max_length=1200)
    variant_command: str = Field(default='', max_length=1200)
    metric_name: str = Field(default='', max_length=100)
    metric_unit: str = Field(default='', max_length=80)
    repetitions: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)

    def check_confirmation(self):
        required = ('data_version', 'code_version', 'baseline_command', 'variant_command', 'metric_name', 'metric_unit')
        missing = [key for key in required if not getattr(self, key).strip()]
        if self.repetitions is None:
            missing.append('repetitions')
        if missing:
            raise ValueError('请补齐实验卡字段：' + ', '.join(missing))
        decisions = {part.casefold() for part in (self.advance, self.stop, self.inconclusive)}
        if len(decisions) != 3:
            raise ValueError('继续、停止和证据不足的判据必须能够区分')


class CreateExperiment(BaseModel):
    model_config = ConfigDict(extra='forbid')

    request_id: Id
    exploration_id: Id


class SaveExperiment(BaseModel):
    model_config = ConfigDict(extra='forbid')

    revision: int = Field(strict=True, ge=1, le=2**53 - 1)
    state: Literal['draft', 'confirmed']
    protocol: ExperimentProtocol


def _now():
    return datetime.now(timezone.utc).isoformat()


def _read_pilot(exploration_id):
    try:
        with closing(connect_state()) as conn:
            report = topic_explorer.HISTORY.get(conn, exploration_id)
    except LookupError as exc:
        raise KeyError('领域评估记录不存在') from exc

    if not isinstance(report, dict) or report.get('exploration_id') != exploration_id:
        raise ProjectStorageError('领域评估标识与记录不符')
    if report.get('status') != 'pilot' or report.get('analysis') != 'complete' or not report.get('experiment'):
        raise ProjectConflict('这份评估还缺少可转入预实验的同任务证据')

    try:
        first = report['directions'][0]
        selected = set(first['evidence_ids'])
        evidence = [item for item in report['findings'] if item['evidence_id'] in selected]
        matched = {item['evidence_id'] for item in evidence}
        if selected != matched or not any(item['scope'] == 'direct' for item in evidence):
            raise ValueError('第一方向缺少已经核对的同任务证据')
        references = {paper['evidence_id']: paper for paper in report['papers'] if paper['evidence_id'] in selected}
        evidence = [dict(item, paper=references[item['evidence_id']]) for item in evidence]
        protocol = ExperimentProtocol(question=first['question'], hypothesis=first['hypothesis'], **report['experiment'])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise ProjectStorageError('领域评估的预实验或出处无法判读') from exc
    return protocol, evidence


def _view(row):
    card = dict(row)
    try:
        card['protocol'] = ExperimentProtocol.model_validate_json(card['protocol']).model_dump()
        card['evidence'] = json.loads(card['evidence'])
        if not isinstance(card['evidence'], list) or card['state'] not in ('draft', 'confirmed'):
            raise ValueError('实验卡状态或出处损坏')
    except (TypeError, ValueError) as exc:
        raise ProjectStorageError('实验卡记录无法判读') from exc
    return card


class ProjectExperimentStore:
    def __init__(self):
        self.projects = ProjectStore()

    @contextmanager
    def _cards(self, project_id, *, write=False):
        identifier(project_id)
        with self.projects.connection() as conn:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            project = self.projects.read(conn, project_id)
            if write and project['status'] != 'active':
                raise ProjectConflict('请先恢复归档课题，再编辑实验卡')
            if write:
                conn.execute(_SCHEMA)
            yield conn, project

    @staticmethod
    def _record(conn, card_id):
        return conn.execute('SELECT * FROM project_experiments WHERE id=?', (card_id,)).fetchone()

    def list(self, project_id):
        with self._cards(project_id) as (conn, project):
            read_only = project['status'] != 'active'
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='project_experiments'").fetchone() is None:
                return {'cards': [], 'read_only': read_only}
            cards = conn.execute(
                'SELECT * FROM project_experiments WHERE project_id=? ORDER BY created_at DESC, id',
                (project_id,),
            ).fetchall()
            return {'cards': [_view(row) for row in cards], 'read_only': read_only}

    def create(self, project_id, body: CreateExperiment):
        with self._cards(project_id, write=True) as (conn, _):
            previous = self._record(conn, body.request_id)
            if previous is not None:
                if previous['project_id'] != project_id or previous['exploration_id'] != body.exploration_id:
                    raise ProjectConflict('该请求号已绑定另一张实验卡')
                return _view(previous)
            protocol, evidence = _read_pilot(body.exploration_id)
            stamp = _now()
            conn.execute(
                'INSERT INTO project_experiments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (body.request_id, project_id, body.exploration_id, 'draft', 1, protocol.model_dump_json(),
                 json.dumps(evidence, ensure_ascii=False, allow_nan=False), stamp, stamp),
            )
            return _view(self._record(conn, body.request_id))

    def update(self, project_id, card_id, body: SaveExperiment):
        identifier(card_id)
        if body.state == 'confirmed':
            body.protocol.check_confirmation()
        with self._cards(project_id, write=True) as (conn, _):
            record = self._record(conn, card_id)
            if record is None or record['project_id'] != project_id:
                raise KeyError('课题实验卡不存在')
            card = _view(record)
            if card['state'] == body.state and card['protocol'] == body.protocol.model_dump():
                if body.revision in (card['revision'], card['revision'] - 1):
                    return card
            if body.revision != card['revision'] or card['state'] != 'draft':
                raise ProjectConflict('实验卡已有新版本或已确认，请查看当前记录')
            conn.execute(
                'UPDATE project_experiments SET protocol=?, state=?, revision=revision+1, updated_at=? WHERE id=?',
                (body.protocol.model_dump_json(), body.state, _now(), card_id),
            )
            return _view(self._record(conn, card_id))


@contextmanager
def _route_errors():
    try:
        yield
    except ProjectConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except (ProjectStorageError, OSError, sqlite3.Error) as exc:
        raise HTTPException(503, '课题实验卡存储暂不可用') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def register_project_experiment_routes(app):
    from app.backend.project_experiment_runs import register_experiment_run_routes

    register_experiment_run_routes(app)
    prefix = '/api/research-projects/{project_id}/experiments'
    local = [Depends(require_local_origin)]

    @app.get(prefix, dependencies=local)
    def list_experiments(project_id: Id):
        with _route_errors():
            return ProjectExperimentStore().list(project_id)

    @app.post(prefix, dependencies=local, status_code=201)
    def create_experiment(project_id: Id, body: CreateExperiment):
        with _route_errors():
            return ProjectExperimentStore().create(project_id, body)

    @app.patch(prefix + '/{card_id}', dependencies=local)
    def update_experiment(project_id: Id, card_id: Id, body: SaveExperiment):
        with _route_errors():
            return ProjectExperimentStore().update(project_id, card_id, body)
