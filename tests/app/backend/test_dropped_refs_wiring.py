"""后端聊天兼容接口的参考文献过滤。新版工作台由浏览器测试覆盖。"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHAT_PY = ROOT / "app" / "backend" / "chat.py"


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
