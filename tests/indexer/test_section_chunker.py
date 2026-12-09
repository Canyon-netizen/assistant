r"""小节感知切块（`indexer.chunker.chunk_by_section`）+ 共享 section 识别。

## 为什么这组用例长这样

`chunk_text` 按 `\n\s*\n` 切段落，而 **PDF 抽出的文本几乎没有空行** ——
那 3 个空行还是页边距伪影。于是整篇论文 = 2 个「段落」，
实测 7 页 18746 字符的论文被切成 3 块、均长 6245、每块跨 2~3 个小节。
后果不是「切得不好看」，而是**检索单元失真**：问一个只出现在某一节的问题，
命中的是含三个小节的 7214 字符大块，注入 prompt 的上下文约 7/8 无关。

所以这里的断言不只查「切了几块」，还查**没丢内容**（并集 == 原文）、
**没混节**（每块只属于一个小节）、**没拦腰断词**（切点落在行边界）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import sections as S  # noqa: E402
from indexer.chunker import (  # noqa: E402
    SECTION_MAX_CHARS,
    SECTION_OVERLAP,
    chunk_by_section,
    chunk_text,
)

# ── 夹具：模拟 PDF 抽出的文本（硬换行、几乎没有空行） ──────────────

BODY = ("we split documents into overlapping windows and embed each window "
        "independently before fusing the lexical and dense rankings at query time")


def _para(seed: int, n: int = 46) -> str:
    return " ".join("%s%02d" % (w, seed * 100 + i) for i, w in enumerate(BODY.split()[:n]))


def pdf_like_text(sections=("1 Introduction", "2 Related Work", "3 Method",
                            "4 Experiments", "5 Results", "6 Limitations",
                            "7 Conclusion"),
                  paras_per_section=6, width=88, with_abstract=True) -> str:
    """造一份「像 PDF 抽出来的」正文：有小节标题，但**一个空行都没有**。

    `with_abstract=False` 时不塞 Abstract 行 —— 否则它自己就是一个具名小节，
    「只有 1 个具名小节」那种输入根本造不出来（实测踩过：回退用例一直没走到回退）。
    """
    out = ["Chunking Granularity Under Scrutiny", "R. One, S. Two"]
    if with_abstract:
        out.append("Abstract")
    for i, s in enumerate(sections):
        out.append(s)
        for j in range(paras_per_section):
            # 硬换行：每行 width 个字符，段尾是短行 —— 和真实 PDF 一致
            body = " ".join(_para(i * 10 + j) for _ in range(3))
            for k in range(0, len(body), width):
                out.append(body[k:k + width])
    return "\n".join(out)


# ── 切块：核心行为 ──────────────────────────────────────────────────

class TestChunkBySection:
    def test_每个块只属于一个小节(self):
        text = pdf_like_text()
        chunks = chunk_by_section(text)
        # 每块正文里不应出现**别的**小节标题行
        heads = [ln for ln in text.split("\n")
                 if S.looks_like_heading(ln)]
        for _seq, sec, body in chunks:
            for h in heads:
                if h == sec:
                    continue
                assert not re.search(r"(?m)^%s$" % re.escape(h), body), (
                    "块 section=%r 里混进了别的小节标题 %r" % (sec, h))

    def test_没丢内容_每行都能在某个块里找到(self):
        """每一行原文都能在某个块里找到。

        判据**对重叠免疫**：切块带 OVERLAP 是设计（跨块的句子才接得上），
        所以「拼起来 == 原文」这个断言本身是错的 —— 它假设没有重叠。
        真正要断的是「有没有被**抹掉**」：`_split_section` 曾经只把
        carry（已发出部分尾部）当成新 buf，carry 与 rest 之间那一大段
        没人要，实测一次 flush 抹掉几百上千字符、整篇丢 17%，
        而块数块长全都正常、静默无报错。
        """
        text = pdf_like_text(paras_per_section=16)
        chunks = chunk_by_section(text)
        blob = "\n".join(b for _q, _s, b in chunks)
        missing = [ln for ln in text.split("\n")
                   if len(ln.strip()) >= 20 and ln.strip() not in blob]
        assert not missing, "有 %d 行原文在任何块里都找不到，例如 %r" % (
            len(missing), missing[0][:60] if missing else "")

    def test_重复量有界_重叠不会无限膨胀(self):
        """重叠是「每块多带一点上一块的尾巴」，总重复量必须封顶在 overlap×块数。"""
        text = pdf_like_text(paras_per_section=16)
        chunks = chunk_by_section(text)
        norm = lambda s: re.sub(r"\s+", "", s)
        total, orig = norm("".join(b for _q, _s, b in chunks)), norm(text)
        budget = SECTION_OVERLAP * len(chunks) + len(text) * 0.05
        assert len(total) - len(orig) <= budget, (
            "重复量 %d 超出预算 %d（重叠逻辑可能失控）"
            % (len(total) - len(orig), budget))

    def test_seq_连续且从0开始(self):
        chunks = chunk_by_section(pdf_like_text())
        assert [q for q, _s, _b in chunks] == list(range(len(chunks)))

    def test_块长不超过上限(self):
        text = pdf_like_text(paras_per_section=14)
        chunks = chunk_by_section(text)
        for _q, _s, b in chunks:
            assert len(b) <= SECTION_MAX_CHARS + 200, (
                "块长 %d 远超上限 %d" % (len(b), SECTION_MAX_CHARS))

    def test_相邻块带重叠_跨块句子才接得上(self):
        """同一小节内相邻两块必须共享一段文字。

        没有重叠的话，一句被切点劈开的句子在**任何一块里都不完整** ——
        检索命中哪一块都拿不到那句。反过来，块里也没有重复负担
        （重叠 176 字符 / 上限 180）。
        """
        text = pdf_like_text(paras_per_section=16)
        # 找一对同属一个小节的相邻块
        chunks = chunk_by_section(text)
        for i in range(len(chunks) - 1):
            if chunks[i][1] != chunks[i + 1][1] or chunks[i][1] == S.PREAMBLE_NAME:
                continue
            a, b = chunks[i][2], chunks[i + 1][2]
            shared = 0
            for k in range(min(len(a), len(b)), 0, -1):
                if a[-k:] == b[:k]:
                    shared = k
                    break
            assert shared > 0, "块 %d 与 %d 之间没有重叠（%s / %s）" % (
                i, i + 1, a[-40:], b[:40])
            assert shared <= SECTION_OVERLAP, "重叠 %d 超过上限 %d" % (shared, SECTION_OVERLAP)
            return
        pytest.fail("没有找到同一小节内的相邻块，夹具失效")

    def test_重叠为0时确实没有重叠(self):
        """负控：overlap=0 时重叠长度必须是 0 —— 否则上一条是假通过。"""
        chunks = chunk_by_section(pdf_like_text(paras_per_section=16), overlap=0)
        for i in range(len(chunks) - 1):
            a, b = chunks[i][2], chunks[i + 1][2]
            for k in range(min(len(a), len(b)), 0, -1):
                if a[-k:] == b[:k]:
                    raise AssertionError("overlap=0 却仍有 %d 字符重叠" % k)

    def test_切点不拦腰断行(self):
        """每块都以完整行为单位拼成 —— 单词不会从中间被切开。

        判据：块的**最后一行**与**第一行**都能在原文里找到原样的一行。
        """
        text = pdf_like_text(paras_per_section=14)
        src_lines = set(text.split("\n"))
        for _q, _s, body in chunk_by_section(text):
            ls = [l for l in body.split("\n") if l.strip()]
            assert ls, "空块"
            for edge in (ls[0], ls[-1]):
                # 标题行可能被 strip 掉首尾空白，比较时也 strip
                assert edge.strip() in {s.strip() for s in src_lines}, (
                    "块的边缘不是原文的一整行：%r" % edge[:60])

    def test_每块都带section名(self):
        chunks = chunk_by_section(pdf_like_text())
        assert all(sec for _q, sec, _b in chunks), "存在 section 为空的块"

    def test_前言不被丢掉(self):
        """标题/作者/摘要那一段必须单独成块 —— 丢掉等于把摘要移出检索。"""
        chunks = chunk_by_section(pdf_like_text())
        first = chunks[0][2]
        assert "Chunking Granularity Under Scrutiny" in first
        assert chunks[0][1] == S.PREAMBLE_NAME

    def test_认不出小节时回退到chunk_text(self):
        plain = "no headings here at all\njust body text line one\nline two\n" * 40
        assert chunk_by_section(plain) == chunk_text(
            plain, max_chars=SECTION_MAX_CHARS, overlap=180)

    def test_小节太少时回退(self):
        """前言 + 只有 1 个具名小节 = 等于没分，切了也只会得到碎片。

        `with_abstract=False` 是必须的：Abstract 自己也是一个具名小节，
        带上它就变成 2 个，回退分支根本走不到。
        """
        text = pdf_like_text(sections=("1 Introduction",), paras_per_section=8,
                             with_abstract=False)
        assert chunk_by_section(text) == chunk_text(
            text, max_chars=SECTION_MAX_CHARS, overlap=SECTION_OVERLAP)


# ── 中文与 markdown ─────────────────────────────────────────────────

class TestOtherFormats:
    def test_中文小节(self):
        lines = ["基于深度学习的跨模态检索方法研究", "张三, 李四", "摘要",
                 "跨模态检索旨在给定一种模态的查询时找回候选集合。"]
        for name in ("1 引言", "2 相关工作", "3 方法", "4 实验", "5 结论"):
            lines.append(name)
            lines.extend("这是第 %s 小节的正文内容，重复若干次以形成长度。" % name
                         for _ in range(3))
        chunks = chunk_by_section("\n".join(lines))
        secs = {s for _q, s, _b in chunks}
        for want in ("1 引言", "3 方法", "5 结论"):
            assert want in secs, "中文小节 %r 没被认出来，实得 %r" % (want, secs)

    def test_markdown小节(self):
        md = "# 标题\n\n摘要。\n\n## 2 方法\n\n我们这样做。\n\n### 2.1 数据集\n\n数据集说明。\n"
        secs = [s for _q, s, _b in chunk_by_section(md)]
        assert "2 方法" in secs or "2.1 数据集" in secs
        # markdown 标题不带 # 号进 section
        assert all(not s.startswith("#") for s in secs)


# ── 共享识别模块 ────────────────────────────────────────────────────

class TestCoreSections:
    @pytest.mark.parametrize("line", [
        "41.2", "50.8", "53.6", "341", "48.1", "137", "1 0.82 0.71",
    ])
    def test_纯数字行不是小节标题(self, line):
        r"""正文里的数字（表格、指标值）曾被当成编号小节。

        实测真 PDF（paper.pdf）切出 '41.2'/'50.8'/'53.6'/'341'/'48.1'/'137'
        六个「小节」，5~53 字一个，还把真的 Method/Results 腰斩了。
        根因是编号式模式里分隔符写成可选，正则回溯后 `\d+` 单独就能匹配。
        """
        assert not S.looks_like_heading(line), (
            "纯数字行 %r 被当成了小节标题" % line)

    @pytest.mark.parametrize("line", [
        "1 引言", "1引言", "二、相关工作", "3.1 数据集", "摘要", "结论",
    ])
    def test_真小节仍认得出(self, line):
        assert S.looks_like_heading(line), "真小节 %r 认不出来了" % line

    @pytest.mark.parametrize("line", [
        "1. Introduction", "1 Introduction", "2.1 Related Work",
        "12.3 Experimental Setup", "3. Method", "Abstract", "References",
    ])
    def test_英文编号式小节(self, line):
        assert S.looks_like_heading(line), "英文小节 %r 认不出来了" % line

    @pytest.mark.parametrize("line", ["2026年10月", "Oct 2026", "2026", "March 26, 2026"])
    def test_日期行不是小节(self, line):
        assert not S.looks_like_heading(line), "日期行 %r 被当成了小节标题" % line

    def test_iter_by_heading_首尾相接不重不漏(self):
        text = pdf_like_text()
        parts = S.iter_by_heading(text)
        assert parts[0][1] == 0
        assert parts[-1][2] == len(text)
        for a, b in zip(parts, parts[1:]):
            assert a[2] == b[1], "小节之间有缝或有重叠：%r -> %r" % (a, b)

    def test_iter_by_heading_与heading_spans同源(self):
        text = pdf_like_text()
        spans = S.heading_spans(text)
        parts = S.iter_by_heading(text)
        # 每个小节的起点都必须是某个标题行（除前言）
        starts = {s for _n, s, _e in parts} - {0}
        assert starts == {s for s, _e, _t in spans}

    def test_heading_spans_两种来源各出一条不重复(self):
        """普通文本标题与 `##` 标题都要收进来，各出一条。

        两种来源按构造互斥（一个要求行首 `#`、一个要求数字/字母），
        所以这里断的是**都收进来了且不重**，不是「去重逻辑在工作」。
        """
        text = "3 Method\nwe do things here\n\n## 2 Data\n\nmore text\n"
        spans = S.heading_spans(text)
        assert [t for _s, _e, t in spans] == ["3 Method", "2 Data"], spans
        starts = [s for s, _e, _t in spans]
        assert len(starts) == len(set(starts)), "有重叠的标题行：%r" % spans

    def test_split_sections_不含标题行(self):
        """与 heading_spans 相反：start 在标题**之后**（摘要抽取依赖这个位置）。

        判据不写死下一个字符 —— `m.end()` 落在行尾换行**之前**，
        所以 `text[start:]` 是 `'\nwe do things here'` 而不是 `'we d...'`。
        """
        text = "intro\n3 Method\nwe do things here\n"
        sec = S.split_sections(text)[0]
        assert not text[sec["start"]:].startswith("3 Method"), "start 落在标题行里"
        assert text[sec["start"]:].lstrip().startswith("we do things here")

    def test_heading_spans_含标题行(self):
        text = "intro\n3 Method\nwe do things here\n"
        s, _e, title = S.heading_spans(text)[0]
        assert text[s:s + len("3 Method")] == "3 Method"
        assert title == "3 Method"


# ── 主路径守门（2026-10-05）：脏标题不许变成小节 ───────────────────────
#
# 起因：`is_plausible_section_name` 一直只装在 `indexer.chunker._guess_section`
# （`chunk_text` **兜底路**）里，而生产主路径
# `chunk_by_section → iter_by_heading → heading_spans` **从不调它**。
# ⇒ 真库里 628 种 / 2810 块脏小节名是**当前代码自己产出的**：
#   `scripts/papers/rebuild_sections.py` 的 dry-run 实测
#   `正文块 51121 → 51121 · 小节名 11115 → 11115 · 闸判脏 1161 → 1161`，
#   **逐个数字相同 ⇒ 重建是空操作**，只有把闸挂到主路径上才清得掉。

JUNKY_DOC = (
    "Title: A Paper\nAuthors: Someone\n\n"          # 前言
    "1 Introduction\nintro body here\n\n"           # 真标题
    "27.78%\nthis is a table residue line\n\n"     # 脏：纯百分比
    "2 Related Work\nrelated body here\n\n"         # 真标题
    "73.91 ms\nlatency table row\n\n"              # 脏：纯时间量
    "3 Conclusion\nconclusion body here\n"          # 真标题
)


class TestJunkHeadingNeverBecomesSection:
    def test_脏标题不出现在小节名里(self):
        names = [n for n, _s, _e in S.iter_by_heading(JUNKY_DOC)]
        assert "27.78%" not in names
        assert "73.91 ms" not in names
        assert "1 Introduction" in names and "3 Conclusion" in names

    def test_脏标题那段正文并入上一个真小节(self):
        """丢的是**切界**，不是内容。

        ⚠ 这条是安全红线：脏标题下面的正文必须还在库里，
        否则重建之后会**静默丢内容** —— 而检索不报错，只是答不出来。
        """
        parts = S.iter_by_heading(JUNKY_DOC)
        blob = "".join(JUNKY_DOC[s:e] for _n, s, e in parts)
        assert "this is a table residue line" in blob
        assert "latency table row" in blob
        # 具体落点：脏段应该挂在它前面那个真小节名下
        by_name = {n: JUNKY_DOC[s:e] for n, s, e in parts}
        assert "this is a table residue line" in by_name["1 Introduction"]
        assert "latency table row" in by_name["2 Related Work"]

    def test_丢标题后仍然覆盖全文不漏不重(self):
        parts = S.iter_by_heading(JUNKY_DOC)
        assert parts[0][1] == 0
        assert parts[-1][2] == len(JUNKY_DOC)
        for a, b in zip(parts, parts[1:]):
            assert a[2] == b[1], "小节之间有缝或有重叠：%r -> %r" % (a, b)

    def test_边界仍然是标题行_不是凭空造的(self):
        """⚠ 丢脏标题后这条从「相等」变成「子集」——
        既有判据 `test_iter_by_heading_与heading_spans同源` 用的是没有脏标题的
        夹具（实测 8 个标题 0 个脏），所以它逐字不动地继续绿。
        """
        starts = {s for _n, s, _e in S.iter_by_heading(JUNKY_DOC)} - {0}
        assert starts <= {s for s, _e, _t in S.heading_spans(JUNKY_DOC)}

    def test_第一个标题就脏时全文并入前言(self):
        text = "Title: A Paper\nsummary\n\n27.78%\nresidue\n\n2 Method\nbody\n"
        parts = S.iter_by_heading(text)
        assert parts[0][0] == S.PREAMBLE_NAME
        assert "residue" in text[parts[0][1]:parts[0][2]]
        assert parts[-1][2] == len(text)


class TestControlCharSectionName:
    """真库 15 种小节名含 `\\x00-\\x1f`，其中 3 种/5 块能过前四条判据
    （`2\\x03+Et` 只有 2 个字母、`⌦\\x00min Figure 3: …` 有 69 个字母）。
    ⇒ 补一条「不得含控制字符」。零误杀：没有真小节名会含 `\\x00-\\x1f`。"""

    @pytest.mark.parametrize("junk", [
        "2\x03+Et", "2\x11", "2\x03", "\x060 \x00\x06",
        "⌦\x00min Figure 3: Illustration of a Simplex-style mechanism",
        "D\x00sg( pT (· | x, r )) pS",
        "\x19\x11\x14\x13\x15\x12\x03 \x04\x15\x12",
    ])
    def test_含控制字符判为脏(self, junk):
        assert S.is_plausible_section_name(junk) is False, repr(junk)

    @pytest.mark.parametrize("real", [
        # ⚠ 负控：这些是**排版/数学符号**，不是控制字符，必须留下
        "3.1 Problem Formulation",
        "A Unified View of Attention",
        "∑ over the simplex set",          # Σ U+2211，**不是** \x1a
        "x ≥ y for all ε",           # ≥ ε
        "Figure 3: Illustration of a Simplex-style mechanism",
        "（前言）",
    ])
    def test_正常符号名一个都不能误杀(self, real):
        assert S.is_plausible_section_name(real) is True, repr(real)

    def test_被控制字符规则误伤的不是超参行(self):
        """⚠ 我第一版把 `Method (Fixed)` 放进上面那组负控，红了 ——
        查下去是**我选错了样本**：它被 2026-10-04 的超参行规则
        （`_HPARAM_ROW_RE`）有意判脏，与控制字符无关。
        ⇒ 按规矩**改期望值、不改判据**：拿掉它，并在这里钉住这个事实，
          免得下一个人再拿同一条去试。
        """
        assert S.is_plausible_section_name("Method (Fixed)") is False
        assert S._HPARAM_ROW_RE.search("Method (Fixed)") is not None


# ── 收敛：必须是别名而不是拷贝 ──────────────────────────────────────

class TestConvergence:
    def test_paper_summarizer用同一份正则(self):
        import skills.research.paper_summarizer as PS
        assert PS.SECTION_RE is S.SECTION_RE, "paper_summarizer 拷贝了一份正则"
        assert PS.SECTION_PATTERNS is S.SECTION_PATTERNS
        assert PS._split_sections is S.split_sections
        assert PS._looks_like_heading is S.looks_like_heading
        assert PS._is_date_line is S.is_date_line

    def test_chunker用同一份正则(self):
        import indexer.chunker as C
        assert C.SECTION_RE is S.SECTION_RE, "chunker 拷贝了一份正则"

    def test_library的markdown正则同源(self):
        from app.backend import library as L
        assert L._SEC_HEAD_RE is S.MARKDOWN_HEADING_RE


# ── 不许动的东西（本次是加法式改动的守门人） ─────────────────────────

class TestDPRInvariantUnchanged:
    def test_DPR卡片仍然恰好切成1块(self):
        """`db/dpr_source.chunk_source` 依赖这个性质。

        它的卡片 median 1935 / max 4930 字符，**全部 < 8192**，
        所以「每篇 1 块」= RAG_TOP_K=4 能给出 4 篇不同论文。
        改 chunk_text 的切分逻辑等于动这个前提 —— 所以这次是加法式改动。
        """
        card = ("\n".join(["A Paper Title About Retrieval", "中文标题: 检索论文",
                           "作者: A, B, C", "摘要: some abstract text here."] +
                          ["这是正文里的一行内容。" * 3] * 120))
        assert len(chunk_text(card)) == 1, (
            "chunk_text 对 DPR 卡片的 1 块性质被破坏了 → %d 块" % len(chunk_text(card)))


# ── 静默降级护栏 ────────────────────────────────────────────────────

class TestNoSilentDegradation:
    """`_parse_pdf` 里包着 `except Exception` → 退回文件名。

    这个 except 是有意的（抽取器不可用不该让整篇论文索引失败），
    但代价是**任何抽取器内部错误都会静默降级**：本轮真的踩到过 ——
    收敛 section 正则时误删了 `_ABSTRACT_HEADINGS`，`NameError` 被吞掉，
    表现只是「标题变成文件名、abstract_source 变 none」，
    块数块长全都正常，没有一行报错。
    所以这里正向断言「抽取器真的抽到了」，而不是断言「不报错」。
    """

    @staticmethod
    def _make_pdf(tmp_path, cjk=False):
        fitz = pytest.importorskip("fitz")
        doc = fitz.open()
        page = doc.new_page()
        if cjk:
            page.insert_text((60, 70), "基于深度学习的跨模态检索方法研究",
                             fontsize=15, fontname="china-s")
            page.insert_text((60, 100), "张三, 李四, 王五",
                             fontsize=10, fontname="china-s")
            page.insert_text((60, 130), "摘要", fontsize=11, fontname="china-s")
            for i, line in enumerate([
                    "跨模态检索旨在给定一种模态的查询时从另一种模态",
                    "中找回语义相关的候选集合。近年来基于深度学习的",
                    "方法在这一任务上取得了显著的提升。"]):
                page.insert_text((60, 155 + i * 16), line, fontsize=9.5,
                                 fontname="china-s")
            page.insert_text((60, 215), "1 引言", fontsize=11, fontname="china-s")
            page.insert_text((60, 240), "传统做法依赖人工设计的特征。",
                             fontsize=9.5, fontname="china-s")
        else:
            page.insert_text((60, 70), "Cross-Encoder Re-ranking for Dense Retrieval",
                             fontsize=14)
            page.insert_text((60, 95), "A. Researcher, B. Scientist", fontsize=10)
            page.insert_text((60, 120), "Abstract", fontsize=11)
            for i, line in enumerate([
                    "We present a systematic evaluation of retrieval augmented",
                    "generation for scientific question answering and report",
                    "precision, recall and ndcg on three public benchmarks."]):
                page.insert_text((60, 145 + i * 16), line, fontsize=9.5)
            page.insert_text((60, 205), "1 Introduction", fontsize=11)
            page.insert_text((60, 230), "Dense retrieval replaced sparse matching.",
                             fontsize=9.5)
        p = tmp_path / ("cjk.pdf" if cjk else "en.pdf")
        doc.save(str(p))
        doc.close()
        return str(p)

    def _run(self, tmp_path, cjk):
        from indexer.pipeline import _parse_pdf
        text, title, abstract, tsrc, asrc, authors = _parse_pdf(self._make_pdf(tmp_path, cjk))
        return text, title, abstract, tsrc, asrc, authors

    def test_英文PDF_标题来自正文而不是文件名(self, tmp_path):
        _t, title, _a, tsrc, asrc, authors = self._run(tmp_path, cjk=False)
        assert tsrc == "text", "标题退回了 %r（抽取器很可能抛了异常被 except 吞掉）" % tsrc
        assert title == "Cross-Encoder Re-ranking for Dense Retrieval", title
        assert authors == ["A. Researcher", "B. Scientist"], authors
        assert asrc == "section", "摘要没走 section 路径：%r" % asrc

    def test_中文PDF_标题与作者都抽得到(self, tmp_path):
        _t, title, _a, tsrc, asrc, authors = self._run(tmp_path, cjk=True)
        assert tsrc == "text", "中文标题退回了 %r" % tsrc
        assert title == "基于深度学习的跨模态检索方法研究", title
        assert authors == ["张三", "李四", "王五"], authors
        assert asrc == "section", "中文摘要没走 section 路径：%r" % asrc



class TestGuessSectionNoCrash:
    """`_guess_section` 曾对四种常见开头直接抛 AttributeError。

    2026-10-02 真实 arXiv 全文入库时炸出来：83k 字符的 PDF 抽出的文本，
    第一个块以 "2 Related Work" 之类开头，AttributeError 直接把整次
    入库打断。

    根因：`core.sections.SECTION_RE` 是**四个分支的 alternation，每个分支
    各带一个捕获组**（共 4 组），而 `_guess_section` 写的是 `m.group(1)`
    —— 匹配落到第 2/3/4 分支时 group(1) 是 None，`.strip()` 就炸。
    凡是以 `Abstract` / `Introduction` / `摘要` / `引言` 开头的文本必崩，
    而这正是学术论文最常见的开头，中英文都中招。
    """

    # (开头, 期望的 section)：四个分支各一条，外加一个不该匹配的
    CASES = [
        ("1 Introduction", "1 Introduction"),          # 分支1 编号式
        ("Abstract", "Abstract"),                      # 分支2 英文具名
        ("三、方法", "三、方法"),                       # 分支3 中文编号式
        ("摘要", "摘要"),                               # 分支4 中文具名
        ("正文随便一段话", ""),                         # 不该匹配
    ]

    def test_四种开头都不崩且取到标题(self):
        from indexer.chunker import _guess_section
        for head, want in self.CASES:
            got = _guess_section(head + "\n\nbody text")
            assert got == want, "开头 %r 解析成 %r，期望 %r" % (head, got, want)

    def test_整条chunk_text不崩(self):
        """守卫要钉在真正会炸的那一层，不是内部小函数。"""
        from indexer.chunker import chunk_text
        for head, _want in self.CASES:
            pieces = chunk_text((head + "\n\nbody text. ") * 30)
            assert pieces, "开头 %r 切不出块" % head

    def test_真实arXiv全文形态不崩(self):
        """复现现场：PDF 抽出来的文本以全大写标题开头，块首落在具名小节上。"""
        from indexer.chunker import chunk_text
        text = ("RANKING-AWARE PROMPT OPTIMIZATION FOR\n\nTian Xia Minghao Liu\n\n"
                "Abstract\n\nWe study prompt optimization.\n\n"
                "1 Introduction\n\nRecent work has explored agents.\n\n"
                "2 Related Work\n\nEarlier systems ranked candidates.\n\n"
                "3 Method\n\nWe propose a ranking aware objective.\n\n"
                "4 Experiments\n\nWe evaluate on three benchmarks.\n\n"
                "5 Conclusion\n\nPrompt ordering matters.\n")
        pieces = chunk_text(text)
        assert pieces, "切不出块"
        assert all(isinstance(p[1], str) for p in pieces)
        # chunk_text 只保证不崩；按小节切是 chunk_by_section 的职责
        by_sec = chunk_by_section(text)
        assert len(by_sec) >= 3, "按小节切只切出 %d 块：%s" % (
            len(by_sec), [b[1] for b in by_sec])
        secs = [b[1] for b in by_sec if b[1]]
        assert "Abstract" in secs, "小节标题没抽出来：%s" % secs
        assert "5 Conclusion" in secs, "编号式小节没抽出来：%s" % secs
