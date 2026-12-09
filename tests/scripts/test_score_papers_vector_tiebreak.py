#!/usr/bin/env python3
"""判据：并列块内的向量二次排序（`--tiebreak-vector`）。

## 为什么必须钉住这几条

`total = 0.6×tag + 0.4×venue`，两个输入都是**离散小词表**
⇒ 真库 18698 篇只产生 6 个 `total` 值，最大一块**并列 9334 篇（49.9%）**。
`vector_scores_for` + `--tiebreak-vector` 就是补在那个缺口上的连续量。

1. **取论文各块的「最大」余弦，不是平均** —— 平均会把「一个块极相关、
   其余不相关」的论文拉平，而那正是检索场景里最该被召回的论文。
2. **端点不可用时抛异常，绝不返回空 dict** —— 空 dict 会让调用方以为
   「这些论文余弦都是 0」，同分块全部退回原序，输出与**没开开关一模一样**
   ⇒ 用户无从判断连续量到底生效没。这是本项目反复治的那族：降级被
   渲染成正常。
3. **CLI 层必须把失败说出来**（`tiebreak_vector=false` + `tiebreak_note`
   非空），且**不得**偷偷改变名次。
4. **余弦相同处必须保持原序** —— 排序必须稳定，否则同分论文的名次
   会随运行跳动。
5. **`total` 的口径不得因为加了排序键而改变**。

## ⚠ 两条自证纪律

**① 不许把生产排序在判据里重抄一遍。** 第一版第 ④ 条在测试里写了一份
`sorted(key=...)` 然后断言它排得对 —— 那证明的是「我抄的那份 key 是对的」，
生产里那行 `sorted` 改成 `reverse=False` 判据照样全绿。⇒ ④⑤⑥ 一律走
**真实 `main()`**（`--json`），断言打印出来的名次。

**② mock 比真的宽松 = 判据给生产 bug 开绿灯。** `_FakeRetriever` 用
`(*a, **k)` 收下任何调用 ⇒ 真实的 `PaperRetriever.__init__` 若改了签名、
`vector_scores_for` 照旧这么调，判据**测不出来**。⇒ 第 ⑦ 条用
`inspect.signature().bind()` 对真签名做静态约束。
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import math
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import (  # noqa: E402
    main, score_paper, vector_scores_for,
)

_SRC = _ROOT / "scripts" / "papers" / "score_papers.py"

# ⚠⚠ venue 的官方标记是**正向列举**（OFFICIAL_MARKERS），写
#   `{"evidence": "official"}` **一个都匹配不上** ⇒ 落到 self_reported
#   （权重 0.30）⇒ total = 0.675 而非 0.85 ⇒ 「三篇 total 全同」这个
#   夹具前提会**静默不成立**，判据变成在测别的东西。必须用真标记。
_TIE_META = ('{"categories": {"task": ["llm_reasoning"]},'
             ' "venue_status": {"evidence": "acl_anthology_official"}}')


def _vec(*xs):
    n = math.sqrt(sum(x * x for x in xs)) or 1.0
    return [x / n for x in xs]


def _mkdb(tmp_path, chunks, meta=_TIE_META, ids=("A", "B", "C", "D")):
    """最小库：papers(id,title,meta_json) + chunks + embeddings。

    chunks: [(chunk_id, paper_id, vec)]
    """
    db = Path(tmp_path) / "p.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL,
                                 vector BLOB NOT NULL, model TEXT NOT NULL);""")
    con.executemany("INSERT INTO papers VALUES(?,?,?)",
                    [(i, "t" + i, meta) for i in ids])
    con.executemany("INSERT INTO chunks VALUES(?,?,?)",
                    [(c, p, "x" * 100) for c, p, _ in chunks])
    for cid, _pid, v in chunks:
        con.execute("INSERT INTO embeddings VALUES(?,?,?,?)",
                    (cid, len(v), struct.pack("<%df" % len(v), *v), "bge-m3"))
    con.commit()
    con.close()
    return db


class _FakeRetriever:
    """顶掉 `indexer.search.PaperRetriever` —— 判据绝不真连网络。

    ⚠ 签名故意**写死**（不是 `*a, **k`）：宽松签名会掩盖真类的签名变更。
    第 ⑦ 条再用 `inspect.signature` 对真类做一次静态绑定，把这个洞堵上。
    """
    qvec = None

    def __init__(self, db_path, embed_model="bge-m3", ollama_url=None):
        self.ollama_url = ollama_url or "http://fake"
        self.qvec = _FakeRetriever.qvec

    def _embed_query(self, q):
        return self.qvec


def _patch_qvec(monkeypatch, qvec):
    import indexer.search as S
    monkeypatch.setattr(S, "PaperRetriever", _FakeRetriever)
    _FakeRetriever.qvec = qvec


def _patch_dead_endpoint(monkeypatch):
    class _Dead(_FakeRetriever):
        def _embed_query(self, q):
            return None
    import indexer.search as S
    monkeypatch.setattr(S, "PaperRetriever", _Dead)


def _json_block(raw: str) -> dict:
    """从 stdout 里抠出 `--json` 那段。

    ⚠ 不能假设 stdout 是纯 JSON：开关的生效/失败说明打在 JSON **之前**
       （`print("同分块内已按…")` / `print(vec_err)`），这正是要断言的东西。
    """
    i = raw.index('{\n  "tags"')
    return json.loads(raw[i:])


def _run(argv):
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(argv)
    return rc, buf.getvalue()


# ── ① 取最大余弦，不是平均 ────────────────────────────────────────
def test_取各块最大余弦而不是平均(tmp_path, monkeypatch):
    # 查询方向 (1,0)。A 有一块几乎平行 (1,0)、另一块正交 (0,1)
    #   ⇒ 平均 0.5、最大 1.0 —— 两者必须区分开，否则这个判据没分辨力。
    db = _mkdb(tmp_path,
               [(1, "A", _vec(1.0, 0.0)), (2, "A", _vec(0.0, 1.0)),
                (3, "B", _vec(0.7, 0.7))],
               ids=("A", "B"))
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    got = vector_scores_for(db, ["A", "B"], "q")
    assert got["A"] > 0.99, "A 应取到最大余弦≈1.0（平均只有 0.5），实测 %r" % got["A"]
    assert got["B"] < 0.8, "B 只有一块，余弦应≈0.707，实测 %r" % got["B"]
    assert got["A"] > got["B"], "多块论文要靠**最好那块**排前面，平均会把它拉平"


# ── ② 端点不可用必须抛异常，不能静默返回空 dict ──────────────────
def test_端点不可用时抛异常而非返回空dict(tmp_path, monkeypatch):
    db = _mkdb(tmp_path, [(1, "A", _vec(1, 0))], ids=("A",))
    _patch_dead_endpoint(monkeypatch)
    try:
        got = vector_scores_for(db, ["A"], "q")
    except RuntimeError as e:
        msg = str(e)
        assert "PAPER_EMBED_URL" in msg or "查询向量" in msg, \
            "异常必须说清处方，实测 %s" % e
        return
    raise AssertionError(
        "拿不到查询向量时返回了 %r 而不是抛异常 ⇒ 调用方会把「没算」"
        "当成「余弦都是 0」，同分块静默退回原序" % (got,))


# ── ③ total 口径不变：余弦是排序键，不是分数的一部分 ──────────────
def test_加向量排序不改变total口径():
    import ast
    a = score_paper(_TIE_META, True, ["llm_reasoning"], None, "A")
    assert a.total == 1.0, "夹具前提：tag=1.0 × official=1.0 ⇒ total=1.0，实测 %r" % a.total
    b = score_paper(_TIE_META, True, ["llm_reasoning"], None, "B")
    assert a.total == b.total, "同标签同 venue ⇒ total 必须完全相同"

    # ⚠ 2026-10-19：`score_paper` 搬进了 `core/research_rank.py`
    #   （CLI 与论文库排序档要共用同一份公式 ⇒ 定义只能有一处）
    _CORE_SRC = _ROOT / "core" / "research_rank.py"
    fn = {n.name: n for n in ast.parse(_CORE_SRC.read_text(encoding="utf-8")).body
          if isinstance(n, ast.FunctionDef)}["score_paper"]
    src = ast.unparse(fn)
    assert "vector_scores_for" not in src, \
        "score_paper 不该知道余弦 —— 它是**排序键**，不是分数的一部分"
    # ⚠⚠ 2026-10-19 口径改了（用户拍板「A 相关优先」）：
    #   `total = W_TAG×tag_score + W_VENUE×vweight + W_BASIS×bweight`
    #   ⇒ 这条**照旧**钉住「公式写在函数体里」，只是三个系数换了。
    #   ⚖ 仍然禁止 `vector_scores_for` 出现在 `score_paper` 里 ——
    #   余弦是**排序键**，不是分数的一部分。
    assert "W_TAG * tag_score + W_VENUE * vweight" in src, \
        "total 的公式必须原样保留（三个系数不许被顺手改）"


# ── ④ 并列内按余弦定序（**走真实 main()**，不在判据里重抄排序）─────
def test_真实CLI并列内按余弦降序且同值保原序(tmp_path, monkeypatch):
    # 查询方向 (1,0) ⇒ 块向量与它的点积就是余弦。
    # 四篇 total 全同 0.85（0.6×1 + 0.25×1 + 0.15×0，2026-10-19 新口径）；
    # 余弦 A 0.98 > B 0.90 > C 0.70 = D 0.70
    #   ⇒ 期望 A、B、C、D；C/D 余弦相同 ⇒ 靠**稳定排序**保原序。
    db = _mkdb(tmp_path,
               [(1, "A", _vec(0.98, 0.199)), (2, "B", _vec(0.90, 0.436)),
                (3, "C", _vec(0.70, 0.714)), (4, "D", _vec(0.70, 0.714))])
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))

    rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "4",
                    "--tiebreak-vector", "--embed-url", "http://fake", "--json"])
    d = _json_block(out)
    assert rc == 0, "标签有命中 ⇒ 不该判 degenerate，实测 rc=%s" % rc
    assert d["tiebreak_vector"] is True, \
        "端点可用却报未生效，实测 note=%r" % d["tiebreak_note"]
    order = [r["paper_id"] for r in d["results"]]
    cos = {r["paper_id"]: r["vector_cos"] for r in d["results"]}
    assert abs(cos["A"] - 0.98) < 1e-3, "cos 列必须真的带上数值，实测 %r" % cos["A"]
    assert order == ["A", "B", "C", "D"], (
        "并列块内必须**余弦降序**；余弦相同处保原序。\n"
        "  实测 order=%r\n  实测 cos  =%r\n"
        "  ⚠ 若这里是升序，看 scripts/papers/score_papers.py 里 sorted() 的 reverse —— "
        "单个 reverse 会把键里已经取负的余弦再反转一次。"
        % (order, {k: round(v, 4) for k, v in cos.items()}))
    # ⚠ 2026-10-19 数值随口径变了（本 fixture 无正文 ⇒ 证据档权重 0）：
    #   0.6×1.0 + 0.25×1.0 + 0.15×0 = **0.85**（原 1.0）
    #   ⚖ **「total 不得被排序键改动」这个语义没变** ✅
    assert all(r["total"] == 0.85 for r in d["results"]), "total 不得被排序键改动"


# ── ⑤ 开关关闭时不得出现 cos 列，也不得声称排序已生效 ──────────────
def test_不开开关时输出不含cos列(tmp_path, monkeypatch):
    db = _mkdb(tmp_path, [(1, "A", _vec(0.2, 0.98)), (2, "B", _vec(0.9, 0.44))],
               ids=("A", "B"))
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    _rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "2", "--json"])
    d = _json_block(out)
    assert d["tiebreak_vector"] is False, "没传开关却报已生效"
    assert all(r["vector_cos"] is None for r in d["results"]), \
        "没算余弦就不该有 cos 值（None ≠ 0.0）"
    assert "cos=" not in out, "非 JSON 渲染层也不该凭空出现 cos 列"


# ── ⑥ 端点在 CLI 层挂掉：必须说破，且不得偷偷改名次 ────────────────
def test_端点挂了必须说破且名次不变(tmp_path, monkeypatch):
    db = _mkdb(tmp_path,
               [(1, "A", _vec(0.98, 0.199)), (2, "B", _vec(0.90, 0.436)),
                (3, "C", _vec(0.70, 0.714)), (4, "D", _vec(0.70, 0.714))])
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    _rc, base = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "4", "--json"])
    base_order = [r["paper_id"] for r in _json_block(base)["results"]]

    _patch_dead_endpoint(monkeypatch)
    args = ["--db", str(db), "--tags", "llm_reasoning", "--top", "4",
            "--tiebreak-vector", "--embed-url", "http://dead"]
    rc, out = _run(args + ["--json"])
    d = _json_block(out)
    assert rc == 0, "端点挂掉不该让 CLI 崩（崩溃不是降级），实测 rc=%s" % rc
    assert d["tiebreak_vector"] is False, "拿不到向量却报已生效 —— 这正是假绿灯"
    assert "未生效" in d["tiebreak_note"], \
        "必须明说没生效，实测 note=%r" % d["tiebreak_note"]
    assert "未生效" in out, "非 JSON 路径也要看得见失败"
    assert [r["paper_id"] for r in d["results"]] == base_order, \
        "端点挂掉时名次必须与不开开关完全一致"
    assert all(r["vector_cos"] is None for r in d["results"])

    # ⚠ `--json` 在渲染「并列警告」**之前**就 return 了 ⇒ 那句
    #   「你已经传了 --tiebreak-vector，但它没生效」只在**非 JSON** 路径。
    #   （我第一版在 --json 输出里找它，红了 —— 是判据找错了地方。）
    _rc, plain = _run(args)
    assert "你已经传了" in plain, \
        "已传开关时不该再提示「加这个开关」，实测输出=%r" % plain[-400:]
    assert "⇒ 加 `--tiebreak-vector`" not in plain, \
        "已传开关却还在劝你加它"


# ── ⑦ mock 不许比真的宽松（否则给生产签名 bug 开绿灯）─────────────
def test_假检索器不许比真的宽松():
    import indexer.search as S
    sig = inspect.signature(S.PaperRetriever.__init__)
    sig.bind("/tmp/p.db", embed_model="bge-m3", ollama_url=None)   # 真类必须收下
    with pytest.raises(TypeError):
        # 判据里的假类也必须收不下多余关键字 —— 否则它比真的宽松，
        # `vector_scores_for` 多传/少传参数都测不出来。
        inspect.signature(_FakeRetriever.__init__).bind(
            "/tmp/p.db", embed_model="bge-m3", ollama_url=None, 多余=1)
    # 真类里 `_embed_query` 也必须存在（vector_scores_for 依赖它）
    assert hasattr(S.PaperRetriever, "_embed_query")


# ── ⑦ 覆盖范围必须说破：只排了 200 条，不能说成 2437 篇 ────────────
def _tied_db(tmp_path, n):
    """n 篇 total 全同 1.0 的库（模拟真库那个 2437 篇的并列块）。"""
    (Path(tmp_path)).mkdir(parents=True, exist_ok=True)
    ids = tuple(str(i) for i in range(n))
    # 余弦各不相同 ⇒ 排完序后顺序是确定的，不会全靠稳定排序兜着
    chunks = [(i + 1, str(i), _vec(1.0 - i * 1e-4, 0.5)) for i in range(n)]
    return _mkdb(tmp_path, chunks, ids=ids)


def test_并列块大于余弦覆盖时必须说破(tmp_path, monkeypatch):
    """⚠ 这条判据的由来（2026-10-08 以用户视角读真库输出才发现）：

    输出里同时出现两句**自相矛盾**的话——
        「编号 1..N 不表示优劣顺序…块内没有任何相关性差异」
        「编号顺序已按块最大余弦在同分块内定过」
    而那个并列块有 2437 篇，`--tiebreak-top` 默认只算前 **200** 条。
    「前 200 条」那句披露被放在**整个输出的最顶上**，滚走就没人看见。
    ⇒ 覆盖范围必须在**并列块旁边**再说一遍。
    """
    db = _tied_db(tmp_path, 250)
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    _rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "3",
                     "--tiebreak-vector", "--embed-url", "http://fake"])
    assert "只有前 200 条" in out, \
        "并列块 250 > 覆盖 200，必须在并列块旁边说破，实测输出=%r" % out[-500:]
    assert "第 201~250 名" in out, "要点名没排到的区间"
    assert "入库顺序" in out, "要说清那段的顺序取决于什么"
    assert "--tiebreak-top 250" in out, "要给出可执行的处方"
    # ⚠ 旧文案：它声称整块都排过了
    assert "编号顺序**已按块最大余弦**在同分块内定过" not in out, \
        "这句比事实说得更强（覆盖不到整块时）"
    # ⚠ 那两句不能同时出现：一个说「不表示优劣顺序」，一个说「已按余弦定过」。
    # ⚠⚠ 这条要**双向**钉，否则就是恒绿：第一版我写成
    #   `not ("A" in out and "B" in out)`，而 B 用的是旧文案、
    #   我把生产文案改掉之后 B 恒假 ⇒ 整个断言恒真 ⇒ 变异台抓到它却报绿。
    #   ⇒ 「余弦生效时」与「余弦没生效时」各钉一次，两个方向都不能空。
    NOT_ORDERED = "编号 1..N **不表示优劣顺序**"
    ORDERED = "但**先后**已由块最大余弦定过"
    assert NOT_ORDERED not in out, \
        "余弦已生效，却还宣称「编号不表示优劣顺序」：%r" % out[-400:]
    assert ORDERED in out, \
        "余弦已生效，必须说先后已定过（这句找不到 ⇒ 判据该更新了）：%r" % out[-400:]

    # 反向：余弦没生效（端点挂）时，那两句必须**同时**出现且矛盾
    db2 = _tied_db(tmp_path / "dead", 20)
    _patch_dead_endpoint(monkeypatch)
    _rc, out2 = _run(["--db", str(db2), "--tags", "llm_reasoning", "--top", "3",
                      "--tiebreak-vector", "--embed-url", "http://dead"])
    assert NOT_ORDERED in out2, \
        "余弦没生效时必须说「编号不表示优劣顺序」：%r" % out2[-400:]
    assert ORDERED not in out2, \
        "余弦没生效却宣称已按余弦定过：%r" % out2[-400:]


def test_并列块被完全覆盖时要说全部(tmp_path, monkeypatch):
    db = _tied_db(tmp_path, 50)
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    _rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "3",
                     "--tiebreak-vector", "--embed-url", "http://fake"])
    assert "全部" in out and "算过余弦并定过序" in out, \
        "覆盖到整块时应说「全部」，实测输出=%r" % out[-500:]
    assert "仍是原序" not in out, "覆盖到整块就不该说还有没排到的"


# ── ⑧ JSON 必须带上覆盖范围（消费方只看到 true 会误读）────────────
def test_json带覆盖范围且tie_reason不自称无差异(tmp_path, monkeypatch):
    db = _tied_db(tmp_path, 250)
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))
    _rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "3",
                     "--tiebreak-vector", "--embed-url", "http://fake", "--json"])
    d = _json_block(out)
    assert d["tiebreak_vector"] is True
    # ⚠ 只给 true 不足以判断「排到哪」—— 必须同时给出条数。
    # ⚠ 注意：覆盖由 **`--tiebreak-top`（默认 200）** 决定，
    #   **不是**由「有没有向量」决定。夹具 250 篇全都有向量，
    #   但默认只算前 200 条 ⇒ 200。（我第一版在这里写成 250，被判据打回。）
    assert d["tiebreak_covered"] == 200, \
        "默认 --tiebreak-top 200 ⇒ 覆盖 200，实测 %r" % d["tiebreak_covered"]
    assert "第 201~250 名" in d["tie_reason"], \
        "未覆盖区间必须点名，实测 %r" % d["tie_reason"]

    # 覆盖到整块时，tie_reason 不得还自称「块内无相关性差异」
    _rc, out2 = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "3",
                      "--tiebreak-vector", "--tiebreak-top", "300",
                      "--embed-url", "http://fake", "--json"])
    d2 = _json_block(out2)
    assert d2["tiebreak_covered"] == 250, \
        "--tiebreak-top 300 且只有 250 篇 ⇒ 覆盖 250，实测 %r" % d2["tiebreak_covered"]
    assert "全部" in d2["tie_reason"] or "已按块最大余弦定过" in d2["tie_reason"], \
        "排全了就说排全了，实测 %r" % d2["tie_reason"]
    assert "块内无相关性差异" not in d2["tie_reason"], \
        "排全了还自称「无相关性差异」就是错的：%r" % d2["tie_reason"]


# ── ⑨ `--json` 的产物必须能**直接**喂 json.loads（2026-10-15 修）──
def test_json加向量开关时stdout必须是纯JSON(tmp_path, monkeypatch):
    """⚠⚠ 这条钉的是「`--json` 的产物能不能直接给机器解析」。

    修前：`scripts/papers/score_papers.py:828` 那句生效说明用 `print(...)`
    走 **stdout**，而 `--json` 分支也用 `print(json.dumps(...))` 走 stdout
    ⇒ 两段首尾相接 ⇒ `json.loads(整个文件)` 在 **char 0** 就炸：

        JSONDecodeError: Expecting value: line 1 column 1 (char 0)

    ⚗ `--json` 单独用没事（那句不打印）；
      `--json --tiebreak-vector` **100% 产出非法 JSON** ——
      而它恰好是**最该被机器读**的组合（覆盖范围只在 JSON 里给）。
    ⇒ 静默失效：CLI rc=0、stdout 看着有内容，直到下游解析才炸。

    ⚠⚠ **双向钉**：不许污染 stdout，**也不许把那行删掉** ——
    删掉是更坏的「修法」（人看不到余弦到底生效没）。
    ⇒ 本判据先证明 stdout 是纯 JSON，再证明那行**仍在 stderr 里**。
    """
    db = _mkdb(tmp_path,
               [(1, "A", _vec(0.98, 0.199)), (2, "B", _vec(0.90, 0.436)),
                (3, "C", _vec(0.70, 0.714))], ids=("A", "B", "C"))
    _patch_qvec(monkeypatch, _vec(1.0, 0.0))

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc, out = _run(["--db", str(db), "--tags", "llm_reasoning", "--top", "3",
                        "--tiebreak-vector", "--embed-url", "http://fake",
                        "--json"])
    assert rc == 0

    # ① stdout 必须**从头**就是 JSON —— 不用 `_json_block` 那种抠法
    try:
        d = json.loads(out)
    except ValueError as e:
        raise AssertionError(
            "`--json --tiebreak-vector` 的 stdout 不是纯 JSON：%s\n"
            "  stdout 头 120 字 = %r\n"
            "  ⚠ 这一条正是消费方会踩的坑：它不抠首行、直接 json.loads。"
            % (e, out[:120]))
    assert d["tiebreak_vector"] is True
    assert [r["paper_id"] for r in d["results"]] == ["A", "B", "C"]

    # ② 那行提示**不许被删掉**，只是不许占 stdout
    msg = "同分块内已按块最大余弦排序"
    assert msg in err.getvalue(), \
        "状态行必须保留在 stderr（删掉比污染 stdout 更坏：人看不到余弦生效没），"\
        "实测 stderr=%r" % err.getvalue()[:200]
    assert msg not in out, "状态行不许再回到 stdout"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
