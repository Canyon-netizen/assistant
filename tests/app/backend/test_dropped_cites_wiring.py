# tests/app/backend/test_dropped_cites_wiring.py
# 用途：`dropped_cites`（纯引文块被剔掉的数量）必须**真的走到界面上**。
#
# ⚠⚠ 为什么这条要单独写一份（而不是并进 `test_dropped_refs_wiring.py`）：
#   那一份守卫**只查源码里有没有这个字段名**（grep 级）⇒
#   「字段在后端造出来了、但没接到聊天这条路上」它照样绿。
#   ⛔ 2026-10-20 实测：本轮把 `dropped_cites` 加进 `indexer/search.py` 后，
#   `chat.py` 里**一处都没有**（只有 `dropped_refs`）⇒ 过滤对用户仍是静默的，
#   而 `test_dropped_refs_wiring.py` 全绿 —— **绿灯盖住了断链**。
#
# ⚖ 判据分三层，强度递减但都必要：
#   ① **行为层**（强）：造一个临时真库，走**真实** `PaperRetriever` ⇒
#      断言 `retrieve_sources_detailed` 返回的每条 source 都带 `dropped_cites`
#      键（**0 时也带**），且 `status["dropped_cites"]` 报出剔掉的数量。
#   ② **接线层**（中）：断言 product 真的剔掉了那个纯引文块
#      （否则 ① 可能因为「一个都没剔」而恒绿）。
#   ③ **消费层**（弱，源码级）：断言前端 `js/chat.js` 读了 `dropped_cites`
#      并把它渲染出来 —— 本机没有 node，前端判据只能到源码级
#      （与项目既有范式 `test_dropped_refs_wiring.py` 一致）。
#
# ⚖ **尺子住在判据自己这里**：判据只断言**可观察的输出**，
#   不复用产品的判断函数（`looks_like_pure_citation` 等）⇒
#   产品改了口径时，本判据不会跟着一起漂。
"""纯引文块过滤的计数必须从检索层一路走到界面。"""
import pathlib
import re

import pytest

from app.backend import chat, config
from db import connect

PID = "2610.55555v1"

#: 正文块：正常散文，用来当「不该被剔」的对照。
BODY = ("Retrieval augmented generation combines a dense retriever with a "
        "generator. The retriever ranks passages so that the generator can "
        "ground its answer in the source document. " * 12)

#: 纯引文块：整块都是文献条目，且**小节名被写坏**（不是 References）。
#: ⚖ 这正是真库实测到的病根：论文 `2610.01936v2` 的 REFERENCES 段 55 块里
#:   只有 1 块的小节名叫 `'REFERENCES'`，其余被写成 `'Methods'`(49) /
#:   `'evaluation'`(5) ⇒ 按小节名判**结构上抓不到**。
#: ⚖ 内容形状：`Smith, J.` 这种「姓, 首字母.」≥2 处 ⇒ 命中内容侧判据。
#:   检索词 `augmented` 放在里面 ⇒ FTS 能召回它（这样它才会进候选池）。
CITE_BLOCK = ("augmented generation was studied by Smith, J. and Doe, A. in "
               "Proceedings of NeurIPS, 2020. Another one by Brown, K. "
               "appeared in ICML, 2021. More refs: Lee, D. ACL 2022.")


@pytest.fixture
def wired_db(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (PID, "Wiring Paper"))
    ids = []
    for seq, section, text in [
        (0, "1 Introduction", BODY),
        (1, "Methods", CITE_BLOCK),
    ]:
        cur = conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (PID, seq, text, section, max(1, len(text) // 4)))
        ids.append(cur.lastrowid)
        conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, PID))
    conn.commit()
    conn.close()
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    monkeypatch.setattr(config.config.llm, "context_window", 32768)
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
    return path, ids


# ── ① 行为层：字段必须真的到了 source 与 status ────────────────────────


def test_每条source都带dropped_cites键(wired_db):
    """⛔ 0 时也必须带这个键 —— 调用方不必写 `if "dropped_cites" in s`。"""
    _path, _ids = wired_db
    sources, _status = chat.retrieve_sources_detailed("augmented generation",
                                                       paper_id=PID)
    assert sources, "这个库里应当有命中"
    for s in sources:
        assert "dropped_cites" in s, \
            "source 里没有 dropped_cites 键 —— 调用方写 `in` 判断会走进错分支"


def test_status报出剔掉的纯引文块数(wired_db):
    """status 必须报出**数量**，而不是让过滤静默发生。"""
    _path, _ids = wired_db
    _sources, status = chat.retrieve_sources_detailed("augmented generation",
                                                      paper_id=PID)
    assert "dropped_cites" in status, \
        "status 里没有 dropped_cites —— 用户看不到「这次剔掉了什么」"
    assert status["dropped_cites"] >= 1, \
        "剔掉了纯引文块却报 %r" % status["dropped_cites"]


def test_status的dropped_cites等于命中里的最大值(wired_db):
    """口径与 `dropped_refs` 同构：每条 source 带的是**同一个**标量，
    status 取最大值 ⇒ 将来「每条可能不同」也稳。"""
    _path, _ids = wired_db
    sources, status = chat.retrieve_sources_detailed("augmented generation",
                                                      paper_id=PID)
    if sources:
        want = max(int(s.get("dropped_cites") or 0) for s in sources)
        assert status["dropped_cites"] == want


def test_source里的dropped_cites是真剔掉的数量(wired_db):
    """⛔⛔ **不能只断言「键存在」**。

    ⚖ `h.get("dropped_cites", 0)` 的兜底让两种坏法**长得一样**：
      ① 字段没接（恒 0） ② 真的一个都没剔（也是 0）
    ⇒ 「键存在」这条判据在①上**恒绿** ⇒ 它测不出断链。
    ⚖ 这个装置里确实剔掉了 **1** 块（那个小节名写坏的纯引文块），
      所以 source 里的值必须是 **1** —— 兜底出来的 0 立刻被抓。
    """
    _path, _ids = wired_db
    sources, _status = chat.retrieve_sources_detailed("augmented generation",
                                                       paper_id=PID)
    assert sources, "这个库里应当有命中"
    for s in sources:
        assert int(s.get("dropped_cites") or 0) == 1, \
            "source 里的 dropped_cites 应为 1（这个库剔了 1 块纯引文块），" \
            "实为 %r —— 字段没接到聊天这条路上？" % s.get("dropped_cites")


# ── ② 接线层：那个纯引文块真的被剔掉了（否则 ① 可能恒绿） ──────────────


def test_纯引文块真的不在展示面里(wired_db):
    """小节名写坏（`'Methods'`）也认得出来 ⇒ 内容侧判据真的在工作。"""
    _path, ids = wired_db
    sources, _status = chat.retrieve_sources_detailed("augmented generation",
                                                       paper_id=PID)
    got = {s.get("chunk_id") for s in sources}
    assert ids[1] not in got, "纯引文块还在展示面里 ⇒ 内容侧过滤没生效"
    assert ids[0] in got, "正文块被误伤了"


# ── ③ 消费层：前端真的读了它（源码级 —— 本机没有 node） ─────────────────


def test_前端真的读了dropped_cites():
    src = pathlib.Path(__file__).resolve().parents[3] / "app/frontend/js/chat.js"
    text = src.read_text(encoding="utf-8")
    assert "dropped_cites" in text, \
        "dropped_cites 在前端一处都没被读 —— 后端产出、前端不消费，" \
        "过滤对用户仍然是静默的"
    # 必须渲染出来，不能只是读进来不用。
    行 = [ln for ln in text.splitlines() if "dropped_cites" in ln]
    渲染 = [ln for ln in 行 if re.search(r"meta\.push|push\(", ln)]
    assert 渲染, \
        "dropped_cites 在 chat.js 里只被读取、没有进 meta.push ⇒ 界面上看不到"


def test_前端显示的字样说清是引文条目():
    """⚖ 不能与 `dropped_refs` 的文案混为一谈 ——
    两者是**不同的两档**（小节名判的 vs 内容判的）。"""
    src = pathlib.Path(__file__).resolve().parents[3] / "app/frontend/js/chat.js"
    text = src.read_text(encoding="utf-8")
    assert re.search(r"dropped_cites[\s\S]{0,400}引文", text), \
        "dropped_cites 的文案里没有「引文」二字 ⇒ 用户分不清剔掉的是" \
        "参考文献小节还是纯引文条目"
