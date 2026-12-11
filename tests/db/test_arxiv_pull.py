"""tests/db/test_arxiv_pull.py — 每日拉取编排层（db/arxiv_pull.py）

被测的是**决策**而不是 IO：哪些标签该变订阅、为什么被跳过、
一条论文都拉不到时 ok 是不是 False。IO 全用注入的假 fetch。
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from db.arxiv_pull import (
    FALLBACK_SUBSCRIPTION,
    FIELD_RULES,
    queries_from_library,
    run_pull,
)

_ROOT = Path(__file__).resolve().parents[2]


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _add_papers(conn, counts):
    """按 {task 标签: 篇数} 造库。id 用**全局递增**计数器 ——
    按 len(counts) 推 id 会在不同标签间撞主键（首轮跑就撞了）。"""
    n = 0
    for label, count in counts.items():
        for _ in range(count):
            n += 1
            pid = "2600.%05dv1" % n
            conn.execute(
                "INSERT INTO papers (id, title, source, meta_json) "
                "VALUES (?,?,'arxiv',?)",
                (pid, "T %s %d" % (label, n),
                 json.dumps({"categories": {"task": [label]}})))
    conn.commit()


def _paper(aid, title="T"):
    return {"arxiv_id": aid, "title": title, "abstract": "abstract text " * 8,
            "authors": ["A"], "published": "2026-10-01T00:00:00Z",
            "categories": ["cs.LG"], "arxiv_url": "u", "pdf_url": "p"}


# ── 领域 → 订阅 ───────────────────────────────────────────────────────────


class TestQueriesFromLibrary:
    """⚠⚠ 2026-10-07：这几条原本用 `rl` / `mas` / `multi-agent` /
    `self-distillation` / `rlhf` / `rag` / `reasoning` / `game-ai` /
    `llm-agent` / `agent` / `intervention` 做 fixture。

    **那 12 个 label 与真库词表零交集** —— 也就是说这些用例测的是一个
    不存在的库，全绿，而生产里 12 条规则**全部**永久失效、每晚走兜底。
    **它们把 bug 钉住了**：断言「给 rl/mas 就派生 rl/mas」能通过，
    前提是 `FIELD_RULES` 里写着 `rl`/`mas` —— 而写不写都没区别，
    因为真库里根本没有这些词。

    ⇒ 改用真库词表与真量级，保住这几条原本要测的行为
    （阈值 / 上限 / 跳过要说理由 / 词表轴）。
    词表守卫见 `tests/db/test_field_rules_match_vocabulary.py`。
    """

    def test_按实测分布生成订阅(self, tmp_path):
        """真实库的量级：llm_reasoning 401 / rl_agents 345 …"""
        conn = _conn(tmp_path)
        _add_papers(conn, {"llm_reasoning": 401, "llm_alignment": 298,
                           "rl_agents": 345, "rl_algorithms": 332,
                           "interpretability": 105, "offline_rl": 17})
        r = queries_from_library(conn)
        labels = {d["label"] for d in r["derived"]}
        assert {"rl_agents", "rl_algorithms", "llm_reasoning"} <= labels, labels
        assert r["subscription"]["keywords"], "一条检索式都没生成"
        assert r["total_papers"] == 401 + 298 + 345 + 332 + 105 + 17

    def test_每条检索式是英文的(self, tmp_path):
        """中文检索式会撞术语表闸门整条作废，所以生成的必须是英文。"""
        conn = _conn(tmp_path)
        _add_papers(conn, {"rl_agents": 345, "llm_reasoning": 401})
        r = queries_from_library(conn)
        for q in r["subscription"]["keywords"]:
            assert not any("一" <= ch <= "鿿" for ch in q), q

    def test_低于阈值的标签不进订阅但要说明原因(self, tmp_path):
        """低于阈值的标签与当前库中未观察到的标签分别报告。"""
        conn = _conn(tmp_path)
        _add_papers(conn, {"rl_agents": 345, "llm_reasoning": 2})
        r = queries_from_library(conn)
        labels = {d["label"] for d in r["derived"]}
        assert "llm_reasoning" not in labels
        skipped = {s["label"]: s for s in r["skipped"]}
        assert "llm_reasoning" in skipped, "没进订阅也没说明为什么"
        assert "低于阈值" in skipped["llm_reasoning"]["reason"]

        missing = {m["label"]: m for m in r["missing"]}
        assert "llm_reasoning" not in missing
        assert "value_alignment" not in skipped
        assert missing["value_alignment"] == {
            "label": "value_alignment",
            "axis": "method",
            "reason": "当前论文库词表中未发现标签 method.value_alignment",
        }

    def test_按篇数降序并受上限约束(self, tmp_path):
        conn = _conn(tmp_path)
        _add_papers(conn, {"llm_reasoning": 401, "llm_alignment": 298,
                           "rl_agents": 345, "rl_algorithms": 332,
                           "interpretability": 105, "ai_safety": 165,
                           "instruction_tuning": 118, "offline_rl": 17})
        r = queries_from_library(conn, max_subs=3)
        assert len(r["subscription"]["keywords"]) == 3
        counts = [d["count"] for d in r["derived"]]
        assert counts == sorted(counts, reverse=True), counts
        assert any("上限" in s["reason"] for s in r["skipped"])

    def test_不把method_type当领域(self, tmp_path):
        """method/type 里的**通用工程手法**不该当领域。

        ⚠ 2026-10-07 政策变更：`method` 轴**不再一刀切排除**，但**只收
        「方向型」method**（`activation_steering` / `value_alignment` /
        `retrieval_augmented`）—— 理由写在 `FIELD_RULES` 里。
        `ppo` / `lora_peft` / `pruning_distillation` 是纯手法，仍不收。
        本条同时验两件事：手法不收、方向收（见下一条）。
        """
        conn = _conn(tmp_path)
        for i in range(200):
            conn.execute(
                "INSERT INTO papers (id, title, source, meta_json) VALUES (?,?,?,?)",
                ("2600.%05dv1" % i, "T", "arxiv",
                 json.dumps({"categories": {"method": ["ppo"],
                                            "type": ["empirical"]}})))
        conn.commit()
        r = queries_from_library(conn)
        assert "ppo" not in {d["label"] for d in r["derived"]}, \
            "通用工程手法被当成了研究领域"
        assert r["subscription"] == FALLBACK_SUBSCRIPTION, \
            "只含通用手法的库不该生成领域订阅"
        assert r["note"]

    def test_方向型method能被收(self, tmp_path):
        """反向锁：steering 是**有名字的研究方向**，必须能派生出来。

        ⚠ 不收它就等于「这个方向永远拉不到」—— 而 steering 正是用户
        订阅的方向。方法与领域的那条线划在哪里，见 `FIELD_RULES` 注释。
        """
        conn = _conn(tmp_path)
        for i in range(40):
            conn.execute(
                "INSERT INTO papers (id, title, source, meta_json) VALUES (?,?,?,?)",
                ("2601.%05dv1" % i, "T", "arxiv",
                 json.dumps({"categories": {"method": ["activation_steering"]}})))
        conn.commit()
        r = queries_from_library(conn)
        labels = {d["label"] for d in r["derived"]}
        assert "activation_steering" in labels, \
            f"方向型 method 收不到：{labels}"

    def test_空库用兜底且说明(self, tmp_path):
        r = queries_from_library(_conn(tmp_path))
        assert r["subscription"] == FALLBACK_SUBSCRIPTION
        assert r["total_papers"] == 0
        assert r["note"]

    def test_坏meta_json不炸(self, tmp_path):
        conn = _conn(tmp_path)
        conn.execute("INSERT INTO papers (id, title, meta_json) VALUES ('x','T','{坏')")
        conn.execute("INSERT INTO papers (id, title, meta_json) VALUES ('y','T','[]')")
        conn.execute("INSERT INTO papers (id, title, meta_json) VALUES ('z','T',NULL)")
        conn.commit()
        r = queries_from_library(conn)
        assert r["subscription"] == FALLBACK_SUBSCRIPTION

    def test_每条规则都有query和阈值(self):
        """规则表写错一个字符就是一条永远拉不到东西的订阅。"""
        for rule in FIELD_RULES:
            assert rule.get("query"), rule
            assert isinstance(rule.get("categories"), list), rule
            assert rule.get("min_count", 0) > 0, rule
            assert rule.get("label"), rule

    def test_value_alignment派生出的是AND写法那条(self, tmp_path):
        """⚠⚠⚠ **接线判据**：常量表改了不等于派生产物改了。

        判据 A12–A14（`skills/tests/test_arxiv_field_prefix.py`）验的是
        「规则表里那条串是对的」+「检索层原样发它」，
        ⚗ 但**没有一条验它真的流进了 `subscription["keywords"]`** ——
        而那才是夜间任务实际拿去打 arXiv 的东西。
        ⇒ 「表里写对了、派生产物里还是旧的」这种失效，那个组合抓不住。
        """
        conn = _conn(tmp_path)
        for i in range(40):
            conn.execute(
                "INSERT INTO papers (id, title, source, meta_json) VALUES (?,?,?,?)",
                ("2601.%05dv1" % i, "T", "arxiv",
                 json.dumps({"categories": {"method": ["value_alignment"]}})))
        conn.commit()
        r = queries_from_library(conn)
        kws = r["subscription"]["keywords"]
        assert kws == ["all:value AND all:alignment AND all:language AND all:model"], (
            "派生的订阅里不是那条 AND 写法 ⇒ 夜间任务仍在发裸短语，"
            "而短语侧实测 total=1 且 0/1 相关（每轮拿 0 篇）。实得 %r" % (kws,))


    # ── 轮转（2026-10-15 补的真库形状 fixture）──────────────────────────
    #
    # ⚠⚠ **这三条的 fixture 必须用真库 2026-10-15 的真实形状**：
    #   `served_labels` 里**同一个标签会出现多次**（每轮一次）。
    #   我第一版 fixture 只放了一个「几乎不重复」的列表 ⇒
    #   ⛔ **测不出反转 bug**（唯一出现一次的标签，前后两种实现结果相同）。
    _REAL_COUNTS = {"llm_reasoning": 130, "rl_agents": 129,
                    "llm_alignment": 128, "rl_algorithms": 127,
                    "interpretability": 126, "ai_safety": 125,
                    "instruction_tuning": 124,
                    "hallucination_factuality": 123, "rlhf_finetuning": 122,
                    "activation_steering": 121, "value_alignment": 120,
                    "retrieval_augmented": 119, "offline_rl": 118}
    _EIGHT = ["offline_rl", "value_alignment", "rlhf_finetuning",
              "activation_steering", "retrieval_augmented",
              "hallucination_factuality", "interpretability",
              "instruction_tuning"]
    _FIVE = ["llm_reasoning", "llm_alignment", "rl_agents",
             "rl_algorithms", "ai_safety"]

    @classmethod
    def _hist_real_shape(cls):
        """真库 `served_labels` 的形状（29 条，最新在前）。

        真实时间线（由新到旧）：
            第 3 轮：_EIGHT（8 条，下标 0-7）
            第 2 轮：_EIGHT（8 条，下标 8-15）
            第 1 轮：_FIVE （5 条，下标 16-20）  ← **等了两轮没被服务**
            第 0 轮：_EIGHT（8 条，下标 21-28，反序）
        """
        return cls._EIGHT + cls._EIGHT + cls._FIVE + list(reversed(cls._EIGHT))

    def test_轮转服务的是等最久的方向_不是刚服务过的(self, tmp_path):
        """🔴🔴🔴 2026-10-15：这一条抓的是**轮转整个反过来**。

        原实现：`rank = {label: i for i, label in enumerate(hist)}`
        ⚠⚠ 字典推导里**后出现的键覆盖先出现的**，而 `hist` 是**最新的在前**
        ⇒ 重复出现的标签，`rank` 拿到的是**最旧那一次**的下标，
          而 `_prio` 要的恰恰是**最近那一次**
        ⇒ 越**近**被服务过的方向 `_prio` 越小 ⇒ 越优先 ⇒ **越会被选中**
        ⇒ 轮转在**专挑刚拉过的方向拉，把等了两轮的继续让位**
        —— 正是 `served_labels` 游标当初要根治的那个饿死缺陷。

        ⚗⚠ **为什么一直没被发现**：`max_subs=8` 对 13 个方向
        ⇒ **任何标签都会在两轮内重复** ⇒ 这不是边界情况，是**稳态**。

        ⚠ 本条也钉住「排序」与「消息」是两件事：数字消息曾经是对的
        （它和错的排序自洽），所以只查消息查不出这个 bug。
        """
        conn = _conn(tmp_path)
        _add_papers(conn, dict(self._REAL_COUNTS))
        hist = self._hist_real_shape()
        assert len(hist) == 29
        assert hist.index("ai_safety") == 20
        assert [i for i, x in enumerate(hist) if x == "offline_rl"] == [0, 8, 28]

        r = queries_from_library(conn, max_subs=8, recently_served=hist)
        kept = [d["label"] for d in r["derived"]]
        kept_set = set(kept)

        # ① 等了两轮的那 5 个（真库下标 16-20）**必须**被选中
        assert set(self._FIVE) <= kept_set, (
            "等了两轮的方向被让位了，轮转反了：kept=%s" % kept)
        # ② 刚在最近一轮服务过的（真库下标 0）**必须**让位
        assert "offline_rl" not in kept_set, (
            "offline_rl 出现在最近一次服务里（下标 0），本轮不该再选：kept=%s"
            % kept)
        assert len(kept_set) == 8, kept
        # ③ 选中顺序：等最久的排最前（`_prio` 最小 = 下标最大 = 最久没拉）
        assert kept[:5] == list(reversed(self._FIVE)), (
            "前 5 席应按等待轮次从久到近，实得 %s" % kept[:5])

    def test_让位理由报的是服务次数_不是轮数(self, tmp_path):
        """`reason` 原来写「%d 轮前」，而那个数是**服务次数**，不是轮数。

        `scripts/papers/arxiv_pull.py::_state_update` 每轮把本轮那 `max_subs` 条
        label **一次性追加**进 `served_labels`（上限 64 条，最新在前），
        ⇒ `hist` 混着好几轮，`rank[lb] + 1` 量的是**服务次数**。

        真库 `--dry-run` 实测：消息说「21 轮前」，真值**约 3.5 轮前**，
        虚高 8×（`max_subs=8`）。

        ⚠ 这句是**唯一**能看出「为什么这个方向这轮没被拉」的地方，
        虚高 8× 会把人推向「轮转窗口很长、有方向在被饿死」的误诊
        ⇒ 再去调大 `--max_subs`（每晚多拉近 3 倍论文）。

        ⚠ **只钉单位**：光断言「报的数字等于 rank+1」**抓不到这个 bug**
        —— 改回旧代码同样报 1。必须断言它**不自称轮数**。
        """
        conn = _conn(tmp_path)
        _add_papers(conn, dict(self._REAL_COUNTS))
        hist = self._hist_real_shape()

        r = queries_from_library(conn, max_subs=8, recently_served=hist)
        reasons = {s["label"]: s["reason"] for s in r["skipped"]}
        assert "offline_rl" in reasons, r["skipped"]

        why = reasons["offline_rl"]
        # ① ⛔ 核心：**不许自称轮数**（这条才是抓单位 bug 的那一条）
        assert "轮前" not in why, (
            "让位理由把「服务次数」说成了「轮数」：%r\n"
            "真库实测虚高 8× ⇒ 会被误读成方向被饿了 8 倍久" % why)
        # ② 必须说清单位是「次服务」，并把窗口大小一起给出来
        assert "次服务" in why, why
        assert "29" in why, "没给窗口大小，读者无法判断它到底是多早：%r" % why
        # ③ 数字是它在历史里的位次（1 = 最近一次）
        assert "第 1 位" in why, why

    def test_重复出现的标签按最近那次算(self, tmp_path):
        """⚠⚠ 最小可分 fixture —— 专门分开「取首次」与「取末次」。

        `hist` 里 `ai_safety` 出现**两次**（下标 0 与 2），`hist` 最新在前：

            正确（取**首次** = 下标 0）：它**刚**被服务过 ⇒ 本轮让位
                                     ⇒ 选中 llm_alignment
            ⛔ 旧实现（字典推导取**末次** = 下标 2）：算成「久没拉」
                                     ⇒ 反而选中 ai_safety

        ⚗ `max_subs=1` 让两臂的分歧无处可藏：不是顺序问题，是选谁的问题。
        """
        conn = _conn(tmp_path)
        _add_papers(conn, {"ai_safety": 300, "llm_alignment": 200})
        hist = ["ai_safety", "llm_alignment", "ai_safety"]
        assert [i for i, x in enumerate(hist) if x == "ai_safety"] == [0, 2]

        r = queries_from_library(conn, max_subs=1, recently_served=hist)
        kept = [d["label"] for d in r["derived"]]
        assert kept == ["llm_alignment"], (
            "ai_safety 在下标 0（最近一次）刚被服务过，本轮该让位；"
            "实得 kept=%s ⇒ `rank` 取了最后一次出现" % kept)


# ── 端到端编排 ────────────────────────────────────────────────────────────


def test_cli_reports_zero_observed_tags(tmp_path, monkeypatch):
    db_path = tmp_path / "p.db"
    with closing(_conn(tmp_path)) as conn:
        _add_papers(conn, {"rl_agents": 30})

    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(db_path))
    result = subprocess.run(
        [sys.executable, "scripts/papers/arxiv_pull.py", "--dry-run", "--db", str(db_path)],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "当前论文库词表中未发现标签 method.value_alignment" in result.stdout
    assert "规则失效" not in result.stdout


class TestRunPull:
    def _sub(self, **kw):
        s = {"name": "t", "keywords": ["rl", "mas"], "categories": [],
             "max_results": 5}
        s.update(kw)
        return s

    def _runner(self, mapping, calls=None):
        def run_it(**kw):
            if calls is not None:
                calls.append(kw["query"])
            got = mapping.get(kw["query"])
            if isinstance(got, dict):
                return got
            return list(got or [])
        return run_it

    def _pdf(self, text="body " * 300):
        import fitz
        d = fitz.open()
        p = d.new_page()
        for i in range(0, min(len(text), 700), 90):
            p.insert_text((40, 40 + 14 * (i // 90)), text[i:i + 90])
        raw = d.tobytes()
        d.close()
        return raw

    def test_完整链路(self, tmp_path):
        conn = _conn(tmp_path)
        runner = self._runner({"rl": [_paper("2601.00001v1")],
                               "mas": [_paper("2601.00002v1")]})
        r = run_pull(conn, self._sub(), arxiv_runner=runner,
                     dest_root=tmp_path / "src",
                     http_get=lambda url: self._pdf())
        assert r["ok"] is True, r["errors"]
        assert r["ingest"]["papers"] == 2
        assert r["fulltext"]["downloaded"] == 2
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] >= 2

    def test_一条都没拉到时ok为False(self, tmp_path):
        """ok 是给 launchd 决定退出码的，报成功等于夜间任务静默失效。"""
        conn = _conn(tmp_path)
        r = run_pull(conn, self._sub(),
                     arxiv_runner=self._runner({"rl": [], "mas": []}))
        assert r["ok"] is False
        assert r["errors"], "失败必须带原因"

    def test_检索全线失败时带出限流原因(self, tmp_path):
        conn = _conn(tmp_path)
        r = run_pull(conn, self._sub(), arxiv_runner=self._runner({
            "rl": {"papers": [], "error": "arXiv 请求失败：429"},
            "mas": {"papers": [], "error": "arXiv 请求失败：429"}}))
        assert r["ok"] is False
        assert any("429" in e for e in r["errors"]), r["errors"]

    def test_部分检索式失败仍入库其余(self, tmp_path):
        conn = _conn(tmp_path)
        r = run_pull(conn, self._sub(),
                     arxiv_runner=self._runner({
                         "rl": [_paper("2601.00001v1")],
                         "mas": {"papers": [], "error": "429"}}),
                     download_fulltext=False)
        assert r["ok"] is True
        assert r["ingest"]["papers"] == 1
        assert any("mas" in e for e in r["errors"])

    def test_全文失败不影响入库(self, tmp_path):
        """拿不到原文的论文仍然该以「标题+摘要」入庫可检索，
        只是 meta_json 里 chunk_basis 是 api。"""
        conn = _conn(tmp_path)
        r = run_pull(conn, self._sub(),
                     arxiv_runner=self._runner({"rl": [_paper("2601.00001v1")]}),
                     dest_root=tmp_path / "src",
                     http_get=lambda url: b"<html>429</html>")
        assert r["ok"] is True
        assert r["ingest"]["papers"] == 1
        assert r["fulltext"]["failed"] == 1
        assert any("全文未落地" in e for e in r["errors"])
        meta = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["chunk_basis"] == "api"

    def test_不下载全文时也能入库(self, tmp_path):
        conn = _conn(tmp_path)
        r = run_pull(conn, self._sub(),
                     arxiv_runner=self._runner({"rl": [_paper("2601.00001v1")]}),
                     download_fulltext=False)
        assert r["ok"] is True and r["ingest"]["papers"] == 1

    def test_拉到的论文立刻可搜(self, tmp_path):
        """每日拉取的全部意义就是「明天能搜到」。"""
        from indexer.search import cjk_segment
        conn = _conn(tmp_path)
        run_pull(conn, self._sub(),
                 arxiv_runner=self._runner(
                     {"rl": [_paper("2601.00001v1")] * 1}),
                 download_fulltext=False)
        n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                         (cjk_segment("abstract"),)).fetchone()[0]
        assert n >= 1

    def test_拉到论文但一篇都没入库时ok为False(self, tmp_path):
        """盲区（2026-10-02 变异自测抓出来的）：早退路径覆盖不到这行。

        `run_pull` 里 `ok` 有两处赋值 —— 「一条没拉到」走提前 return，
        「拉到但入库 0 篇」走末尾那句。前者有测试、后者没有，于是把
        末尾那句改成 `ok = True` 时 16 条全绿。
        """
        conn = _conn(tmp_path)
        blank = {"arxiv_id": "2601.00009v1", "title": "", "abstract": "",
                 "authors": [], "published": "", "categories": [],
                 "arxiv_url": "", "pdf_url": ""}
        r = run_pull(conn, self._sub(),
                     arxiv_runner=self._runner({"rl": [blank]}),
                     download_fulltext=False)
        assert r["ingest"]["papers"] == 0
        assert r["ok"] is False, "一篇都没入库却报成功 —— 夜间任务会静默空转"
        assert r["errors"]

    def test_重复跑不涨行数(self, tmp_path):
        """seen 之外，arXiv_source 的基 id 查重也要兜住。"""
        conn = _conn(tmp_path)
        runner = self._runner({"rl": [_paper("2601.00001v1")]})
        for _ in range(3):
            run_pull(conn, self._sub(), arxiv_runner=runner,
                     download_fulltext=False)
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
