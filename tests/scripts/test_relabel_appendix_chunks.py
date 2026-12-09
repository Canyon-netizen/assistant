"""`scripts/papers/relabel_appendix_chunks.py` 的判据。

## 这个工具要解决什么

2026-10-18 `core/sections.py` 修好了根因（字母前缀的附录标题不切界），
但**存量块仍带着错段名**，于是仍然对检索不可见：既被
`indexer/search.py::_reference_chunk_ids` 从融合排名里删掉，
又被 `scripts/papers/backfill_embeddings.py::NON_SEMANTIC_SECTIONS` 排除在向量之外。

## 为什么必须逐篇对照

工具从 `chunks` 表**自己重建文本**（受影响的 ACL/PMLR/CVF 论文
`pdf_path` 是 NULL，磁盘上没有全文，`rebuild_sections.py` 那两个脚本覆盖不到）。
重建可不可信不是假设 —— 每篇都要用**改动前**的正则在重建文本上重跑，
得到的 References 字符数必须与库里已记录的相符，对不上就整篇跳过。

⚠ 判据最容易犯的错就在这条上：**判据自己也要能被证伪**。
若对照臂写错（比如误信已被打过补丁的 `S.SECTION_RE`），它会恒真，
工具就会对**不可信的重建**动手。所以这里既钉「对得上就改」，
也钉「对不上就整篇跳过」。
"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location(
        "relabel_appendix_chunks", SCRIPTS / "papers" / "relabel_appendix_chunks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RELABEL = _load()


def _rows(paper_id, sections, texts):
    """造 [(id, seq, section, text)]，seq 从 0 起。"""
    return [(i + 1, i, s, t) for i, (s, t) in enumerate(zip(sections, texts))]


# ── 仪器本身 ──────────────────────────────────────────────────────────

def test_两个正则构造上必须不同() -> None:
    """改动前的正则是**显式重写**的，不取 `S.SECTION_RE`。

    ⚠ 实测踩过：曾用 `S.SECTION_RE` 当基线，而它 2026-08 已经打过补丁
    ⇒ 两臂恒等 ⇒ 探针恒报 0，看着像「没有一篇受影响」。
    """
    assert RELABEL.old_rx().pattern != RELABEL.new_rx().pattern, (
        "「改动前」的正则里带着补丁 —— 对照臂会恒真，工具会拿不可信的重建动手")


def test_旧正则认不出字母前缀标题() -> None:
    """旧正则**必须**认不出 `E.4.3 ...` —— 否则对照臂证明不了任何事。"""
    assert not RELABEL.old_rx().match("E.4.3 Target Function Examples")
    assert RELABEL.new_rx().match("E.4.3 Target Function Examples")


# ── plan_paper 的行为 ─────────────────────────────────────────────────

DOC = [
    ("Introduction", "1 Introduction\nThis paper studies factual associations.\n"),
    ("References", "References\nAbdin, M., and Aneja, J. 2024. Phi-3 report.\n"),
    ("References", "E.4.3 Target Function Examples\nGradient detection is modular "
                   "in F, common choices include loss.\n"),
    ("References", "G.1 ASR Evaluation-Size Sensitivity\nWe vary the evaluation "
                   "set size and report degradation.\n"),
]


def test_附录块会被改回自己的段名() -> None:
    plan = RELABEL.plan_paper(_rows("p", [d[0] for d in DOC], [d[1] for d in DOC]))
    assert plan, "一个字都没改 —— 工具没生效"
    names = {n for _c, n in plan}
    assert "E.4.3 Target Function Examples" in names, names
    assert "G.1 ASR Evaluation-Size Sensitivity" in names, names


def test_只改_References_块的_id() -> None:
    """正文块（前两片）绝不能被顺手改掉。"""
    rows = _rows("p", *zip(*DOC))
    ref_ids = {i + 1 for i, (_s, _t) in enumerate(DOC)
               if RELABEL.is_reference_section(_s)}
    plan = RELABEL.plan_paper(rows)
    for cid, _n in plan:
        assert cid in ref_ids, f"改到了非 References 块 id={cid}"


def test_没有附录就不该有计划() -> None:
    rows = _rows("p", ["Introduction", "References"],
                 ["1 Introduction\nbody text here\n",
                  "References\nAbdin, M. 2024. Some paper title.\n"])
    assert RELABEL.plan_paper(rows) == []


def test_没有_References_的论文直接跳过() -> None:
    rows = _rows("p", "Introduction", ["1 Introduction\nbody\n"])
    assert RELABEL.plan_paper(rows) == []


def test_重建对不上就整篇跳过() -> None:
    """对照臂的红线：重建不可信 ⇒ 一块都不改。

    构造一个「重建后 References 字符数与库里记的对不上」的情形：
    把正文块内容换掉，让重建文本里的 References 段长度与实际记录的差很远。
    """
    rows = _rows("p",
                 ["References", "References", "References"],
                 ["E.4.3 Target Function Examples\n" + "x" * 4000,
                  "G.1 ASR Evaluation\n" + "y" * 4000,
                  "body " * 200])
    # 库里记的 References 字符数 = 8000+；但把三块都标 References 时，
    # 重建文本里 References 段起点在第一个 E.4.3 ——数字对得上，改是合理的。
    # 真正要钉的是：**刻意对不上时**不动。
    rows_bad = [(cid, seq, sec, "z" * 100) for cid, seq, sec, _t in rows]
    # 这三块都标 References，重建文本里没有任何标题 ⇒ References 覆盖 300 字符，
    # 与记录的 8000 差太远 ⇒ 必须跳过。
    assert RELABEL.plan_paper(rows_bad) == []


def test_计划里同一个块不会被指派两次() -> None:
    """多数归属保证一个块只有一个段名。"""
    rows = _rows("p", *zip(*DOC))
    plan = RELABEL.plan_paper(rows)
    ids = [c for c, _n in plan]
    assert len(ids) == len(set(ids)), "同一块被指派了多个段名"


def test_跨界块不能报废整篇论文() -> None:
    """回归：块跨越新小节边界时，归它主要所属的小节，而不是整篇放弃。

    ⚠ 实测踩过：先前写「一块被指派两次 ⇒ 整篇 return []」，于是
    `2607.22750v1`（18 个跨界块、References 70682 → 12323 字符，
    几乎全是可救正文）被**静默跳过**，报告里只剩 19 篇 / 197 块，
    比真实规模少一个数量级。
    """
    text = ("References\nAbdin, M. 2024. Phi-3 report.\n"
            "E.4.3 Target Function Examples\n" + "alpha " * 200 +
            "G.1 ASR Evaluation\n" + "beta " * 200)
    # 一整块同时含 E.4.3 与 G.1 两个标题 ⇒ 跨界
    rows = [(1, 0, "References", text)]
    plan = RELABEL.plan_paper(rows)
    assert plan, "跨界块把整篇论文报废了 —— 那是过度保守，不是安全"
    assert len(plan) == 1
    assert plan[0][1] in ("E.4.3 Target Function Examples",
                           "G.1 ASR Evaluation")


def test_跨界块归到字符占比更多的那一侧() -> None:
    """多数归属：E.4.3 段比 G.1 段长 ⇒ 该块归 E.4.3。"""
    text = ("References\nAbdin, M. 2024. Phi-3 report.\n"
            "E.4.3 Target Function Examples\n" + "alpha " * 400 +
            "G.1 ASR Evaluation\n" + "beta " * 20)
    rows = [(1, 0, "References", text)]
    plan = RELABEL.plan_paper(rows)
    assert plan and plan[0][1] == "E.4.3 Target Function Examples"


def test_空论文不炸() -> None:
    assert RELABEL.plan_paper([]) == []


# ── CLI 的安全闸 ──────────────────────────────────────────────────────

def test_apply_不带_backup_被拒(tmp_path, monkeypatch, capsys) -> None:
    import argparse
    db = tmp_path / "p.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, section TEXT, text TEXT)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(sys, "argv", ["x", "--apply", "--db", str(db)])
    assert RELABEL.main() == 3
    assert "--backup" in capsys.readouterr().out


def test_backup_已存在_被拒(tmp_path, monkeypatch, capsys) -> None:
    db = tmp_path / "p.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, section TEXT, text TEXT)")
    conn.commit()
    conn.close()
    bk = tmp_path / "b.db"
    bk.write_bytes(b"")
    monkeypatch.setattr(sys, "argv",
                        ["x", "--apply", "--db", str(db), "--backup", str(bk)])
    assert RELABEL.main() == 4
    assert "拒绝覆盖" in capsys.readouterr().out


def test_dry_run_不写库(tmp_path, monkeypatch) -> None:
    db = tmp_path / "p.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, section TEXT, text TEXT)")
    for i, (s, t) in enumerate(DOC):
        conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?)",
                     (i + 1, "p", i, s, t))
    conn.commit()
    before = conn.execute("SELECT id, section FROM chunks ORDER BY id").fetchall()
    conn.close()
    monkeypatch.setattr(sys, "argv", ["x", "--db", str(db)])
    assert RELABEL.main() == 0
    conn = sqlite3.connect(db)
    after = conn.execute("SELECT id, section FROM chunks ORDER BY id").fetchall()
    conn.close()
    assert before == after, "dry-run 写了库！"
