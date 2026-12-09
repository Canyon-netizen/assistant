"""Save a reviewed selection of local project evidence and render it offline."""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.backend import paper_reading_workbench, paper_studio_api, project_paper_notes
from app.backend.export import export_markdown_artifact
from app.backend.project_experiment_runs import ExperimentRunStore
from app.backend.project_experiments import Id, _now, _route_errors
from app.backend.research_artifacts import availability
from app.backend.research_projects import ProjectConflict, ProjectStore
from app.backend.security import require_local_origin
from workflows.history import validate_run_id

_SCHEMA = """CREATE TABLE IF NOT EXISTS project_evidence_exports (
    project_id TEXT NOT NULL, id TEXT NOT NULL, card_id TEXT NOT NULL,
    card_revision INTEGER NOT NULL, created_at TEXT NOT NULL, digest TEXT NOT NULL,
    manifest TEXT NOT NULL, writing TEXT NOT NULL,
    PRIMARY KEY(project_id, id)
)"""
_REVISION = Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
_DIGEST = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]
_NO_STORE = {'Cache-Control': 'no-store'}
_PPTX_MEDIA = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
_RUN_STATES = {
    'pending': '等待运行', 'running': '运行中', 'interrupted': '运行中断',
    'failed': '运行失败', 'missing': '缺少结构化指标', 'measured': '已测得',
    'unverified': '指标与确认协议不符', 'unavailable': '运行账本不可用', 'dry_run': '仅试运行',
}


class ManuscriptVersion(BaseModel):
    model_config = ConfigDict(extra='forbid')

    id: Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_-]{1,64}$')]
    revision: _REVISION


class ReadingNoteVersion(paper_reading_workbench.PaperSelection):
    kind: Literal['four-part', 'deep-dive']
    version: _REVISION


class EvidenceSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')

    card_id: Id
    card_revision: _REVISION
    run_ids: list[str] = Field(max_length=24)
    manuscript: ManuscriptVersion | None = None
    reading_notes: list[ReadingNoteVersion] = Field(default_factory=list, max_length=24)


class SaveEvidence(BaseModel):
    model_config = ConfigDict(extra='forbid')

    id: Id
    selection: EvidenceSelection
    expected_digest: _DIGEST


class MeetingTemplate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    template_path: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _line(value):
    return ' '.join(''.join(char for char in str(value) if char.isprintable() or char.isspace()).split())


def _snapshot_run(receipt, root):
    fields = ('run_id', 'arm', 'repetition', 'state', 'started_at', 'completed_at', 'created_at')
    run = {name: receipt[name] for name in fields}
    if receipt['state'] == 'measured':
        for name in ('metric', 'conditions', 'conditions_digest', 'execution_environment', 'code_commit'):
            run[name] = receipt[name]
        path = receipt['artifact_path']
        run['artifact_state'] = availability(path, root)['state'] if path else 'unavailable'
    return run


def _paired_measurements(runs):
    measured = [run for run in runs if run['state'] == 'measured']
    if not measured:
        return []
    first = measured[0]
    conditions = first['conditions']
    digest = conditions.get('data_sha256')
    if not isinstance(digest, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', digest):
        return []
    repetitions = {}
    for run in measured:
        if (run['conditions_digest'] != first['conditions_digest'] or run['code_commit'] != first['code_commit']
                or not run['execution_environment'] or run['execution_environment'] != first['execution_environment']
                or any(run['metric'][field] != first['metric'][field] for field in ('name', 'unit'))):
            return []
        arms = repetitions.setdefault(run['repetition'], {})
        if run['arm'] in arms:
            return []
        arms[run['arm']] = run
    return [arms for _, arms in sorted(repetitions.items()) if len(arms) == 2]


def _audit_summary(row):
    audit = paper_studio_api._audit(row['sections'], row['bibtex'])
    return {
        'missing_keys': audit['citations']['missing_keys'],
        'duplicate_keys': audit['citations']['duplicate_keys'],
        'unsupported_claims': len(audit['unsupported_claims']),
        'placeholders': len(audit['placeholders']),
        'numerical_conflicts': len(audit['numerical_consistency']),
    }


def _issues(manifest):
    runs = manifest['runs']
    measured = sum(run['state'] == 'measured' for run in runs)
    paired = len(manifest['comparison']) * 2
    issues = []
    if not measured:
        issues.append({'kind': 'no_measurements'})
    elif not paired:
        issues.append({'kind': 'no_comparable_pair'})
    elif paired < measured:
        issues.append({'kind': 'unpaired_measurements', 'count': measured - paired})
    for run in runs:
        if run['state'] != 'measured':
            issues.append({'kind': 'run', 'source': run['run_id'], 'state': run['state']})
        elif run['artifact_state'] != 'available':
            issues.append({'kind': 'artifact', 'source': run['run_id']})
    manuscript = manifest['manuscript']
    if manuscript:
        audit = manuscript['audit']
        for kind in ('missing_keys', 'duplicate_keys'):
            issues.extend({'kind': kind, 'source': key} for key in audit[kind])
        for kind in ('unsupported_claims', 'placeholders', 'numerical_conflicts'):
            if audit[kind]:
                issues.append({'kind': kind, 'count': audit[kind]})
    for note in manifest.get('reading_notes', ()):
        if note['state'] != 'verified':
            issues.append({'kind': 'note_' + note['state'],
                           'source': f"{note['paper_id']} · {note['kind']} · v{note['version']}"})
    return issues


_ISSUE_LABELS = {
    'no_measurements': '缺少所选已验证测量', 'no_comparable_pair': '未建立同条件基线与变体配对',
    'unpaired_measurements': '未纳入图表的未配对测量',
    'artifact': '运行附件在保存时不可用', 'missing_keys': '手稿引用未定义', 'duplicate_keys': '手稿引用键重复',
    'unsupported_claims': '手稿论断缺少出处', 'placeholders': '手稿仍有占位符',
    'numerical_conflicts': '手稿数值有冲突',
    'note_missing': '精读笔记版本已无法读取', 'note_unlinked': '精读笔记尚未关联原文',
    'note_stale': '精读笔记原文待重新核验',
}


def _report(manifest):
    project, card = manifest['project'], manifest['experiment']
    sources = [
        f"课题 {_line(project['title'])} · {project['id']} · v{project['revision']}",
        f"实验卡 {card['id']} · v{card['revision']}",
        f"实验卡版本日期 · {card['updated_at']}",
        f"研究问题 · {_line(card['question'])}",
    ]
    manuscript = manifest['manuscript']
    if manuscript:
        sources.append(f"手稿 {_line(manuscript['title'])} · {manuscript['id']} · v{manuscript['revision']}")
        sources.append(f"手稿版本日期 · {manuscript['updated_at']}")
    for note in manifest.get('reading_notes', ()):
        if note['state'] == 'missing':
            continue
        kind = '四段精读' if note['kind'] == 'four-part' else '深入精读'
        sources.append(f"{kind}笔记 · {_line(note['paper_id'])} · v{note['version']} · {note['created_at']}")
        sources.append(f"笔记节选 · {_line(note['excerpt'])}")
        if note['state'] == 'verified':
            ref = note['source']
            basis = {'pdf': 'PDF 原文', 'indexed': '索引原文', 'abstract': '原始摘要'}[ref['kind']]
            position = ref.get('page') or ref.get('section')
            if position:
                basis += f" · {_line(position)}"
            sources.append(f"{basis} SHA-256 · {ref['sha256']}")
    for run in manifest['runs']:
        arm = '基线' if run['arm'] == 'baseline' else '变体'
        sources.append(f"{arm}第 {run['repetition']} 轮 · {run['run_id']} · {_RUN_STATES[run['state']]}")
        if run['completed_at'] or run['started_at']:
            sources.append(f"运行日期 · {run['completed_at'] or run['started_at']}")
        else:
            sources.append(f"关联日期 · {run['created_at']}")
        if run['state'] == 'measured':
            metric, conditions = run['metric'], run['conditions']
            sources.append(f"{_line(metric['name'])} = {metric['value']} {_line(metric['unit'])} · "
                           f"{_line(conditions['dataset'])} / {_line(conditions['split'])}")
            sources.append(f"代码 · {_line(run['code_commit'])}")
            sources.append(f"数据 SHA-256 · {_line(conditions.get('data_sha256') or '未记录')}")
    issues = []
    for issue in manifest['issues']:
        kind = issue['kind']
        label = _RUN_STATES[issue['state']] if kind == 'run' else _ISSUE_LABELS[kind]
        detail = issue.get('source', issue.get('count'))
        issues.append(f"{label} · {_line(detail)}" if detail is not None else label)
    return sources, issues


def _snapshot_reading_notes(conn, project_id, selections):
    result = []
    for paper_id, kind, version in sorted({(note.paper_id, note.kind, note.version) for note in selections}):
        reference = {'paper_id': paper_id, 'kind': kind, 'version': version}
        try:
            note = project_paper_notes.get_version(project_id, paper_id, kind, version, connection=conn)
        except KeyError:
            result.append({**reference, 'state': 'missing'})
            continue
        source = note['source']
        state = 'unlinked'
        if source is not None:
            try:
                paper_reading_workbench.confirm_saved_project_note_source(paper_id, source)
            except HTTPException as exc:
                if exc.status_code != 412:
                    raise
                state = 'stale'
            else:
                state = 'verified'
        fields = note.get('content_json', {})
        excerpt = next((value for value in fields.values() if isinstance(value, str) and value.strip()), note['content'])
        result.append({**reference, 'state': state, 'source': source,
                       'created_at': note['created_at'], 'content': note['content'], 'excerpt': _line(excerpt)[:240]})
    return result


class EvidenceExportStore:
    def __init__(self):
        self.projects = ProjectStore()
        self.runs = ExperimentRunStore()

    @staticmethod
    def _lookup(conn, project_id, export_id):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='project_evidence_exports'").fetchone() is None:
            return None
        return conn.execute(
            'SELECT * FROM project_evidence_exports WHERE project_id=? AND id=?', (project_id, export_id),
        ).fetchone()

    def _resolve(self, conn, project, selection):
        run_ids = tuple(sorted({validate_run_id(run_id) for run_id in selection.run_ids}))
        card, receipts = self.runs.capture(conn, project['id'], selection.card_id, selection.card_revision, run_ids)
        row = None
        manuscript = None
        if version := selection.manuscript:
            row = paper_studio_api.project_manuscript(project['id'], version.id, version.revision)
            manuscript = {field: row[field] for field in ('id', 'title', 'revision', 'updated_at')}
            manuscript['audit'] = _audit_summary(row)
        manifest = {
            'schema_version': 1,
            'project': {field: project[field] for field in ('id', 'title', 'revision')},
            'experiment': {field: card[field] for field in ('id', 'revision', 'updated_at')},
            'runs': [_snapshot_run(receipt, self.runs.history.root) for receipt in receipts],
            'manuscript': manuscript,
        }
        manifest['experiment']['question'] = card['protocol']['question']
        manifest['comparison'] = [
            {arm: run['run_id'] for arm, run in pair.items()} for pair in _paired_measurements(manifest['runs'])
        ]
        # Keep the manifest digest stable for selections saved before note support.
        if selection.reading_notes:
            manifest['reading_notes'] = _snapshot_reading_notes(conn, project['id'], selection.reading_notes)
        manifest['issues'] = _issues(manifest)
        writing = {}
        if row is not None:
            sources, issues = _report(manifest)
            writing = paper_studio_api._export(row, 'safe', evidence=tuple(sources + issues))
        digest = hashlib.sha256(_json({'manifest': manifest, 'writing': writing}).encode()).hexdigest()
        return manifest, writing, digest

    def preview(self, project_id, selection):
        with self.projects.connection() as conn:
            conn.execute('BEGIN')
            project = self.projects.read(conn, project_id)
            manifest, _, digest = self._resolve(conn, project, selection)
        return {'manifest': manifest, 'digest': digest}

    def save(self, project_id, body):
        with self.projects.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            project = self.projects.read(conn, project_id)
            existing = self._lookup(conn, project_id, body.id)
            if existing is not None:
                if existing['digest'] != body.expected_digest:
                    raise ProjectConflict('该导出编号已用于另一份证据')
                return self._saved(existing)
            if project['status'] != 'active':
                raise ProjectConflict('请先恢复已归档的课题，再保存导出')
            manifest, writing, digest = self._resolve(conn, project, body.selection)
            if digest != body.expected_digest:
                raise ProjectConflict('证据或手稿在预览后已改变，请重新预览')
            conn.execute(_SCHEMA)
            conn.execute(
                'INSERT INTO project_evidence_exports VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (project_id, body.id, body.selection.card_id, body.selection.card_revision,
                 _now(), digest, _json(manifest), _json(writing)),
            )
            return self._saved(self._lookup(conn, project_id, body.id))

    @staticmethod
    def _saved(row):
        return {field: row[field] for field in ('id', 'card_id', 'card_revision', 'created_at', 'digest')}

    def list(self, project_id):
        with self.projects.connection() as conn:
            conn.execute('BEGIN')
            project = self.projects.read(conn, project_id)
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='project_evidence_exports'").fetchone()
            records = conn.execute(
                'SELECT id,card_id,card_revision,created_at,digest FROM project_evidence_exports '
                'WHERE project_id=? ORDER BY created_at DESC,id', (project_id,),
            ).fetchall() if table is not None else []
        return {'exports': [self._saved(row) for row in records], 'read_only': project['status'] != 'active'}

    def read(self, project_id, export_id):
        with self.projects.connection() as conn:
            conn.execute('BEGIN')
            self.projects.read(conn, project_id)
            row = self._lookup(conn, project_id, export_id)
            if row is None:
                raise KeyError('课题证据导出不存在')
            return self._saved(row), json.loads(row['manifest']), json.loads(row['writing'])


def _add_comparison_chart(deck, manifest, slide_layout):
    if not manifest['comparison']:
        return
    runs = {run['run_id']: run for run in manifest['runs']}
    pairs = [{arm: runs[run_id] for arm, run_id in pair.items()} for pair in manifest['comparison']]

    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_DATA_LABEL_POSITION, XL_LEGEND_POSITION
    slide = deck.slides.add_slide(slide_layout)
    title = slide.shapes.title
    for placeholder in list(slide.placeholders):
        if title is None or placeholder.shape_id != title.shape_id:
            placeholder._element.getparent().remove(placeholder._element)
    if title is None:
        title = slide.shapes.add_textbox(deck.slide_width // 12, deck.slide_height // 20,
                                         deck.slide_width * 5 // 6, deck.slide_height // 8)
    metric = pairs[0]['baseline']['metric']
    title.text = f"{_line(metric['name'])} ({_line(metric['unit'])})"
    chart_data = CategoryChartData()
    chart_data.categories = [str(pair['baseline']['repetition']) for pair in pairs]
    for arm, name in (('baseline', 'Baseline'), ('variant', 'Variant')):
        chart_data.add_series(name, [pair[arm]['metric']['value'] for pair in pairs])
    chart = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, deck.slide_width // 15, deck.slide_height * 3 // 14,
        deck.slide_width * 13 // 15, deck.slide_height * 7 // 10, chart_data,
    ).chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    plot = chart.plots[0]
    plot.has_data_labels = True
    plot.data_labels.position = XL_DATA_LABEL_POSITION.OUTSIDE_END
    plot.data_labels.number_format = 'General'


def _deck_bytes(deck):
    output = io.BytesIO()
    deck.save(output)
    return output.getvalue()


def _meeting_deck(rendered, manifest):
    if not manifest['comparison']:
        return rendered
    from pptx import Presentation

    deck = Presentation(io.BytesIO(rendered))
    _add_comparison_chart(deck, manifest, deck.slide_layouts[5])
    return _deck_bytes(deck)


def _stamp(saved):
    return f"证据 {saved['id']} · {saved['created_at']} · SHA-256 {saved['digest']}"


def _meeting_from_template(path, saved, manifest):
    from reading import meeting_pptx_layout as layout

    try:
        source = layout.local_file(path, {'.pptx'}, layout.MAX_PPTX)
        deck = layout.open_pptx(source)
    except FileNotFoundError as exc:
        raise KeyError('所选 PPTX 模板不存在') from exc

    _, _, content_layout = layout.infer_layouts(deck)
    sources, issues = _report(manifest)
    stamp = _stamp(saved)
    slides = []
    for title, lines in (
        ('来源与测量', sources), ('待核查项', issues), ('导出记录', [stamp]),
    ):
        for start in range(0, len(lines), 4):
            slides.append({
                'title': title if start == 0 else f'{title}（{start // 4 + 1}）',
                'layout': 'title_bullets', 'section': 'progress',
                'bullets': lines[start:start + 4], 'speaker_notes': stamp,
            })

    layout.render(deck, {
        'cover': {'title': _line(manifest['project']['title']) + ' · 课题证据',
                  'date_str': saved['created_at'][:10]},
        'slides': slides,
    })
    _add_comparison_chart(deck, manifest, content_layout)
    return _deck_bytes(deck)


def _render(kind, saved, manifest, writing):
    sources, issues = _report(manifest)
    stamp = _stamp(saved)
    body = '## 来源与测量\n\n' + '\n'.join('- ' + line for line in sources)
    if issues:
        body += '\n\n## 待核查项\n\n' + '\n'.join('- ' + line for line in issues)
    body += '\n\n## 导出记录\n\n' + stamp + '\n'
    title = _line(manifest['project']['title']) + ' · 课题证据'
    if kind == 'writing':
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as out:
            main_tex = writing.get('main_tex')
            if main_tex is None:
                main_tex, _, _ = export_markdown_artifact(title, body, 'tex', meta_line=saved['created_at'])
            # Preserve the first-line compiler hint used by Paper Studio.
            main_tex = main_tex.replace('\\begin{document}', f'% {stamp}\n\\begin{{document}}', 1)
            out.writestr('main.tex', main_tex)
            out.writestr('references.bib', writing.get('references_bib', ''))
            out.writestr('evidence.json', _json({**saved, 'manifest': manifest}) + '\n')
            evidence_md, _, _ = export_markdown_artifact(title, body, 'md')
            out.writestr('evidence.md', evidence_md)
        return archive.getvalue(), '.zip', 'application/zip'
    if kind == 'meeting':
        rendered, ext, media = export_markdown_artifact(title, body, 'pptx', meta_line=saved['created_at'])
        return _meeting_deck(rendered, manifest), ext, media
    return export_markdown_artifact(title, body, 'md')


def register_project_evidence_export_routes(app):
    prefix = '/api/research-projects/{project_id}/evidence-exports'
    local = [Depends(require_local_origin)]

    @app.get(prefix, dependencies=local)
    def list_exports(project_id: Id, response: Response):
        response.headers.update(_NO_STORE)
        with _route_errors():
            return EvidenceExportStore().list(project_id)

    @app.post(prefix + '/preview', dependencies=local)
    def preview_export(project_id: Id, body: EvidenceSelection, response: Response):
        response.headers.update(_NO_STORE)
        with _route_errors():
            return EvidenceExportStore().preview(project_id, body)

    @app.post(prefix, dependencies=local, status_code=201)
    def save_export(project_id: Id, body: SaveEvidence, response: Response):
        response.headers.update(_NO_STORE)
        with _route_errors():
            return EvidenceExportStore().save(project_id, body)

    @app.post(prefix + '/{export_id}/meeting-template', dependencies=local)
    def download_template_meeting(project_id: Id, export_id: Id, body: MeetingTemplate):
        with _route_errors():
            saved, manifest, _ = EvidenceExportStore().read(project_id, export_id)
            content = _meeting_from_template(body.template_path, saved, manifest)
        return Response(content, media_type=_PPTX_MEDIA, headers={
            **_NO_STORE, 'Content-Disposition': f'attachment; filename="evidence-{export_id}-meeting.pptx"',
        })

    @app.get(prefix + '/{export_id}/{kind}', dependencies=local)
    def download_export(project_id: Id, export_id: Id, kind: Literal['meeting', 'writing', 'progress']):
        with _route_errors():
            content, ext, media = _render(kind, *EvidenceExportStore().read(project_id, export_id))
        return Response(content, media_type=media, headers={
            **_NO_STORE, 'Content-Disposition': f'attachment; filename="evidence-{export_id}{ext}"',
        })
