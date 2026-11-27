"""单篇/多文件 PDF 上传接口的判据（离线，真实 PDF 由 PyMuPDF 生成）。

覆盖：成功入库、同文件撞库、同题撞库、force、非法扩展名/魔数、超限、
扫描件显式失败、文件名去路径、embed=0 如实报告、路由顺序。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import paper_import as api

BODY = ("1 Introduction\nThis paper studies grounded reading with local evidence.\n"
        "2 Method\nWe use a dual encoder with cross attention over paper chunks.\n"
        "3 Results\nRecall improves by 8.2 points over the dense baseline.\n")


def make_pdf(title='Dual Encoder for Reading', body=BODY, text=True):
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    if text:
        page.insert_textbox(fitz.Rect(72, 72, 520, 720), body, fontsize=11)
    doc.set_metadata({'title': title})
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    app = FastAPI()
    api.register_paper_import_routes(app)

    @app.get('/api/papers/{paper_id:path}')
    async def greedy(paper_id: str):
        return {'status': 'detail', 'paper_id': paper_id}

    return TestClient(app), tmp_path


def post(c, data=None, filename='paper.pdf', **params):
    return c.post('/api/papers/import', params={'filename': filename, **params},
                  content=data if data is not None else make_pdf(),
                  headers={'Content-Type': 'application/pdf'})


@pytest.fixture(autouse=True)
def _embed_backend_is_an_input_not_an_environment_fact(monkeypatch):
    """把「嵌入后端在不在」从**环境事实**变成这条判据的**输入**。

    ## ⚠⚠ 2026-10-22 实测（本轮抓到的第 13 条红，见账本 D23）

    这份文件原来有一句：

        assert first['embedded'] == 0 and first['embedding_state'] == 'none'
        # 本机无嵌入后端

    ⇒ 那条注释里的「本机无嵌入后端」是**环境事实**、不是产品事实
    ⇒ ⇒ 同一天有人把嵌入后端接上了（SSH 隧道 → zju-46 的 ollama · `bge-m3`
      · 实测 `/api/tags` 回了模型名、`/api/embeddings` 回了 1024 维向量）
    ⇒ ⇒ **同一份代码、同一条判据** ⇒ 实得 `embedded == 3` ⇒ **判红**
    ⇒ ⇒ 红的原因**不是产品坏了**，是这条判据的结论
      **由「跑在哪台机器、那一刻后端在不在」决定**
      ⇒ 换台机器结论就变 ⇒ 这条判据**不可复现**。

    ## 为什么要「造」而不是「碰巧」

    · 默认把后端**造**成不可用（`_embed` 抛错）⇒ 降级那半边被**保证**测到
    · 「后端可用」那半边**单独**写成一条用例 ⇒ 不靠环境撞上
    · 另有一道保险：`PAPER_EMBED_URL` 指到一个**没人听的**地址
      ⇒ 即使将来有人把桩删了，这条判据也**连不到**真的后端
      ⇒ 判据不许有「在外面一喊就变」的输入

    ⚠ 这**不是**为了让红变绿：改完之后，红绿由**判据自己**说了算，
      而产品那两句话（「有没有向量」「向量状态是什么」）仍是原样被断言的。
    """

    def _backend_down(texts, model=None):
        raise RuntimeError('嵌入后端不可用（判据里造出来的，不是环境碰巧）')

    monkeypatch.setattr('indexer.pipeline._embed', _backend_down)
    monkeypatch.setenv('PAPER_EMBED_URL', 'http://127.0.0.1:9')


def test_upload_ok_ledger_and_same_file_duplicate(setup):
    c, root = setup
    # ⚠ 必须复用同一份字节：make_pdf() 每次生成都带不同元数据时间戳，
    #   重新生成会让 sha256 变掉 —— 那测的是「同题」而不是「同文件」。
    data = make_pdf()
    first = post(c, data=data).json()
    assert first['status'] == 'ok', first
    assert first['paper_id'] and first['chunks'] > 0
    assert first['source'] == 'manual_upload'
    # 后端不可用 ⇒ 降级为纯全文索引，且**如实**说「没有向量」。
    # ⚠「后端不可用」是这条判据的**输入**（autouse fixture 造的），
    #   不是「这台机器恰好没有后端」——见上面那个 fixture 的说明。
    assert first['embedded'] == 0 and first['embedding_state'] == 'none'
    con = sqlite3.connect(root / 'papers.db')
    try:
        row = con.execute('SELECT source,pdf_path FROM papers WHERE id=?',
                          (first['paper_id'],)).fetchone()
        assert row[0] == 'manual'
        assert row[1].endswith('.pdf') and '..' not in row[1]
        assert con.execute('SELECT count(*) FROM chunks WHERE paper_id=?',
                           (first['paper_id'],)).fetchone()[0] == first['chunks']
    finally:
        con.close()
    ledger = sqlite3.connect(root / 'paper_imports.db')
    try:
        assert ledger.execute('SELECT paper_id FROM paper_imports WHERE sha256=?',
                              (first['sha256'],)).fetchone()[0] == first['paper_id']
    finally:
        ledger.close()
    again = post(c, data=data).json()
    assert again['status'] == 'duplicate'
    assert again['duplicate']['kind'] == 'same_file'
    forced = post(c, data=data, force=True).json()
    assert forced['status'] == 'ok' and forced['forced'] is True
    con = sqlite3.connect(root / 'papers.db')
    try:
        assert con.execute('SELECT count(*) FROM papers').fetchone()[0] == 1
    finally:
        con.close()


def test_same_title_duplicate_and_force(setup):
    c, root = setup
    from db import connect
    conn = connect(str(root / 'papers.db'))
    try:
        conn.execute("INSERT INTO papers(id,title,year,source,meta_json) VALUES(?,?,?,?,?)",
                     ('existing00000001', 'Same Title Paper', 2026, 'official_proceedings', '{}'))
        conn.commit()
    finally:
        conn.close()
    dup = post(c, data=make_pdf(title='Same Title Paper'), filename='renamed.pdf').json()
    assert dup['status'] == 'duplicate', dup
    assert dup['duplicate']['kind'] == 'same_title'
    assert dup['duplicate']['matches'][0]['paper_id'] == 'existing00000001'
    forced = post(c, data=make_pdf(title='Same Title Paper', body=BODY + '4 Extra\nDifferent body.\n'),
                  filename='renamed.pdf', force=True).json()
    assert forced['status'] == 'ok', forced
    assert forced['paper_id'] != 'existing00000001'
    con = sqlite3.connect(root / 'papers.db')
    try:
        assert con.execute('SELECT count(*) FROM papers').fetchone()[0] == 2
    finally:
        con.close()


def test_invalid_extension_and_magic(setup):
    c, _ = setup
    bad_ext = post(c, filename='paper.txt').json()
    assert bad_ext['status'] == 'error' and '.pdf' in bad_ext['error']
    bad_magic = post(c, data=b'not a pdf at all', filename='paper.pdf').json()
    assert bad_magic['status'] == 'error' and 'PDF' in bad_magic['error']


def test_oversize_is_413_and_nothing_written(setup, monkeypatch):
    c, root = setup
    monkeypatch.setattr(api, 'MAX_BYTES', 10)
    r = c.post('/api/papers/import', params={'filename': 'paper.pdf'},
               content=make_pdf(), headers={'Content-Type': 'application/pdf'})
    assert r.status_code == 413
    assert not (root / 'papers.db').exists()


def test_no_text_layer_is_explicit_failure_without_ledger(setup):
    c, root = setup
    out = post(c, data=make_pdf(body='', text=False)).json()
    assert out['status'] == 'error'
    assert '文本层' in out['error']
    ledger = root / 'paper_imports.db'
    if ledger.exists():
        con = sqlite3.connect(ledger)
        try:
            assert con.execute('SELECT count(*) FROM paper_imports').fetchone()[0] == 0
        finally:
            con.close()


def test_filename_path_is_stripped(setup):
    c, root = setup
    out = post(c, filename='../../../evil/paper.pdf').json()
    assert out['status'] == 'ok', out
    assert '/' not in out['file'] and '\\' not in out['file']
    assert out['file'].endswith('paper.pdf')


def test_embed_false_reports_zero_vectors(setup):
    c, _ = setup
    out = post(c, embed=False).json()
    assert out['status'] == 'ok'
    assert out['chunks'] > 0 and out['embedded'] == 0


def test_upload_reports_embedding_ok_when_backend_works(setup, monkeypatch):
    """后端**可用**时，接口必须**如实**说有向量（不许谎报 `none`）。

    ⚠⚠ 2026-10-22 补的另一半：原来那份判据**只在「后端不可用」那半边**有断言
      ⇒ ⇒ 「后端可用时接口会不会谎报」**从来没被量过**
      ⇒ 而这正是本项目反复治的那族：**后端知道，界面不说**。
      ⇒ 现在两条半边各有一条用例 ⇒ 中间那个分叉（`"ok" if embedded else "none"`）
        被**两头**夹住 ⇒ 改坏了必红。

    ⚠ 这条**不许**靠「本机碰巧有后端」来测 ⇒ 后端是桩造的。
    """
    c, root = setup

    def _backend_up(texts, model=None):
        return [[0.01] * 8 for _ in texts]

    monkeypatch.setattr('indexer.pipeline._embed', _backend_up)
    out = post(c).json()
    assert out['status'] == 'ok', out
    assert out['chunks'] > 0
    # 这份 PDF 的三节都不是参考文献 ⇒ 每一块都该被向量化
    assert out['embedded'] == out['chunks']
    assert out['embedding_state'] == 'ok'

    # 向量真的落库了（不是只在响应里说「有」）
    con = sqlite3.connect(root / 'papers.db')
    try:
        rows = con.execute(
            'SELECT COUNT(*) FROM embeddings e JOIN chunks c ON c.id=e.chunk_id '
            'WHERE c.paper_id=?', (out['paper_id'],)).fetchone()[0]
        assert rows == out['chunks']
    finally:
        con.close()


def test_server_registers_import_before_greedy_library_route():
    source = (_ROOT / 'app' / 'backend' / 'server.py').read_text(encoding='utf-8')
    assert source.index('_try("paper_import"') < source.index('_try("library"')
    assert source.index('_try("paper_synthesis"') < source.index('_try("paper_import"')
