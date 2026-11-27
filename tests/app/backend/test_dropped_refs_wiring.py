#!/usr/bin/env python3
# tests/app/backend/test_dropped_refs_wiring.py
#
# `dropped_refs` 从加出来到**用户看得见**，整条链都得通。
#
# 背景（2026-10-02）：这个字段在 `indexer/search.py` 里加出来时，
# 只出现在 `/search` 的响应里。而 `chat.py:769` 的注释自己写着
# 「本端点目前没有任何前端消费方」—— 也就是说
#
#     grep dropped_refs app/backend/chat.py app/frontend/*.js  →  0 处
#
# **用户真正用的聊天那条路上，这个字段根本没通电。**
# 与其同形的缺陷 chat.py:730 的注释当天就写过：
# 「消费者写好了不代表字段通电」。
#
# 这组用例分三层，缺一层就会漏掉上面那种断链：
#   1. retrieve() 真的产出这个字段（已由 test_reference_filter.py 守，这里只确认接线）
#   2. chat.py 的 source 里带着它
#   3. 前端真的读它 —— **结构守卫**：字段在后端有、前端不读 = 又一次静默
"""dropped_refs 必须真的走到界面上。"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHAT_PY = ROOT / "app" / "backend" / "chat.py"
CHAT_JS = ROOT / "app" / "frontend" / "js" / "chat.js"
PAPERS_JS = ROOT / "app" / "frontend" / "js" / "papers.js"


# ── 1. 检索器真的产出这个字段 ──

def test_检索结果每条都带dropped_refs(tmp_path):
    """0 时也带键 —— 调用方不必写 `if "dropped_refs" in h`。

    这条不成立的话，下游 chat.py 的 `h.get("dropped_refs", 0)`
    就会把「没有这个字段」和「剔了 0 条」混成同一个 0。
    """
    from indexer.search import PaperRetriever
    from db import connect
    from indexer.search import cjk_segment
    p = tmp_path / "d.db"
    c = connect(str(p))
    c.execute("INSERT INTO papers (id,title) VALUES ('a1','A')")
    cur = c.execute("INSERT INTO chunks (paper_id,seq,text,section) "
                    "VALUES ('a1',0,'attention body','1 Introduction')")
    c.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
              (cjk_segment("attention body"), cur.lastrowid, "a1"))
    c.commit(); c.close()
    hits = PaperRetriever(db_path=str(p)).retrieve("attention", top_k=3)
    assert hits, hits
    for h in hits:
        assert "dropped_refs" in h, "0 时也必须带这个键"
        assert h["dropped_refs"] == 0


# ── 2. chat.py 的 source 里带着它 ──

def test_chat的source里带着dropped_refs():
    src = CHAT_PY.read_text(encoding="utf-8")
    assert '"dropped_refs"' in src, \
        "chat.py 的 source 字典里没有 dropped_refs —— 聊天这条路断链了"
    # 确认是在 source 字典**内部**取，而不是只在注释里提到
    行 = [ln for ln in src.splitlines() if '"dropped_refs"' in ln]
    assert any("h.get(" in ln for ln in 行), \
        "只找到字面量、没找到从检索结果取值：%s" % 行


def test_chat的status里也记了它():
    """status 描述整次检索，source 描述单条 —— 两个层次都要有。

    注：目前两个调用点用的都是 `retrieve_sources()`（列表视图），
    status 被丢掉了。所以**界面上能看到的只有 source 上那一份**，
    status 这份是给程序化调用方的。这条钉住的是「它存在」，
    不是「它一定到得了界面」。
    """
    src = CHAT_PY.read_text(encoding="utf-8")
    assert re.search(r'status\["dropped_refs"\]\s*=', src), \
        "status 里没有记 dropped_refs"


# ── 3. 前端真的读它（结构守卫）──

def test_前端真的读了dropped_refs():
    """⚠ 这一条是本文件的核心。

    字段在后端产出、前端不读 = 用户永远看不到，而所有后端测试照样全绿。
    2026-10-02 那个断链就是这么发生的：不是谁写错了，
    是**没人检查「加出来的字段有没有人读」**。
    """
    有 = []
    for p in (CHAT_JS, PAPERS_JS):
        if not p.exists():
            continue
        if "dropped_refs" in p.read_text(encoding="utf-8"):
            有.append(p.name)
    assert 有, (
        "dropped_refs 在前端一处都没被读 —— 后端产出、前端不消费，"
        "等于没通电。（chat.py:730 的注释当天就写过这句话）")


def test_前端不是只在注释里提到它():
    """把字段名写进注释不算消费。判据：有一行真的在读它。"""
    src = CHAT_JS.read_text(encoding="utf-8")
    读的 = [ln for ln in src.splitlines()
            if "dropped_refs" in ln and not ln.strip().startswith("//")
            and not ln.strip().startswith("*") and not ln.strip().startswith("/*")]
    assert 读的, "全是注释，没有一行真的读它"


def test_显示用的是中文而不是原始字段名():
    """这个坑 chat.js:243 的注释自己记过：英文枚举值直接漏到界面上。"""
    src = CHAT_JS.read_text(encoding="utf-8")
    命 = [ln for ln in src.splitlines() if "dropped_refs" in ln and "meta.push" in ln]
    assert 命, "没有把它 push 进 meta 行"
    assert re.search(r"[一-鿿]", 命[0]), \
        "显示的是原始字段名/数字，没有中文说明：%s" % 命[0].strip()


# ── 4. 措辞不许撒谎 ──

def test_说剔掉的是参考文献而不是泛指的命中():
    """写「已剔除 12 条」而不说是哪一类，用户会以为少了 12 条相关论文。"""
    src = CHAT_JS.read_text(encoding="utf-8")
    命 = [ln for ln in src.splitlines() if "dropped_refs" in ln and "meta.push" in ln]
    assert "参考文献" in 命[0], \
        "没说清剔掉的是参考文献：%s" % 命[0].strip()
