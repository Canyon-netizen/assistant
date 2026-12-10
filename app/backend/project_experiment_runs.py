"""Link a confirmed experiment version to real workflow runs and measured values."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.backend.project_experiments import (
    EXPERIMENT_DEPENDENCIES, EXPERIMENT_PATH, Id, ProjectExperimentStore, _now, _route_errors,
)
from app.backend.research_plans import PlanStore
from app.backend.research_projects import ProjectConflict
from core.reproduction_metrics import validate_document
from workflows.history import RunHistory, validate_run_id

_SCHEMA = """CREATE TABLE IF NOT EXISTS project_experiment_runs (
    run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, card_id TEXT NOT NULL,
    revision INTEGER NOT NULL, arm TEXT NOT NULL, repetition INTEGER NOT NULL,
    created_at TEXT NOT NULL
)"""


class LinkExperimentRun(BaseModel):
    model_config = ConfigDict(extra='forbid')

    run_id: str = Field(min_length=1, max_length=160)
    revision: int = Field(strict=True, ge=1, le=2**53 - 1)
    arm: Literal['baseline', 'variant']
    repetition: int = Field(strict=True, ge=1, le=2**31 - 1)


def _recorded_value(step, role):
    values = step.get('values') or {}
    record = values.get(role) if isinstance(values, dict) else None
    if not isinstance(record, dict) or record.get('state') not in ('recorded', 'partial'):
        return {}
    value = record.get('value')
    return value if isinstance(value, dict) else {}


def _receipt(binding, card, workflow):
    result = dict(binding, state='unavailable', workflow_status=None, started_at=None, completed_at=None)
    if workflow is None:
        return result
    status = workflow['status']
    result.update(workflow_status=status, started_at=workflow.get('started_at'))
    if workflow.get('ended_ts') is not None:
        result['completed_at'] = datetime.fromtimestamp(workflow['ended_ts'], timezone.utc).isoformat()
    if status in ('pending', 'running'):
        return dict(result, state=status)
    if status == 'interrupted' or workflow.get('stop_requested'):
        return dict(result, state='interrupted')
    if status == 'failed':
        return dict(result, state='failed')
    step = next((item for item in workflow['steps'] if item.get('id') == 'run_repro'), None)
    if step is None:
        return dict(result, state='missing')

    output = _recorded_value(step, 'output')
    capture = output.get('metrics_capture')
    if output.get('dry_run') is True:
        return dict(result, state='dry_run')
    if step['status'] == 'failed' or output.get('failed') or output.get('error'):
        return dict(result, state='failed')
    if not isinstance(capture, dict) or capture.get('state') != 'captured':
        return dict(result, state='missing')
    try:
        document = validate_document(capture.get('data'))
    except ValueError:
        return dict(result, state='missing')

    protocol = card['protocol']
    metric = next((item for item in document['metrics'] if item['name'] == protocol['metric_name']), None)
    if metric is None:
        return dict(result, state='missing')
    conditions = document['conditions']
    conditions_digest = hashlib.sha256(
        json.dumps(conditions, sort_keys=True, ensure_ascii=False, allow_nan=False).encode(),
    ).hexdigest()
    command = protocol[binding['arm'] + '_command']
    request = _recorded_value(step, 'inputs').get('params')
    producer = capture.get('producer')
    repository = output.get('repository')
    environment = output.get('execution_environment')
    expected_commit = protocol['code_version'].strip().lower()
    verified = (
        metric['unit'] == protocol['metric_unit'].strip() and conditions['dataset'] == protocol['data_version'].strip()
        and isinstance(request, dict) and request.get('run_command') == command
        and isinstance(producer, dict) and producer.get('returncode') == 0
        and isinstance(repository, dict) and repository.get('state') == 'bound'
        and isinstance(repository.get('commit'), str) and repository['commit'].lower() == expected_commit
    )
    check = next((item for item in workflow['steps'] if item.get('id') == 'metrics_check'), {})
    result.update(
        state='measured' if verified else 'unverified',
        metric={field: metric[field] for field in ('name', 'unit', 'value')},
        conditions={field: conditions[field] for field in ('dataset', 'split', 'data_sha256') if field in conditions},
        conditions_digest=conditions_digest,
        execution_environment=environment.get('mode') if isinstance(environment, dict) else None,
        code_commit=repository.get('commit') if isinstance(repository, dict) else None,
        artifact_path=check.get('output_path'),
    )
    return result


class ExperimentRunStore:
    def __init__(self):
        self.cards = ProjectExperimentStore()
        self.history = RunHistory(read_only=True)

    def _confirmed_card(self, conn, project_id, plan_id, exploration_id):
        card = self.cards._card(conn, project_id, plan_id, exploration_id)
        if card is None or card['state'] != 'confirmed':
            raise ProjectConflict('请确认实验卡再关联运行回执')
        return card

    @staticmethod
    def _bindings(conn, card, run_ids=None):
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='project_experiment_runs'").fetchone()
        if table is None or run_ids == ():
            return []
        scope = (card['project_id'], card['id'])
        condition = 'project_id=? AND card_id=?'
        if run_ids is not None:
            placeholders = ','.join('?' for _ in run_ids)
            condition += f' AND run_id IN ({placeholders})'
            scope += run_ids
        return conn.execute(
            f'SELECT * FROM project_experiment_runs WHERE {condition} ORDER BY created_at DESC, run_id', scope,
        ).fetchall()

    def _receipts(self, card, rows):
        runs = []
        for row in rows:
            if row['revision'] != card['revision']:
                raise ProjectConflict('运行回执与确认的实验卡版本不同')
            try:
                workflow = self.history.get(row['run_id'])
            except (KeyError, sqlite3.Error, OSError):
                workflow = None
            runs.append(_receipt(row, card, workflow))
        return runs

    def list(self, project_id, plan_id):
        with self.cards._cards(project_id, plan_id) as (conn, project, exploration_id):
            card = self._confirmed_card(conn, project_id, plan_id, exploration_id)
            rows = self._bindings(conn, card)
        return {'runs': self._receipts(card, rows), 'read_only': project['status'] != 'active'}

    def capture(self, conn, project_id, plan_id, revision, run_ids):
        exploration_id = PlanStore.approved_pilot_exploration(conn, project_id, plan_id)
        card = self._confirmed_card(conn, project_id, plan_id, exploration_id)
        if revision != card['revision']:
            raise ProjectConflict('实验卡版本已改变，请重新选择证据')
        rows = self._bindings(conn, card, run_ids)
        if len(rows) != len(run_ids):
            raise KeyError('所选运行回执不属于该课题实验卡')
        return card, self._receipts(card, rows)

    def link(self, project_id, plan_id, body: LinkExperimentRun):
        run_id = validate_run_id(body.run_id)
        with self.cards._cards(project_id, plan_id, write=True) as (conn, _, exploration_id):
            card = self._confirmed_card(conn, project_id, plan_id, exploration_id)
            if card['revision'] != body.revision:
                raise ProjectConflict('运行回执须对应当前已确认的实验卡版本')
            if body.repetition > card['protocol']['repetitions']:
                raise ValueError('重复轮次须在已确认的重复次数内')
            conn.execute(_SCHEMA)
            row = conn.execute('SELECT * FROM project_experiment_runs WHERE run_id=?', (run_id,)).fetchone()
            scope = dict(project_id=project_id, card_id=plan_id, revision=body.revision,
                         arm=body.arm, repetition=body.repetition)
            if row is not None:
                if any(row[key] != value for key, value in scope.items()):
                    raise ProjectConflict('该运行 ID 已经关联其他实验位置')
                return dict(row)
            if not self.history.path.is_file():
                raise KeyError('找不到该工作流运行回执')
            try:
                workflow = self.history.get(run_id)
            except KeyError as exc:
                raise KeyError('找不到该工作流运行回执') from exc
            if workflow['name'] != 'repro_bench':
                raise ValueError('请选择已有复现实验工作流的运行 ID')
            binding = dict(run_id=run_id, **scope, created_at=_now())
            conn.execute(
                'INSERT INTO project_experiment_runs VALUES (:run_id,:project_id,:card_id,:revision,:arm,:repetition,:created_at)',
                binding,
            )
            return binding


def register_experiment_run_routes(app):
    path = EXPERIMENT_PATH + '/runs'

    @app.get(path, dependencies=EXPERIMENT_DEPENDENCIES)
    def list_experiment_runs(project_id: Id, plan_id: Id):
        with _route_errors():
            return ExperimentRunStore().list(project_id, plan_id)

    @app.post(path, dependencies=EXPERIMENT_DEPENDENCIES, status_code=201)
    def link_experiment_run(project_id: Id, plan_id: Id, body: LinkExperimentRun):
        with _route_errors():
            return ExperimentRunStore().link(project_id, plan_id, body)
