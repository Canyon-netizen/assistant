# -*- coding: utf-8 -*-
"""`tests/scripts/test_doctor_proceedings_panel.py` — 体检的「登记 vs 行使」面板

## 为什么要有这个文件（2026-10-12）

真库实测：`pmlr` 6552 篇、`cvf` 4042 篇，**`chunk_basis` 全是 `api`**，
而 `backfill_proceedings.SOURCES` 里这两个源**早就登记了**、`preflight()`
也能逐源探活 —— 只是 `--prefix` 默认 `acl` 且 help 写着
「本机唯一可达的源」，于是那两条**从未被跑过**，缺口挂了数周。

⇒ 体检原来**完全看不出**这件事：它只报一个总体的「有全文 871/18749」，
而那个数里 ACL 的 4533 与 ICML/CVPR 的 0 **被平均掉了**。
⚠ 与「并排两个分母不同的数造成误读」是同一族，但方向相反：
这里是**总量把结构盖住了**。

## 这个面板量的是什么

「**登记了 N 个源，实际行使了几个**」这个**差**。
⚠ 只报「某源 0 篇」不够 —— 「没试过」和「试过但源坏了」在数据上长得一样，
处方完全相反（一个该去跑，一个该去修）。

## 判据强度说明

⚠ **不联网**：只读临时库，不碰真库。
⚠ 面板的报警条件是「登记在册 ∧ 有论文 ∧ 0 正文」，
  所以判据必须能造出这三种状态，并造出**不该报警**的那几种。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCTOR = ROOT / "scripts" / "papers" / "doctor_papers.py"
BACKFILL = ROOT / "scripts" / "papers" / "backfill_proceedings.py"


@pytest.fixture()
def m():
    spec = importlib.util.spec_from_file_location("_doc_mod", str(DOCTOR))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_doc_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def _lib(tmp_path, papers):
    """papers: [(id, source, chunk_basis 或 None, 有无 chunk)]

    ⚠⚠ 文件名**必须**是 `papers.db`：`check()` 里写死了
        `active_db = data_root() / "papers.db"`，
        所以 `_pure_check` 桩 `data_root()` 时目录里得有这个名字。
        我第一版建的是 `p.db` ⇒ active 指向不存在的文件
        ⇒ `active.papers=0` ⇒ 面板那一段 `continue` 掉了，
        而失败信息是「库里没有论文」，**完全指不到真正的原因**。
    """
    from db import connect
    c = connect(str(tmp_path / "papers.db"))
    for pid, src, cb, has_chunk in papers:
        meta = {"categories": {"task": ["x"]}}
        if cb is not None:
            meta["chunk_basis"] = cb
        c.execute("INSERT INTO papers (id,title,source,meta_json) VALUES (?,?,?,?)",
                  (pid, "T " + pid, src, json.dumps(meta)))
        if has_chunk:
            c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES (?,0,?)",
                      (pid, "body text " * 50))
    c.commit()
    c.close()
    return tmp_path / "papers.db"


# ── D1/D2 分组：带冒号的才算前缀，其余归 source ────────────────────────

def test_D1_只把带冒号的id当前缀(m, tmp_path):
    """⚠ **arXiv 的 id 没有冒号**（`2506.00253v3`）。
    无脑 `pid.split(":")[0]` 会把整条 id 当前缀 ⇒ 「每篇一行」的垃圾输出
    （我第一版就这样，真库跑出几百行 `✗ 2512.04752v2 ... 0.0%`）。
    """
    db = _lib(tmp_path, [
        ("acl:a-1", "official_proceedings", "fulltext", True),
        ("2506.00253v3", "arxiv", "api", True),
        ("2410.07877v1", "arxiv", "fulltext", True),
    ])
    rows = m._proceedings_coverage(db)["rows"]
    assert "acl" in rows, rows
    assert rows["acl"]["total"] == 1, rows
    # ⚠ arXiv 的三篇必须归到 source=arxiv 一组，**不能**各自成行
    assert "source=arxiv" in rows, rows
    assert rows["source=arxiv"]["total"] == 2, rows
    # ⚠ 整条 id 当键 = 一篇一行，必须一个都不许有
    assert not any("2506." in k or "2410." in k for k in rows), rows


# ── D3/D4 报警：登记 ∧ 有论文 ∧ 0 正文 ─────────────────────────────────

def test_D3_登记在册却零正文必须被点名(m, tmp_path):
    """**这就是本面板存在的理由**：ICML+CVPR 那 10594 篇。"""
    db = _lib(tmp_path, [
        ("acl:a-1", "official_proceedings", "fulltext", True),
        ("pmlr:p-1", "official_proceedings", "api", True),
        ("cvf:c-1", "official_proceedings", "api", True),
    ])
    r = m._proceedings_coverage(db)
    assert set(r["idle"]) == {"pmlr", "cvf"}, r
    assert r["registered_known"] is True, r
    assert "acl" not in r["idle"], r


def test_D4_有正文的源不得被点名(m, tmp_path):
    """排除对照：期望**恰好为空**。"""
    db = _lib(tmp_path, [
        ("acl:a-1", "official_proceedings", "fulltext", True),
        ("pmlr:p-1", "official_proceedings", "fulltext", True),
        ("cvf:c-1", "official_proceedings", "fulltext", True),
    ])
    r = m._proceedings_coverage(db)
    assert r["idle"] == [], r
    # ⚠ 配套第二口径：确保它**真的**扫到了东西，
    #   否则「压根没扫到」与「扫到了但判绿」在输出上完全一样。
    assert len(r["rows"]) == 3, r


# ── D5 报警的三个条件缺一不可 ─────────────────────────────────────────

def test_D5a_库里没有该源就不该报警(m, tmp_path):
    """⚠ 条件①：`registered` ∧ `有论文`。库为空时**不得**点名任何源 ——
    否则刚装好的空库会收到一条「2 个源没补正文」的假警报，
    而告警报的是不存在的事（与 CLAUDE.md 第 10 例同一族）。"""
    db = _lib(tmp_path, [("acl:a-1", "official_proceedings", "fulltext", True)])
    r = m._proceedings_coverage(db)
    assert r["idle"] == [], r


def test_D5b_未登记的源即便零正文也不点名(m, tmp_path, monkeypatch):
    """⚠ 条件②：只有**登记在册**的源，0 覆盖才是「该去跑它」的信号。
    未登记的源 0 覆盖是别的问题（多半是压根没那批论文）。"""
    db = _lib(tmp_path, [("weird:w-1", "official_proceedings", "api", True)])
    r = m._proceedings_coverage(db)
    assert "weird" not in r["idle"], r
    assert r["rows"]["weird"]["total"] == 1, r


def test_D6_读不到源定义时必须说读不到而不是编一个清单(m, tmp_path):
    """⚠ 条件③：源定义读不到时返回 `None` 且 `registered_known=False`。
    ⚠ **绝不能** fallback 成一个硬编码的 ["acl","pmlr","cvf"]——
    那是「看起来很专业的、其实是编的」，两边一漂移就永远查不出。

    ⚠⚠ **第一版这条判据是假的**：我把 `_registered_backfill_sources`
    整个 monkeypatch 成 `lambda: None` —— 那等于**把被测的那段代码
    从路径上移走了**，于是「生产函数失败时编清单」这个缺陷它根本碰不到
    （变异台 P5 臂判红 0 条，当场抓住）。
    ⇒ 现在改成**让生产函数自己失败**：把 `_ROOT` 指到一个没有
    `backfill_proceedings.py` 的空目录 ⇒ 它的 `except` 分支真被走到。
    """
    monkeypatch_root = tmp_path / "_no_such_root"
    (monkeypatch_root / "scripts").mkdir(parents=True)
    m._ROOT = monkeypatch_root          # ⚠ 直接改模块属性，不打桩那个函数
    assert m._registered_backfill_sources() is None, \
        "源文件不存在时却报出了前缀清单 —— 那是编出来的"
    db = _lib(tmp_path, [("pmlr:p-1", "official_proceedings", "api", True)])
    r = m._proceedings_coverage(db)
    assert r["registered"] is None, r
    assert r["registered_known"] is False, r
    assert r["idle"] == [], "读不到登记就不该点名 —— 那是编出来的结论"


# ── D7 口径：必须用 `_basis_of` 那个唯一判据 ───────────────────────────

def test_D7_登记列表必须来自生产脚本而非硬编码(m):
    """⚠ 「登记了哪些源」这个事实必须**读生产那份** `SOURCES`。
    硬编码一份列表 ⇒ 两边漂移时这个面板会安静地变成恒绿
    （与 `test_R12_三个源都要登记` 只查键存在是同一族）。"""
    reg = m._registered_backfill_sources()
    assert reg is not None, "读不到 backfill_proceedings.SOURCES"
    spec = importlib.util.spec_from_file_location("_bp_ref", str(BACKFILL))
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    assert reg == sorted(ref.SOURCES.keys()), (reg, sorted(ref.SOURCES.keys()))


def _pure_check(monkeypatch, m, db):
    """走**真 `check()`**，只桩掉其余真 IO。

    ⚠ 为什么不手拼 report dict：本轮第一版就是手拼的，
    `render()` 直接 `KeyError: 'path'` ——
    拼出来的形状不是生产形状，断言再漂亮也验不到接线。
    （沿用 `test_parse_coverage_report.py::_pure_check` 的做法。）
    """
    monkeypatch.setattr(m, "_dpr_source_alive",
                        lambda: {"root": "x", "top_level_files": 0,
                                 "readable_papers": 0})
    monkeypatch.setattr(m, "_source_health", lambda db: {"ok": True, "rows": 0})
    monkeypatch.setattr(m, "_fulltext_verbatim", lambda db: {"ok": True})
    monkeypatch.setattr(m, "_orphan_source_files",
                        lambda db, limit=12: {"ok": True, "total_txt": 0,
                                              "orphans": 0, "sample": []})
    monkeypatch.setattr(m, "_embed_leg_probe",
                        lambda: {"probed": False, "url": "", "reachable": False,
                                 "reason": "桩：不连网"})
    monkeypatch.setattr(m, "_pull_state",
                        lambda *a, **k: {"present": False, "path": "x",
                                          "ok": False})
    monkeypatch.setattr(m, "_in_git_tracked", lambda db: False)
    monkeypatch.setattr(m, "_ignored_by_git", lambda db: False)
    monkeypatch.setattr(m, "_in_dist", lambda: [])
    # ⚠ `check()` 用 `data_root()` 取 active 库 ⇒ 桩成我们造的那个，
    #   否则会去读**开发者本机的真库**，判据就依赖环境了。
    import core.paths as _paths
    monkeypatch.setattr(_paths, "data_root", lambda: db.parent)
    return m.check(str(db))


def test_D8_渲染必须把口径写出来(m, tmp_path, monkeypatch):
    """⚠⚠ 本面板说 `acl 4533/4613`，而下面老行说「有全文 871/18749」——
    两个数**看着自相矛盾**。它们口径不同（前者 `chunk_basis`，
    后者只数 `local_txt`，而补正文脚本从 PDF 在内存里解析、不落 txt）。
    ⚠ 不写出来就是「并排两个分母不同的数造成误读」——
    正是本文件自己第 20 行警告的那一族。"""
    db = _lib(tmp_path, [
        ("acl:a-1", "official_proceedings", "fulltext", True),
        ("pmlr:p-1", "official_proceedings", "api", True),
    ])
    txt = m.render(_pure_check(monkeypatch, m, db))
    assert "会议正文覆盖" in txt, txt[-1500:]
    # ⚠⚠⚠ **断言不能用「口径」这种常见词** ——
    #   pytest 的临时目录**用测试函数名命名**，而本函数名里就有「口径」：
    #   渲染出的 `[当前生效的库] /…/test_D8_渲染必须写出口径0/` 这行
    #   就把它满足了 —— **与被测代码毫无关系**，却让 P7 臂「删掉那一行」
    #   依然全绿（变异台第一轮 P7 判红 0 条、当场定位到这里）。
    # ⇒ 断言**只有那一行才有的标记**：`chunk_basis=fulltext`。
    assert "chunk_basis=fulltext" in txt, \
        "没写口径 ⇒ 与下面那个 local_txt 的数会被误读成矛盾"
    assert "pmlr" in txt, txt[-1500:]
    assert "backfill_proceedings.py" in txt, \
        "报警必须给出**可执行的下一步**，只喊「有个源没补」没人知道该干什么"