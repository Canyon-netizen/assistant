# -*- coding: utf-8 -*-
r"""变异自测：把 `sections` 的实现退回去，缺陷必须复活。

与 test_paper_sections.py **分文件**（变异自测自己会改源码）。

**必须变红的是日常回归**，本文件只负责确认「把修复退回去，回归真的会红」。

每条变异配它自己要用的输入：
  · 顺序变异  → 用「10 Conclusion 排在 2 Method 之后」这种字典序会错的输入
  · 字段缺失  → 直接看返回体里有没有那个键
"""
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = str(ROOT / "app" / "backend" / "library.py")
TMP = os.path.join(str(ROOT), ".cache", "probe", "mutant_sections")

NAMES = ["1 Introduction", "2 Method", "10 Results", "11 Conclusion"]


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    name = "mutant_lib_%s" % tag
    path = os.path.join(TMP, "%s.py" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _body(r):
    if hasattr(r, "body"):
        return json.loads(bytes(r.body).decode())
    return r


# 探针统一收 (module, ctx)；ctx 同时带 db 路径和连接，
# 因为「查 _sections_of」要连接、而「看端点返回体」要路径。
def _probe_order(m, ctx):
    return m._sections_of(ctx["conn"], "p1")


def _probe_detail_has_sections(m, ctx):
    return "sections" in _body(m.get_paper("p1"))


def _probe_fulltext_has_sections(m, ctx):
    return "sections" in _body(m.get_fulltext("p1"))


def _probe_txt_path_has_sections(m, ctx):
    """DPR .txt 路径也必须给 sections —— 两条路径字段集要一致。"""
    conn = sqlite3.connect(ctx["db"])
    conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                 (json.dumps({"dpr_txt": ctx["txt"]}),))
    conn.commit()
    conn.close()
    return "sections" in _body(m.get_fulltext("p1"))


_txt_path = None


@pytest.fixture()
def lib():
    global _txt_path
    d = tempfile.mkdtemp(dir=TMP if os.path.isdir(TMP) else None)
    db = os.path.join(d, "papers.db")
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(db)
    init_db(conn)
    _txt_path = os.path.join(d, "p1.txt")
    # ⚠ 2026-10-03：夹具补到真实长度，**变异与判据一个字没动**。
    #   这份 txt 原来只有 11 字符 ⇒ 2026-10-02 加的 `_txt_is_stub` 把它判成
    #   抓取残骸 ⇒ `get_fulltext` 走 chunks 重建分支 ⇒
    #   **「txt 路径」那条分支一次都没被执行**。
    #   后果：两条变异都变成了「打在死代码上」——
    #     · fulltext_drops_sections 锚点失效（代码形态变了）
    #     · txt_path_drops_sections 锚点还准，但症状**不再复活**，
    #       因为被变异的那条分支根本没跑到（实测症状 True≠期望 False）
    #   真实论文的 txt 从来没有那么短（真库残骸实测 208 字节、完整论文上万）。
    Path(_txt_path).write_text(
        "## 1 Method\n\n方法。\n\n" + ("深度神经网络在长序列建模上的表现"
                                        "说明注意力机制必须分层。") * 40 + "\n",
        encoding="utf-8")
    for pid, secs in (("p1", NAMES), ("p2", ["", "", "1 Method", ""])):
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES (?,?,?)", (pid, "x", "{}"))
        for seq, sec in enumerate(secs):
            body = "正文内容 %d" % seq
            cur = conn.execute(
                "INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, sec, body, 2))
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)", (body, cur.lastrowid, pid))
    conn.commit()
    yield db, conn
    conn.close()
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


# (tag, [(锚点, 替换)], 取值器名, 正常值, 实测坏值)
MUTATIONS = [
    ("lexicographic_order",
     [("            \"GROUP BY section ORDER BY first_seq ASC\", (paper_id,)).fetchall()",
       "            \"GROUP BY section ORDER BY section ASC\", (paper_id,)).fetchall()")],
     "_probe_order", NAMES,
     ["1 Introduction", "10 Results", "11 Conclusion", "2 Method"]),
    # ⚠ 刻意**不收**一条变异：把 SQL 里的 `section IS NOT NULL AND section <> ''`
    #   去掉为什么测不出症状？因为 Python 侧还有一层
    #   `if (r[0] or "").strip()` 过滤。两处都在，删掉任一处都不改变结果 ——
    #   **症状永远是「无差异」**，写进来只是制造假变异。
    #   两层都保留是有理由的：SQL 那层少取回空行；Python 那层还挡
    #   「只有空白字符的 section」（`'   '` 过得了 `<> ''`）。
    ("detail_drops_sections",
     [("            \"chunk_count\": chunk_count,\n"
       "            # 有哪些小节可看。之前**没有任何端点**返回它，\n"
       "            # 于是前端的「按小节浏览」既没有数据源也没有参数 ——\n"
       "            # 后端 `?section=` 过滤早就能用，但没人调用。\n"
       "            \"sections\": sections,", "            \"chunk_count\": chunk_count,")],
     "_probe_detail_has_sections", True, False),
    # `sections` 在文件里出现两次（chunks 路径在前、DPR .txt 路径在后），
    # 所以「只删第一个」就是 chunks 路径，「删第二个」要带上前一行做唯一锚点。
    # ⚠ 2026-10-03 重指锚点：chunks 分支的返回里后来插进了
    #   `"matched_sections": matched,`（告诉用户「这次合并了哪几节」），
    #   夹在 `overlap_trimmed` 与 `sections` 之间 ⇒ 旧锚点匹配不上。
    #   报「变异锚点失效」时改的是**锚点**，判据与变异意图一个字都不动：
    #   仍然是「把 chunks 分支响应里的 sections 键删掉」。
    ("fulltext_drops_sections",
     [('        "matched_sections": matched,\n'
       '        # 这篇论文可按小节浏览的**全部**名字（不只是被选中的那个）。\n'
       '        # 之前前端拿不到它 —— 没有任何端点返回小节列表，于是「按小节看」\n'
       '        # 这件事在后端可做、前端无路可走（`papers.js` 也确实从不发 `?section=`）。\n'
       '        "sections": _sections_of(conn, paper_id),',
       '        "matched_sections": matched,')],
     "_probe_fulltext_has_sections", True, False),
    ("txt_path_drops_sections",
     [('            "source": "dpr_txt",\n            "chunks": 0,\n'
       '            "overlap_trimmed": False,\n'
       '            "sections": _sections_of(conn, paper_id),',
       '            "source": "dpr_txt",\n            "chunks": 0,\n'
       '            "overlap_trimmed": False,')],
     "_probe_txt_path_has_sections", True, False),
]


@pytest.mark.parametrize("tag, edits, probe_name, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, lib, tag, edits, probe_name, good, bad):
    db, conn = lib
    text = source
    for old, new in edits:
        assert old in text, (
            "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag)
        mutated = text.replace(old, new, 1)
        assert mutated != text, "变异没有生效（替换成了自己？）"
        text = mutated

    import app.backend.library as real
    try:
        base = _load("base", source)
        base.db_path = lambda: __import__("pathlib").Path(db)
        mut = _load(tag, text)
        mut.db_path = lambda: __import__("pathlib").Path(db)
        probe = globals()[probe_name]
        ctx = {"db": db, "conn": conn, "txt": _txt_path}
        assert probe(base, ctx) == good, "基线值对不上，变异测了也说明不了问题"
        assert probe(mut, ctx) == bad, (
            "实测症状对不上 —— 先怀疑变异有没有真的打进去")
    finally:
        for n in ("mutant_lib_base", "mutant_lib_%s" % tag):
            sys.modules.pop(n, None)
        sys.modules["app.backend.library"] = real


def test_production_source_untouched(source):
    with open(SRC, encoding="utf-8") as f:
        assert f.read() == source, "变异自测动了 app/backend/library 源码"
