r"""论文切块：优先按段落边界，8192 字符上限，512 字符重叠。

产出 [(seq, section, text), ...]，section 从块首猜测（Abstract/Introduction/...）。

## 两个切块函数，刻意并存

- `chunk_text` —— **原样保留**，DPR 导入（`db/dpr_source.py`）与
  `db/indexer/incremental.py` 依赖它「只按 max_chars 合并段落」的行为。
  `db/dpr_source.py:chunk_source` 的注释写得很明确：它**故意**让每篇论文
  恰好切成 1 块（median 1935 / max 4930 字符 < 8192），
  这个「1 篇 1 块」是 `RAG_TOP_K=4` 能给出 4 篇不同论文的前提。
  动它等于动这个前提。
- `chunk_by_section` —— **小节感知**，只用于用户自己导入 PDF 的那条路
  （`indexer/pipeline.index_pdf`）。

## 为什么 PDF 需要另一个函数

`chunk_text` 按 `\n\s*\n` 切段落，而 **PDF 抽出的文本几乎没有空行**
—— 实测 7 页 322 行的论文只有 3 个空行，那 3 个还是页边距伪影。
于是整篇论文 = 2 个「段落」：

| 输入 | 文本 | 段落数 | chunk_text 结果 |
|---|---|---|---|
| 6 小节英文 PDF | 2835 字 | 2 | 1 块，section 空 |
| 7 页 7 小节 PDF | 18746 字 | 2 | 3 块，均长 6245，**每块跨 2~3 个小节** |

后果实测（真库、真检索器）：

    问 "temporal drift"（只出现在 6 Limitations）
    → 命中一个 7214 字符的块，里面 5/6/7 三个小节
    → 注入 prompt 的上下文有 ~1/8 与问题相关

另外 `chunks.section` 于是恒空，`/api/papers/{id}/fulltext?section=X`
7 个小节里 5 个报 `section_missing`。

⚠ **本次没有、也不打算修「前端小节导航」**。2026-10-02 核对过：
  `app/frontend/js/papers.js:1742` 的 `splitFulltextSections()` 靠 markdown
  `^#{1,6}` 切分，而 PDF 正文没有 `#`，于是它对 PDF 恒切出 1 个假小节；
  `papers.js:1294` 的 `fulltextUrl()` **从不拼 `?section=`**，
  点击小节按钮只改本地下标、不重新请求。也就是说：
    · `?section=` 过滤至今**没有任何前端调用方**
    · 也没有任何端点返回小节名列表（`_summary()`/`get_paper()` 都没有）
  所以「后端小节过滤可用」与「用户能按小节浏览」是两件事。
  要通电需要：后端补一个枚举小节的字段或端点 → 前端改传 `?section=`。
  别把这一条记成「已修」。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.sections import (PREAMBLE_NAME, SECTION_RE,  # noqa: E402
                          is_plausible_section_name, iter_by_heading)

MAX_CHARS = 8192
OVERLAP = 512

# ── 小节感知切块的参数 ────────────────────────────────────────────────
# 节内一块的上限。比 MAX_CHARS 小一个数量级：检索单元是 8192 字符的话，
# 一次 embedding 把整节揉成一个向量，相似度主要由「这节大概讲什么」决定，
# 而不是「这段文字答不答得上」。
SECTION_MAX_CHARS = 1800
SECTION_OVERLAP = 180

# 至少要有这么多个**具名**小节才值得按小节切。
# 刻意**不算**前言（`（前言）`）—— 一篇只有引言和方法的论文切成 3 片是合理的，
# 但「前言 + 唯一一个小节」等于没分，再切只会得到一堆无从判断归属的碎片。
MIN_SECTIONS_FOR_SPLIT = 2

def _guess_section(text: str) -> str:
    """块首那 200 字符里有没有小节标题（取整条标题，含编号）。

    标题判定已收敛到 `core.sections`，和 `skills/paper_summarizer`、
    `app/backend/library` 同一份正则 —— 以前这三份各自演化，
    中文支持只补到了其中一份，于是「切块时认得中文、小节抽取时不认」。

    ⚠ 2026-10-02 实测踩到的崩溃：这里原来写 `m.group(1).strip()`，但
    `SECTION_RE` 是**四个分支的 alternation、每个分支各带一个捕获组**
    （共 4 组）。匹配落到第 2/3/4 个分支时，`group(1)` 是 **None**，
    `.strip()` 直接 AttributeError。实测凡是以 `Abstract` /
    `Introduction` / `摘要` / `引言` 开头的文本必崩 —— 而这恰恰是
    学术论文最常见的开头，中英文都中招。真实 arXiv 全文入库时
    （83k 字符，第一个块以 "2 Related Work" 之类开头）当场炸掉。
    所以这里取**第一个非 None 的捕获组**。
    """
    m = SECTION_RE.match(text[:200])
    if not m:
        return ""
    for g in m.groups():
        if g:
            name = g.strip()
            # ⚠ 2026-10-02 加闸门：正则会放进表格/图形残留当标题
            #   （'100%' 37 块 / '0,' 104 块 / '∑' 202 块 / 最长 4326 字符的
            #   整段提示词）。根因在 `core.sections.SECTION_PATTERNS` 的尾巴
            #   字符类太宽，但那份正则被 `split_sections` /
            #   `paper_summarizer` / `looks_like_heading` 共用，改它的连带面太大，
            #   所以**只在这里**拦一道。判据与理由见 `is_plausible_section_name`。
            #   返回空串 = 「这块没有小节名」，与「没匹配上标题」同义，调用方
            #   本来就按这个语义处理。
            return name if is_plausible_section_name(name) else ""
    return ""


def chunk_text(text: str, max_chars: int = MAX_CHARS,
               overlap: int = OVERLAP) -> List[Tuple[int, str, str]]:
    """返回 [(seq, section, chunk), ...]。"""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: List[Tuple[int, str, str]] = []
    buf = ""
    seq = 0

    def flush():
        nonlocal buf, seq
        if buf:
            chunks.append((seq, _guess_section(buf), buf))
            seq += 1
            buf = ""

    for p in paragraphs:
        if len(p) > max_chars:
            flush()
            # 超长段落硬切（带重叠）
            start = 0
            step = max_chars - overlap
            while start < len(p):
                piece = p[start:start + max_chars]
                chunks.append((seq, _guess_section(piece), piece))
                seq += 1
                if start + max_chars >= len(p):
                    break
                start += step
            continue
        if buf and len(buf) + len(p) + 2 > max_chars:
            flush()
        buf = (buf + "\n\n" + p) if buf else p

    flush()
    return chunks


# ── 小节感知切块 ──────────────────────────────────────────────────────

def _typical_width(text: str) -> int:
    """正文的典型行宽 —— PDF 硬换行的行几乎等宽。

    用 85 分位而不是最大值：一行超长（标题、公式）不该把基准拉高，
    否则「短行」的门槛跟着抬高，真正的段尾反而认不出来。
    """
    widths = sorted(len(l) for l in text.split("\n") if l.strip())
    return widths[int(len(widths) * 0.85)] if widths else 0


def _split_section(body: str, max_chars: int, overlap: int) -> List[str]:
    """把一个小节的正文切成不超过 max_chars 的若干块。

    切点优先落在**行边界**上（绝不拦腰断一个词），
    并优先落在「短行」上（短行 = PDF 硬换行里的段尾）：
    先攒到达到 max_chars，再往回找一个最靠后的短行作为切点；
    找不到就切在当时的行边界上。

    ⚠ **不保证每块都 ≤ max_chars**：单行本身就超了的时候没法在不切断词的前提下
      满足，只能整行保留（PDF 里的宽表格/公式行会走到这里）。
      「不切断词」优先于「不超长」—— 切断的文本进了向量库就是脏数据。

    ⚠⚠ **「加个按空格切开的兜底」是个看起来显然的修法，别做**（2026-10-02 实测）

    这个取舍看着像疏漏，所以先量一遍再决定。三条证据指向同一结论：

    1. **它会打破一条既有的变异守卫。** `tests/indexer/test_section_chunker_mutant.py`
       里的 `line_split_to_ws_split` 变异就是把 `body.split("\\n")` 换成
       `body.split()`，期望 `v_edge_not_src` 从 0 变 1（块的边缘不再是原文整行）。
       **按空白切正是那条守卫要防的退化** —— 加上兜底后该变异不再可测，
       那条用例直接红（实测 tests/indexer+db+scripts：1 failed / 497 passed）。
    2. **检索确实变差了一点**，尽管块长指标大幅改善。834 篇真实全文，
       10 查询 × top5，两套切分器各建一个临时库跑同一批查询：

           块长 max            23804 → 5787      （好）
           超限块内字符        1284 万 → 609 万   （好）
           召回里的超长块      10/50 → 2/50       （好）
           每次命中不同论文数  4.0 → 3.7          （差）
           References 命中占比 18% → 22%          （差）

    3. **它治不了真正的病。** 参考文献噪声是**小节级**问题：小节被切成更多
       块之后，单独一条参考文献反而更容易被 FTS 命中（References 块
       4802 → 5894）。这就是为什么 `max_per_paper` 对它完全无效 ——
       限的是「每篇几条」，而噪声是「每条块本身就不该被召回」。

    ⇒ 真要降参考文献噪声，得在**小节层面**处理（识别 + 不召回），
      那是一个检索策略决定，不在切块器这一层。
      **2026-10-02 已按这个方向做完**：`core.sections.is_reference_section`
      判小节名（整名匹配，末尾放行 2-4 位页码残留），
      `PaperRetriever.retrieve` 在 RRF 融合后、`top_k*2` 截断**之前**
      把这些块剔掉。实测 top5 里的 References 命中 18% → **0%**，
      且没有任何查询凑不满 5 条。

    测量脚本：`.cache/probe/wordfallback_eval.py`（不保证留在仓库里）。
    """
    lines = body.split("\n")
    typical = _typical_width(body)
    # 段尾判据：明显短于典型行宽。留 14 字符的绝对余量，
    # 否则窄栏排版的论文（行宽本来就只有 60）会一个段尾都认不出。
    short_cut = max(int(typical * 0.72), typical - 14) if typical else 0

    out: List[str] = []
    buf: List[str] = []
    size = 0
    last_short = -1        # buf 内最后一个可作段尾的行下标
    for line in lines:
        if buf and size + len(line) + 1 > max_chars:
            cut_at = last_short + 1 if last_short >= 0 else len(buf)
            if cut_at <= 0:
                cut_at = len(buf)
            out.append("\n".join(buf[:cut_at]).strip())
            # ⚠ 这里曾经**丢内容**：新 buf 只取 carry（已发出部分尾部 ~overlap 字符），
            #   而 carry 与 rest 之间的那段（`buf[cut_at:]` 的前段）没人要，
            #   于是一次 flush 就抹掉几百到上千字符。实测：
            #     6 段/节 × 7 节 → 丢 4291 / 25137 字（17%）
            #     20 段/节        → 丢 9071 / 84273 字
            #   丢掉的正好是**每小节里两个段尾之间的那一大段正文** ——
            #   静默、没报错、块数块长全都正常，只是内容没了。
            #   正确写法：rest（还没发出的）**一行都不能少**，
            #   重叠是**额外**从已发出部分尾部复制过来的，不是替代。
            rest = buf[cut_at:]
            carry: List[str] = []
            if overlap > 0:
                acc = 0
                for l in reversed(buf[:cut_at]):
                    if acc + len(l) + 1 > overlap:
                        break
                    carry.insert(0, l)
                    acc += len(l) + 1
            buf = carry + rest
            size = sum(len(l) + 1 for l in buf)
            last_short = -1
        buf.append(line)
        size += len(line) + 1
        if short_cut and len(line.strip()) and len(line) <= short_cut:
            last_short = len(buf) - 1
    if buf:
        tail = "\n".join(buf).strip()
        if tail:
            out.append(tail)
    return [t for t in out if t]


def chunk_by_section(text: str, max_chars: int = SECTION_MAX_CHARS,
                     overlap: int = SECTION_OVERLAP) -> List[Tuple[int, str, str]]:
    """小节感知切块：先按小节标题切，节内再切。

    返回与 `chunk_text` **完全相同**的 [(seq, section, chunk), ...] 形状，
    所以消费端（`indexer/pipeline.index_pdf` → chunks 表）零改动。

    认不出小节时（具名小节 < `MIN_SECTIONS_FOR_SPLIT` 个，或整篇无标题）
    回退到 `chunk_text` 的**切分策略**（按段落合并），但仍用本函数的
    `max_chars`/`overlap`，**不是** `chunk_text` 的 8192/512。

    ⚠ 别把这写成「退回旧行为」—— 那是假的，而且方向错了。
      结构识别失败的 PDF（扫描件 OCR 结果、版式古怪的两栏）本来就没法按小节切，
      这时**更**需要细粒度：8192 的大块对检索是灾难（每块跨多个小节、
      一个向量揉进整节语义）。实测那种输入从 ~4 块×6245 字变成
      ~14 块×1800 字，块数变多但 `section` 仍然为空 —— 那是**预期**的
      （没有小节名可记），不是退化。
    """
    parts = iter_by_heading(text)
    named = sum(1 for n, _s, _e in parts if n != PREAMBLE_NAME)
    if named < MIN_SECTIONS_FOR_SPLIT:
        return chunk_text(text, max_chars=max_chars, overlap=overlap)

    out: List[Tuple[int, str, str]] = []
    seq = 0
    for name, s, e in parts:
        body = text[s:e].strip()
        if not body:
            continue
        for piece in _split_section(body, max_chars, overlap):
            out.append((seq, name, piece))
            seq += 1
    if not out:
        return chunk_text(text, max_chars=max_chars, overlap=overlap)
    return out


__all__ = ["MAX_CHARS", "OVERLAP", "SECTION_MAX_CHARS", "SECTION_OVERLAP",
           "PREAMBLE_NAME", "chunk_text", "chunk_by_section", "_guess_section"]
