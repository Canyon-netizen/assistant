"""Paper-scoped sources, versioned notes and claim review for the Nexus workbench."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.backend import library, paper_pdf, project_paper_notes, project_paper_sessions, reading_citations
from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectConflict, ProjectStorageError
from app.backend.security import require_local_origin
from core.paper_ids import normalize_paper_id
from core.paths import data_path
from mcp_server.state import add_note, connect_state
from reading import four_part


class PaperSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    paper_id: str = Field(min_length=1, max_length=300)


class ScopedPaperSelection(PaperSelection):
    project_id: str | None = Field(default=None, max_length=64)


class NoteContent(PaperSelection):
    kind: Literal['four-part', 'deep-dive']
    content: str = Field(min_length=1, max_length=12000)


class NoteWrite(NoteContent):
    base_created_at: str | None = Field(max_length=100)


class IndexedSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['indexed']
    section: str | None = Field(default=None, max_length=300)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class ProjectReadingSelection(PaperSelection):
    project_id: str = Field(min_length=1, max_length=64)
    source: IndexedSource | None = None


class AbstractSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['abstract']
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class PdfSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['pdf']
    page: int = Field(strict=True, ge=1, le=paper_pdf.MAX_PAGES)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


ProjectNoteSource = Annotated[IndexedSource | AbstractSource | PdfSource, Field(discriminator='kind')]
_NOTE_SOURCE = TypeAdapter(ProjectNoteSource)


class ProjectNoteWrite(NoteContent):
    project_id: str = Field(min_length=1, max_length=64)
    base_version: int | None = Field(strict=True, ge=1, le=2**53-1)
    source: ProjectNoteSource | None = None


class ClaimCheck(ScopedPaperSelection):
    claim: str = Field(min_length=1, max_length=2000)
    quotation: str = Field(min_length=8, max_length=800)
    section: str | None = Field(default=None, max_length=300)
    page: int | None = Field(default=None, ge=1, le=paper_pdf.MAX_PAGES)
    review_support: bool = False


@contextmanager
def _project_errors():
    try:
        yield
    except ProjectConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except (sqlite3.Error, ProjectStorageError, OSError) as exc:
        raise HTTPException(503, 'Project reading storage is unavailable') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _require_project_paper(project_id, paper_id, *, write=False):
    shelf = PaperShelfStore()
    with _project_errors(), shelf.connection() as conn:
        conn.execute('BEGIN')
        shelf.reading_member(conn, project_id, paper_id, write=write)


def _paper(paper_id: str, *, exact=False) -> dict:
    candidates = (paper_id,)
    if not exact:
        try:
            key = normalize_paper_id(paper_id)
        except ValueError as exc:
            raise HTTPException(422, 'Invalid paper ID') from exc
        candidates = (paper_id, key, 'arxiv:' + key)
    database = Path(library.db_path()).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(database, uri=True, timeout=2)) as connection:
            connection.row_factory = sqlite3.Row
            for candidate in dict.fromkeys(candidates):
                row = connection.execute('SELECT * FROM papers WHERE id=?', (candidate,)).fetchone()
                if row is not None:
                    return dict(row)
    except sqlite3.Error as exc:
        raise HTTPException(503, 'Paper library is unavailable') from exc
    raise HTTPException(404, 'Paper not found')


def _reading_paper(paper_id, project_id):
    if project_id is None:
        return _paper(paper_id)
    _require_project_paper(project_id, paper_id)
    return _paper(paper_id, exact=True)


def _text_hash(text):
    return sha256(text.encode('utf-8')).hexdigest()


def get_fulltext(
    paper_id: str,
    section: Annotated[str | None, Query(max_length=300)] = None,
    project_id: Annotated[str | None, Query(max_length=64)] = None,
    exact_section: bool = False,
) -> dict:
    """Return browser-safe indexed text and its available sections."""
    if project_id is None:
        return _indexed_view(_paper(paper_id), section, exact_section=exact_section)
    _require_project_paper(project_id, paper_id)
    try:
        paper = _paper(paper_id, exact=True)
    except HTTPException as exc:
        if exc.status_code not in (404, 503):
            raise
        reason = 'paper_missing' if exc.status_code == 404 else 'library_unavailable'
        return dict(library.public_fulltext(None, paper_id), reason=reason)
    return _indexed_view(paper, section, include_refs=True, exact_section=exact_section)


def _indexed_view(paper, section, *, include_refs=False, exact_section=False):
    options = {"exact_section": True} if exact_section else {}
    result = library.public_fulltext(library.get_fulltext(paper['id'], section, **options), paper['id'])
    if include_refs:
        abstract = (paper.get('abstract') or '').strip()
        result['abstract'] = abstract
        if abstract:
            result['abstract_ref'] = {'kind': 'abstract', 'sha256': _text_hash(abstract)}
        if result['text'] and not result.get('section_missing'):
            result['text_ref'] = {'kind': 'indexed', 'section': (section or '').strip() or None,
                                  'sha256': _text_hash(result['text'])}
    return result


def get_pdf_page(
    paper_id: str,
    page: Annotated[int, Query(ge=1, le=paper_pdf.MAX_PAGES)] = 1,
    project_id: Annotated[str | None, Query(max_length=64)] = None,
) -> dict:
    """Return a bounded page excerpt from a verified local or cached PDF."""
    return _pdf_page(_reading_paper(paper_id, project_id), page)


def _pdf_page(paper, page):
    data, identity = paper_pdf.resolve_pdf(paper, allow_fetch=False)
    if data is None:
        return {'status': 'unavailable', 'reason': identity['reason']}
    try:
        import pymupdf

        with pymupdf.open(stream=data, filetype='pdf') as document:
            pages = min(len(document), paper_pdf.MAX_PAGES)
            if page > pages:
                raise HTTPException(404, 'PDF page not found')
            text = document[page - 1].get_text()
            return {'status': 'ok', 'page': page, 'pages': pages, 'total_pages': len(document),
                    'source_sha256': identity['sha256'], 'text': text[:paper_pdf.MAX_TEXT],
                    'truncated': len(text) > paper_pdf.MAX_TEXT}
    except (ImportError, RuntimeError, OSError):
        return {'status': 'unavailable', 'reason': 'pdf_load_unavailable'}


def _note_content(body):
    content = body.content.strip()
    if not content:
        raise HTTPException(422, 'Note text is required')
    if body.kind == 'four-part':
        try:
            fields = json.loads(content)
        except ValueError as exc:
            raise HTTPException(422, 'Invalid structured note') from exc
        if not isinstance(fields, dict) or any(not isinstance(fields.get(field), str) for field in four_part.REQUIRED):
            raise HTTPException(422, 'Structured note fields must be text')
    return content


def save_note(body: NoteWrite) -> dict:
    """Append a note only if the version that the editor read is current."""
    paper = _paper(body.paper_id)
    key = normalize_paper_id(paper['id'])
    content = _note_content(body)
    created_at = datetime.now(timezone.utc).isoformat()
    try:
        with closing(connect_state()) as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute(
                'SELECT created_at FROM paper_notes WHERE paper_id=? AND kind=? ORDER BY id DESC LIMIT 1',
                (key, body.kind),
            ).fetchone()
            if (row[0] if row else None) != body.base_created_at:
                raise HTTPException(409, 'Note changed. Reload before saving another version.')
            add_note(connection, key, body.kind, content, {'source': 'nexus-workbench'}, created_at)
    except sqlite3.Error as exc:
        raise HTTPException(503, 'Note storage is unavailable') from exc
    return {'status': 'ok', 'paper_id': key, 'kind': body.kind, 'created_at': created_at}


def reserve_project_session(body: ProjectReadingSelection):
    section = None
    if body.source is not None:
        section = (body.source.section or "").strip()
        if not section:
            raise HTTPException(422, "Choose an indexed section")
        paper = _reading_paper(body.paper_id, body.project_id)
        current = _indexed_view(paper, section, include_refs=True, exact_section=True)
        if current.get("text_ref") != body.source.model_dump():
            return JSONResponse(status_code=409, content={
                "code": "reading-section-changed",
                "message": "The selected section changed. Reopen it before starting a session.",
            })
    with _project_errors():
        return project_paper_sessions.reserve(body.project_id, body.paper_id, section=section)


def read_project_notes(project_id: str, paper_id: str) -> dict:
    with _project_errors():
        return project_paper_notes.get_notes(project_id, paper_id)


def read_project_note_version(
    project_id: str, paper_id: str, kind: Literal['four-part', 'deep-dive'],
    version: Annotated[int, Query(ge=1, le=2**53-1)],
) -> dict:
    with _project_errors():
        return project_paper_notes.get_version(project_id, paper_id, kind, version)


def _confirmed_source(paper_id, source):
    if source is None:
        return None
    try:
        paper = _paper(paper_id, exact=True)
        if source.kind == 'pdf':
            page = _pdf_page(paper, source.page)
            current = ({'kind': 'pdf', 'page': source.page, 'sha256': page['source_sha256']}
                       if page.get('text', '').strip() else None)
        elif source.kind == 'abstract':
            abstract = (paper.get('abstract') or '').strip()
            current = {'kind': 'abstract', 'sha256': _text_hash(abstract)} if abstract else None
        else:
            full = _indexed_view(paper, source.section, include_refs=True)
            current = full.get('text_ref')
    except HTTPException as exc:
        if exc.status_code not in (404, 503):
            raise
        current = None
    if current != source.model_dump():
        raise HTTPException(412, 'Saved source cannot be verified. Reopen or remove the source.')
    return current


def confirm_saved_project_note_source(paper_id, source):
    return _confirmed_source(paper_id, _NOTE_SOURCE.validate_python(source))


def save_project_note(body: ProjectNoteWrite) -> dict:
    _require_project_paper(body.project_id, body.paper_id, write=True)
    content = _note_content(body)
    source = _confirmed_source(body.paper_id, body.source)
    with _project_errors():
        return project_paper_notes.save_note(
            body.project_id, body.paper_id, body.kind, content, body.base_version, source,
        )


def _configured_model():
    from app.backend.chat import build_llm_client
    from app.backend.config import config

    target = f'{config.llm.provider} {config.llm.llm_model} {config.llm.llm_base_url}'.casefold()
    beijing_hour = datetime.now(timezone(timedelta(hours=8))).hour
    if 20 <= beijing_hour < 23 and 'minimax' in target:
        raise HTTPException(409, 'MiniMax is paused from 20:00 to 23:00 Beijing time')
    client, _ = build_llm_client()
    if client is None:
        raise HTTPException(503, 'Configure a model to run this action')
    return client


def generate_note(body: ScopedPaperSelection) -> dict:
    """Draft a structured note from the indexed paper or its abstract."""
    from reading.llm import Caller

    paper = _reading_paper(body.paper_id, body.project_id)
    full = _indexed_view(paper, None, include_refs=body.project_id is not None)
    text = full['text'] or (paper.get('abstract') or '').strip()
    if not text:
        raise HTTPException(422, 'Paper has no full text or abstract')
    caller = Caller(_configured_model(), data_path('assistant_state.db'), uuid4().hex,
                    budget_tokens=36000, actor='nexus-paper-reading')
    try:
        fields = four_part.make(caller, paper, text)
    except Exception as exc:
        raise HTTPException(502, 'Unable to generate a complete reading note') from exc
    result = {'status': 'ok', 'content': fields, 'source': 'fulltext' if full['text'] else 'abstract'}
    if body.project_id is not None:
        result['source_ref'] = full.get('text_ref' if full['text'] else 'abstract_ref')
    return result


def check_claim(body: ClaimCheck) -> dict:
    """Locate the quotation in the selected source and optionally review its support."""
    from agents import SourceClaimReviewer

    if body.page is not None and body.section:
        raise HTTPException(422, 'Choose either a PDF page or a full-text section')
    if not body.claim.strip() or len(body.quotation.strip()) < 8:
        raise HTTPException(422, 'Enter a claim and at least eight characters of quoted evidence')
    if body.page is None:
        source = get_fulltext(body.paper_id, body.section, body.project_id)
    else:
        source = get_pdf_page(body.paper_id, body.page, body.project_id)
    text = source.get('text', '')
    result = {'status': 'ok', 'location': 'not_found', 'verdict': 'unknown',
              'paper_id': body.paper_id, 'page': body.page, 'section': body.section,
              'truncated': bool(source.get('truncated'))}
    if not text or source.get('section_missing'):
        return dict(result, location='unavailable')
    quotation = body.quotation.strip()
    offset = text.find(quotation)
    if offset < 0:
        return result
    if text.find(quotation, offset + 1) >= 0:
        return dict(result, location='ambiguous')
    result.update(location='located', quotation=quotation, offset=offset)
    if body.review_support:
        markers = reading_citations.markers(body.claim)
        citation_numbers = {number for marker in markers for number in marker['numbers']}
        if any(marker['reason'] for marker in markers) or len(citation_numbers) > 1:
            return dict(result, reason='Select a claim citing a single source')
        number = next(iter(citation_numbers), 1)
        claim = {'id': 1, 'text': body.claim, 'citations': [number],
                 'citation_spans': reading_citations.spans_for(markers, number), 'reason': ''}
        start = max(0, offset - 400)
        end = offset + len(quotation) + 400
        evidence = {number: {'paper_id': body.paper_id, 'snippet': text[start:end], 'section': body.section}}
        review = SourceClaimReviewer().review([claim], evidence, _configured_model())
        entry = review.entries[0]
        result.update(verdict=entry['verdict'], reason=entry.get('reason') or review.reason,
                      evidence=entry['evidence'])
    return result


def register_workbench_reading_routes(app, get_notes):
    """Mount the exact workbench paths and require local writes and model calls."""
    app.add_api_route('/api/paper-reading/fulltext', get_fulltext, methods=['GET'])
    app.add_api_route('/api/paper-reading/pdf-page', get_pdf_page, methods=['GET'])
    app.add_api_route('/api/paper-reading/notes', get_notes, methods=['GET'])
    app.add_api_route('/api/paper-reading/project-notes', read_project_notes, methods=['GET'])
    app.add_api_route('/api/paper-reading/project-note-version', read_project_note_version, methods=['GET'])
    for suffix, action in (('notes', save_note), ('notes/generate', generate_note), ('claims/check', check_claim),
                           ('project-notes', save_project_note), ('project-session', reserve_project_session)):
        app.add_api_route('/api/paper-reading/' + suffix, action, methods=['POST'],
                          dependencies=[Depends(require_local_origin)])
