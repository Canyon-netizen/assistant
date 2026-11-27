"""返回顺序必须等于分数降序 —— 标题腿建起来之后才暴露的旧缺陷。

## 活证据（2026-10-03，真库 837 篇 + 刚重建的 `papers_fts`）

调**生产** `PaperRetriever().retrieve('图神经网络', top_k=5)`：

| 返回位 | score | chunk | 论文 |
|---|---|---|---|
| 1 | 0.04866 | 4997 | 2608.148 (BRAID) |
| 2 | 0.042567 | 52601 | **2608.148（同一篇）** |
| 3 | **0.045379** | 4572 | 2607.237 (GNN) ← **比第 2 位高** |
| 4 | 0.042292 | 4594 | PLATO |
| 5 | 0.037814 | 4325 | — |

`score 序列严格降序? False`。

## 根因：乱序造在 `_dedup_versions`，不是造在排序语句

`retrieve()` 里的排序是**对的**：

    ranked = sorted(fused, key=lambda cid: -fused[cid])[:top_k * 2]
    results = self._hydrate(ranked, fused)      # 又按分降序排了一次

但接下来 `_dedup_versions` 按**论文**分组再拼回去：

    order = []                                  # key 的首次出现顺序
    ...
    out = [r for k in order for r in groups[k]]

于是「A 篇的第 2 块」紧跟在「A 篇的第 1 块」后面，**不管它的分数
是否低于 B 篇的第 1 块** —— 组内有序，组间按首次出现，
两者**从不互相比较**。

`order` 保的是「哪篇先出现」，而 `_hydrate` 排的是「哪块分高」，
两个顺序在这条路径上**从未被对齐过**。

## 为什么这个缺陷以前没人看见

标题/摘要腿没建时（`papers_fts` 0 行），**所有查询的 top1 分数
完全相同（0.01639）** —— 没有任何区分度，顺序是任意的，
而「任意的顺序」看起来和「降序」一模一样。
重建之后分数普遍 2.6–3 倍且互相拉开，乱序才显形。

⇒ 这不是标题腿引入的缺陷，是它**让一个旧缺陷可见了**。
这一点必须记下来，否则下次会误判成「重建索引搞坏了排序」。

## 影响面

`retrieve()` 的返回顺序就是：
- 聊天回答里引用文献 `[n]` 的编号顺序
- 论文库检索结果的展示顺序

用户看到「第 3 条比第 2 条更相关却排在后面」，
而如果前端改成按 `score` 排序，会得到**另一个顺序**。
"""
import pytest

from indexer.search import PaperRetriever


def _r():
    return PaperRetriever.__new__(PaperRetriever)


class Test同篇低分块不许插到别篇高分块前面:
    """这是真库的形态：A 篇的分数跨度大到跨过了 B 篇。"""

    def test_返回顺序等于分数降序(self):
        r = _r()
        rows = [
            {"paper_id": "2608.148v1", "chunk_id": 4997, "score": 0.048660},
            {"paper_id": "2608.148v1", "chunk_id": 52601, "score": 0.042567},
            {"paper_id": "2607.237v1", "chunk_id": 4572, "score": 0.045379},
            {"paper_id": "2607.250v1", "chunk_id": 4594, "score": 0.042292},
        ]
        out = r._dedup_versions(rows, top_k=10)
        got = [x["score"] for x in out]
        assert got == sorted(got, reverse=True), \
            "同篇的低分块插到了别篇高分块前面：%s" % got
        assert set(x["chunk_id"] for x in out) == {4997, 52601, 4572, 4594}, \
            "排序不许丢块：%s" % [x["chunk_id"] for x in out]

    def test_同篇三个块交错也一样(self):
        r = _r()
        rows = [
            {"paper_id": "aaav1", "chunk_id": 1, "score": 0.90},
            {"paper_id": "aaav1", "chunk_id": 2, "score": 0.30},
            {"paper_id": "bbbv1", "chunk_id": 3, "score": 0.70},
            {"paper_id": "aaav1", "chunk_id": 4, "score": 0.50},
            {"paper_id": "bbbv1", "chunk_id": 5, "score": 0.60},
        ]
        out = r._dedup_versions(rows, top_k=10)
        got = [x["score"] for x in out]
        assert got == sorted(got, reverse=True), got
        assert len(out) == 5, "同篇多块一条都不能少：%s" % got


class Test降级与恒等:
    """负控：排序不许把本来正确的顺序改坏，也不许引入不确定性。"""

    def test_本来就降序时顺序不变(self):
        r = _r()
        rows = ([{"paper_id": "aaav1", "chunk_id": i, "score": 0.9 - i * 0.01}
                 for i in range(3)]
                + [{"paper_id": "bbbv1", "chunk_id": 10 + i, "score": 0.5 - i * 0.01}
                   for i in range(2)])
        out = r._dedup_versions(rows, top_k=10)
        assert [x["chunk_id"] for x in out] == [0, 1, 2, 10, 11]

    def test_同分时保持输入顺序不随机(self):
        """分数相同的块顺序不能变 —— 「随机但稳定」等于不可预测。"""
        r = _r()
        rows = ([{"paper_id": "aaav1", "chunk_id": i, "score": 0.5} for i in (1, 2, 3)]
                + [{"paper_id": "bbbv1", "chunk_id": 9, "score": 0.5}])
        for _ in range(3):
            out = r._dedup_versions(list(rows), top_k=10)
            assert [x["chunk_id"] for x in out] == [1, 2, 3, 9]

    def test_最新版本语义不被排序破坏(self):
        """取「最新版本」是**选择**规则，不是顺序规则 —— 两者不能混。"""
        r = _r()
        rows = [
            {"paper_id": "2607.12254v1", "chunk_id": 2, "score": 0.99},
            {"paper_id": "2607.12254v3", "chunk_id": 1, "score": 0.10},
        ]
        out = r._dedup_versions(rows, top_k=10)
        assert [x["paper_id"] for x in out] == ["2607.12254v3"], \
            "排序把「留最新版本」换成了「留分数最高」：%s" % [x["paper_id"] for x in out]

    def test_内部字段仍不泄漏(self):
        r = _r()
        rows = [{"paper_id": "aaav1", "chunk_id": i, "score": 0.5} for i in range(3)]
        for x in r._dedup_versions(rows, top_k=10):
            assert "_ver" not in x


class Test端到端不变量:
    """打在 `retrieve()` 上 —— 私有函数改名或被绕过时仍抓得住回退。"""

    @pytest.fixture()
    def small_db(self, tmp_path):
        """六块 A + 一块 B，且 **A 的块排名跨过 B 的块排名**。

        ⚠ 夹具第一版是「A 两块 + B 一块」，端到端那 4 条**全绿** ——
        覆盖缺口，不是判据没牙齿：A 的两块里只有一块含 `gamma`，
        另一块只含 `alpha`，所以查 gamma 时 A 只贡献 1 块，
        分数天然递减，**造不出乱序形态**。
        真实的乱序要求「同一篇的多个块，分数跨度大到跨过别篇的块」，
        真库里那篇 BRAID 正是如此（2 个块分列 0.0487 / 0.0426，
        而 GNN 的块在 0.0454 夹在中间）。

        现在的构造：A 有 6 块，块 1/2 强（含多词元）、块 3–6 弱（只含
        `gamma` 一个词元，且块更长 ⇒ BM25 更低）；B 的块含 `gamma`
        加一个别的词元 ⇒ 分数落在 A 的强块与弱块**之间**。
        查 `gamma` 时 A 的 6 块 + B 的 1 块都命中，排名天然交错。

        ⚠⚠ **paper_id 必须是真 arXiv 形态**（第二版夹具踩的坑）：
        `_dedup_versions` 只对 `_ARXIV_ID_RE` 匹配得上的 id 分组，
        匹配不上就按 `"#chunk#<id>"` 独立成条（本地 PDF 走的是那条）。
        第一版夹具用 `aaav1` / `bbbv1` —— **不匹配** ⇒ 压根不分组
        ⇒ 端到端三条判据全绿，而它测的根本不是出问题的路径。
        实测真库：837 篇里 **832 篇（99.4%）匹配**，即绝大多数走分组。
        """
        from db import connect
        from indexer.search import _ARXIV_ID_RE
        path = tmp_path / "order.db"
        conn = connect(str(path))

        A, B, C = "2608.14856v1", "2402.12939v1", "2410.07877v1"
        for pid in (A, B, C):
            assert _ARXIV_ID_RE.match(pid), (
                "夹具的 paper_id %r 不匹配 _ARXIV_ID_RE ⇒ 不走分组路径，"
                "这条用例就测不到出问题的代码" % pid)

        def add(pid, section, text):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,0,?,?,?)", (pid, text, section, len(text) // 4))
            # ⚠ `chunks_fts` 是 FTS5 虚表且**没有触发器** ——
            #   只往 `chunks` 插的话 `retrieve()` 一条都召不回来
            #   （第一版夹具就踩了这个，断言拿到 `[]`）。
            #   与 tests/indexer/test_search_version_dedup.py 的夹具同法。
            conn.execute(
                "INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                (text, cur.lastrowid, pid))

        try:
            for pid, title in ((A, "A paper"), (B, "B paper"),
                               (C, "C paper")):
                conn.execute(
                    "INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                    (pid, title))
            strong = ("gamma alpha beta gamma alpha beta gamma alpha beta "
                      "delta epsilon zeta eta theta iota kappa")
            for i in (1, 2):
                add(A, "%d Strong" % i, strong)
            filler = " ".join(["gamma"] + ["filler%d" % n for n in range(120)])
            for i in (3, 4, 5, 6):
                add(A, "%d Weak" % i, filler)
            add(B, "2 Method", "gamma delta epsilon gamma delta epsilon")
            add(C, "5 Conclusion", "zeta eta theta zeta eta theta")
            conn.commit()
        finally:
            conn.close()
        return str(path), (A, B, C)

    def test_夹具本身能造出乱序形态(self, small_db):
        _path, (A, B, _C) = small_db
        """⚠ 反空跑守卫，且**与排序无关**。

        第一版守卫断的是「B 夹在 A 的块中间」—— 那恰恰是**修复之后**的
        形态，拿它当「形态存在」的证据是**逻辑反了**（它证明的恰恰是
        修好的样子）。现在改断纯数据前提：
          ① A 的块分数**不全相同**（弱块确实弱）
          ② B 的块分数**落在 A 的最强与最弱之间**（交错，不是追加在末尾）
        两条都与顺序无关，只回答「有没有乱序的可能」。

        实测形态（`retrieve('gamma', top_k=7)`，修复后）：
            aaav1 .016393 / aaav1 .016129 / bbbv1 .015873 /
            aaav1 .015625 / aaav1 .015385 / aaav1 .015152 / aaav1 .014925
        修复前按论文分组会输出成 A 的 6 块连排、B 掉到第 7 位，
        而 B(.015873) 比 A 的第 6 块(.014925) 高 ⇒ 乱序 **且丢召回**。
        """
        r = PaperRetriever(db_path=_path)
        hits = r.retrieve("gamma", top_k=7)
        by_pid = {}
        for h in hits:
            by_pid.setdefault(h["paper_id"], []).append(h["score"])
        a = by_pid.get(A) or []
        b = by_pid.get(B) or []
        assert len(a) >= 3, "A 篇没贡献多个块：%s" % by_pid
        assert b, "B 篇没被召回：%s" % by_pid
        assert len(set(a)) > 1, "A 的块分数全相同，弱块没弱下来：%s" % a
        assert max(a) > b[0] > min(a), \
            "B 没落在 A 的强弱之间（现在只是追加在末尾）：A=%s B=%s" % (a, b)

    def test_同篇的块不许把别篇挤出topk(self, small_db):
        _path, (A, B, _C) = small_db
        """⚠ 比「顺序乱」更重的一条：**丢召回**。

        修前 A 的 6 个块连排，`top_k=6` 时 B 被整个挤出去 ——
        用户搜一个跨论文的词，拿到的 6 条引用**全是同一篇的不同小节**。
        这与 `_select_distinct_papers` 那道闸存在的原因完全相同
        （它 docstring 写的正是「top_k=4 会变成同一篇的 4 个小节」），
        但那道闸默认 `max_per_paper=0`（不限），所以这条路径上没人挡。
        """
        r = PaperRetriever(db_path=_path)
        hits = r.retrieve("gamma", top_k=6)
        pids = {h["paper_id"] for h in hits}
        assert len(pids) >= 2, \
            "top_k=6 却只召回 %d 篇论文，用户点开 6 条引用发现是同一篇：%s" % (
                len(pids), [h["section"] for h in hits])
        assert B in pids, "B 篇被同篇的低分块挤出 top_k：%s" % [
            (h["paper_id"], h["score"]) for h in hits]

    def test_retrieve返回的score非递增(self, small_db):
        """⚠ `top_k` 必须给到 7 而不是 6。

        修前 top_k=6 时返回的是 A 的 6 个块（按 `ranked` 降序进去的），
        **它们本来就有序** ⇒ 这条判据会绿。
        也就是说「`score` 非递增」这条不变量**单独看几乎抓不住东西**，
        真正有牙齿的是上面那条「别篇不许被挤出 top_k」。
        两条并存：一条断顺序不变量，一条断召回损失。

        留 7 是为了让 B 进来 —— 池子够大，B 一旦落到名次里，
        分组序就会把它压到 A 的低分块之后，顺序立刻乱。
        """
        _path, _ids = small_db
        r = PaperRetriever(db_path=_path)
        for q in ("gamma", "gamma delta", "alpha beta", "zeta", "epsilon"):
            hits = r.retrieve(q, top_k=7)
            scores = [h["score"] for h in hits]
            assert scores == sorted(scores, reverse=True), \
                "查询 %r 的返回顺序不是分数降序：%s" % (q, scores)
