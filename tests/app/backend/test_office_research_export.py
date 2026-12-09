"""Professional office & research export tests (.docx / .tex / .pptx + /api/export/document)."""
from __future__ import annotations

import base64
import io
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.export import (  # noqa: E402
    export_markdown_artifact,
    export_session,
    register_export_routes,
    to_docx_bytes,
    to_docx_bytes_from_markdown,
    to_latex,
    to_latex_document,
    to_pptx_bytes,
    to_pptx_bytes_from_markdown,
)


SAMPLE_MD = """# 实验方案与汇报

本项目聚焦**高效世界模型**与长程规划，核心收益提升 18.5%。

## 方法对比表

| 方法 | 数据集 | 指标 |
| --- | --- | --- |
| Baseline | Bench-A | 61.2% |
| Ours | Bench-A | 79.7% |

## 关键发现

- 第一点：**结构化记忆**显著降低遗忘率
- 第二点：`C_t = 0.9` 时收敛最稳定

> 引用注记：需要补充消融实验。

```python
def score(x):
    return x * 2
```
"""


def _sample_session():
    return {
        "id": "sess_office_1234",
        "title": "世界模型周报与方案",
        "messages": [
            {"role": "user", "ts": "2026-12-07T09:00:00", "content": "请总结本周实验方案。"},
            {
                "role": "assistant",
                "ts": "2026-12-07T09:01:00",
                "content": SAMPLE_MD + "\n结论见 [2]。",
                "sources": [
                    {"n": 2, "title": "World Models Survey", "section": "Sec 3", "paper_id": "wm_002"},
                ],
            },
        ],
    }


def test_docx_bytes_valid_ooxml_with_tables_and_xml_escaping():
    raw = to_docx_bytes_from_markdown(
        "方案 <script>alert(1)</script> & 测试",
        SAMPLE_MD + "\n补充 <tag> & **加粗**\x07",
        meta_line="2026-12-07",
    )
    assert raw[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml"} <= names
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        styles_xml = zf.read("word/styles.xml").decode("utf-8")
    ET.fromstring(doc_xml)
    ET.fromstring(styles_xml)
    assert "<script>" not in doc_xml
    assert "&lt;script&gt;" in doc_xml
    assert "高效世界模型" in doc_xml
    assert "<w:tbl>" in doc_xml
    assert "Baseline" in doc_xml
    assert "79.7%" in doc_xml


def test_docx_session_preserves_source_numbers():
    raw = to_docx_bytes(_sample_session())
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "[2]" in doc_xml
    assert "World Models Survey" in doc_xml


def test_latex_escaping_and_structure():
    tex = to_latex_document(
        "实验报告 50% & _v2 #1",
        "公式 $x$ 与 \\path 和 {braces} ~ ^\n\n" + SAMPLE_MD,
        meta_line="2026-12-07",
    )
    assert r"\documentclass[11pt,a4paper]{article}" in tex
    assert r"\section{" in tex
    assert r"\subsection{" in tex
    assert r"\begin{tabular}" in tex
    assert r"\toprule" in tex
    assert r"\%" in tex
    assert r"\_" in tex
    assert r"\&" in tex
    assert r"\#" in tex
    assert r"\textbackslash{}" in tex
    # Ensure \textbackslash{} braces were not double-escaped
    assert r"\textbackslash\{\}" not in tex

    sess_tex = to_latex(_sample_session())
    assert "[2]" in sess_tex
    assert "World Models Survey" in sess_tex


def test_pptx_opens_cleanly_with_cover_bullets_and_table():
    raw = to_pptx_bytes_from_markdown("组会汇报", SAMPLE_MD, meta_line="2026-12-07")
    prs = Presentation(io.BytesIO(raw))
    assert len(prs.slides) >= 3
    all_text = "\n".join(
        shape.text
        for slide in prs.slides
        for shape in slide.shapes
        if getattr(shape, "has_text_frame", False)
    )
    assert "组会汇报" in all_text
    assert "结构化记忆" in all_text
    has_table = any(
        getattr(shape, "has_table", False) for slide in prs.slides for shape in slide.shapes
    )
    assert has_table

    sess_raw = to_pptx_bytes(_sample_session())
    sess_prs = Presentation(io.BytesIO(sess_raw))
    assert len(sess_prs.slides) >= 3


def test_export_session_and_artifact_dispatch():
    session = _sample_session()
    for fmt, expected_ext, is_bytes in [
        ("tex", ".tex", False),
        ("latex", ".tex", False),
        ("docx", ".docx", True),
        ("word", ".docx", True),
        ("pptx", ".pptx", True),
        ("slides", ".pptx", True),
    ]:
        content, ext, _media = export_session(session, fmt)
        assert ext == expected_ext
        assert isinstance(content, bytes) is is_bytes

    doc_content, doc_ext, _ = export_markdown_artifact("单篇产物", SAMPLE_MD, "docx")
    assert doc_ext == ".docx"
    assert isinstance(doc_content, bytes) and doc_content[:2] == b"PK"


def test_export_routes_session_and_document(monkeypatch):
    session = _sample_session()

    class _FakeStore:
        def load(self, sid):
            return session if sid == session["id"] else None

    monkeypatch.setattr("app.backend.session.get_store", lambda: _FakeStore())
    app = FastAPI()
    register_export_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:7860")

    # 1. GET session export binary & base64
    r_bin = client.get(f"/api/chat/sessions/{session['id']}/export?format=docx&download=1")
    assert r_bin.status_code == 200
    assert r_bin.content[:2] == b"PK"
    assert "attachment;" in r_bin.headers["content-disposition"]

    r_json = client.get(f"/api/chat/sessions/{session['id']}/export?format=docx")
    assert r_json.status_code == 200
    data = r_json.json()
    assert data["status"] == "ok"
    assert data["encoding"] == "base64"
    decoded = base64.b64decode(data["content"])
    assert decoded[:2] == b"PK"

    for fmt in ("tex", "pptx"):
        r_fmt = client.get(f"/api/chat/sessions/{session['id']}/export?format={fmt}")
        assert r_fmt.status_code == 200
        assert r_fmt.json()["status"] == "ok"

    # 2. POST /api/export/document requires local origin
    r_bad_origin = client.post(
        "/api/export/document",
        json={"title": "Test", "content": SAMPLE_MD, "format": "docx"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_bad_origin.status_code == 403

    local_headers = {"Origin": "http://127.0.0.1:7860"}
    for fmt in ("docx", "tex", "pptx", "md"):
        resp = client.post(
            "/api/export/document",
            json={"title": "测试文档", "content": SAMPLE_MD, "format": fmt},
            headers=local_headers,
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "ok", f"{fmt}: {payload}"
        assert payload["filename"].endswith(f".{fmt}")

    resp_dl = client.post(
        "/api/export/document",
        json={"title": "汇报演示", "content": SAMPLE_MD, "format": "pptx", "download": True},
        headers=local_headers,
    )
    assert resp_dl.status_code == 200
    assert resp_dl.content[:2] == b"PK"

    # 3. Oversized content rejected cleanly
    resp_big = client.post(
        "/api/export/document",
        json={"title": "TooBig", "content": "x" * 2_000_005, "format": "md"},
        headers=local_headers,
    )
    assert resp_big.status_code == 200
    assert resp_big.json()["status"] == "error"
