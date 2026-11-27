"""paper_summarizer skill — 抽 PDF / arxiv_id / raw text 的关键信息。

不调 LLM 的版本（rule-based）：
- 抽 title / authors / abstract / sections / figures / tables / references 位置
- 算一些简单统计：字数、段落数、figure 数、citation 数
- 输出结构化摘要（dict）

⚠️ **MVP 不做"理解式摘要"**（需要 LLM）。用户问"这篇论文讲啥"时输出结构化摘要，
不是 LLM-style 自然语言摘要。LLM 摘要留给用户自己写 prompt 调 `LLMClient`。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SKILL_NAME = "paper_summarizer"
SKILL_VERSION = "1.0.0"

# ── 章节标题模式 / 小节切分 / 日期行 ──
#
# 2026-10-02 收敛到 `core.sections`。原来这一整块在本文件里**自成一份**，
# 而 `indexer/chunker.py` 另有一份只含 11 个英文词的 —— 三份正则各自演化，
# 中文支持只补到了本文件这一份，于是「切块时认得中文、小节抽取时不认」；
# 正文里的纯数字行（'41.2'）被当成编号小节这类误判，也只在一半路径上修。
#
# 下面这些名字是**别名**（不是拷贝），改动只发生在 core.sections 一处。
from core.sections import (  # noqa: E402,F401
    PREAMBLE_NAME,
    SECTION_PATTERNS,
    SECTION_RE,
    is_date_line as _is_date_line,
    looks_like_heading as _looks_like_heading,
    split_sections as _split_sections,
)


# CJK 字符范围（常用汉字 + 扩展A + 中文标点）
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _is_cjk_initial(line: str) -> bool:
    """这一行以 CJK 字符开头 —— `isupper()` 在 CJK 上恒为 False，
    所以「首字母大写」这条判据对中文标题完全不适用。"""
    l = (line or "").strip()
    return bool(l) and bool(_CJK_RE.match(l))


def _title_len_ok(line: str) -> bool:
    """标题长度门 —— 拉丁与 CJK 用**不同的下限**。

    拉丁沿用 10 < len < 200（不变，避免回归）。
    CJK 用 4 <= len <= 100：
      · 下限 4：'知识图谱构建' 4 个字就是个完整论文标题，
        而 3 个字以下（'综述'）更可能是小节标题而不是论文标题。
      · 上限 100：200 个汉字的「标题」一定是正文。
        CJK 单字信息量远大于拉丁字母，同一上限对 CJK 明显过宽。
    """
    l = (line or "").strip()
    n = len(l)
    if _is_cjk_initial(l):
        return 4 <= n <= 100
    return 10 < n < 200



FIGURE_RE = re.compile(r"(?i)\b(figure|fig\.?)\s*(\d+)[\s:.]")
TABLE_RE = re.compile(r"(?i)\btable\s*(\d+)[\s:.]")
EQUATION_RE = re.compile(r"^\s*(\(\d+\))\s*$", re.MULTILINE)

# ── 多行标题的续行判定 ─────────────────────────────────────────────────
#
# ⚠ 2026-10-01 修：原来取到第一条像标题的行就 break，于是 LaTeX 里
# \title{第一行:\\第二行} 这种（极常见）只抽到前半截。实测真 PDF：
#     抽到 'Cross-Encoder Re-running for Dense Retrieval:'    ← 少了副标题
#     应为 'Cross-Encoder Re-running for Dense Retrieval:
#            A Controlled Study on Latency-Accuracy Trade-offs'
# 出处里显示的就是这个截断串，用户根本看不出论文全名。
#
# 但**不能无脑吸收下一行** —— 标题后面紧跟着的正是作者 / 单位 / 日期 /
# Abstract 小节，吸错就把作者写进标题。所以只在「第一行明显没写完」时
# 才往下找，且每一行都要过 _title_line_veto。
#
# ⚠ 2026-10-02 补的 CJK 支持（原来这条注释说的是「已知限制：中文标题抽不到」）：
#   判据 `line[0].isupper()` 对 CJK 恒为 False，而 10 < len() < 200 这个
#   长度门是按**拉丁字符数**定的，对 CJK 也不合适（'大语言模型综述' 7 个字
#   就是完整标题，'机器学习' 4 个字也不算短）。
#   现在分成两套门，见 _title_len_ok()。

# 标题「没写完」的信号：行尾是续行标点，或行尾悬着介词/连词。
_TITLE_CONTINUATION_PUNCT = (":", ",", ";", "-", "–", "—", "/", "(", "[")
_TITLE_DANGLING_RE = re.compile(
    r"\b(for|of|on|in|to|with|and|or|via|under|through|from|by|as|at|is|are|"
    r"the|a|an|its|their|between|among|towards|into|based|using)$",
    re.IGNORECASE)

# 最多吃几行续行。真实的多行标题九成是两行；放到 3 行以上，
# 一旦判错就是把整段摘要吸进标题。
_TITLE_MAX_CONTINUATION_LINES = 3

# 作者行的形态之一：缩写带点（"A. Researcher, B. Scientist"）。
# 刻意**不加 IGNORECASE** —— 加上之后 [A-Z] 会匹配小写，
# 判别力大幅下降。
_TITLE_AUTHOR_INITIALS_RE = re.compile(r"\b[A-Z]\.\s*[A-Z]")
# 作者行的形态之二：邮箱 / URL / 单位 / 版权声明。
_TITLE_AUTHOR_AFFIL_RE = re.compile(
    r"(@|https?://|university|institute|inst\.|department|dept\.|laborator|"
    r"\blab\b|college|academy|research (?:center|centre|group)|e-?mail|"
    r"corresponding author|all rights reserved|licen[sc]e|"
    r"creative commons)", re.IGNORECASE)
# 作者行的形态之三：「首字母大写的词」用逗号并列成清单
# （"Ashish Vaswani, Noam Shazeer" / "Jane Doe, John Roe"）。
# 没有这条，单行标题 'Attention Is All You Need' 下一行的作者行
# 会被当成续行吞进标题。
_TITLE_NAME_LIST_RE = re.compile(
    r"^[A-Z][\w.'’-]*(?:\s+[A-Z]\.)*(?:\s+[A-Z][\w.'’-]*)*"
    r"(?:\s*,\s*[A-Z][\w.'’-]*(?:\s+[A-Z]\.)*"
    r"(?:\s+[A-Z][\w.'’-]*)*)+$")
# LaTeX \date{...} 抽出来就一行：'Oct 2026' / 'March 26, 2026' / '26 March 2026'。
# 三种写法都要认 —— 只认 'Month YYYY' 的话，\date{March 26, 2026}
# 会被当成标题续行吃掉（实测：日期行 13 字，过得了 10..200 的长度门）。
_TITLE_DATE_RE = re.compile(
    r"^(?:"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"|\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
    r")"
    r"(?:\s+\d{1,2}\b)?"      # 日：'March 26, 2026'
    r"\s*\.?"
    r"(?:\s*,?\s*\d{2,4})?"   # 年
    r"$", re.IGNORECASE)

# ── 摘要线索短语（在 abstract 段里找） ──
ABSTRACT_CUES = [
    "we propose", "we present", "we introduce", "we show", "we demonstrate",
    "this paper", "in this work", "our contributions", "our approach",
    "我们提出", "本文", "我们",
]

# 摘要段落的字符数下限 / 上限。
#
# ⚠️ 上限原先硬编码在 _extract_abstract 里写成 1500，超过就**静默不认**，
# 返回 abstract=None 而不报任何错 —— 实测 arXiv:2005.14165（GPT-3，摘要 1789 字）
# 因此被判成"抽到了标题作者、就是没摘要"，整条 paper_deep_read 链照样全绿，
# 下游把 "摘要：\nnull" 喂给了 review。1789 字的长摘要在 arXiv 上很常见，
# 所以这里放宽到 8000（再长就不是摘要而是正文了）。
_ABSTRACT_MIN_CHARS = 80
_ABSTRACT_MAX_CHARS = 8000

# 抽不出摘要就是"没抽到"，不能返回一个"看起来成功"的结果。
# 这些字段为空时给结果挂上 error 键，交由调用方（工作流引擎）判失败/降级。
ESSENTIAL_FIELDS = ("title", "abstract")


# ── 证据边界（2026-10-04 新增）────────────────────────────────
# 「本次调用手上有没有正文」这句话以前**只写在 METADATA["notes"] 里**。
# 那是给读文档的人看的，而 paper_deep_read 模板喂给模型的**只有 result**。
#
# 实测（.cache/probe/probe_arxiv_sections.py，离线复现 summarize_arxiv 的拼文本逻辑）：
#     arxiv_id 路径 → sections 恒 []、section_count 恒 0、
#                   stats.figure_mentions / table_mentions / equation_labels 恒 0、
#                   error 为 None ⇒ 引擎 `_classify_result` 判 **ok** ⇒ 步骤行画 ✅
# ⇒ 三个 0 全都长得像「这篇论文没有章节、没有图表、没有公式」，
#    而真相是「本 skill 压根没下载 PDF，没东西可切」。
#    **「没拿到」被渲染成了「没有」** —— 本项目反复治的那一族。
#
# ⇒ 所以这句话必须进返回值。`body_available` 给程序判，
#   `evidence_scope` 给模型读（它会原样进 prompt，措辞按「读者是人或模型」写）。
#
# ⚠ 两条必须一起改，只改一条会出现更坏的状态：
#   只加 body_available → 模型看不到，仍会把 sections=[] 讲成「论文没有章节」
#   只加 evidence_scope → 程序看不到，仍可能按「有正文」处理
SCOPE_NO_BODY = (
    "【只有元数据，没有正文】本次只取到 arXiv 元数据（标题/作者/摘要），"
    "未下载 PDF。因此 sections 为空、section_count 为 0、"
    "stats 里的图表/公式计数为 0，都是「无正文可切」，"
    "**不是**这篇论文没有章节或图表。"
    "凡是需要正文才拿得到的东西（实验设置、消融、表格数字、可复现性细节），"
    "一律明说「未获取到正文，无法判断」，不要从摘要推断。"
)
SCOPE_HAS_BODY = (
    "【有正文】本次输入 %d 字符，可按章节切分；"
    "sections 为空说明这份输入里没有可识别的章节标题，"
    "而**不是**没拿到正文。"
)


def _attach_evidence_scope(result: Dict[str, Any], has_body: bool,
                           char_count: int = 0) -> Dict[str, Any]:
    """给结果挂上「本次手上有没有正文」。见上面 SCOPE_* 的说明。"""
    result["body_available"] = bool(has_body)
    result["evidence_scope"] = (
        SCOPE_HAS_BODY % char_count if has_body else SCOPE_NO_BODY
    )
    return result



# abstract 字段的来源标记。三种取值，调用方/前端据此判断可不可信：
#   section    真的从 Abstract 章节抽的        —— 可信
#   body_para  从正文里捞的「我们提出…」段落 —— **不是摘要**，要标出来
#   None       没抽到                            —— 走 error

# 小节标题里代表「摘要」的那些写法。中文论文写「摘要」/「摘 要」，
# 英文写 Abstract / ABSTRACT。
# ⚠ 原来这个元组里 '摘 要' **写了两遍**（同一个字符串，不可能有意为之），
#   位置被 '摘  要'（两个空格，Word 里手动对齐标题时很常见）占了。
_ABSTRACT_HEADINGS = ("abstract", "摘要", "摘 要", "摘  要", "内容摘要")


def _is_abstract_heading(title: str) -> bool:
    t = (title or "").strip().lower()
    return any(t.startswith(h) for h in _ABSTRACT_HEADINGS)


# 无空行 PDF 上，一个「段落」大概是几行？双栏排版里正文段落通常折成
# 3-8 行；超过这个数基本意味着已经跨过了小节边界而标题没被认出来。
_BODY_PARA_MAX_LINES = 8


def _clip_around_cue(block: str) -> str:
    """把一整块没有空行结构的文本，裁到**含线索词的那一段**。

    ⚠ 锚点必须在**线索词所在行**，不能从块首开始走。
    第一版从块首走、遇到小节标题就停，结果在 'Introduction' 处停下，
    线索词所在的 'We propose ...' 那行整个落在外面，
    实测 321 字的整篇文档变成了 source='none' —— 是不撒谎了，
    但把唯一可用的那句贡献陈述也丢了。

    现在：先找第一行含线索词的行，从**那一行**开始往后收，
    遇到小节标题或超过 _BODY_PARA_MAX_LINES 行就停。
    裁完还不到 _ABSTRACT_MIN_CHARS 就返回空串，让调用方记 'none' ——
    「拿不到就说拿不到」，而不是退回整篇文档。
    """
    lines = block.splitlines()
    start = 0
    for i, line in enumerate(lines):
        if any(cue in line.lower() for cue in ABSTRACT_CUES):
            start = i
            break
    keep = []
    for line in lines[start:]:
        if keep and _looks_like_heading(line):
            break
        keep.append(line)
        if len(keep) >= _BODY_PARA_MAX_LINES:
            break
    return "\n".join(keep).strip()


def _extract_abstract(text: str, sections: List[Dict[str, Any]]
                      ) -> Tuple[Optional[str], str]:
    """抽 Abstract 段。返回 (摘要, 来源标记)。

    ⚠ 2026-10-01 改：原来只返回摘要文本，fallback 命中时**不带任何来源标记**
    就把一个正文段落当摘要返回。实测：某篇论文没有 Abstract 章节，
    抽出来的是

        abstract = 'Our Setup\nIn this work, we propose ...'

    —— 那是正文里的一小节，字段名叫 `abstract`，下游 review 照单全收。
    `ESSENTIAL_FIELDS` 只查非空，所以它还「成功」了。
    拿不到摘要就说拿不到；退而求其次用正文段落时必须标出来。
    """
    # 1) 找 Abstract section
    for sec in sections:
        # ⚠ 2026-10-02 补中文：原来只认 startswith("abstract")，
        #   于是中文论文的「摘要」小节一个都认不出来，
        #   摘要抽取直接掉进 body_para 兜底 —— 而兜底在无空行 PDF 上
        #   会把整篇文档当摘要（见下面第 2 步）。
        if _is_abstract_heading(sec["title"]):
            # ⚠ 2026-10-01 修：原来取 `text[start : start + 3000]`，
            # 明明手上就有 sec["end"] 这个边界却不用。
            # 而「按 \n\n 切第一个段落」在**没有空行的 PDF** 上会失效 ——
            # PyMuPDF.get_text() 不保证保留段落间的空行，
            # 实测造出来的 PDF 抽出来是整篇连成 `\n` 分行：
            #     '…Abstract\nDense retrieval systems…precision. We present a controlled s\n
            #      1 Introduction\nDense retrieval replaced sparse lexical matching…'
            # split("\n\n") 切不开，于是「第一个段落」一路吃到下一节标题，
            # 摘要字段里混进了 1 Introduction 的正文。
            # 先按 section 边界夹住，再取段落 —— 两道都不依赖空行。
            hi = min(sec["start"] + 3000, sec.get("end") or len(text))
            # ⚠ 必须先 lstrip：sec["start"] 是 SECTION_RE 匹配的**行尾**，
            #   后面通常紧跟空行。直接按空行切，parts[0] 就是空串 → 整段
            #   被丢掉、掉进 body_para 兜底。
            #   以前没露馅是因为旧模式用 `\s*$`，`\s` 含换行，
            #   match 顺带吃掉了尾部的空行，start 恰好落在正文开头 ——
            #   2026-10-02 把 `\s` 收紧成 `[ \t]`（防 '2026\nIntroduction'
            #   被当成一个标题）之后，这个「巧合」就没了，症状才显形。
            chunk = text[sec["start"]:hi].lstrip()
            # 没有空行可切时，退到按行切、遇到下一个章节标题就停。
            parts = re.split(r"\n\s*\n", chunk)
            got = parts[0].strip()
            if "\n" in got:
                keep = []
                for line in got.splitlines():
                    if _looks_like_heading(line):
                        break
                    keep.append(line)
                got = "\n".join(keep).strip()
            if got:
                return got, "section"
    # 2) fallback：找第一个含 "we propose" / "我们提出" 的**段落**。
    #    命中即标记 body_para —— 它是正文，不是摘要。
    #
    # ⚠ 2026-10-02 修：无空行 PDF 上这里会把**整篇文档**当摘要。
    #    `re.split(r"\n\s*\n", ...)` 在没有空行的文本上切不开，
    #    于是 paragraphs == [整篇文档]，含线索词就整篇返回。
    #    实测（英文，无 Abstract 小节、无空行）：abstract 长度 321，
    #    内容是「标题+作者+单位+每个小节」。
    #    修法与上面 section 路径同形：拿到没有空行结构的那一块时，
    #    按行走，遇到小节标题就停，并限行数。
    for p in re.split(r"\n\s*\n", text[:5000]):
        if not (any(cue in p.lower() for cue in ABSTRACT_CUES)):
            continue
        got = p.strip()
        if "\n" in got:
            got = _clip_around_cue(got)
        if got and _ABSTRACT_MIN_CHARS < len(got) < _ABSTRACT_MAX_CHARS:
            return got, "body_para"
    return None, "none"


def _attach_error_if_incomplete(result: Dict[str, Any],
                                fields: Iterable[str] = ESSENTIAL_FIELDS) -> Dict[str, Any]:
    """必填字段抽空时给结果挂 error 键 —— 让"没抽到"不再长得像"抽到了"。

    保留已经抽到的字段（用户仍能拿到标题/作者），但结果里带了 error：
    调用方一眼能看出这是降级结果，工作流引擎的 _classify_result 也会
    判成 partial/failed 而不是 ok。
    """
    missing = [f for f in fields if not str(result.get(f) or "").strip()]
    if missing:
        result["error"] = "以下字段未能从输入中抽取: %s" % ", ".join(missing)
    return result


def _title_line_veto(line: str) -> bool:
    """这一行**肯定不是**标题的续行吗（True = 一律不吃）。

    任何一条命中就否决。作者 / 单位 / 日期 / 章节标题 / 纯页码 /
    Abstract 开头，全在这里拦。
    """
    l = (line or "").strip()
    if not l:
        return True
    # 与单行标题同一套长度门：'Oct 2026' 8 字、太短的续行都在这里出局
    if not (10 < len(l) < 200):
        return True
    if re.match(r"^[\d\.\s]+$", l):          # '1' / '1.2.3' / 页码
        return True
    if l.lower().startswith(("abstract", "arxiv", "preprint", "published",
                             "under review", "to appear", "submitted",
                             "copyright", "cc-by")):
        return True
    if _TITLE_AUTHOR_INITIALS_RE.search(l):
        return True
    if _TITLE_AUTHOR_AFFIL_RE.search(l):
        return True
    if _TITLE_NAME_LIST_RE.match(l):
        return True
    if _TITLE_DATE_RE.match(l):
        return True
    if _looks_like_heading(l):               # 复用章节判定，不另造一套
        return True
    # 「这是正文折行，不是标题的一部分」——两条一起拦：
    #   1) 句中句号：'. ' 后面跟大写字母 = 一句话说完了在开下一句
    #      '…top-ranked precision. We present' 直接出局
    #   2) 行尾句号：标题极少以句号收尾
    # ⚠ 这两条是**吸收前**否决。早先写成「吸收完再 break」——等于没拦，
    # 摘要正文已经被拼进标题了才 break（实测残留风险探针第 1、2 条）。
    # 副作用（认下）：标题里带 e.g. / U.S. 这类缩写会被判成正文而截断。
    if re.search(r"\.\s+[A-Z]", l) or l.endswith("."):
        return True
    return False


def _title_continuation(lines: List[str], idx: int) -> List[str]:
    """lines[idx] 是标题首行 —— 返回属于同一个标题的续行列表。

    只在首行**明显没写完**（行尾是续行标点，或悬着介词/连词）时才往下找。
    逐行过 _title_line_veto，命中即停。
    """
    head = lines[idx]
    look = lines[idx + 1] if idx + 1 < len(lines) else ""
    anchored = (
        head.rstrip().endswith(_TITLE_CONTINUATION_PUNCT)
        or bool(_TITLE_DANGLING_RE.search(head))
        # \title{Deep Learning\\for Sequence Labeling} —— 首行既没有续行标点、
        # 也没有悬空介词，全靠「下一行以小写开头」认出来。
        # 作者行 / 日期 / 章节标题一律大写开头，摘要正文也是大写开头。
        or (look[:1].islower() and look[:1].isalpha())
    )
    if not anchored:
        return []
    out: List[str] = []
    joined = head
    for line in lines[idx + 1: idx + 1 + _TITLE_MAX_CONTINUATION_LINES]:
        if _title_line_veto(line):
            break
        grown = (joined + " " + line).strip()
        if len(grown) > 200:                  # 越吃越长 = 吃错了
            break
        out.append(line)
        joined = grown
    return out


def _looks_like_license_line(line: str) -> bool:
    """这一行是不是**许可/版权声明**，而不是标题。

    ⚠ 2026-10-03 实测加的。来源是 arXiv:1706.03762（Attention Is All You Need）
    的真 PDF 全文抽取：

        第 1 行：Provided proper attribution is provided, Google hereby grants
                 permission to reproduce the tables and figures in this paper
                 solely for use in journalistic or scholarly works.
        第 4 行：Attention Is All You Need          ← 真标题在这

    `_looks_like_title_line` 原本已经把页码、日期、`Abstract`/`arXiv` 前缀、
    章节标题（`Introduction`/`摘要`）都排掉了，**唯独没排许可声明** ——
    而 arXiv 的 NeurIPS/ACL/ICML 版本**普遍**在首页第一行放版权块
    （NeurIPS 的 attribution notice、ACL 的 "Licensed under CC BY"、
    ACM 的 "Reprinted with permission"）。

    后果不是"标题抽错"这么轻：**这个 title 会一路落进 `papers.title`**，
    于是聊天来源卡顶部的标题、论文库列表那一行、检索结果的标题全是
    一段许可证正文。实测 `papers.title` 存的就是
    "Provided proper attribution is provided, Google hereby grants…"，
    而 `title_source='text'`（不是 filename 兜底）⇒ 看起来"抽取成功了"。

    判据只用**法律/授权语汇**，不用长度启发式 ——
    长度判据会误伤长标题（"Retrieval-Augmented Generation for
    Knowledge-Intensive NLP Tasks" 也是 60+ 字符）。
    """
    l = (line or "").strip().lower()
    if not l:
        return False
    return any(k in l for k in (
        "hereby grant",          # "...hereby grants permission"
        "provided proper attribution",
        "grants permission",
        "permission to reproduce",
        "reprinted with permission",
        "all rights reserved",
        "copyright ©", "copyright (c)", "copyright 20",
        "licensed under",        # ACL: "Licensed under CC BY 4.0"
        "creative commons",
        "advance access",        # IEEE: "This is a pre-print version... advance access"
        "to appear in",          # "To appear in NeurIPS 2017"
        "this preprint has been removed",
    ))


def _looks_like_title_line(line: str) -> bool:
    """这一行像不像论文标题。

    ⚠ 2026-10-02 补 CJK：原来判据是 `line[0].isupper()`，
    而 CJK 字符 isupper() **恒为 False** —— 于是中文论文的标题
    一行都认不出来，抽取器直接退回文件名。
    实测真中文 PDF：papers.title='cjk_paper'，title_source='filename'，
    论文列表里显示的是文件名，用户按标题搜不到。
    """
    l = (line or "").strip()
    if not _title_len_ok(l):
        return False
    if re.match(r"^[\d\.\s]+$", l):        # 纯数字 / 页码
        return False
    if _is_date_line(l):                   # '2026年10月' / 'Oct 2026'
        return False
    if l.lower().startswith(("abstract", "arxiv", "preprint")):
        return False
    if _looks_like_heading(l):             # '摘要' / '1 引言' / 'Introduction'
        return False
    if _looks_like_license_line(l):        # 版权 / 许可声明（arXiv 首页常见）
        return False
    return l[0].isupper() or _is_cjk_initial(l)


def _extract_authors_title(text: str) -> Dict[str, Optional[str]]:
    """从首 2000 字里抽 title + authors（heuristic）。"""
    head = text[:2000]
    # title 通常在前 5 行，是最长的非空行
    lines = [l.strip() for l in head.splitlines() if l.strip()]
    title = None
    title_idx = -1
    continuation: List[str] = []
    for i, l in enumerate(lines[:8]):
        if _looks_like_title_line(l):
            continuation = _title_continuation(lines, i)
            title = " ".join([l] + continuation)
            title_idx = i
            break
    # authors 紧跟 title（含续行）之后，常含逗号 + 缩写大写
    #
    # ⚠ 2026-10-01 修：原来固定从 lines[1:] 开始扫，与标题落在第几行无关。
    # 标题里带逗号时（'Retrieval-Augmented Generation, Revisited: A Survey'）
    # 第二个条件 `',' in l and len(l) < 200` 会把**标题自己**当成作者。
    #
    # 没抽到标题时退回原来的 lines[1:10] —— 不在没证据的地方改行为。
    authors = None
    scan_from = title_idx + 1 + len(continuation) if title_idx >= 0 else 1
    for l in lines[scan_from:][:9]:
        if "," in l and re.search(r"\b[A-Z]\.\s*[A-Z]", l):  # "A. Smith"
            authors = l
            break
        if "," in l and len(l) < 200 and not l.startswith("http"):
            authors = l
            break
    return {"title": title, "authors": authors}


def _count_stats(text: str) -> Dict[str, int]:
    """字数 + figure / table / equation 计数。"""
    return {
        "char_count": len(text),
        "word_count": len(re.findall(r"\b\w+\b", text)),
        "figure_mentions": len(FIGURE_RE.findall(text)),
        "table_mentions": len(TABLE_RE.findall(text)),
        "equation_labels": len(EQUATION_RE.findall(text)),
        "reference_brackets": len(re.findall(r"\[\d+\]", text)),
    }


def summarize_text(
    text: str,
    source: str = "raw",
) -> Dict[str, Any]:
    """对纯文本生成结构化摘要。"""
    if not text or not text.strip():
        return {"error": "输入文本为空"}
    sections = _split_sections(text)
    abstract, abstract_source = _extract_abstract(text, sections)
    meta = _extract_authors_title(text)
    stats = _count_stats(text)
    result = {
        "source": source,
        "title": meta["title"],
        "authors": meta["authors"],
        "abstract": abstract,
        # 从正文段落兜底来的摘要必须能一眼认出来
        "abstract_source": abstract_source,
        "sections": [s["title"] for s in sections],
        "section_count": len(sections),
        "stats": stats,
        "head_500_chars": text[:500].strip(),
        "tail_500_chars": text[-500:].strip(),
        "note": "MVP rule-based，不做 LLM 摘要",
    }
    # 这里手上是**调用方给的整份文本**（PDF / 纯文本 / 文件），
    # 所以 has_body=True。summarize_arxiv 会用同一段拼出来的假文本走这里，
    # 再把 scope 改回「没有正文」—— 它是唯一知道自己没真文本的那个。
    _attach_evidence_scope(result, has_body=True, char_count=len(text))
    return _attach_error_if_incomplete(result)


def summarize_pdf(path: str) -> Dict[str, Any]:
    """对 PDF 抽文本 + summarize（依赖 PyMuPDF）。"""
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return {"error": "需要 PyMuPDF（pip install pymupdf）"}
    p = Path(path)
    if not p.exists():
        return {"error": f"文件不存在: {path}"}
    try:
        doc = fitz.open(p)
        pages = []
        for page in doc:
            pages.append(page.get_text())
        doc.close()
        text = "\n".join(pages)
        result = summarize_text(text, source=f"pdf:{path}")
        result["page_count"] = len(pages)
        return result
    except Exception as e:
        return {"error": f"PDF 解析失败: {e}"}


def _atom_text(node: Any, path: str, ns: Dict[str, str]) -> str:
    """取 Atom 节点文本；缺节点/缺文本一律返回空串，不抛 AttributeError。"""
    el = node.find(path, ns)
    if el is None or el.text is None:
        return ""
    return " ".join(el.text.split())     # Atom 里换行是排版噪声，压成单空格


def summarize_arxiv(arxiv_id: str) -> Dict[str, Any]:
    """对 arxiv 论文抽 abstract + 元数据（无 PDF 下载）。

    title / authors / abstract 全部**直接取自 Atom feed**。早期实现把三者拼成一段
    假文本再丢回 summarize_text() 让启发式重新解析，实测两个后果：
      1. authors 变成 Python list 的 repr（"['Ashish Vaswani', ...]"），单引号不是
         合法 JSON，会原样糊进下游 prompt；
      2. 摘要过不了启发式的长度上限时被静默丢弃，abstract=None 且不带 error。
    拼出来的假文本仍用于算 stats / head / tail，但不再当作事实来源。
    """
    import urllib.request
    import xml.etree.ElementTree as ET
    NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    url = f"http://export.arxiv.org/api/query?id_list={arxiv_id}"
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            data = resp.read()
    except Exception as e:
        return {"error": f"arXiv API 失败: {e}"}
    # 解析单独兜住：限流页 / 404 页 / 空响应体返回的是 HTML 或截断的 XML，
    # ET.fromstring 会抛 ParseError 直接冒出 run()，错误信息还是"mismatched tag"，
    # 读的人完全不知道是 arXiv 那边返回了 HTML。
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        head = (data[:80] if isinstance(data, (bytes, bytearray)) else b"") or b""
        return {"error": f"arXiv 返回的不是合法 Atom XML（可能是限流/错误页）: {e}; 响应开头: {head!r}"}
    entry = root.find("atom:entry", NS)
    if entry is None:
        return {"error": f"arXiv 没找到: {arxiv_id}"}
    title = _atom_text(entry, "atom:title", NS)
    abstract = _atom_text(entry, "atom:summary", NS)
    authors = [a for a in
               (_atom_text(n, "atom:name", NS) for n in entry.findall("atom:author", NS))
               if a]
    published = _atom_text(entry, "atom:published", NS)
    if not title and not abstract:
        # entry 在但内容全空 —— 这不是"抽到了一篇没摘要的论文"，是拿到了坏数据
        return {"error": f"arXiv entry 缺少标题与摘要: {arxiv_id}"}
    # 用拼出来的文本跑同一套 stats/head/tail
    fake_text = f"{title}\n\n{', '.join(authors)}\n\n{abstract}"
    result = summarize_text(fake_text, source=f"arxiv:{arxiv_id}")
    if "error" in result:
        # summarize_text 的启发式在拼出来的文本上必然抽不到摘要（没有 Abstract 小节），
        # 那是预期的 —— 真正的事实来源是上面的 feed，摘不到不算失败。
        result.pop("error")
    # 覆盖成 feed 里的权威值：作者拼成逗号分隔字符串（paper_summarizer.yaml
    # 的 output_schema 声明 authors 是 string），同时留一份结构化的 authors_list。
    result["title"] = title or None
    result["authors"] = ", ".join(authors) or None
    result["authors_list"] = authors
    result["abstract"] = abstract or None
    result["arxiv_id"] = arxiv_id
    result["published"] = published
    result["pdf_url"] = next(
        (l.attrib["href"] for l in entry.findall("atom:link", NS) if l.attrib.get("title") == "pdf"),
        None,
    )
    # 本函数是**唯一**真的知道「没有正文」的那个：fake_text 是拿 feed 里的
    # 标题/作者/摘要拼出来的，本 skill 没有下载过 PDF。上面 summarize_text
    # 按「有正文」挂了 scope，这里必须覆盖掉 —— 见 SCOPE_* 的说明。
    _attach_evidence_scope(result, has_body=False)
    return _attach_error_if_incomplete(result, fields=("abstract",))


# ────────────────────────── run() + CLI ──────────────────────────


def run(
    text: Optional[str] = None,
    path: Optional[str] = None,
    arxiv_id: Optional[str] = None,
) -> Dict[str, Any]:
    """统一入口：3 选 1。"""
    if arxiv_id:
        return summarize_arxiv(arxiv_id)
    if path:
        # 优先当 PDF 处理
        if path.lower().endswith(".pdf"):
            return summarize_pdf(path)
        # 否则当 raw text
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return {"error": f"读文件失败: {e}"}
        return summarize_text(text, source=f"file:{path}")
    if text:
        return summarize_text(text, source="raw")
    return {"error": "需要 text / path / arxiv_id 之一"}


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--text", help="原始文本")
    grp.add_argument("--path", help="PDF 路径 或 文本文件路径")
    grp.add_argument("--arxiv-id", dest="arxiv_id", help="arxiv ID")
    args = ap.parse_args()
    result = run(text=args.text, path=args.path, arxiv_id=args.arxiv_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 三选一都没给时返回 error dict。
#
# 注：本 skill 是 rule-based 的，**不需要 LLM**（见文件头 docstring）。
_RUN_KEYS = ("text", "path", "arxiv_id")

METADATA = {
    "description": "从原始文本 / PDF / arxiv_id 抽取论文结构化摘要（title/authors/abstract/sections/figures，不调 LLM）",
    "version": SKILL_VERSION,
    "inputs": {
        "text": {"type": "str", "required": False, "description": "论文原始文本（与 path / arxiv_id 三选一）"},
        "path": {"type": "str", "required": False, "description": "PDF 路径或文本文件路径"},
        "arxiv_id": {"type": "str", "required": False, "description": "arXiv ID（走 arXiv API 取摘要，免下载 PDF）"},
    },
    "outputs": {
        "type": "dict",
        "description": (
            "结构化摘要 dict；缺参数、抽不到摘要或来源不可用时带 error 键。"
            "所有路径都带 body_available（bool，本次是否拿到正文）与 "
            "evidence_scope（同一件事的可读版本，会被工作流原样送进 prompt）"
        ),
    },
    "notes": (
        "text/path/arxiv_id 都没给时返回 error dict；path 走 PDF 需要 PyMuPDF；"
        "arxiv_id 模式下 title/authors/abstract 直接取自 arXiv Atom feed（authors 为逗号分隔字符串，"
        "结构化列表在 authors_list），sections 恒为空（未下载 PDF，无正文可切）——"
        "**这一条现在也在返回值的 evidence_scope 字段里**，因为调用方看到的是 result 不是 notes"
    ),
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 依赖缺失/网络异常一律降级，不让 dispatch 冒泡
        return {"error": f"paper_summarizer 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    main()