"""Paper-scoped sources, versioned notes and claim review for the Nexus workbench."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.backend import library, paper_pdf, reading_citations
from app.backend.security import require_local_origin
from core.paper_ids import normalize_paper_id
from core.paths import data_path
from mcp_server.state import add_note, connect_state
from reading import four_part


class PaperSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    paper_id: str = Field(min_length=1, max_length=300)


class NoteWrite(PaperSelection):
    kind: Literal['four-part', 'deep-dive']
    content: str = Field(min_length=1, max_length=12000)
    base_created_at: str | None = Field(max_length=100)


class ClaimCheck(PaperSelection):
    claim: str = Field(min_length=1, max_length=2000)
    quotation: str = Field(min_length=8, max_length=800)
    section: str | None = Field(default=None, max_length=300)
    page: int | None = Field(default=None, ge=1, le=paper_pdf.MAX_PAGES)
    review_support: bool = False


def _paper(paper_id: str) -> dict:
    try:
        key = normalize_paper_id(paper_id)
    except ValueError as exc:
        raise HTTPException(422, 'Invalid paper ID') from exc
    database = Path(library.db_path()).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(database, uri=True, timeout=2)) as connection:
            connection.row_factory = sqlite3.Row
            for candidate in dict.fromkeys((paper_id, key, 'arxiv:' + key)):
                row = connection.execute('SELECT * FROM papers WHERE id=?', (candidate,)).fetchone()
                if row is not None:
                    return dict(row)
    except sqlite3.Error as exc:
        raise HTTPException(503, 'Paper library is unavailable') from exc
    raise HTTPException(404, 'Paper not found')


def get_fulltext(paper_id: str, section: str | None = Query(default=None, max_length=300)) -> dict:
    """Return browser-safe indexed text and its available sections."""
    paper = _paper(paper_id)
    full = library.get_fulltext(paper['id'], section)
    if not isinstance(full, dict) or full.get('status') != 'ok':
        return {'status': 'unavailable', 'paper_id': paper['id'], 'text': '', 'sections': []}
    return {key: full[key] for key in ('status', 'paper_id', 'text', 'source', 'sections',
                                      'section', 'section_missing', 'truncated') if key in full}


def get_pdf_page(paper_id: str, page: int = Query(default=1, ge=1, le=paper_pdf.MAX_PAGES)) -> dict:
    """Return a bounded page excerpt from a verified local or cached PDF."""
    paper = _paper(paper_id)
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


def save_note(body: NoteWrite) -> dict:
    """Append a note only if the version that the editor read is current."""
    paper = _paper(body.paper_id)
    key = normalize_paper_id(paper['id'])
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


def generate_note(body: PaperSelection) -> dict:
    """Draft a structured note from the indexed paper or its abstract."""
    from reading.llm import Caller

    paper = _paper(body.paper_id)
    full = get_fulltext(paper['id'], None)
    text = full['text'] or (paper.get('abstract') or '').strip()
    if not text:
        raise HTTPException(422, 'Paper has no full text or abstract')
    caller = Caller(_configured_model(), data_path('assistant_state.db'), uuid4().hex,
                    budget_tokens=36000, actor='nexus-paper-reading')
    try:
        fields = four_part.make(caller, paper, text)
    except Exception as exc:
        raise HTTPException(502, 'Unable to generate a complete reading note') from exc
    return {'status': 'ok', 'content': fields, 'source': 'fulltext' if full['text'] else 'abstract'}


def check_claim(body: ClaimCheck) -> dict:
    """Locate the quotation in the selected source and optionally review its support."""
    from agents import SourceClaimReviewer

    if body.page is not None and body.section:
        raise HTTPException(422, 'Choose either a PDF page or a full-text section')
    if not body.claim.strip() or len(body.quotation.strip()) < 8:
        raise HTTPException(422, 'Enter a claim and at least eight characters of quoted evidence')
    if body.page is None:
        source = get_fulltext(body.paper_id, body.section)
    else:
        source = get_pdf_page(body.paper_id, body.page)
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
    for suffix, action in (('notes', save_note), ('notes/generate', generate_note), ('claims/check', check_claim)):
        app.add_api_route('/api/paper-reading/' + suffix, action, methods=['POST'],
                          dependencies=[Depends(require_local_origin)])
