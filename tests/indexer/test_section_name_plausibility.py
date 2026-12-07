r"""小节名脏数据：表格/图形残留与提示词不该变成小节名。

## 真实库实测（837 篇 / 51958 块 / 11115 个 distinct 小节名）

    '...'   182 块    '0,'   104 块   '2,'   77 块   '100%'  37 块
    '∑'     202 块    '+'     29 块   '2 ='   13 块   '| {z }' 40 块
    '1 −'    45 块    '2.0M'  102 块   '1 −γ'  29 块   '1/√T'   24 块

最长一条 4326 字符的
`'System Prompt: BDI-II Transcript Scorer You are a clinical assessment …'`
——一整段 LLM 提示词被当成了小节名。另有扑克牌测试用例
`'Test Case Solution (Sample 220974) Hand: 8s8c Scenario: BTN_vs_BB_3B …'`（3261 字符）。

按去重后的「可点小节项」算：**17045 → 16180，挡掉 865 个 = 5.1%**。
受影响最重的论文一半以上的小节名是垃圾：
`2607.29218v1` 56→12、`2607.10805v1` 71→18、`2608.06161v1` 86→25。

## 成因

`core/sections.SECTION_PATTERNS[0]` 的尾巴是
`[A-Za-z \\t\\-:'/]{2,60}`，在 `re.IGNORECASE` 下 **`a`** 就满足「两个以上字符」
——任何 `数字 + 空格 + 一个字母` 开头的行都算标题。第 3 条（中文编号式）的
尾巴 `[^\n\d\s.．、:：]{1,24}` 更宽：它只排除数字/空白/少量标点，
`%` `,` `=` `+` 全都算「标题文字」。

那份正则被 `split_sections` / `paper_summarizer` / `looks_like_heading` 共用，
改它的连带面太大，所以**只在三个消费点各加一道闸门**，不动物判定本身。

## 为什么这个题要测「误杀」

判据一旦写宽，真标题被滤掉的后果比脏名字更隐蔽 —— 列表少了一项，
用户只会觉得「这篇文章没有这一节」，不会怀疑是判据吃错了。
所以每个判据都必须有**反向用例**：真标题一个都不能少。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.sections import (AUTHOR_LIST_MAX_HITS,      # noqa: E402
                           SECTION_NAME_MAX_CHARS,
                           _TIME_ONLY_RE,
                           is_plausible_section_name)


# ── 判据本身 ──────────────────────────────────────────────────────────

class TestPlausibleSectionName:
    @pytest.mark.parametrize("junk", [
        "...", "0,", "2,", "100%", "+", "2 =", "9.9%", "2025,",
        "∑", "| {z }", "1 −", "1 −γ", "1/√T", "2ϵ", "1.0x", "0.5M",
        "   ", "", None,
    ])
    def test_表格与图形残留判为脏(self, junk):
        assert is_plausible_section_name(junk) is False, repr(junk)

    @pytest.mark.parametrize("real", [
        # 真实库里按块数排的 12 个最高频真标题，零误杀是硬要求
        "References", "1 Introduction", "（前言）", "Abstract", "Method",
        "Introduction", "REFERENCES", "Experiments", "Conclusion",
        "Related Work", "2 Related Work", "6 Conclusion",
        # 带编号 / 带页码尾巴 / 中文 / 缩写
        "4 Discussion 506", "3.4 Robustness of Emergent Strategies 463",
        "1 Introduction 34", "1 引言", "二、相关工作", "3.1 数据集",
        "摘要", "致谢", "Appendix", "ACKNOWLEDGEMENTS", "2.1 Preliminaries",
        # 长度那一档：真实库 121~160 档里站着真附录标题，必须留下
        "Appendix-Progressive 2: A Teacher-Student Progressive Co-Evolving "
        "Knowledge Distillation Method for Continual Learning",
    ])
    def test_真标题一个都不能误杀(self, real):
        assert is_plausible_section_name(real) is True, repr(real)

    def test_长度阈值就是文档里那个数(self):
        """阈值必须与注释里写的一致 —— 不然注释就是骗人的。"""
        s = "A" * SECTION_NAME_MAX_CHARS
        assert is_plausible_section_name(s) is True
        assert is_plausible_section_name(s + "A") is False

    def test_整段提示词判为脏(self):
        prompt = ("System Prompt: BDI-II Transcript Scorer You are a "
                  "clinical assessment expert ") * 60
        assert is_plausible_section_name(prompt) is False
        assert len(prompt) > SECTION_NAME_MAX_CHARS

    def test_判据是按字符不是按字节(self):
        """中文按字符算：150 个汉字是 450 字节，但不该因此被判脏。"""
        assert is_plausible_section_name("中" * 150) is True


class TestAuthorListRejected:
    """作者行判为脏，以及**被否决的三条规则**的反向用例。

    ## 为什么后半截比前半截重要

    2026-10-04 实测过三条「更有效」的收紧规则（挡得更多），它们**都会杀真标题**：

        结尾是逗号/冒号/连字符  → 杀 `1. Thickness:` / `Conclusion:` / `2. Capability Boundaries:`
        数字密度 ≥ 0.18          → 杀 `18.16 Research frontiers toward 2026` / `25.14 A 2026–2035 research agenda`
        词数上限                 → 杀 `UC-PSRO: … Curriculum for Game-Play`（真标题 13 词）

    当初差点被一个假结论骗过去：只对着**手挑的 20 条**真标题测，
    报出来是「零误杀」；**同一次运行的击杀名单里就躺着 `Conclusion:`**。

    ⇒ 这组反向用例的作用是：**把「为什么不加那三条」钉在判据里**。
    下一个会话看到「还能再挡 105 个」时，会先撞上这批用例，
    而不是重新拍一遍脑袋。
    """

    @pytest.mark.parametrize("junk", [
        # 全部来自真实库（探针 .cache/probe/mvs_probe_section_killlists.py 的全名单）
        "Lichao Ma 1,2, ∗, Yang Sun 3, ∗, Shuaitao Zhao 2,4, ∗, "
        "Yangyi Fang 5, ∗, Cong Qin 1, ∗,Xiaoliang Fu 3, , Yuhan",
        "Hangrui Xu 1,⋆ , Jiarui Wang 1,⋆ , Yang Yang 1,⋆, †, "
        "Chuanbo Zhu 1, Fangda Chen 1,",
        "Binbin Zheng 1,2 ∗† , Zijun Xie 2,3 ∗† , Guanqun Zhao 2,4 ∗† , Enlei Gong 2‡",
        "Xing Ma 5, Xiaoliang Fu 6, Zeyu Chen 2‡",
        "Jamie Santos 1 , Ayhan Alp Aydeniz 1 , Raghav Thakar 1 and Kagan Tumer 11The "
        "Collaborative Robotics and Intell",
    ])
    def test_作者行判为脏(self, junk):
        assert is_plausible_section_name(junk) is False, repr(junk)

    @pytest.mark.parametrize("real", [
        # ↓ 结尾带冒号/逗号的真标题（「结尾截断」规则会杀它们）
        "1. Thickness:", "2. Capability Boundaries:", "3. Length Limit:",
        "Conclusion:", "Explanation:", "Fluid Structure, Rigid Record:",
        "Learning Suffers More Than the Policy Class Under Partial Observability:",
        "2. Formatting Requirements:", "3. Dual Feasibility and Primal Feasibility:",
        "Inductive Step:", "Input Format:", "Output Rules:",
        # ↓ 数字多的真标题（「数字密度」规则会杀它们）
        "18.16 Research frontiers toward 2026",
        "25.14 A 2026–2035 research agenda",
        "6 Experiments 1 2 3 4 5 6 7 8 9 10",
        "3.4 Robustness of Emergent Strategies 463",
        "20.11 Systems: DeepSeek-R1, o1-style models, Kimi k1.5, and 2025–2026 trends",
        # ↓ 词数多的真标题（「词数上限」规则会杀它们）
        "UC-PSRO: Utility-Conditioned Policy-Space Response Oracles with a "
        "Communication-Dropout Curriculum for Game-Play",
        "C Appendix for Section 5: On the deceive the defender repeatedly "
        "under multiple attacker types",
        "Physics-enhanced reinforcement learning for real-time optimal "
        "control of dynamical systems",
    ])
    def test_被否决的三条规则会误杀的真标题一个都不能丢(self, real):
        assert is_plausible_section_name(real) is True, repr(real)

    def test_作者阈值是模块里那个数(self):
        """阈值与文档里写的一致 —— 不然文档就是骗人的。

        构造**刚好在阈值两侧**的形状，不抄实现里的常量去断言结果。
        ⚠ 夹具必须**先自证走在出问题的代码路径上**：形状是
          「词 空格 词 空格 数字」，所以第二个词后面必须**直接是空格 + 数字**
          （`FamilyA 1` 会被大写 A 打断，`Name0` 会被名字里的数字打断，
           两个版本都一个都匹配不上 —— 下面那两行自证就是为了防这个）。
        """
        def hits(n):
            return ", ".join("Given Family %d" % (i + 1) for i in range(n))
        # 夹具自证：确实命中了 n 次，否则下面两条断言在测一个空形状
        from core.sections import _AUTHOR_RE
        for n in (AUTHOR_LIST_MAX_HITS - 1, AUTHOR_LIST_MAX_HITS):
            assert len(_AUTHOR_RE.findall(hits(n))) == n, (
                "夹具形状不对，n=%d 实得 %d" % (n, len(_AUTHOR_RE.findall(hits(n)))))
        assert is_plausible_section_name(hits(AUTHOR_LIST_MAX_HITS - 1)) is True
        assert is_plausible_section_name(hits(AUTHOR_LIST_MAX_HITS)) is False

    def test_人名与数字之间必须隔着名字(self):
        """形状必须是「姓 + 名 + 数字」，光有数字不算。

        否则 `Table 1, Table 2, Table 3` 这类真标题会被误杀。
        """
        assert is_plausible_section_name(
            "Table 1, Table 2, Table 3, Table 4") is True


# ── 纯时间量（2026-10-05 加）──────────────────────────────────────────
#
# 起因：重建前的量测发现库里有 19 种 / 106 块小节名是**纯时间量**
# （`73.91 ms` / `12 min` / `0.8 sec` / `2S`），而现有两条判据
# （长度 ≤200 + 至少两个字母）**全都放行** ——
# 因为 `ms` / `min` / `sec` / `s` 都是字母。
#
# ⚠ 这条规则的形式是 `fullmatch` 而不是 `search`：
#   `Runtime 30 s` 是表格里的片段、`12 min of training` 是正文，
#   两者都**不该**被当成「纯时间量」判脏。
#   误杀面已全量量过：真库 11115 个 distinct section 里 77 个命中，
#   **逐条列出来人工看过，零真标题**；带标注真值集
#   `tests/indexer/data/section_names_labeled.json`（107 条）也零误杀。

class TestTimeOnlyRejected:
    @pytest.mark.parametrize("junk", [
        "73.91 ms", "0.8 sec", "12 min", "17min", "0.002 s", "1.5 hrs",
        "3 minutes", "5 mins.", "0s", "6H", "4S", "9.0s", "61.57 s",
    ])
    def test_纯时间量判为脏(self, junk):
        assert is_plausible_section_name(junk) is False, repr(junk)

    @pytest.mark.parametrize("real", [
        # ⚠ 负控：掺了别的词就**不是**纯时间量，必须留下
        "12 min of training",
        "Runtime 30 s",
        "Min 3",                       # 数字在单位前面
        "min",                         # 光有单位、没有数字
        "Training",                    # 正常单词
    ])
    def test_掺了别的词就不是纯时间量(self, real):
        assert is_plausible_section_name(real) is True, repr(real)

    def test_规则是整串匹配不是子串(self):
        """这条判据一旦写成 `search`，`Runtime 30 s` 就会被误杀。"""
        assert _TIME_ONLY_RE.search("Runtime 30 s") is not None, (
            "夹具自证：子串确实命中，否则下面的断言在测一个空形状")
        assert _TIME_ONLY_RE.fullmatch("Runtime 30 s") is None

    def test_单位大小写与末尾句点都算(self):
        assert is_plausible_section_name("2S") is False
        assert is_plausible_section_name("5 mins.") is False


# ── 切块入口：新数据不该再产生脏名字 ──────────────────────────────────

class TestChunkerGate:
    @pytest.mark.parametrize("text,expect", [
        ("1 Introduction\n正文", "1 Introduction"),
        ("Abstract\nThis paper...", "Abstract"),
        ("References\n[1] x", "References"),
        ("1 引言\n正文", "1 引言"),
        ("100%\n正文", ""),
        ("0,\n1,", ""),
        ("...\n省略", ""),
        ("∑\n求和", ""),
        # ⚠ 2026-10-05：纯时间量曾从这里漏进库里 106 块
        ("12 min\n正文", ""),
        ("73.91 ms\n正文", ""),
    ])
    def test_切块时脏名字被挡(self, text, expect):
        from indexer.chunker import _guess_section
        assert _guess_section(text) == expect


# ── 展示与过滤：存量脏数据也不许露出来 ────────────────────────────────

def _body(r):
    if hasattr(r, "body"):
        return json.loads(bytes(r.body).decode())
    return r


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    from app.backend import library as L
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn


def _add(conn, pid, sections):
    conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                 "VALUES (?,?,?)", (pid, "P " + pid, "{}"))
    for seq, sec in enumerate(sections):
        body = ("这是 %s 小节的英文正文内容。" % sec) * 4
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens)"
                           " VALUES (?,?,?,?,?)", (pid, seq, sec, body, len(body) // 4))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                     "VALUES (?,?,?)", (body, cur.lastrowid, pid))
    conn.commit()


class TestLibraryGate:
    def test_列表里不出现脏名字(self, lib):
        L, conn = lib
        _add(conn, "p1", ["1 Introduction", "100%", "0,", "Abstract", "∑"])
        assert L._sections_of(conn, "p1") == ["1 Introduction", "Abstract"]

    def test_脏名字请求不到内容(self, lib, tmp_path):
        """负控的核心：列表拒了，过滤也必须拒。"""
        L, conn = lib
        _add(conn, "p1", ["1 Introduction", "100%"])
        f = tmp_path / "p1.txt"
        f.write_text("## 1 Introduction\n\n正文。\n", encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"local_txt": str(f)}),))
        conn.commit()
        got = _body(L.get_fulltext("p1", section="100%"))
        assert got.get("section_missing") is True, got
        assert (got.get("chars") or 0) == 0, got

    def test_真名字仍然点得动(self, lib, tmp_path):
        L, conn = lib
        _add(conn, "p1", ["1 Introduction", "100%"])
        f = tmp_path / "p1.txt"
        f.write_text("## 1 Introduction\n\n正文。\n", encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"local_txt": str(f)}),))
        conn.commit()
        got = _body(L.get_fulltext("p1", section="1 Introduction"))
        assert got.get("section_missing") is False, got
        assert (got.get("chars") or 0) > 0, got

    def test_列表与过滤同源(self, lib, tmp_path):
        """**每个**列出来的名字都必须点得动，一个都不能例外。"""
        L, conn = lib
        sections = ["（前言）", "1 Introduction", "4 Discussion 506",
                    "Abstract", "2 Related Work", "1 引言"]
        _add(conn, "p1", sections)
        f = tmp_path / "p1.txt"
        f.write_text("只有标题没有正文结构。\n", encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id='p1'",
                     (json.dumps({"local_txt": str(f)}),))
        conn.commit()
        listed = _body(L.get_fulltext("p1"))["sections"]
        assert listed == sections, listed
        for want in listed:
            got = _body(L.get_fulltext("p1", section=want))
            assert got.get("section_missing") is False, \
                "列出来了却点不动：%r" % want

    def test_全部都是脏名字时列表为空而不是报错(self, lib):
        L, conn = lib
        _add(conn, "p1", ["100%", "0,", "..."])
        assert L._sections_of(conn, "p1") == []
        got = _body(L.get_fulltext("p1"))
        assert got.get("sections") == [], got
        assert got.get("status") == "ok", got

    def test_Reference小节不受影响(self, lib):
        """负控：闸门不能顺手把参考文献过滤弄坏。"""
        L, conn = lib
        _add(conn, "p1", ["References", "1 Introduction"])
        assert L._sections_of(conn, "p1") == ["References", "1 Introduction"]
        got = _body(L.get_fulltext("p1"))
        assert "References" in got["sections"]
