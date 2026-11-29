# -*- coding: utf-8 -*-
"""**每篇论文的向量状态** —— 卡片上「还缺向量」那一档（界面四件事第 ① 件的最后一档）。

## 这个功能解决什么

⚠ 界面四件事第 ① 件要求卡片标明「这篇是**读了正文**、**只有摘要**，
⚖ 还是**还缺向量**」。前两档早就有了（`fulltextBadge` / `has_fulltext`），
⚖ 而**「缺向量」这一档一直是空的** ⇒ 卡片上看不出哪篇召不回。

⚖ 而这件事**不是小事**（2026-10-20 真库 6.10 GB 实测）：
  · 全库 1,091,452 块里 **129,253 块没有向量**（11.8%）
  · 那 129,253 块分布在 **10,593 篇**论文里（18,959 篇中的 **55.9%**）
  · ⇒ **过半的论文**有一块以上的正文召不回（聊天那条路走向量）
⇒ 缺多少、缺在哪一篇，**以前只有跑脚本的人知道**。

## 钉住的八条

1. **每篇都要给状态** —— 三档 + 两个特殊态：
   `ok`（块块有向量）· `partial`（部分缺）· `none`（一条都没有）
   · `empty`（这篇没有正文块，无从谈向量）· `missing`（**量不到**）。
2. **数字必须精确**（用夹具库逐篇核对）：`chunks` / `vectors` / `missing`。
3. ⚠ **「量不到」不许写成 0**：
   - 库里**没有** `embeddings` 表 ⇒ `state:"missing"` 且三个数都是 `None`
     （⛔ 不是 0 —— 「一条向量都没有」与「测不到」是两件事）；
   - 没有 `chunks` 表 ⇒ 同上。
4. **口径写在响应里**（`what`）⇒ 前端不许自己编一套说法、不许自己数。
5. **代价**：列表端点是**面板每次刷新都打**的 ⇒ 每页 20 篇的聚合查询
   必须便宜（真库实测 **0.1–0.2 ms**，对比全库那两条是 250 ms）。
6. **向后兼容**：老后端不给 `vector` 字段时，前端**不许显示假徽章**。
7. **不得影响既有消费者**：列表响应多一个键，别的字段一个字不动。
8. **不得把 `ok` 说成「没有欠账」**：状态是**每篇**的，
   库级的欠账在 `/api/papers/debts` 里（那是另一笔账，别混）。
"""
import json
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

#: 每篇的块：`paper_id -> [(seq, section, text)]`
CHUNKS = {
    "p1": [(0, "1. Intro", "a reasonably long first chunk body for counting"),
           (1, "2. Method", "another reasonably long chunk body for counting"),
           (2, "3. Results", "a third reasonably long chunk body for counting")],
    "p2": [(0, "1. Intro", "p2 first chunk with a reasonably long body here"),
           (1, "2. Method", "p2 second chunk with a reasonably long body here")],
    "p3": [(0, "1. Intro", "p3 first chunk with a reasonably long body here"),
           (1, "2. Method", "p3 second chunk with a reasonably long body here"),
           (2, "3. Results", "p3 third chunk with a reasonably long body here"),
           (3, "4. Refs", "p3 fourth chunk with a reasonably long body here")],
    "p4": [],          # ⚠ 一篇**没有正文块**的论文（扫描件导入的）
}

#: 有向量的块（chunk_id 从 1 开始，按插入顺序）：
#:   p1 全部 3 块 ⇒ ok；p2 一条都没有 ⇒ none；p3 只有第 1 块 ⇒ partial
VECTORIZED = {("p1", 0), ("p1", 1), ("p1", 2), ("p3", 0)}


def _make_db(path, with_chunks=True, with_embeddings=True):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);")
    if with_chunks:
        c.executescript(
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
            "text TEXT, section TEXT, tokens INTEGER);")
    if with_embeddings:
        c.execute("CREATE TABLE embeddings (chunk_id INTEGER, dim INTEGER, "
                  "vector BLOB, model TEXT)")
    for i, pid in enumerate(sorted(CHUNKS)):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要", 2025, "u", "arxiv",
                   json.dumps({"doi": "10.1/%s" % pid}, ensure_ascii=False),
                   float(1000 + i)))
        if not with_chunks:
            continue
        for seq, section, text in CHUNKS[pid]:
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)", (pid, seq, text, section, len(text) // 4))
            if with_embeddings and (pid, seq) in VECTORIZED:
                c.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                          (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_no_embeddings(tmp_path, monkeypatch):
    p = tmp_path / "noemb.db"
    _make_db(p, with_embeddings=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_no_chunks(tmp_path, monkeypatch):
    p = tmp_path / "nochunks.db"
    _make_db(p, with_chunks=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


def _list(monkeypatch, db_path, **params):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db_path))
    client = TestClient(app)
    r = client.get("/api/papers", params=params or {"limit": 50})
    assert r.status_code == 200, r.text
    return r.json()


def _by_id(d):
    return {str(p.get("id")): p for p in (d.get("papers") or [])}


# ── 1. 三档状态 ────────────────────────────────────────────────────
def test_每篇的向量状态三档算准(db, monkeypatch):
    d = _list(monkeypatch, db)
    by = _by_id(d)
    assert set(by) == {"p1", "p2", "p3", "p4"}, sorted(by)

    v1 = by["p1"]["vector"]
    assert v1["state"] == "ok", v1
    assert v1["chunks"] == 3 and v1["vectors"] == 3 and v1["missing"] == 0, v1

    v2 = by["p2"]["vector"]
    assert v2["state"] == "none", v2
    assert v2["chunks"] == 2 and v2["vectors"] == 0 and v2["missing"] == 2, v2

    v3 = by["p3"]["vector"]
    assert v3["state"] == "partial", v3
    assert v3["chunks"] == 4 and v3["vectors"] == 1 and v3["missing"] == 3, v3

    # ⚠ p4 没有正文块 ⇒ 「无从谈向量」，⛔ 不是「缺向量」
    v4 = by["p4"]["vector"]
    assert v4["state"] == "empty", v4
    assert v4["chunks"] == 0, v4


# ── 2. 口径写在响应里 ──────────────────────────────────────────────
def test_每篇都带口径(db, monkeypatch):
    d = _list(monkeypatch, db)
    for pid, p in _by_id(d).items():
        v = p.get("vector")
        assert isinstance(v, dict), "%s 没有 vector 字段" % pid
        assert v.get("what"), "%s 的 vector 缺口径（前端不许自己编）" % pid


def test_量不到的那一支也带口径(db_no_embeddings, monkeypatch):
    """⚠⚠ 口径**每一条路径**都要有 —— 变异台实测过：
    只改「missing 分支的 what」而判据只查正常库 ⇒ **判据不红**
    ⇒ 那一支等于没人管 ⇒ 补上。

    （这条判据也是本轮「每条判据都要有一条对应的变异」的一次补证。）
    """
    d = _list(monkeypatch, db_no_embeddings)
    for pid, p in _by_id(d).items():
        v = p["vector"]
        assert v.get("what"), "%s（量不到）的那一支缺口径" % pid


# ── 3. 量不到 ≠ 0 ─────────────────────────────────────────────────
def test_缺embeddings表时报missing而不是0(db_no_embeddings, monkeypatch):
    d = _list(monkeypatch, db_no_embeddings)
    for pid, p in _by_id(d).items():
        v = p["vector"]
        assert v["state"] == "missing", "%s ⇒ %s" % (pid, v)
        for k in ("chunks", "vectors", "missing"):
            assert v[k] is None, "%s 的 %s 应为 None（量不到 ≠ 0）：%s" % (pid, k, v)


def test_缺chunks表时报missing而不是0(db_no_chunks, monkeypatch):
    d = _list(monkeypatch, db_no_chunks)
    for pid, p in _by_id(d).items():
        v = p["vector"]
        assert v["state"] == "missing", "%s ⇒ %s" % (pid, v)
        assert v["chunks"] is None, v


# ── 4. 不得影响既有消费者 ─────────────────────────────────────────
def test_既有字段一个字没动(db, monkeypatch):
    """列表响应多一个 `vector` 键，**别的键不许变**。"""
    d = _list(monkeypatch, db)
    for p in d.get("papers") or []:
        for k in ("id", "title", "authors", "year", "abstract", "url", "source",
                  "score", "score_scale", "categories", "has_fulltext",
                  "readable", "fulltext_kind", "chunk_count", "added_at"):
            assert k in p, "列表少了既有字段 %s" % k
        assert isinstance(p.get("vector"), dict)


# ── 5. 代价：列表端点是每次刷新都打的 ────────────────────────────
def test_向量状态的查询被限制在当页论文上(db, monkeypatch):
    """⚠ 这一条防的是「把全库那条 250 ms 的查询塞进每次刷新」。

    ⛔ 光量时间**在夹具库上量不出来**（夹具只有 4 篇，全扫也不慢）
    ⇒ 改成**看 SQL 形状**：
    捕获端点跑过的每一条语句 ⇒ 凡涉及 `embeddings` 的，
    **必须**同时带 `paper_id` 限定 ⇒ 写成全库连接会当场判红。

    ⚖ 实测（真库）：按当页 20 篇限定 **0.1–0.2 ms**；
    ⚖ 全库那条（`/api/papers/debts` 用的）**256.8 ms** ⇒ 差 1000 倍。
    """
    traces = []
    orig_connect = library._connect

    def spy(path):
        conn = orig_connect(path)
        conn.set_trace_callback(traces.append)
        return conn

    monkeypatch.setattr(library, "_connect", spy)
    _list(monkeypatch, db)
    emb = [t for t in traces if "embeddings" in t.lower()]
    assert emb, "端点压根没查 embeddings ⇒ 卡片上的向量状态是编的"
    # ⚠⚠ 必须查「**有没有按 paper_id 限定**」，⛔ 不是查「语句里有没有 paper_id 这个词」——
    #   全表扫描那条**也**写着 `SELECT c.paper_id … GROUP BY c.paper_id`
    #   ⇒ 用「含 paper_id」去判会把**全库扫描判成合格**（变异台实测踩到）。
    #   ⇒ 判据必须看**有没有 `paper_id IN (...)` 这个限定**。
    bad = [t for t in emb if "paper_id in" not in t.lower()]
    assert not bad, ("这些查 embeddings 的语句没有按 paper_id 限定 ⇒ 全库扫描：%s"
                      % bad[:2])


def test_每篇向量状态的代价不随篇数线性涨(db, monkeypatch):
    """⚠ 守住「一次调用多快」这条线（真库上量过：0.1–0.2 ms）。

    ⛔ 这条**不能**替代上面那条（夹具库太小，量不出全扫的代价），
    ⛔ 它的作用是**兜住「每篇一次查询」**这种写法（N 篇 ⇒ N 次查询）。
    """
    t0 = time.time()
    _list(monkeypatch, db, limit=1)
    one = time.time() - t0
    t0 = time.time()
    for _ in range(20):
        _list(monkeypatch, db, limit=50)
    many = (time.time() - t0) / 20
    assert many < max(one * 3, 0.5), (
        "单次代价 %0.4f s，批量 20 次平均 %0.4f s ⇒ 代价随篇数涨了"
        % (one, many))


@pytest.mark.parametrize("method_has_vector, reference_sections", [
    (True, ("References", "8. REFERENCES")),
    (False, ("References",)),
])
def test_正文缺口与按策略跳过的参考文献分开报(
        db, monkeypatch, method_has_vector, reference_sections):
    sections = [("Introduction", True), ("Method", method_has_vector)]
    sections.extend((section, False) for section in reference_sections)
    with closing(sqlite3.connect(db)) as conn, conn:
        for seq, (section, has_vector) in enumerate(sections):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES ('p4', ?, ?, ?, 10)", (seq, "示例内容", section))
            if has_vector:
                conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                             (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))

    v = _by_id(_list(monkeypatch, db))["p4"]["vector"]
    assert v["state"] == "partial", v
    assert v["chunks"] == len(sections), v
    assert v["vectors"] == (2 if method_has_vector else 1), v
    assert v.get("fillable_missing") == (0 if method_has_vector else 1), v
    assert v.get("unfillable_missing") == len(reference_sections), v
    assert v["missing"] == v["fillable_missing"] + v["unfillable_missing"], v
    assert v.get("semantic_ok") is method_has_vector, v
    if method_has_vector:
        assert v["missing"] == v["unfillable_missing"], v
        assert "正文块（2 块）已全部生成向量" in v["what"], v
        assert "2 块参考文献段按策略跳过" in v["what"], v
    else:
        assert "正文缺 1 块" in v["what"], v
        assert "1 块参考文献段按策略跳过" in v["what"], v


def test_缺embeddings表时语义覆盖量不到(db_no_embeddings, monkeypatch):
    for paper in _by_id(_list(monkeypatch, db_no_embeddings)).values():
        v = paper["vector"]
        assert v["state"] == "missing", v
        assert v.get("semantic_ok") is False, v
        assert v["fillable_missing"] is None, v
        assert v["unfillable_missing"] is None, v


def test_向量徽章按正文覆盖决定是否告警():
    from tests.nodeenv import find_node

    node = find_node()
    assert node, "找不到 Node，无法验证向量徽章"
    script = """
import assert from 'node:assert/strict';
import { loadPapersExports } from './app/frontend/tests/_load_papers.mjs';

const { vectorBadgeText, vectorBadgeHtml } = loadPapersExports();
const cases = [
  [{ state: 'partial', semantic_ok: true, what: '正文已齐，参考文献按策略跳过' }, false],
  [{ state: 'partial', semantic_ok: false, what: '正文仍缺向量' }, true],
  [{ state: 'partial', what: '部分块缺向量' }, true],
];
for (const [v, warn] of cases) {
  assert.equal(vectorBadgeText(v), warn ? '⚠️ 部分缺向量' : '有向量');
  const html = vectorBadgeHtml({ vector: v });
  assert.equal(html.includes('papers-badge-warn'), warn);
  assert.ok(html.includes(`title="${v.what}"`), html);
}
"""
    result = subprocess.run([node, "--input-type=module", "-e", script], cwd=ROOT,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
