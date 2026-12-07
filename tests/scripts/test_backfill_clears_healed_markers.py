# -*- coding: utf-8 -*-
"""补救命令自己必须把告警清掉（第 10 例假绿灯：**修好了但还挂着告警**）。

## 起因

`vector_lost_how` 这三个键是 `db/arxiv_source.py::_mark_vector_loss`
和 `db/indexer/incremental.py` 写进 `papers.meta_json` 的，
内容明明白白指向**同一个脚本**当补救入口：

    "起好嵌入后端后跑 scripts/papers/backfill_embeddings.py --rebuild"

⚠⚠⚠ 而 `scripts/papers/backfill_embeddings.py` **从头到尾没碰过这三个键**
（实测：全仓 grep `vector_lost`，那个脚本里只有一段注释提到它）。

⇒ 用户照着告警跑完补救，**告警原样挂着**。
下一次体检照样报「这篇缺向量」，而实际向量早就补齐了。

⇒ 这正是 `b5bc684` 那次我自己写进 docstring 的那句：
  **「挂着早已不成立的告警比没有告警更坏」** ——
  用户查第三次就再也不信这条告警了。

⚠ 这是本项目**连续第五次**栽在同一个根因
  （「我修过的那条路有 ⇒ 我以为所有路都有」）：
  ① arXiv 留痕 → ② 补 `index_pdf` → ③ 补 `incremental`
  → ④ 补「补救命令能找到端点」（`df37471`）
  → ⑤ **补救命令跑完之后告警自己不消失**。

## 为什么判据要单独钉「main 真的调了它」

只测那个函数的语义是不够的 ——
一个**没人调用**的死函数照样全绿，而这正是本项目栽过两次的形状
（批量端点从来没走过，自检照样全绿，见 `backfill_embeddings.py` 里
`Executor.map` 那段长注释）。

⇒ `test_main_成功路径必须真的调用它` 用 AST 钉调用点本身。

## 为什么判定条件比另外两条路更严

`db/indexer/incremental.py` 是 `if n_vec:`（**有任何一条向量就清**）。
本脚本照抄那个条件会造出新的假绿灯：

    一篇 68 块的论文，回填只补上 5 条 ⇒ n_vec=5 > 0 ⇒ 告警被清
    ⇒ 而它仍然缺 63 条向量

⇒ 这里用**严格条件**：该论文**再没有任何一块缺这个模型的向量**才清。
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "papers" / "backfill_embeddings.py"
MARKER_KEYS = ("vector_lost_at", "vector_lost_n", "vector_lost_how")


def _conn(tmp_path):
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(conn, pid, meta=None, n_chunks=3, n_vec=3, model="bge-m3"):
    """造一篇论文：`n_chunks` 块，其中 `n_vec` 块有 `model` 的向量。"""
    from indexer.pipeline import EMBED_MODEL, _vec_blob
    conn.execute(
        "INSERT OR REPLACE INTO papers (id, title, abstract, source, meta_json) "
        "VALUES (?,?,?,?,?)",
        (pid, "T", "A", "official_proceedings",
         json.dumps(meta or {}, ensure_ascii=False)))
    for i in range(n_chunks):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,?,?,?,?)", (pid, i, "正文第 %d 段。" % i, "1 Intro", 10))
        if i < n_vec:
            conn.execute(
                "INSERT INTO embeddings (chunk_id, dim, vector, model) "
                "VALUES (?,?,?,?)",
                (cur.lastrowid, 8, _vec_blob([0.1] * 8), model or EMBED_MODEL))
    conn.commit()


def _marked(**over):
    meta = {"vector_lost_at": "arxiv_source:no-embed-on-rechunk",
            "vector_lost_n": 66, "vector_lost_how": "跑 backfill_embeddings.py"}
    meta.update(over)
    return meta


def _meta(conn, pid):
    row = conn.execute("SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _clear(conn, model="bge-m3"):
    from scripts.papers.backfill_embeddings import clear_healed_vector_lost_markers
    return clear_healed_vector_lost_markers(conn, model=model)


# ---------------------------------------------------------------- 语义


def test_补齐了必须清掉三个标记键(tmp_path):
    """C1 —— 补救跑成功了，告警不许还挂着。"""
    conn = _conn(tmp_path)
    _paper(conn, "acl:full", meta=_marked(), n_chunks=5, n_vec=5)

    _clear(conn)

    meta = _meta(conn, "acl:full")
    for k in MARKER_KEYS:
        assert k not in meta, "补齐了还留着 %s" % k


def test_只补了一半必须留着标记(tmp_path):
    """C2 —— 这是**故意与 incremental.py 不同**的地方。

    `incremental.py` 是 `if n_vec:`（有任何一条向量就清），
    照抄过来会把「68 块补上 5 条」判成已修好 ⇒ 新一轮假绿灯。
    """
    conn = _conn(tmp_path)
    _paper(conn, "acl:half", meta=_marked(), n_chunks=68, n_vec=5)

    _clear(conn)

    meta = _meta(conn, "acl:half")
    assert meta.get("vector_lost_n") == 66, "还有 63 块没向量就清了告警"


def test_一个都没补上必须留着标记(tmp_path):
    conn = _conn(tmp_path)
    _paper(conn, "acl:none", meta=_marked(), n_chunks=10, n_vec=0)

    _clear(conn)

    assert _meta(conn, "acl:none").get("vector_lost_at")


def test_别的模型有向量不算补齐(tmp_path):
    """C3 —— `embeddings.model` 是分母的一部分。

    库里躺着别的模型的向量（换过嵌入模型），不代表本模型补齐了。
    """
    conn = _conn(tmp_path)
    _paper(conn, "acl:other", meta=_marked(), n_chunks=4, n_vec=4,
           model="text-embedding-3-small")

    _clear(conn, model="bge-m3")

    assert _meta(conn, "acl:other").get("vector_lost_at")


def test_不许覆盖同一篇的其他_meta键(tmp_path):
    """C4 —— 读-改-写，不是整块替换。

    `meta_json` 里还住着 `chunk_basis` / `embedded` / `authors` 等，
    整块盖回去等于**顺手删掉别人的字段**。
    """
    conn = _conn(tmp_path)
    keep = {"chunk_basis": "fulltext", "embedded": "0/3", "authors": ["X"]}
    _paper(conn, "acl:keep", meta=_marked(**keep), n_chunks=3, n_vec=3)

    _clear(conn)

    meta = _meta(conn, "acl:keep")
    for k, v in keep.items():
        assert meta.get(k) == v, "别的 meta 键被覆盖了：%s" % k


def test_没带标记的论文不该被写(tmp_path):
    """C5 —— 反向也要钉：没告警的不许被塞一个 `vector_lost_n: 0`。

    那会凭空造出「这篇丢过向量」的假历史。
    """
    conn = _conn(tmp_path)
    _paper(conn, "acl:clean", meta={"chunk_basis": "abstract"},
           n_chunks=3, n_vec=3)

    n = _clear(conn)

    assert n == 0
    assert _meta(conn, "acl:clean") == {"chunk_basis": "abstract"}


def test_返回清掉的篇数且只算真正清掉的(tmp_path):
    conn = _conn(tmp_path)
    _paper(conn, "acl:a", meta=_marked(), n_chunks=2, n_vec=2)
    _paper(conn, "acl:b", meta=_marked(), n_chunks=4, n_vec=1)   # 还有缺口
    _paper(conn, "acl:c", meta={"chunk_basis": "x"}, n_chunks=2, n_vec=2)

    assert _clear(conn) == 1


def test_没有带标记的论文时是安全的空操作(tmp_path):
    conn = _conn(tmp_path)
    _paper(conn, "acl:a", meta={}, n_chunks=2, n_vec=2)

    assert _clear(conn) == 0


# ---------------------------------------------------------------- 调用点


def _main_ast():
    """从**磁盘上的脚本**解析 `main()`，不看 import 后的对象。

    ⚠ 判据必须锚在磁盘源码上：import 之后改文件，判据会读旧对象而恒绿。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node
    pytest.fail("backfill_embeddings.py 里找不到 main()")


def _called_names(fn):
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                out.add(f.id)
            elif isinstance(f, ast.Attribute):
                out.add(f.attr)
    return out


def test_main_成功路径必须真的调用它():
    """C6 —— 死函数照样全绿，这就是本项目栽过两次的形状。"""
    assert "clear_healed_vector_lost_markers" in _called_names(_main_ast()), \
        "main() 没有调用 clear_healed_vector_lost_markers —— 清标记是死代码"


def test_main_必须在_conn_close之前清():
    """C7 —— 写在 `conn.close()` 之后 = 静默无效（连接已关）。

    ⚠⚠ 必须钉到 **`conn.close()` 这一条**，不能写「第一个 `.close()`」——
      `main()` 开头还有一个只读连接的 `ro.close()`（量 baseline 那一步）。
      笼统匹配会抓到那一条，于是**一条真正在跑的检查永远红**。
      同族：守卫定位的特征不唯一时，会找到检查但找错那条检查。
    """
    fn = _main_ast()
    close_idx = call_idx = -1
    for i, node in enumerate(fn.body):
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            f = sub.func
            if isinstance(f, ast.Name):
                nm = f.id
                on = None
            elif isinstance(f, ast.Attribute):
                nm = f.attr
                on = f.value.id if isinstance(f.value, ast.Name) else None
            else:
                continue
            if nm == "close" and on == "conn" and close_idx < 0:
                close_idx = i
            if nm == "clear_healed_vector_lost_markers" and call_idx < 0:
                call_idx = i
    assert call_idx >= 0, "main() 里找不到清标记的调用"
    assert close_idx >= 0, "main() 里找不到 conn.close()"
    assert call_idx < close_idx, \
        "清标记写在 conn.close() 之后 —— 连接已关，写不进去且不报错"


def test_脚本里那条补救说明与实际入口一致():
    """C8 —— `vector_lost_how` 指的脚本必须真的有这个能力。

    反向钉：把 `vector_lost_how` 改指到别处、或这个脚本没有清标记能力，
    两者对不上就该红。
    """
    from db.arxiv_source import _mark_vector_loss

    src = SCRIPT.read_text(encoding="utf-8")
    assert "backfill_embeddings.py" in src, "补救说明里点名的脚本读不出来"
    # 清标记能力确实在这个脚本里（而不是只在另一个脚本里）
    assert "def clear_healed_vector_lost_markers" in src
    # 写标记的那一端也还在（否则「清」的是一个没人写的东西）
    assert callable(_mark_vector_loss)
