r"""paper_evidence_audit skill — 论文证据审计（v2，取代 paper_venue_score）

## 为什么重做：v1 的病灶是实测出来的，不是猜的

v1 用六维机械计数加权求和，再映射到会议量表预测分数。2026-10-11 拿 23 篇真实
ICML 2026 全文（其中 2 篇 spotlight）对着 OpenReview 评审等级做过二分类：

    AUC = 0.143        （0.5 = 无区分力，1.0 = 完美）
    spotlight 均分 1.93 · regular 均分 3.01

**比随机还差，方向是反的。** 逐维拆开后病灶比「权重没调好」窄得多：

| | E 实证 | B 基线 | S 统计 | R 可复现 | T 理论 | L 局限 |
|---|---:|---:|---:|---:|---:|---:|
| spotlight (n=2) | 3 | **0** | 2 | 4 | **5** | 4 |
| regular  (n=21) | 3 | **3** | 3 | 3 | 3 | 3 |

只有 **B 维（基线覆盖，权重 0.20）** 单独反向：两个 spotlight 都是理论论文，
不跟 baseline 比，于是拿 0 分。**问题不是「理论论文分数低」，是「这条判据不适用
却被当成 0 分记了」。**

⚠ n=2 只够说方向、不够说比例（spotlight 率约 9%，要 30 个正例需约 330 篇全文）。
⚠ 这 23 篇是按 tier 分组后取的字母序前缀，**有偏**；v2 的判据样本改用固定种子
随机抽样（`.runtime/_grab_icml60.py`，SEED=20261011）。

## v2 的四条规则（每条都对应一个外部权威）

1. **不按默认权重聚合数值。**
   CCF generic-7：`do not weight these dimensions by default`。
   academic-paper-reviewer：`Do not aggregate dimension judgements numerically`。
   ⇒ v2 **不输出总分，也不输出会议分数**。`composite()` / `WEIGHTS` /
   `VENUE_SCALES` / `to_venue()` / `icml_pred` 全部删除，不是隐藏是删除。

2. **`N/A` 与 `not assessed` 都不是 0。**
   generic-7 明写二者都不折算成分数。v2 的 `verdict` 有六个取值，
   `N_A`（该判据对此类论文不适用）与 `NOT_ASSESSED`（机器判不了）都**不出现在
   任何"低分"统计里**。这正是 v1 的 B 维 bug 的修法。

3. **先定贡献类型，再选判据。**
   framework §2 按 empirical / theoretical / literature-review / case study /
   policy 五类给了各自的判据集；universal rubric 也写明
   `No universal checklist of experiment counts or SOTA wins applies`。
   ⇒ v2 先判论文类型（结构证据，不信 auto-tagger），再套该类型的判据表。

4. **机器判不了的维度老实说判不了。**
   正则数不出「新颖」「意义」「表达质量」。v2 对这类维度输出
   `mechanically_judgeable: false` + `NOT_ASSESSED`，而不是硬凑一个分。

## 类型判定为什么不信 auto-tagger

真库实测：`pmlr:abbadi26a`（What Preferences Can—and Cannot—Predict in
Multi-Agent Online Learning，spotlight）的 `categories.task` 被标成
`pose_estimation`。⇒ 类型判定只走**结构证据**（定理声明数 / 证明块 / 消融 /
显著性检验 / 数据集数），且输出每条规则的命中与未命中，供复核。

## fatal_risks 的用法

universal rubric 对那 8 条写得很清楚：

> Treat the following as **prompts for investigation, not automatic rejection
> triggers.** ... **Check the strongest answer in the manuscript and supplied
> appendix before retaining the finding.**

⇒ v2 的每个可机械检查的风险项都带 `strongest_answer_checked` 字段：先在附录里
找最强的那个回答，找到了就不保留该风险；找不到才报。

## 和 paper_review 的分工（不变）

| | paper_review | paper_evidence_audit（本文件） |
|---|---|---|
| 判断来源 | 模型的阅读印象 | **可 grep 复核的原文 span** |
| 结论形态 | 自由文本 | 六档 verdict + 每条检查的原始信号 |
| 缺证据时 | 照样给分 | `NOT_ASSESSED` / `N_A`，不给分也不记 0 |
| 总分 | 有 overall 1-10 | **无**（两个参照框架都反对） |

v2.0.0: 删除会议分数预测；引入类型分档判据、N_A/not-assessed 语义、
     score-free 合成、claim-evidence 审计
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "paper_evidence_audit"
SKILL_VERSION = "2.0.0"

VERDICTS = ("EXCEEDS", "MEETS", "PARTLY_MEETS", "DOES_NOT_MEET", "NOT_ASSESSED", "N_A")

VERDICT_ZH = {
    "EXCEEDS": "超出预期", "MEETS": "达到", "PARTLY_MEETS": "部分达到",
    "DOES_NOT_MEET": "未达到", "NOT_ASSESSED": "机器判不了（需人读）",
    "N_A": "该判据对此类论文不适用",
}


# ══════════════════════════════════════════════════════════════════════
# 一、证据层：每条命中都带可回查的原文 span
# ══════════════════════════════════════════════════════════════════════
#
# ⚠⚠ 这里唯一硬性要求是：**每条证据都必须能拿回原文复核**。
# `found=False` 与 `value=0` 是两个不同的东西 —— v1 把它们混成一个整数，
# 于是「不适用」被记成「做得差」，就是 B 维 bug 的机制。

PATTERNS: Dict[str, re.Pattern] = {
    # ── v1 保留的 17 条（已实测可 grep 复核）──
    "number": re.compile(r"\d+\.\d+\s*%|\d+\.\d+\b|\d+\s*[×x]\b|[→>]\s*\d+\.\d+"),
    "table": re.compile(r"(?i)\b(?:Table|Tab\.)\s*\d+"),
    "figure": re.compile(r"(?i)\b(?:Figure|Fig\.)\s*\d+"),
    "ablation": re.compile(r"(?i)\bablation\b|ablat\w+\s+stud|消融"),
    "baseline": re.compile(r"(?i)\bbaselines?\b|\bstate[- ]of[- ]the[- ]art\b|\bSOTA\b"),
    "dataset": re.compile(r"(?i)\bbenchmarks?\b|\bdatasets?\b|\bcorpus\b|数据集"),
    "sigtest": re.compile(r"(?i)\bp\s*[<=>]\s*0?\.\d+|significan|confidence interval|置信区间"),
    "errbar": re.compile(r"(?i)\bstd\.?\s*dev|\b±|\b\\pm\b|\bMAD\b|\bIQR\b|误差棒"),
    "sample_size": re.compile(r"(?i)\bN\s*=\s*[\d,]{3,}|\bn\s*=\s*[\d,]{3,}"),
    # ⚠⚠ 点号两侧允许空白：PyMuPDF 会把 URL **从中间断行**，
    #   归一化后 "https://github.com/x" 变成 "https://github. com/x"
    #   （断行处补了一个空格）。第一版写死 `github\.com` ⇒
    #   实测 qiu26x 这种明明有 GitHub 链接的论文 code_link=0，
    #   于是 FR6「实证论文没有代码链接」变成**假 flag**。
    "code_link": re.compile(
        r"(?i)github\s*\.\s*com|gitlab\s*\.\s*com|anonymous\s*\.\s*4open\s*\.\s*science"
        r"|huggingface\s*\.\s*co|project[- ]?page|code (?:is )?available at"),
    "pseudocode": re.compile(r"(?i)\bpseudo[- ]?code\b|Algorithm\s*\d"),
    "repro_statement": re.compile(r"(?i)\breproduc(?:ible|tion|e)\b|\bdeterministic\b|固定随机种子"),
    "proof": re.compile(r"(?i)\bwe prove\b|\btheorem\b|\bproof\b|\blemma\b|我们证明"),
    "bound": re.compile(r"(?i)\b(?:error )?bound\b|收敛到|\bconverg"),
    "limitation": re.compile(r"(?i)\blimitations?\b|\bfailure cases?\b|局限|失败案例"),
    "ethics": re.compile(r"(?i)\bethic(?:s|al)\b|\bbias(?:ness)?\b|\bfairness\b|伦理|偏见"),

    # ── v2 新增：类型判定 + 判据需要 ──
    # 定理族声明（Theorem 3 / Lemma 2 …）—— 理论论文的决定性结构信号
    "theorem_decl": re.compile(
        r"\b(?:Theorem|Lemma|Proposition|Corollary|Assumption|Definition)\s+"
        r"(?:[IVXLC]+|\d+)(?:\.\d+)?\b"),
    # 证明块
    "proof_block": re.compile(r"(?i)\bproof\s*[\.\:]|\bQ\.?E\.?D\.?\b|证明\s*[:：]"),
    # 新颖性/主张标记（只证明「主张在」，不证明主张为真）
    "novelty_claim": re.compile(
        r"(?i)\bfor the first time\b|\bfirst (?:to|work|study)\b|\bwe are the first\b"
        r"|\bunlike (?:prior|previous|existing)\b|不同于已有|首次"),
    "claim_marker": re.compile(
        r"(?i)\bwe (?:show|demonstrate|find|observe|prove) that\b"
        r"|\bour (?:results|experiments|evaluation) show\b|结果表明"),
    "sota_claim": re.compile(r"(?i)\boutperform\w*\b|\bimprove[sd]? (?:over|upon|by)\b"
                             r"|\bstate[- ]of[- ]the[- ]art\b|\bSOTA\b|\bsurpass\w*\b"),
    # 泛化/外部效度主张
    "generalization_claim": re.compile(
        r"(?i)\bgeneraliz\w+ (?:to|across|beyond)\b|\btransfer\w* to\b"
        r"|\broadly applicable\b|\bin (?:practice|the wild)\b|泛化到"),
    # 超参数/协议透明性
    "hyperparam": re.compile(
        r"(?i)\blearning rate\b|\bbatch size\b|\bepochs?\b|\boptimizer\b|\bdropout\b"
        r"|\bbeam (?:size|width)\b|\btemperature\b|\bhyper-?parameters?\b"
        r"|\bnumber of (?:steps|iterations|epochs)\b|学习率|批大小"),
    "split_protocol": re.compile(
        r"(?i)\b(?:train|validation|test)[ /-]split\b|\bheld[- ]out\b|\bcross[- ]validation\b"
        r"|\bwe (?:split|divide)\b|\bfive[- ]fold\b|划分"),
    "assumptions_stated": re.compile(
        r"(?i)\bassum(?:e|es|ing|ption)\b|\bgiven that\b|\bwe require\b|\bunder the assumption\b"
        r"|\brequires? (?:that|access)\b|假设"),
    # 反例/反驳
    "counterarg": re.compile(
        r"(?i)\bcounter[- ]?example\b|\brefute\b|\bdisprove\b|\bhowever\b|\bcontrary to\b"
        r"|\bdoes not (?:hold|apply)\b|反例|反驳"),
    # 人类受试 / 伦理审批
    "human_subject": re.compile(
        r"(?i)\bhuman (?:subjects|participants|annotators)\b|\bparticipants\b"
        r"|\bIRB\b|\bethics (?:board|committee|approval)\b|\binformed consent\b|人类受试"),
    # 「代码以后会给」这类空承诺
    "code_promise_only": re.compile(
        r"(?i)\bcode (?:will|is to) be (?:released|made) (?:soon|later|upon|currently)\b"
        r"|\bwill (?:be )?release\b|\bcoming soon\b|\bTODO\b|即将开源"),
    # 污染/泄漏
    "contamination": re.compile(
        r"(?i)\bcontamination\b|\bdata leakage\b|\btest set leak\w*\b|\bdecontaminat\w+\b"
        r"|\bbenchmark (?:validity|integrity)\b|数据泄漏"),
    # 延迟/吞吐/开销
    "overhead": re.compile(
        r"(?i)\blatency\b|\bthroughput\b|\bwall[- ]clock\b|\bGPU hours?\b|\bmemory footprint\b"
        r"|\bFLOPs\b|\bQPS\b|\bcost per \w+"),
    # 综述的检索策略
    "search_strategy": re.compile(
        r"(?i)\bwe search\b|\bsearch (?:string|query)\b|\bGoogle Scholar\b|\bSemantic Scholar\b"
        r"|\bWeb of Science\b|\bpublication (?:date|window)\b|\bcovered (?:papers|work)\b"
        r"|\bretriev\w+\b|检索策略"),
    "inclusion_criteria": re.compile(
        r"(?i)\binclusion criteria\b|\bexclusion criteria\b|\bwe (?:include|exclude|retain)\b"
        r"|\bscreen(?:ed|ing)\b|\bPRISMA\b|纳入标准"),
}


@dataclass
class Span:
    """一个可回查的原文片段。`quote` 必须能在原文里原样找到。"""
    start: int
    end: int
    quote: str
    section: str = ""

    def verifiable_in(self, text: str) -> bool:
        """判据专用：这条 span 是不是真的在原文里。

        ⚠ 这是本 skill 唯一允许的「自证」方式 —— 不信计数，只信原文。
        """
        return self.quote in text


@dataclass
class Evidence:
    key: str
    found: bool                      # ← 与 value==0 严格区分
    value: float
    spans: List[Span] = field(default_factory=list)

    def to_dict(self, limit: int = 3) -> Dict[str, Any]:
        return {
            "found": self.found,
            "value": self.value,
            # ⚠ 计数本身不是结论；给的是能回查的位置
            "span_count": len(self.spans),
            "spans": [
                {"start": s.start, "section": s.section, "quote": s.quote}
                for s in self.spans[:limit]
            ],
        }


# ── 章节切分：只为「命中分布在几个不同章节」服务 ─────────────────────
# ⚠ 不复用 core/sections.py：那是被本轮刚修过的模块（字母前缀附录标题），
# 审计器继承它的 bug 会让「证据落在附录里」这件事查不准。
# 这里要的是粗粒度分布，不是精确边界，所以刻意用更简单的规则。
# ⚠ 标题识别只认**能接上大纲的编号**。实测教训（64 篇 ICML 全文）：
#   第一版的备选 `[A-Z][a-z]+\s+[A-Z][a-z]+`（「任意两个首字母大写的词」）
#   在双栏 PDF 上把**表格内容行**全吃进来了 ——
#   「impact statement」59 次、「bridge」31 次、「environment steps」29 次，
#   全是表格单元，不是章节。
#   收紧成「只要编号 + 全大写」仍不干净：「bridge」31、「mf-npe」23、
#   「blur-npo」22 —— 那是图注和表格标签。
#   ⇒ 唯一在双栏 PDF 上还稳的判据是**大纲序号的单调性**：真章节号首尾相接
#     （1 → 2 → 3.1 → 3.2 → 4），表格里的「3 Bridge」不会刚好接在 2.4 后面。
# ⚠ 影响范围有限：classify() **不用**标题（用定理声明/证明块/消融/显著性
#   检验），所以标题噪声不污染论文类型判定；受影响的只有 Span.section 的
#   展示质量与 confidence 的「命中分布在几个章节」。
_ALLCAPS_LINE_RE = re.compile(r"[A-Z][A-Z0-9\s&,\-–—:.]{3,}[A-Z0-9]")
_OUTLINE_RE = re.compile(r"^(\d+(?:\.\d+){0,3})[.)]?\s+(\S.*)$")


def _outline_ok(num: str) -> bool:
    """大纲号是否合法：各级都是小整数，首级 ≥1
    （免得把表格里的 0/1.x 当成章节）。"""
    parts = [int(x) for x in num.split(".")]
    return 1 <= parts[0] <= 30 and all(0 <= p <= 30 for p in parts[1:])
# ⚠ 逐行匹配，不再用 `^...$`：归一化已把换行折掉，锚点会全线失效。
#   ⚠⚠ v1 只 `.match()`（锚行首），把正文引用误判成附录开头 ——
#     abbadi26a 在偏移 35733 命中 "Appendix B). On the left, we plot the ga"
#   ⚠⚠ v2 加了行长上限 + fullmatch，掉了上一条，但仍然漏：
#     rubacher26a → "Appendix F gives the density-level"
#     sun26x      → "Appendix F provides a detailed com"
#   ⇒ 真判别点：真标题在「Appendix [X]」后面跟的是**大写/数字/标点**，
#     正文引用跟的是**小写动词**。
#   前缀允许一个字母编号（A Appendix）或数字编号（5 Appendix / 5.1 Appendix）
_APPENDIX_PREFIX_RE = re.compile(
    r"^(?:[A-Z]|\d+(?:\.\d+)*[.)]?)?\s*"
    r"(?:appendi(?:x|ces)|supplementary (?:material|information))\b\s*",
    re.IGNORECASE,
)
# ⚠ designator 必须**后面跟着分隔符或行尾**才算编号。
#   写成 `^([A-Z]|\d+)` 会把 "Table of Contents" 的 T 当成编号吃掉，
#   于是 "Appendix Table of Contents" 反而被判成 False。
_APPENDIX_DESIGNATOR_RE = re.compile(r"^([A-Z]|\d+)(?=[.:\-–—]|\s|$)")
# ⚠ 正文引用有三种形态，都不是附录标题：
#   "Appendix B)"  "Appendix B)."  "Appendix A.3)."
_APPENDIX_CITATION_RE = re.compile(
    r"^(?:[A-Z]|\d+)\s*\)"          # Appendix B)
    r"|^(?:[A-Z]\s*\.\s*)?\d+(?:\.\d+)*\s*\)"   # Appendix A.3).
)


def _looks_like_appendix_heading(line: str) -> bool:
    """这一行是**附录标题**，还是正文里的一句 "see Appendix B"。

    ⚠ 这条判错的代价不是标签难看，而是**附录起点判早 ⇒ fatal_risks 的
    触发条件在太少的文本上求值**，进而把该报的风险当成「附录里已有答案」
    消解掉。
    """
    line = line.strip()
    if not (2 < len(line) <= 45):
        return False
    m = _APPENDIX_PREFIX_RE.match(line)
    if not m:
        return False
    rest = line[m.end():]
    # "Appendix B)." / "Appendix 12)" 是正文里的**引用**编号，不是标题
    if _APPENDIX_CITATION_RE.match(rest):
        return False
    d = _APPENDIX_DESIGNATOR_RE.match(rest)
    if d:
        rest = rest[d.end():].lstrip(r".:\-–— ")
    if not rest:                      # 光 "Appendix" 或 "Appendix A"
        return True
    return rest[0].isupper() or rest[0].isdigit() or rest[0] in r".:\-–—"


def _section_of(text: str, pos: int, heads: List[Tuple[int, str]]) -> str:
    name = "(前言)"
    for start, label in heads:
        if start > pos:
            break
        name = label
    return name


def _collect_heads(norm: str, lines: List[Tuple[int, int]]) -> List[Tuple[int, str]]:
    """按**大纲序号单调性**找章节标题。

    ⚠ v1 用 `^...$` + MULTILINE，而归一化把换行折成空格 ⇒ 一行都匹配不到，
    所有 span 的 section 恒为 `(前言)`，而输出看着完全正常。
    ⚠⚠ v2 改用「首字母大写词对」当备选 ⇒ 匹配到大量表格内容行，
    实测 64 篇里「impact statement」被当成标题 59 次。
    ⇒ v3 只保留**能接上前一个已接受编号**的那些。
    """
    heads: List[Tuple[int, str]] = []
    cur: List[int] = []
    for start, end in lines:
        line = norm[start:end].strip()
        if not (2 < len(line) <= 70):
            continue
        if _ALLCAPS_LINE_RE.fullmatch(line):        # 实验节常见的全大写写法
            heads.append((start, line))
            continue
        m = _OUTLINE_RE.match(line)
        if not m:
            continue
        num, title = m.group(1), m.group(2).strip()
        if not _outline_ok(num) or len(title) > 60 or not title[:1].isupper():
            continue
        parts = [int(x) for x in num.split(".")]
        extends = (
            not cur
            # 同级 +1：2 → 3
            or (len(parts) == len(cur) and parts[:-1] == cur[:-1]
                and parts[-1] == cur[-1] + 1)
            # 往下一级：2.3 → 2.4；或回到上一级：3.2 → 3（cur[1] 应为 4）
            or (len(parts) < len(cur) and parts == cur[:len(parts)]
                and cur[len(parts)] == parts[-1] + 1)
            # 进新的顶级：2.5 → 3
            or (len(parts) == 1 and cur[0] == parts[0] - 1)
        )
        if extends:
            heads.append((start, line))
            cur = parts
    return heads


def _appendix_is_confident(norm: str, lines: List[Tuple[int, int]], apx: int) -> bool:
    """这个附录偏移**敢不敢信**。

    ⚠⚠ 判据是「下一行是不是新句子的开头」：标题后面接的是新内容
      （大写/数字起头），而句子被 PyMuPDF 从中间切开时接的是小写。
      实测 sun26x 的 'Appendix F ' 行长只有 10 个字符，
      下一行是 'provides a detailed comparison with …' ⇒ 不确信。
    """
    if apx < 0:
        return False
    idx = next((j for j, (st, _) in enumerate(lines) if st == apx), None)
    if idx is None or idx + 1 >= len(lines):
        return False
    nxt = norm[lines[idx + 1][0]:lines[idx + 1][1]].strip()
    return bool(nxt) and (nxt[0].isupper() or nxt[0].isdigit())


def _appendix_start(norm: str, lines: List[Tuple[int, int]]) -> int:
    """附录起始偏移（归一化坐标）；找不到返回 -1。

    fatal_risks 的「先查最强回答」依赖它 —— 附录里常有主文没写的对照实验。
    ⚠⚠ 实测踩到的坑：PyMuPDF 会把**一句话拆成多行**，于是
        'Appendix F ' / 'provides a detailed comparison with …'
      两行，第一行长得完全像一个附录标题。
      ⇒ 光看「那一行像不像标题」区分不了，得看**下一行是不是新句子的开头**。
    ⚠ 判错的方向是刻意选的：不确定时**不切分**，于是 fatal_risks 宁可多报一条
      风险，也不会把「附录里其实有答案」误当成已有答案而消解掉 ——
      反过来（拿一个错的偏移去切）会**吞掉**真风险，那是更坏的方向。
    ⚠ 调用方**必须**先用 `_appendix_is_confident` 确认再采信。
    """
    for start, end in lines:
        line = norm[start:end].strip()
        if _looks_like_appendix_heading(line):
            return start
    return -1


def _normalize(text: str) -> Tuple[str, List[int], List[Tuple[int, int]]]:
    r"""把 PDF 抽取文本归一化，返回 (归一化文本, 坐标映射, 行边界)。

    ⚠ 这个 docstring 必须是 **raw** 串：里面要展示 `\xa0`、`\n`、`\d`
    这些**字面量**。写成普通串时 `\xa0` 会被当成十六进制转义真的替换成
    U+00A0（文档里看不出问题），`con-\ntext` 显示成真换行，
    `\d`/`\s` 还会触发 DeprecationWarning —— pytest 里报成 `<unknown>:283`。

    ⚠⚠ 为什么必须做（实测踩到两次）：

    1. PyMuPDF 抽出来的论文文本用 U+00A0 不换行空格当词间分隔
       （`school tutoring\xa0\n\xa0improve`），还有连字符断行（`con-\ntext`）。
       用普通空格写字面量的正则在这类文本上会漏命中。

    2. ⚠⚠ **更严重的一条**：把换行折成空格会**摧毁行结构**。
       第一版归一化把 `\n` 全部折成 `' '`，于是
       `_appendix_start` 里 `^`-锚定的 `(?im)^[ \t]*\d*\s*Appendix\b`
       再也匹配不到 `'\n5 Appendix\n'` ⇒ **附录偏移恒为 -1**，
       `resolved_in_appendix` 分支连同它依赖的「先查最强回答」整条失效，
       而且**不报错**。
       同一根因也让 `_collect_heads` 的 `^...$` 匹配不到任何标题 ⇒
       所有 span 的 section 恒为 `(前言)`。
       ⇒ 修法不是「把正则改成不锚定」，而是在归一化时**记下行边界**，
         切分按位置做，完全不依赖 `^`/`$`。

    ⚠ 归一化会**改变长度**，所以必须同时给出坐标映射：
    匹配在归一化文本上做，span 用映射换算回原文坐标再切片，
    这样 `quote in 原文` 恒成立 —— 而「每条 span 能拿回原文复核」
    正是本 skill 唯一允许的自证方式。

    返回：``(norm, index_map, lines)``；``index_map[i]`` 是 ``norm[i]``
    对应的原文下标，``lines`` 是 ``(行首, 行尾)`` 的归一化坐标列表。
    """
    out: List[str] = []
    idx: List[int] = []
    lines: List[Tuple[int, int]] = []
    n = len(text)
    i = 0
    pending_break = True          # 归一化文本的第 0 个字符就是行首
    while i < n:
        c = text[i]
        # 连字符断行：'con-\ntext' → 'context'。只在小写字母前接才合并，
        # 免得把 'state-of-the-art' 这类真连字符也吃掉。
        if c == "-" and i + 1 < n and text[i + 1] == "\n":
            j = i + 2
            if j < n and text[j].islower():
                i += 2
                continue
        if c.isspace():
            # ⚠⚠ 一律补一个空格，**不许整段吃掉**。
            #   PDF 抽取里 `school tutoring\xa0\n\xa0improve` 的分隔符是
            #   「不换行空格 + 换行 + 不换行空格」三连；第一版见到里面有 \n
            #   就整段跳过（只记行边界、不发字符），结果两行被粘成
            #   `tutoringimprove` —— 词被粘在一起，正则照样漏命中。
            saw_newline = False
            j = i
            while j < n and text[j].isspace():
                if text[j] == "\n":
                    saw_newline = True
                j += 1
            if out:
                if saw_newline:
                    pending_break = True      # 行结构照记
                if out[-1] != " ":
                    out.append(" ")           # 但词必须留分隔
                    idx.append(i)
            i = j
            continue
        if pending_break:
            if out:
                lines[-1] = (lines[-1][0], len(out))
            lines.append((len(out), len(out)))
            pending_break = False
        out.append(c)
        idx.append(i)
        i += 1
    if out:
        lines[-1] = (lines[-1][0], len(out))
    return "".join(out), idx, lines


def _collect_evidence_norm(text: str, norm: str, idx: List[int],
                           lines: List[Tuple[int, int]],
                           max_spans: int = 60) -> Dict[str, Evidence]:
    """在归一化文本上匹配，再把坐标换算回原文。"""
    heads = _collect_heads(norm, lines)
    ev: Dict[str, Evidence] = {}
    for key, pat in PATTERNS.items():
        spans: List[Span] = []
        for m in pat.finditer(norm):
            if len(spans) >= max_spans:
                break
            a, b = m.start(), m.end()
            # ⚠ 换算回原文：norm 的 [a,b) 对应原文 [idx[a], idx[b-1]+1)
            os_, oe = idx[a], idx[b - 1] + 1
            spans.append(Span(
                start=os_, end=oe,
                quote=text[os_:oe],                   # ← 原样，判据要拿它 find()
                section=_section_of(norm, a, heads),
            ))
        ev[key] = Evidence(key=key, found=bool(spans),
                           value=float(len(spans)), spans=spans)
    return ev


def collect_evidence(text: str, max_spans: int = 60) -> Dict[str, Evidence]:
    """抽取全部证据。**每条都必须带 span** —— 没有 span 的命中不许进输出。"""
    text = text or ""
    norm, idx, lines = _normalize(text)
    return _collect_evidence_norm(text, norm, idx, lines, max_spans)


# ══════════════════════════════════════════════════════════════════════
# 二、类型判定：结构证据，不信 auto-tagger
# ══════════════════════════════════════════════════════════════════════
#
# ⚠ 为什么不信 tag：真库里 pmlr:abbadi26a（spotlight，博弈论）的
# categories.task 被标成 pose_estimation。分类信号错得离谱，且没人会发现，
# 因为它是「一个看起来很正常的字符串字段」。

THEORY_STRONG = 3       # 定理族声明 ≥3
EMPIRICAL_STRONG = 2    # 消融+显著性+误差棒+样本量 合计 ≥2
COMPARISON_STRONG = 3   # baseline+dataset 合计 ≥3

_TYPE_DECISION: List[Tuple[str, str]] = [
    ("survey", "标题含 survey/review/taxonomy/overview"),
    ("theoretical", f"定理族声明 ≥{THEORY_STRONG} 且 实证信号 <{EMPIRICAL_STRONG}"),
    ("method_theory", f"定理族声明 ≥{THEORY_STRONG} 且 实证信号 ≥{EMPIRICAL_STRONG}"),
    ("empirical", f"其余（实证信号 ≥{EMPIRICAL_STRONG} 或有对照）"),
]


def classify(text: str, title: str = "",
             ev: Optional[Dict[str, Evidence]] = None) -> Dict[str, Any]:
    """判论文类型。返回每条规则的命中情况，供人工复核。"""
    ev = ev if ev is not None else collect_evidence(text)
    th = ev["theorem_decl"]
    empirical = (ev["ablation"].value + ev["sigtest"].value
                 + ev["errbar"].value + ev["sample_size"].value)
    comparison = ev["baseline"].value + ev["dataset"].value
    has_proof = ev["proof_block"].found
    tl = (title or "").strip()

    # 去重定理声明：Theorem 1 / Theorem 1.2 / Theorem 1 引用多处 → 只算声明处
    distinct = {s.quote for s in th.spans}
    n_thm = len(distinct)

    title_survey = bool(re.search(
        r"(?i)\b(?:a\s+)?(?:survey|systematic review|review of|taxonomy|overview)\b", tl))

    checks = {
        "theorem_family": {"value": n_thm, "need": THEORY_STRONG,
                           "hit": n_thm >= THEORY_STRONG},
        "empirical_signal": {"value": empirical, "need": EMPIRICAL_STRONG,
                             "hit": empirical >= EMPIRICAL_STRONG},
        "comparison_signal": {"value": comparison, "need": COMPARISON_STRONG,
                              "hit": comparison >= COMPARISON_STRONG},
        "proof_block": {"value": int(has_proof), "need": 1, "hit": has_proof},
        "title_survey": {"value": int(title_survey), "need": 1, "hit": title_survey},
    }

    if title_survey:
        ptype = "survey"
    elif n_thm >= THEORY_STRONG and empirical < EMPIRICAL_STRONG:
        ptype = "theoretical"
    elif n_thm >= THEORY_STRONG:
        ptype = "method_theory"
    else:
        ptype = "empirical"

    # ⚠ 边界情况要自己说出来：差 1 个计数就换判据的论文，不能装作判定很确定
    margins = {
        k: abs(v["value"] - v["need"])
        for k, v in checks.items()
        if k in ("theorem_family", "empirical_signal", "comparison_signal")
    }
    near = [k for k, d in margins.items() if d <= 1]
    # ⚠ marginal 可以由两个**不同**原因引起，报文案时必须说清是哪个 ——
    #   第一版只报 near_boundary，于是「实证论文却有证明块」这种
    #   near=[] 的 marginal 会显示成「距阈值仅差 1：[]」，自相矛盾。
    reasons = []
    if near:
        reasons.append(f"计数距阈值仅差 1：{near}")
    proof_consistent = (has_proof == (ptype != "empirical"))
    if not proof_consistent:
        reasons.append(
            f"信号自相矛盾：判为 {ptype} 但 has_proof={has_proof}")

    return {
        "paper_type": ptype,
        "confidence": "high" if not reasons else "marginal",
        "marginal_reason": reasons,
        "near_boundary": near,
        "decision_rule": next(d for t, d in _TYPE_DECISION if t == ptype),
        "all_rules": _TYPE_DECISION,
        "signals": {
            "distinct_theorem_declarations": n_thm,
            "empirical_signal_sum": empirical,
            "comparison_signal_sum": comparison,
            "has_proof_block": has_proof,
        },
        "checks": checks,
        "note": ("类型判定只用结构证据（定理声明/证明块/消融/对照），"
                 "**不读** categories.task —— 实测该字段有错标"),
    }


# ══════════════════════════════════════════════════════════════════════
# 三、判据表
# ══════════════════════════════════════════════════════════════════════
#
# 一条判据 = 一组检查项 + 一条明确的判决规则。
# ⚠ 判决规则是 4 行可读的代码，不是隐藏阈值：core 全 yes → MEETS，
# core 有 no → PARTLY_MEETS / DOES_NOT_MEET。optional 不影响档位。
# ⚠⚠ 不含任何「在某个会议分布里排前 X%」式的相对刻度 ——
#   universal rubric：No universal checklist of experiment counts or SOTA wins applies.


def _chk(cid: str, desc: str, rule: str, needs: List[str],
         core: bool = False,
         applies_to: Optional[List[str]] = None) -> Dict[str, Any]:
    """一条检查。rule ∈ {all, any, sum}。

    * ``all``  —— needs 里全部 found 才算 yes
    * ``any``  —— needs 里任一 found 就算 yes
    * ``sum``  —— needs 的 value 之和 ≥ needs[0] 的数值

    ⚠⚠ ``applies_to`` 不是装饰：**它是 v1 B 维 bug 的修法本体**。
    一条检查若对当前论文类型不适用，答案恒为 ``n_a``，而 ``n_a``
    在 _verdict_from 里**不算 no** ——「不适用」被记成「做得差」
    正是 v1 把理论论文压到 1.08 分（全场最低）的机制。
    applies_to 为 None 表示对所有类型适用。
    """
    return {"id": cid, "desc": desc, "rule": rule, "needs": needs,
            "core": core, "applies_to": applies_to}


# ⚠ 哪些类型需要「对照 / 不确定性 / 消融 / 数字」这类**实证**证据。
#   理论论文不需要数据集与代码；generic-7 也明确说理论论文可以用
#   严格证明拿到 evidence 高分。把实证清单套到理论论文上就是 v1 的错。
_EMPIRICALISH = ["empirical", "benchmark", "method_theory"]
_THEORYISH = ["theoretical", "method_theory"]


CRITERIA: List[Dict[str, Any]] = [
    {
        "id": "originality", "name": "新颖性",
        "question": "相对相关文献与目标会议，这篇论文的贡献新在哪？",
        "mechanically_judgeable": False,
        "not_assessed_reason": "正则数不出「新不新」——能测的只是「有没有声称新颖，"
                               "以及该主张附近有没有配支撑」，那是 originality_claim 干的事。",
        "reports_signals": ["novelty_claim"],
    },
    {
        "id": "evidence_sufficiency", "name": "证据充分性",
        "question": "每条实质主张的证据类型、质量与覆盖度够不够？",
        "mechanically_judgeable": True,
        # ⚠ 这四条对**纯理论论文整体不适用** → verdict 恒为 N_A，不是低分。
        #   理论论文的证据充分性由类型扩展里的 proof_chain 回答。
        #   实测依据：abbadi26a（spotlight，18 个定理、0 实证信号）若走 v1 的
        #   B 维会拿 0 分被压到全场最低 1.08；这正是 AUC=0.143 的来源。
        "checks": [
            _chk("has_numbers", "给出可核对的数字结果", "any", ["number"],
                 core=True, applies_to=_EMPIRICALISH),
            _chk("has_comparison", "有对照/基线比较", "any", ["baseline", "sota_claim"],
                 core=True, applies_to=_EMPIRICALISH),
            _chk("has_uncertainty", "报告了不确定性（误差棒/显著性）", "any",
                 ["sigtest", "errbar"], core=True, applies_to=_EMPIRICALISH),
            _chk("has_ablation", "有消融（拆解自身组件的贡献）", "all", ["ablation"],
                 applies_to=_EMPIRICALISH),
        ],
        "theory_redirect": "proof_chain",
    },
    {
        "id": "argument_structure", "name": "论证连贯性",
        "question": "问题→缺口→方法→结果→结论是否成一条可追溯的链？",
        "mechanically_judgeable": True,
        "checks": [
            _chk("problem_stated", "明确的问题/目标", "any",
                 [r"(?i)we (?:address|study|investigate|ask)\b",
                  r"(?i)in this (?:paper|work)"], core=True),
            _chk("gap_stated", "指出了现有工作的缺口", "any",
                 [r"(?i)\bhowever\b|\byet\b|\bremains?\b|\bunclear\b|\bchallenging\b"
                  r"|\bprior work\b|\bexisting (?:methods|approaches)\b", "novelty_claim"],
                 core=True),
            _chk("result_stated", "给出了结果而非只给方法", "any",
                 ["claim_marker", "number"], core=True),
        ],
    },
    {
        "id": "literature_integration", "name": "文献整合",
        "question": "是否批判性地整合了与问题相关的文献、替代方案与自身定位？",
        "mechanically_judgeable": True,
        "checks": [
            _chk("has_related_work", "有 related work", "any",
                 [r"(?i)\brelated work\b", r"(?i)\bprior (?:work|approaches)\b"],
                 core=True),
            _chk("distinguishes", "说明了与已有方法的差别", "any",
                 [r"(?i)\bunlike\b|\bdiffer\w+ from\b|\bcontrary to\b|\bin contrast\b",
                  "novelty_claim"]),
        ],
    },
    {
        "id": "reproducibility", "name": "可复核性",
        "question": "别人能不能按这篇论文的描述把主要结论跑出来？",
        "mechanically_judgeable": True,
        # ⚠ 代码对纯理论论文不适用，证明对纯实证论文不适用 —— 两条都写进 applies_to。
        #   「可复核」在不同类型下指的是不同的东西，用同一张清单去问必然误伤一类。
        # ⚠ method_theory **两边都要**：有方法就该有代码，有定理就该有证明。
        #   若只把它加进理论侧，「既没代码也没证明」的论文会拿到 N_A（不适用），
        #   而那恰恰是最该报 DOES_NOT_MEET 的情况 —— 实测 abe26a 中过这个招。
        "checks": [
            _chk("code_available", "有代码/数据链接", "any", ["code_link"],
                 core=True, applies_to=["empirical", "benchmark", "method_theory"]),
            _chk("specification", "关键实现细节有给出", "any",
                 ["hyperparam", "split_protocol", "pseudocode"],
                 applies_to=["empirical", "benchmark", "method_theory"]),
            _chk("formal_result", "理论主张配了证明", "any", ["proof_block"],
                 core=True, applies_to=_THEORYISH),
            _chk("assumption_stated", "假设被显式陈述（可复核的前提）", "any",
                 ["assumptions_stated"], applies_to=_THEORYISH),
        ],
    },
    {
        "id": "statistical_reporting", "name": "统计报告完整性",
        "question": "效应量、不确定性、假设与排除项是否按要求报了？",
        "mechanically_judgeable": True,
        # ⚠ 整条对纯理论论文不适用（统计报告是实证设计的要求）。
        #   理论论文在这里得 N_A，**不是**「没报统计所以差」。
        "applies_to_types": _EMPIRICALISH,
        "checks": [
            _chk("effect_size", "给了效应量而非只给 p 值", "any",
                 [r"(?i)\beffect size\b|\bCI\b|\b95%\b|绝对提升|relative (?:improvement|gain)"]),
            _chk("n_reported", "报告了样本量/重复次数", "any", ["sample_size"]),
            _chk("assumptions", "陈述了统计假设", "any", ["assumptions_stated"]),
        ],
    },
    {
        "id": "conclusion_conservatism", "name": "结论保守度",
        "question": "结论有没有超出设计与数据能支撑的范围？",
        "mechanically_judgeable": True,
        "checks": [
            _chk("limitations", "有 limitations/失败案例讨论", "any",
                 ["limitation"], core=True),
            _chk("not_overreaching", "泛化主张伴随多设置验证", "any",
                 [r"(?i)\bon (?:three|four|five|six|seven|eight|nine|ten|\d+)\s+"
                  r"(?:datasets|benchmarks|settings)\b|\bacross (?:all|different)\b"
                  r"|多个数据集"], core=True, applies_to=_EMPIRICALISH),
        ],
    },
]

# 按论文类型的附加判据（framework §2）
TYPE_EXTENSIONS: Dict[str, List[Dict[str, Any]]] = {
    "theoretical": [
        {
            "id": "definition_precision", "name": "概念定义精度",
            "mechanically_judgeable": True,
            "question": "核心概念是否被清晰界定？",
            "checks": [
                _chk("defs_defined", "有 Formal Definition / 定义块", "any",
                     [r"(?i)\bdefinition\s*[\.\:]?\s*\d|\bformal definition\b|定义\s*\d"]),
            ],
        },
        {
            "id": "proof_chain", "name": "证明链完整性",
            "mechanically_judgeable": True,
            "question": "前提→推论→结论的链条完整吗？",
            "checks": [
                _chk("assumptions_stated", "假设被显式陈述", "any", ["assumptions_stated"], core=True),
                _chk("has_proofs", "主结果有证明", "any", ["proof_block"], core=True),
                _chk("has_results", "有可陈述的定理/命题", "any", ["theorem_decl"], core=True),
            ],
        },
        {
            "id": "testability", "name": "可检验性",
            "mechanically_judgeable": True,
            "question": "理论能否产生有区分度的推论？",
            "checks": [
                _chk("implications", "给出推论/推论出的下界", "any",
                     [r"(?i)\bcorollary\b|\bimplication\b|\bconsequence\b|推论"]),
                _chk("lower_bound", "给出了界（不是只说渐近）", "any", ["bound"]),
            ],
        },
        {
            "id": "counterargument_handling", "name": "反驳处理",
            "mechanically_judgeable": True,
            "question": "重要的替代解释是否被考虑并回应？",
            "checks": [
                _chk("counterarg", "出现反例/反驳/限定讨论", "any", ["counterarg"]),
            ],
        },
    ],
    "method_theory": [
        {
            "id": "proof_chain", "name": "证明链完整性",
            "mechanically_judgeable": True, "question": "理论部分是否完整？",
            "checks": [
                _chk("has_proofs", "主结果有证明", "any", ["proof_block"], core=True),
                _chk("has_results", "有可陈述的定理/命题", "any", ["theorem_decl"], core=True),
            ],
        },
        {
            "id": "empirical_support", "name": "实证支撑",
            "mechanically_judgeable": True, "question": "实证部分是否支撑理论主张？",
            "checks": [
                _chk("has_comparison", "有对照/基线", "any", ["baseline", "sota_claim"], core=True),
                _chk("has_ablation", "有消融", "all", ["ablation"], core=True),
                _chk("has_uncertainty", "报告了不确定性", "any", ["sigtest", "errbar"]),
            ],
        },
    ],
    "empirical": [
        {
            "id": "design_transparency", "name": "设计透明度",
            "mechanically_judgeable": True,
            "question": "设计与执行是否支持论文所做的推断？",
            "checks": [
                _chk("specification", "关键超参/设置有给出", "any",
                     ["hyperparam", "split_protocol"], core=True),
                _chk("protocol", "有划分/协议说明", "any", ["split_protocol"]),
                _chk("multiple_settings", "多个设置/数据集", "any",
                     [r"(?i)\bon (?:three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:datasets|benchmarks|seeds|settings)\b"
                      r"|\bacross (?:all|different)\b|\bmultiple (?:datasets|settings)\b"]),
            ],
        },
        {
            "id": "statistical_reporting", "name": "统计报告完整性",
            "mechanically_judgeable": True,
            "question": "效应量与不确定性是否按要求报了？",
            "checks": [
                _chk("effect_size", "给了效应量", "any",
                     [r"(?i)\beffect size\b|\b95%\b|\bCI\b|绝对提升"]),
                _chk("has_uncertainty", "有误差棒/显著性", "any", ["sigtest", "errbar"], core=True),
                _chk("n_reported", "报了样本量/重复次数", "any", ["sample_size"]),
            ],
        },
        {
            "id": "internal_validity", "name": "内部效度",
            "mechanically_judgeable": True,
            "question": "可能的混淆与替代解释是否处理了？",
            "checks": [
                _chk("alternatives", "讨论了替代解释/混淆", "any", ["counterarg"]),
                _chk("assumptions", "陈述了假设", "any", ["assumptions_stated"]),
            ],
        },
    ],
    "survey": [
        {
            "id": "search_strategy", "name": "检索策略",
            "mechanically_judgeable": True,
            "question": "检索是否足够全面且可复现？",
            "checks": [
                _chk("search_described", "描述了检索源/时间窗/关键词", "any",
                     ["search_strategy"], core=True),
                _chk("inclusion_stated", "有纳入/排除标准", "any",
                     ["inclusion_criteria"], core=True),
            ],
        },
    ],
}


def _resolve(check: Dict[str, Any], ev: Dict[str, Evidence],
              norm: str, ptype: str) -> Dict[str, Any]:
    """把一条检查解析成 yes/no/n_a，并附上原始信号。

    `needs` 的每一项要么是 PATTERNS 里的具名证据，要么是内联正则。
    ⚠ 两者的信号来源不同，输出里必须标出来 —— 否则「这条 yes 是怎么来的」
    没法复核。

    ⚠ **类型不适用的检查直接短路成 n_a，连信号都不去找**：
    这不只是省时间 —— 如果照样去找，理论论文里恰好出现过一次 "baseline"
    字样就会让「基线覆盖」变成 yes，用例外的偶然命中冒充适用性。
    """
    applies = check.get("applies_to")
    if applies and ptype not in applies:
        return {
            "id": check["id"], "desc": check["desc"], "core": check["core"],
            "answer": "n_a", "not_applicable_reason": f"该检查不适用于 {ptype} 类论文",
            "applies_to": applies, "signals": [],
        }

    needs = check["needs"]
    rule = check["rule"]

    resolved: List[Dict[str, Any]] = []
    for need in needs:
        if need in ev:                                  # PATTERNS 里的具名证据
            e = ev[need]
            resolved.append({"key": need, "source": "ledger",
                             "found": e.found, "value": e.value})
        else:                                           # 内联正则
            hits = len(re.findall(need, norm))
            resolved.append({"key": str(need), "source": "inline_regex",
                             "found": hits > 0, "value": float(hits)})

    if rule == "all":
        ok = all(r["found"] for r in resolved)
        partial = any(r["found"] for r in resolved)
    elif rule == "any":
        ok = any(r["found"] for r in resolved)
        partial = ok
    elif rule == "sum":
        total = sum(r["value"] for r in resolved)
        ok = total >= float(needs[0])
        partial = total > 0
    else:
        ok = partial = False

    any_found = any(r["found"] for r in resolved)
    if ok:
        ans = "yes"
    else:
        # ⚠⚠ 关键：类型适用但**产物缺失**就是 no（真实的发现），
        #    不是 n_a（判据不适用）。两者只差在「这一条检查根本没有跑」，
        #    那个情形由上面的 applies_to 短路独占。
        # ⚠ 第一版这里写成「全都没命中 ⇒ n_a」，结果是「没报效应量」被判成
        #   「效应量判据不适用」—— 把「做得差」和「不适用」又混回一处，
        #   正是 v1 B 维 bug 的同族。判据 tests 里 test_P3_实证论文那条当场抓住。
        ans = "no"

    return {
        "id": check["id"], "desc": check["desc"], "core": check["core"],
        "answer": ans, "applies_to": applies, "signals": resolved,
    }


def _verdict_from(checks: List[Dict[str, Any]], ptype: str = "",
                  applies_to_types: Optional[List[str]] = None
                  ) -> Tuple[str, str]:
    """由检查结果判档。**规则是死的几行，且随输出一并打印**，
    这样「这个档怎么来的」不用读代码也能核对。

    ⚠⚠ 三条不可省的语义：
      1. 核心检查**全是 n_a** ⇒ N_A（这条判据对此类论文不适用），
         不是 PARTLY_MEETS。把 n_a 当 no 就是 v1 的 B 维 bug。
      2. 没有任何检查标 core 时**不能**静默返回 NOT_ASSESSED ——
         那会让声明「机械可判」的判据永远不判，而输出看起来一切正常。
      3. NOT_ASSESSED 只保留给「机器判不了」那条路（有独立的原因字段）。
    """
    if applies_to_types and ptype and ptype not in applies_to_types:
        return "N_A", (f"整条判据不适用于 {ptype} 类论文"
                       f"（适用范围 {applies_to_types}）")

    core = [c for c in checks if c["core"]]
    degraded = False
    if not core:
        core, degraded = list(checks), True
    if not core:
        return "NOT_ASSESSED", "该判据没有定义任何检查项"

    core_no = sum(1 for c in core if c["answer"] == "no")
    core_na = sum(1 for c in core if c["answer"] == "n_a")
    core_ok = len(core) - core_no - core_na
    tail = "（退化路径：无 core 标记，全部检查项按 core 处理）" if degraded else ""

    if core_na == len(core):
        return "N_A", f"{len(core)} 项核心检查全部对该类型不适用{tail}"
    if core_no == 0 and core_na == 0:
        return "MEETS", f"全部 {len(core)} 项核心检查通过{tail}"
    if core_no == len(core) - core_na:
        return "PARTLY_MEETS", f"{core_na}/{len(core)} 项核心检查不适用，{core_ok} 项通过{tail}"
    if core_no == len(core):
        return "DOES_NOT_MEET", f"全部 {len(core)} 项核心检查未通过{tail}"
    return "PARTLY_MEETS", f"{core_no}/{len(core)} 项核心检查未通过{tail}"


def _confidence(results: List[Dict[str, Any]], basis: str,
                ptype: str, type_conf: str) -> int:
    """confidence 1-5，**与 verdict 分开**（generic-7 要求）。

    规则（写死，不学 verdict）：
      1 = 摘要基，或一个可核验 span 都没有
      2 = 全文但只有 1 处命中
      3 = 默认
      4 = ≥3 处命中且分布在 ≥2 个不同章节
      5 = 4 的条件 + 类型判定 high
    """
    spans = sum(r["span_count"] for r in results)
    sections = len({s for r in results for s in r.get("sections", [])})
    if basis != "fulltext":
        return 1
    if spans == 0:
        return 1
    if spans == 1:
        return 2
    if spans >= 3 and sections >= 2:
        return 5 if type_conf == "high" else 4
    return 3


# ══════════════════════════════════════════════════════════════════════
# 四、fatal-risk triage（8 条来自 universal rubric）
# ══════════════════════════════════════════════════════════════════════
#
# ⚠ rubric 原文：treat as **prompts for investigation**, not automatic rejection.
# ⚠ 且：Check the strongest answer in the manuscript and supplied appendix
#        before retaining the finding. ⇒ 每条可机械查的风险都先查附录。

FATAL_RISKS: List[Dict[str, Any]] = [
    {"id": "FR1", "text": "中心贡献不清楚。", "mechanically_checkable": False},
    {"id": "FR2", "text": "新颖性主张在细查已有工作后站不住。", "mechanically_checkable": False},
    {"id": "FR3", "text": "主要主张缺少证据。", "mechanically_checkable": True,
     "detect": "sota_claim 有，number 无"},
    {"id": "FR4", "text": "决定性主张需要一项检视到的证据并未提供的比较。",
     "mechanically_checkable": True, "detect": "sota_claim 有，baseline/dataset 皆无"},
    {"id": "FR5", "text": "方法、证明、威胁模型或评测协议无效。", "mechanically_checkable": False},
    {"id": "FR6", "text": "对这类主张而言，论文不够可复核。",
     "mechanically_checkable": True, "detect": "实证型且无 code_link；理论型且无 proof_block"},
    {"id": "FR7", "text": "会议契合度不对。", "mechanically_checkable": False},
    {"id": "FR8", "text": "政策、匿名性、伦理、数据或负责任研究方面有严重问题。",
     "mechanically_checkable": True, "detect": "human_subject 有，ethics 无"},
]


def _slice_evidence(ev: Dict[str, Evidence], end: int) -> Dict[str, Evidence]:
    """只保留 start < end 的 span —— 用来把「主文」与「附录」分开。

    ⚠⚠ 这是 `_check_fatal_risks` 能真正工作的前提。
    第一版直接在**全文**上求值触发条件（`ev["baseline"].found`），
    于是附录里一旦出现 "baselines"，`triggered` 就恒为 False ——
    `resolved_in_appendix` 分支**永远进不去**，是死代码，
    而判据的第一版还差点因为「status 落在允许集合里」而放它过去。
    """
    out: Dict[str, Evidence] = {}
    for k, e in ev.items():
        spans = [s for s in e.spans if s.start < end]
        out[k] = Evidence(key=k, found=bool(spans), value=float(len(spans)), spans=spans)
    return out


def _check_fatal_risks(ev: Dict[str, Evidence], text: str, ptype: str,
                        lines: List[Tuple[int, int]]) -> List[Dict[str, Any]]:
    """text 是**归一化后**的文本，lines 是它的行边界（归一化坐标）。"""
    apx = _appendix_start(text, lines)
    # ⚠⚠ 不确信就**不采信这个偏移**：否则触发条件会在太少的文本上求值，
    #   进而把该报的风险当成「附录里已有答案」吞掉。宁可多报。
    apx_confident = _appendix_is_confident(text, lines, apx)
    if not apx_confident:
        apx = -1
    # ⚠ 触发条件只看主文；附录单独作为「最强回答」来查。
    main_ev = _slice_evidence(ev, apx) if apx > 0 else ev

    def answered_in_appendix(keys: List[str]) -> bool:
        """该证据是否**只在附录里**出现过。"""
        if apx < 0:
            return False
        for k in keys:
            sp = ev.get(k, Evidence(k, False, 0)).spans
            if sp and all(s.start >= apx for s in sp):
                return True
        return False

    out: List[Dict[str, Any]] = []
    for r in FATAL_RISKS:
        item = {"id": r["id"], "text": r["text"],
                "mechanically_checkable": r["mechanically_checkable"],
                "status": "needs_human_review",
                "strongest_answer_checked_in_appendix": False}
        if not r["mechanically_checkable"]:
            out.append(item)
            continue

        triggered, keys = False, []
        if r["id"] == "FR3":
            triggered = main_ev["sota_claim"].found and not main_ev["number"].found
            keys = ["number"]
        elif r["id"] == "FR4":
            triggered = (main_ev["sota_claim"].found
                         and not main_ev["baseline"].found
                         and not main_ev["dataset"].found)
            keys = ["baseline", "dataset", "ablation"]
        elif r["id"] == "FR6":
            theory_like = ptype in ("theoretical", "method_theory")
            triggered = ((not theory_like and not main_ev["code_link"].found)
                         or (theory_like and not main_ev["proof_block"].found))
            keys = ["code_link", "proof_block"]
        elif r["id"] == "FR8":
            triggered = (main_ev["human_subject"].found
                         and not main_ev["ethics"].found)
            keys = ["ethics"]

        if not triggered:
            item["status"] = "not_triggered"
            item["detail"] = ("触发条件未满足（只查主文）" if apx_confident
                              else "触发条件未满足（附录未定位，按全文求值）")
            out.append(item)
            continue

        # ⚠ rubric：报出之前先查附录里最强的那个回答
        answered = answered_in_appendix(keys)
        item["strongest_answer_checked_in_appendix"] = apx_confident
        item["appendix_offset"] = apx
        if not apx_confident:
            # ⚠ 附录没定位 ⇒ 「查过最强回答」这句话**不成立**，不许说成立
            item["status"] = "flagged_for_investigation"
            item["detail"] = (f"主文缺该证据（查过：{keys}）；**附录未定位**"
                              "（PyMuPDF 把句子拆行，标题形状无法确证），"
                              "按 rubric 本应先查最强回答，此处未做到 —— 偏保守")
        elif answered:
            item["status"] = "resolved_in_appendix"
            item["detail"] = ("主文缺该证据，但附录里存在最强回答 "
                              f"（查过：{keys}）—— 按 rubric 不保留此风险")
        else:
            item["status"] = "flagged_for_investigation"
            item["detail"] = f"主文与附录均未找到支撑（查过：{keys}）"
        out.append(item)
    return out


# ══════════════════════════════════════════════════════════════════════
# 五、claim-evidence 审计 + 两张永不融合的表
# ══════════════════════════════════════════════════════════════════════
#
# rubric: Map each distinct central claim to support.
# Hard rule: unsupported claims must be weakened, removed, or backed by evidence.

_SENT_RE = re.compile(r"(?s)([^.!?]{40,400}?)(?:\.\s|\.\n|$)")


def claim_evidence_audit(text: str, norm: str, idx: List[int],
                         max_claims: int = 12) -> List[Dict[str, Any]]:
    """把带主张标记的句子抽出来，看它附近有没有配证据。

    ⚠ 这是「用搜到的内容检验结果」里**唯一可机械做**的部分：
    它能验证「主张附近有没有证据」，不能验证「证据对不对」。

    ⚠ 匹配在归一化文本上做（PDF 抽取的 `\\xa0` 与连字符断行会让原句匹配不上），
    但 ``where`` 用坐标映射换算回原文，``claim`` 也从原文切 ——
    这样每条 claim 的文本仍能在原文里原样找到。
    """
    cm = PATTERNS["claim_marker"]
    sm = PATTERNS["sota_claim"]
    out: List[Dict[str, Any]] = []
    for m in re.finditer(r"[^.!?]{40,500}[.!?]", norm):
        sent = m.group(0)
        if not (cm.search(sent) or sm.search(sent)):
            continue
        near = norm[max(0, m.start() - 900): m.end() + 900]
        support = [k for k in ("number", "table", "figure", "ablation", "baseline")
                   if PATTERNS[k].search(near)]
        os_, oe = idx[m.start()], idx[m.end() - 1] + 1
        out.append({
            "claim": text[os_:oe].strip(),
            "where": {"start": os_, "end": oe},
            "evidence_nearby": support,
            "strength": "adequate" if support else "weak",
            "deduction": "" if support else "该主张附近 900 字符内未找到任何数字/表格/对照证据",
        })
        if len(out) >= max_claims:
            break
    return out


def _two_tables(ev: Dict[str, Evidence], criteria_results: List[Dict[str, Any]],
                claims: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """相对进展 vs 当前成熟度。

    ⚠⚠ rubric: 这两张表**永不融合**。「比 v2 前进了一步」与「现在就能被人独立核验」
    是两个正交的问题：理论论文往往第一张表好看、第二张表空。
    合成成一个分数就是把它们混起来 —— v1 正是这么干的。
    """
    rel: List[Dict[str, Any]] = []
    for c in claims:
        if c["evidence_nearby"]:
            rel.append({"what": c["claim"][:160],
                        "support": c["evidence_nearby"],
                        "confidence": 3 if len(c["evidence_nearby"]) >= 2 else 2})
    absr: List[Dict[str, Any]] = []
    for r in criteria_results:
        if r["verdict"] == "MEETS":
            continue
        missing = [ck["desc"] for ck in r["checks"] if ck["answer"] == "no"]
        if missing:
            absr.append({"criterion": r["id"], "name": r["name"],
                         "missing": missing,
                         "verdict": r["verdict"]})
    return {"relative_progress": rel, "absolute_readiness": absr}


# ══════════════════════════════════════════════════════════════════════
# 六、主入口
# ══════════════════════════════════════════════════════════════════════


def detect_basis(text: str, chunk_basis: str = "") -> str:
    """证据档：全文还是摘要。

    ⚠ 用**长度**而不是「有没有 Table 引用」—— 后者在摘要里几乎恒为 0，
    拿它当判据会让「摘要」和「很短的全文」分不开。
    """
    if chunk_basis in ("fulltext", "abstract", "metadata", "unknown"):
        return chunk_basis
    return "fulltext" if len(text or "") >= 12000 else "abstract"


def _audit_criterion(crit: Dict[str, Any], ev: Dict[str, Evidence],
                     norm: str, basis: str, ptype: str) -> Dict[str, Any]:
    if not crit.get("mechanically_judgeable", True):
        sig = []
        for k in crit.get("reports_signals", []):
            e = ev.get(k)
            if e and e.found:
                sig.append(k)
        return {
            "id": crit["id"], "name": crit["name"], "question": crit.get("question", ""),
            "mechanically_judgeable": False,
            "verdict": "NOT_ASSESSED", "verdict_zh": VERDICT_ZH["NOT_ASSESSED"],
            "reason": crit.get("not_assessed_reason", "需人工阅读"),
            "confidence": 1, "span_count": 0, "sections": [],
            "reported_signals": sig,
            "checks": [],
        }

    checks = [_resolve(c, ev, norm, ptype) for c in crit.get("checks", [])]
    verdict, why = _verdict_from(checks, ptype, crit.get("applies_to_types"))

    # ⚠ span/section 只能从**具名 ledger 证据**里取；内联正则没有 span，
    #   硬凑出来的 span_count 会虚增「证据充分度」。
    span_keys = {r["key"] for c in crit.get("checks", []) for r in checks
                 for r in r["signals"] if r["source"] == "ledger"}
    spans = [s for k in span_keys if ev.get(k) for s in ev[k].spans]
    sections = sorted({s.section for s in spans})

    # ⚠ N_A 时 confidence 恒为 1：判据压根没运行，报高置信度是虚的
    conf = 1 if verdict in ("N_A", "NOT_ASSESSED") else _confidence(
        [{"span_count": len(spans), "sections": sections}], basis, "", "high")

    return {
        "id": crit["id"], "name": crit["name"], "question": crit.get("question", ""),
        "mechanically_judgeable": True,
        "verdict": verdict, "verdict_zh": VERDICT_ZH[verdict], "reason": why,
        "confidence": conf,
        "span_count": len(spans),
        "sections": sections,
        "checks": checks,
    }


def run(text: str = "", path: str = "", title: str = "",
        basis: str = "", chunk_basis: str = "") -> Dict[str, Any]:
    if not text and path:
        p = Path(path)
        if not p.exists():
            return {"success": False, "error": f"文件不存在：{p}"}
        text = p.read_text(errors="replace")
    if not text:
        return {"success": False, "error": "需要 text 或 path"}

    b = detect_basis(text, basis or chunk_basis)
    # ⚠ 一切匹配都在归一化文本上做，坐标一律用 idx 换算回原文 ——
    #   否则 span 的 quote 在原文里 find() 不到，判据「每条证据可复核」就废了。
    norm, idx, lines = _normalize(text)
    ev = collect_evidence(text)
    cls = classify(norm, title, ev)

    active = list(CRITERIA) + TYPE_EXTENSIONS.get(cls["paper_type"], [])
    # ⚠⚠ 路由不确定时**不许静默丢掉判据**。
    #   实测（20 篇分层抽样 + 读标题摘要的银标）：分类器与人工判断一致率 75%，
    #   且 5 处分歧**全部同向**（method_theory → empirical）—— 系统性高估理论性。
    #   而类型判定在样本里 **75% 准确、调阈值修不了**（最优门槛只多对 1 篇；
    #   定理声明两组区间在 3 和 5 处重叠，实证信号中位反向）。
    #   ⇒ 类型判错 = 用错判据表 = 漏掉该查的东西。
    #   修法与 N_A 同源：不确定就**并上另一种类型的判据**，
    #   让结果偏保守（多判）而不是漏判。
    routing_note = None
    if cls["confidence"] == "marginal":
        pole = "empirical" if cls["paper_type"] == "theoretical" else "theoretical"
        extra = [c for c in TYPE_EXTENSIONS.get(pole, [])
                 if c["id"] not in {x["id"] for x in
                                    TYPE_EXTENSIONS.get(cls["paper_type"], [])}]
        if extra:
            active = active + extra
            routing_note = (
                f"类型判定 marginal（{'；'.join(cls['marginal_reason'])}），"
                f"已**并入** `{pole}` 类型的 {len(extra)} 条判据 "
                f"（{[c['id'] for c in extra]}）—— 多判优于漏判")
    # ⚠ method_theory 的同名判据（proof_chain / statistical_reporting）去重，
    #   否则同一条会算两遍、把「通过的检查项」虚增。
    seen: Dict[str, Dict[str, Any]] = {}
    for c in active:
        seen.setdefault(c["id"], c)
    results = [_audit_criterion(c, ev, norm, b, cls["paper_type"])
               for c in seen.values()]

    claims = claim_evidence_audit(text, norm, idx)
    tables = _two_tables(ev, results, claims)

    # ── 无分数合成：只报「哪些被证实 / 哪些未决 / 哪些可修」──
    graded = [r for r in results if r["verdict"] not in ("NOT_ASSESSED", "N_A")]
    na_ids = [r["id"] for r in results if r["verdict"] == "N_A"]
    not_assessed = [r["id"] for r in results if r["verdict"] == "NOT_ASSESSED"]
    synthesis = {
        "⚠ 没有总分，也不输出会议分数": (
            "CCF generic-7: do not weight these dimensions by default；"
            "academic-paper-reviewer: Do not aggregate dimension judgements numerically。"
            "v1 的加权总分实测 AUC=0.143，比随机更差且方向相反，已删除。"),
        "positively_verified": [r["id"] for r in graded if r["verdict"] in ("EXCEEDS", "MEETS")],
        "unresolved": [r["id"] for r in graded if r["verdict"] in ("PARTLY_MEETS", "DOES_NOT_MEET")],
        "repairable": [t["criterion"] for t in tables["absolute_readiness"]],
        "not_applicable": na_ids,
        "needs_human_reader": not_assessed,
    }

    return {
        "success": True,
        "skill": SKILL_NAME, "version": SKILL_VERSION,
        "evidence_basis": b,
        "basis_note": ("证据只来自摘要：所有 verdict 的 confidence 封顶 1-2，"
                       "结论是「摘要自证强度」而非研究质量。" if b != "fulltext"
                       else "按全文计。"),
        "paper_type": cls,
        "routing_note": routing_note,
        "criteria": results,
        "synthesis": synthesis,
        "fatal_risks": _check_fatal_risks(ev, norm, cls["paper_type"], lines),
        "claim_evidence_audit": claims,
        "relative_progress_vs_absolute_readiness": tables,
        "tables_never_merged": ("relative_progress 与 absolute_readiness 是两个正交问题，"
                                "按 rubric 永不融合成一个分数"),
        "validated_against_reviews": False,
        "validation_result": (
            "v1 六维加权总分对 23 篇真实 ICML 全文算得 AUC=0.143（2 个 spotlight），"
            "比随机更差且方向相反。v2 已删除该聚合路径；本 skill 输出的是"
            "**可 grep 复核的证据审计**，不是对评审结果的预测。"),
        "evidence_ledger": {k: v.to_dict() for k, v in sorted(ev.items()) if v.found},
        "caveats": [
            "⚠ 正则数不出新颖性、意义、表达质量 —— 这几条恒为 NOT_ASSESSED，"
            "不是「低分」，也**没有**被折算进任何统计。",
            "⚠⚠ **Span.section 的章节名在双栏 PDF 上不可全信。** "
            "实测（64 篇 ICML 全文）：PyMuPDF 的 get_text() 纯文本输出把表格"
            "单元和章节标题交错排列且**不带位置信号**，靠行长/大小写/大纲序号都"
            "分不开 ——「impact statement」曾被当成标题 59 次。三次尝试（宽松"
            "正则 → 大纲单调性 → 再加「下一行是正文」）的精度都只有约 10%。"
            "真正的判别信号是**字号/加粗**，需要 get_text(\"dict\") 重抽。"
            "⇒ 章节名只作展示与 confidence 的粗粒度参考，**别据此下判断**。"
            "⚠ 但 `_appendix_start` 是例外：它用独立的专名正则"
            "（Appendix / Supplementary），实测在 acharya26a 上正确命中偏移"
            "60793，fatal_risks 的「先查最强回答」依赖的是它。",
            "判据只回答「证据在不在、够不够」；主张本身对不对要人读。",
            "fatal_risks 是**调查提示**不是拒稿触发器（universal rubric 原文），"
            "每条带 strongest_answer_checked_in_appendix。",
            "无外部标注可校准：OpenReview 评审正文 403 拿不到；citation_count 0/18749。",
            "样本基：论文类型判定阈值（定理≥3 / 实证≥2）是**未校准的先验**，"
            "输出里带 type_confidence=marginal 时请人工确认。",
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=f"{SKILL_NAME} (v{SKILL_VERSION}) — 论文证据审计（无总分、无会议分数）")
    ap.add_argument("--text", default="", help="论文正文/摘要")
    ap.add_argument("--path", default="", help="从文件读")
    ap.add_argument("--title", default="", help="论文标题（影响类型判定）")
    ap.add_argument("--basis", default="",
                    choices=["", "fulltext", "abstract", "metadata", "unknown"])
    ap.add_argument("--out", default="", help="写 JSON 到文件")
    args = ap.parse_args(argv)

    res = run(text=args.text, path=args.path, title=args.title, basis=args.basis)
    txt = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(txt, encoding="utf-8")
        print(f"已写 {args.out}")
    else:
        print(txt)
    return 0 if res.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())