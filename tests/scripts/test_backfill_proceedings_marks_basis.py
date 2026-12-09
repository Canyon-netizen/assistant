# -*- coding: utf-8 -*-
"""ACL 全文入库必须把 `chunk_basis` 记成 `fulltext`（2026-10-11 实测发现）。

## 实测到的病

ACL 全量重跑跑了 4480 篇、切出 293717 块**真正文**（每篇 66 块），
真库里随便挑一篇看 `meta_json`：

    acl:aavang-etal-2026-effective
        chunk_basis : "api"        ← ⚠ 明明有 78 块 PDF 正文
        块 78 · 有向量 0 · vector_lost_n=1

全库分布对得上这个判断：

    chunk_basis = api        17839
    chunk_basis = fulltext     142      ← 4613 篇 ACL 里 **0** 篇是 fulltext
    （无 chunk_basis）          768

## 为什么这会错到打分上

`scripts/papers/score_papers.py::_basis_of` 是**四档回退**，顺序是：

    ① chunk_basis == "fulltext"              → fulltext
    ② chunk_basis == "api"                   → abstract   ← ACL 全部命中这一档
    ③ chunk_basis 缺失 + local_txt 有声明     → fulltext
    ④ 都没有                                   → unknown

⇒ ACL 论文**既有 `chunk_basis='api'` 又没有 `local_txt`**（那条路不写 `local_txt`）
⇒ 第 ② 档先命中 ⇒ **明明读过正文的论文被打成「只有标题+摘要」**，
证据档被谎报，而 `score_papers.py` 的 `basis` 字段是整个打分的诚实性基石。

## 根因

`db/arxiv_source.py` 里 `chunk_basis` 是在 `ingest_arxiv()` 中经
`_meta_json_for(..., basis, ...)` 落盘的（`:508` 调、`:210` 写）。
而 `scripts/papers/backfill_proceedings.py` 是这样调的：

    from db.arxiv_source import _http_get, _replace_chunks, extract_pdf_text
    _replace_chunks(conn, pid, text, embed=args.embed)

⇒ **直接用了 `_replace_chunks`，绕过 `ingest_arxiv`**，
  于是那条路径上**没有任何代码会更新 `chunk_basis`**。

⚠ 讽刺的是 `db/arxiv_source.py:480-482` 自己有一条守卫：
「上轮是 fulltext 而这轮要退成 api ⇒ 不许降级，**meta 也不许跟着谎称**」。
⇒ ACL 这条路做的正是它禁止的那件事，只是方向相反：**升级**没记。

## 判据钉的性质

- 切了真正文 ⇒ `chunk_basis` 必须变 `fulltext`（**读-改-写**，不许覆盖别的键）
- 没有 `meta_json` 的论文也要能写出来
- `main()` 里**真的调用了它** —— 死函数照样全绿
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "papers" / "backfill_proceedings.py"


def _conn(tmp_path):
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(conn, pid, meta=None, basis="api"):
    m = dict(meta or {})
    m["chunk_basis"] = basis
    conn.execute(
        "INSERT OR REPLACE INTO papers (id, title, abstract, source, meta_json) "
        "VALUES (?,?,?,?,?)",
        (pid, "T", "A", "official_proceedings",
         json.dumps(m, ensure_ascii=False)))
    conn.commit()


def _meta(conn, pid):
    row = conn.execute("SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _mark(conn, pid, basis="fulltext"):
    import importlib.util
    spec = importlib.util.spec_from_file_location("bp_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m._mark_chunk_basis(conn, pid, basis)


# ---------------------------------------------------------------- 语义


def test_切了正文必须把_basis_记成_fulltext(tmp_path):
    conn = _conn(tmp_path)
    _paper(conn, "acl:a-2026-x", basis="api")

    _mark(conn, "acl:a-2026-x")

    assert _meta(conn, "acl:a-2026-x").get("chunk_basis") == "fulltext"


def test_必须读改写_不许覆盖别的_meta_键(tmp_path):
    conn = _conn(tmp_path)
    keep = {"venue_status": {"level": "accepted"}, "categories": {"task": ["x"]}}
    _paper(conn, "acl:b-2026-y", meta=keep, basis="api")

    _mark(conn, "acl:b-2026-y")

    meta = _meta(conn, "acl:b-2026-y")
    for k, v in keep.items():
        assert meta.get(k) == v, "别的 meta 键被覆盖：%s" % k
    assert meta.get("chunk_basis") == "fulltext"


def test_没有_meta_json时也写得出来(tmp_path):
    """`meta_json` 是 NULL/空串时不能抛异常，也不能把它写成非 JSON。"""
    conn = _conn(tmp_path)
    conn.execute("INSERT INTO papers (id,title,source) VALUES ('acl:c-2026-z','T','official')")
    conn.commit()

    _mark(conn, "acl:c-2026-z")

    assert _meta(conn, "acl:c-2026-z").get("chunk_basis") == "fulltext"


def test_已经是_fulltext_时保持幂等(tmp_path):
    conn = _conn(tmp_path)
    _paper(conn, "acl:d-2026-w", basis="fulltext")
    before = conn.execute(
        "SELECT meta_json FROM papers WHERE id='acl:d-2026-w'").fetchone()[0]

    _mark(conn, "acl:d-2026-w")

    after = conn.execute(
        "SELECT meta_json FROM papers WHERE id='acl:d-2026-w'").fetchone()[0]
    assert json.loads(after)["chunk_basis"] == "fulltext"
    assert json.loads(before)["chunk_basis"] == "fulltext"


def test_论文不存在时不抛异常(tmp_path):
    """体检/重跑会遍历候选集，缺席的行不该把整轮任务带崩。"""
    conn = _conn(tmp_path)
    assert _mark(conn, "acl:not-there") is False


# ---------------------------------------------------------------- 调用点


def _main_ast():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node
    pytest.fail("backfill_proceedings.py 里找不到 main()")


def test_main_真的调用了它():
    """死函数照样全绿 —— 这正是本项目栽过两次的形状。"""
    called = set()
    for node in ast.walk(_main_ast()):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                called.add(f.id)
            elif isinstance(f, ast.Attribute):
                called.add(f.attr)
    assert "_mark_chunk_basis" in called, \
        "main() 没有调用 _mark_chunk_basis —— 记 basis 是死代码"


def _call_nodes(fn, name):
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            nm = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
            if nm == name:
                out.append(node)
    return out


def test_每一个写块的地方都必须跟着记_basis():
    """⚠⚠ **两个写块分支都要有**（串行 `--workers 1` 与并发）。

    第一版只判「`main()` 里存在至少一个 `_mark_chunk_basis` 调用」，
    于是**删掉串行分支那一个照样全绿** —— 变异台架当场把它标成恒绿：

        m_no_call_没有调用 → 仍绿（并发分支还在）

    ⚠ 而串行分支不是摆设：它就是 `--workers 1` 精确退化后的那条路，
    排障时正靠它对照。少一个 ⇒ 那条路静默不再记 basis，而判据说「验过了」。

    ⇒ 这里判的是**逐个分支**：每个 `_replace_chunks(...)` 调用所在的语句列表里，
    都必须有一个 `_mark_chunk_basis(...)`。
    """
    fn = _main_ast()
    parents = {}
    for node in ast.walk(fn):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node

    def enclosing_body(node):
        """向上找**最近的有 `body` 列表的块**（try/with/for/…），
        返回那条语句列表 —— 兄弟语句就在里面。"""
        cur = parents.get(id(node))
        while cur is not None:
            b = getattr(cur, "body", None)
            if isinstance(b, list) and b and isinstance(b[0], ast.stmt):
                return b
            cur = parents.get(id(cur))
        return None

    rep_sites = _call_nodes(fn, "_replace_chunks")
    assert len(rep_sites) >= 2, \
        "只找到 %d 处 `_replace_chunks` 调用（串行+并发应各一处）" % len(rep_sites)

    missing = []
    for call in rep_sites:
        lst = enclosing_body(call)
        names = set()
        if lst:
            for st in lst:
                for sub in ast.walk(st):
                    if isinstance(sub, ast.Call):
                        f = sub.func
                        names.add(f.id if isinstance(f, ast.Name)
                                  else getattr(f, "attr", ""))
        if "_mark_chunk_basis" not in names:
            missing.append(call.lineno)

    assert not missing, \
        "这些写块分支没有跟着记 basis（行号 %s）" % missing


def test_调用点不许落进_except_分支():
    """⚠⚠ 第一版这条判据只**数了出现次数**，抓不住真正的那个变异：
    把调用挪进 `except` 里 ⇒ 变成「**只有失败时才记 fulltext**」，
    方向正好相反，而「函数存在」和「调用存在」两条判据照样全绿。

    ⇒ 这里判的是**结构**：那个 Call 节点**不许**挂在任何 `ExceptHandler` 下。
    """
    fn = _main_ast()
    calls = _call_nodes(fn, "_mark_chunk_basis")
    assert calls, "main() 里找不到 _mark_chunk_basis 的调用"

    parents = {}
    for node in ast.walk(fn):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node

    for call in calls:
        cur = parents.get(id(call))
        in_except = False
        while cur is not None:
            if isinstance(cur, ast.ExceptHandler):
                in_except = True
                break
            cur = parents.get(id(cur))
        assert not in_except, (
            "_mark_chunk_basis 的调用落在 except 分支里 —— "
            "那会变成「只有失败时才记 fulltext」，方向正好相反")