#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""workflows/tests/test_evidence_scope_visible.py —— 「没拿到正文」不许被读成「这篇论文没有正文」。

# 这个文件守的是什么

`workflows/templates/paper_deep_read.yaml` 的 extract 步传的是 `arxiv_id`，
`skills/research/paper_summarizer.py` 的 `summarize_arxiv` 那一路**从不下载 PDF**。
实测（`.cache/probe/probe_arxiv_sections.py`，离线复现同一段拼文本逻辑，
三份真实形态的 arXiv 元数据）：

    sections       恒 []
    section_count  恒 0
    stats.figure_mentions / table_mentions / equation_labels  恒 0
    error          None        ⇒ 引擎 `_classify_result` 判 **ok** ⇒ 步骤行画 ✅

⇒ 三个 0 与「这篇论文没有章节、没有图表、没有公式」**完全同形**，
  而真相是「没有正文可切」。**「没拿到」被渲染成了「没有」** ——
  本项目反复治的那一族，连着治在 skill 侧与模板侧两个地方。

# 三处修复点（判据逐条对应）

  ① `skills/research/paper_summarizer.py` 的返回值带 `body_available` + `evidence_scope`
     —— 以前这句话只写在 `METADATA["notes"]` 里，而模板喂给模型的**只有 result**。
  ② `paper_deep_read.yaml` 的 breakdown prompt 插值
     `${steps.extract.result.evidence_scope}`（真读那个字段，不是写死一句）
  ③ 同一段 prompt 里要求「无正文时必须明说无法判断」——
     只把边界告诉模型、不给处置办法，等于没告诉。

# 刻意**不做**的事（锁住，免得下一次好心办坏事）

extract 步**不加** `accept`。能表达的条件里没有「至少有 N 个正文章节」，
而 `section_count` 在本模板的默认路径上恒为 0 ⇒ 任何这类守卫
**永远红**（同 `method_contrast.metric_table` 那个被撤掉的草案）。
所以 `test_extract不许加会在默认路径上恒红的验收` 把它钉住，
`test_arxiv形态仍然判ok` 钉住「不要顺手给无正文挂 error 键」。

# 装置说明

端到端那两条用**真模板 + 真 `_resolve` + 真 `summarize_arxiv`**，
不是在测试里重写一遍拼接逻辑 —— 副本测不出「两边对但没连上」这种回归。

跑法（必须分进程，本项目有已知的 mock 泄漏）：
    python3 -m pytest workflows/tests/ -q
"""
from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path
from unittest import mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from skills.research import paper_summarizer as ps  # noqa: E402
from workflows.engine import _classify_result, _resolve  # noqa: E402

TEMPLATE = ROOT / "workflows" / "templates" / "paper_deep_read.yaml"

# 两条路径的**区分标记**。刻意做成模板 prompt 里不会原样出现的括号徽章：
# 这样「模板把这句话写死了」与「模板真的读到了字段」能被负控分开。
NO_BODY_BADGE = "【只有元数据，没有正文】"
HAS_BODY_BADGE = "【有正文】"

# arXiv Atom feed 的最小可用形态（字段与真 feed 对齐：title/summary/author/published）
FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v5</id>
    <published>2017-06-12T00:00:00Z</published>
    <title>Attention Is All You Need</title>
    <summary>The dominant sequence transduction models are based on complex
    recurrent or convolutional neural networks. We propose a new simple
    network architecture, the Transformer, based solely on attention
    mechanisms, dispensing with recurrence and convolutions entirely.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <link title="pdf" href="http://arxiv.org/pdf/1706.03762v5"/>
  </entry>
</feed>
""".encode("utf-8")

# 有真章节标题的文档形态（pdf / 纯文本路径）
DOC_WITH_BODY = """Retrieval Baselines that Actually Matter

Jane Doe

Abstract

We revisit retrieval baselines under a fixed candidate budget.

1 Introduction

Dense retrieval is widely adopted today.

2 Method

We use BM25 with a fixed number of candidates per query.

3 Experiments

Table 1 reports NDCG@10 on three datasets.

4 Conclusion

Tune the baseline first.
"""


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def arxiv_result():
    """真跑 summarize_arxiv（只把 urlopen 换掉），返回它真实的 result。"""
    with mock.patch.object(urllib.request, "urlopen",
                           return_value=_FakeResponse(FEED)):
        return ps.summarize_arxiv("1706.03762")


@pytest.fixture
def breakdown_prompt() -> str:
    """模板里 breakdown 那一步的 prompt 原文（没插值）。"""
    spec = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    step = next(s for s in spec["steps"] if s["id"] == "breakdown")
    return step["prompt"]


def _resolved_breakdown_prompt(extract_result: dict,
                               fulltext: dict | None = None) -> str:
    """走生产函数 `_resolve` 把模板 prompt 插值成真正送进 LLM 的那段文本。

    `fulltext=None` 模拟那一步被 skip（占位符原样留在 prompt 里），
    这正是降级路径 —— `on_error: skip` 之后 breakdown 仍会跑。
    """
    spec = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    step = next(s for s in spec["steps"] if s["id"] == "breakdown")
    ctx = {
        "focus": spec["params"]["focus"]["default"],
        "steps": {
            "extract": {"result": extract_result},
            "structured_review": {"result": {"valid": False, "review": None}},
            "fulltext": {"result": fulltext} if fulltext is not None else None,
        },
    }
    return _resolve(step["prompt"], ctx)


# ═══════════════ ① skill 侧：返回值自带证据边界 ═══════════════


class TestSkillStatesItsEvidenceBoundary:
    def test_arxiv路径必须说清没有正文(self, arxiv_result):
        assert arxiv_result["body_available"] is False
        assert NO_BODY_BADGE in arxiv_result["evidence_scope"]
        # 还要说清「0 是因为无正文可切」，不然模型照样会读成「论文没有图表」
        assert "无正文可切" in arxiv_result["evidence_scope"]

    def test_有正文的路径必须说有正文(self):
        r = ps.summarize_text(DOC_WITH_BODY)
        assert r["body_available"] is True
        assert HAS_BODY_BADGE in r["evidence_scope"]

    def test_两条路径的措辞不许是同一句(self, arxiv_result):
        """防复制粘贴退化：两边共用一句话 ⇒ 「有正文」也会被说成「没正文」。

        这条单独存在是因为它测的是**关系**（两者必须不同），
        上面两条各自都能被「两处都写同一句」同时满足。
        """
        with_body = ps.summarize_text(DOC_WITH_BODY)["evidence_scope"]
        assert arxiv_result["evidence_scope"] != with_body
        # 且互不串台
        assert HAS_BODY_BADGE not in arxiv_result["evidence_scope"]
        assert NO_BODY_BADGE not in with_body

    def test_arxiv形态仍然判ok(self, arxiv_result):
        """钉住一个**刻意的不修**：不给「无正文」挂 error 键。

        本模板的默认路径就是 arxiv_id ⇒ 挂了 error 会让每次跑都 ⚠️，
        用户从此学会忽略这个标记 —— 恒红的守卫比没有守卫更坏。
        边界由返回值里的 `evidence_scope` 表达，不由判级表达。
        """
        status, _ = _classify_result(arxiv_result)
        assert status == "ok", (
            "arXiv 路径的判级应当仍是 ok（无正文不是错误，是证据范围）。"
            "若要改成非 ok，必须同时回答：默认路径怎么不变成恒红。"
        )


# ═══════════════ ②③ 模板侧：prompt 真的读那个字段 ═══════════════


class TestTemplateSaysTheBoundaryOutLoud:
    def test_breakdown必须把证据边界插进prompt(self, breakdown_prompt):
        assert "${steps.extract.result.evidence_scope}" in breakdown_prompt, (
            "breakdown 必须插值 extract 的 evidence_scope —— "
            "写在模板注释里的边界，模型看不到"
        )

    def test_breakdown必须要求无正文时明说无法判断(self, breakdown_prompt):
        """只把边界告诉模型、不给处置办法，等于没告诉。"""
        assert "无法判断" in breakdown_prompt, (
            "必须要求模型在拿不到正文的位置明说「无法判断」"
        )


# ═══════════════ 端到端：skill 与模板真的接上了 ═══════════════


class TestBoundaryReachesTheModel:
    def test_arxiv形态的边界真的进了prompt(self, arxiv_result):
        """真 skill 输出 + 真模板 + 真 `_resolve`。

        各验各的会漏掉「两边都写对了但没连上」——
        那是这条链最可能的回归形态。

        ⚠ 这里**不能**只断言「徽章出现在 prompt 里」，那条没有判别力：
        `${steps.extract.result}` 会把整个 result 转储进 prompt，
        而 result 里本来就带 evidence_scope ⇒ 徽章出现 2 次
        （专门那一行 1 次 + dict 转储 1 次）。
        实测：把模板里那行删掉，徽章**仍然**在 prompt 里（只是只剩 1 次），
        而模型读到的是一堆 JSON 里的一个字段，不是「先读这一行」的提示。
        ⇒ 断言的是**位置**：徽章必须落在「证据边界」标题与「结构化摘要」之间。
        """
        text = _resolved_breakdown_prompt(arxiv_result)
        start = text.find("**证据边界")
        end = text.find("【结构化摘要")
        assert start != -1 and end != -1, "模板的「证据边界」/「结构化摘要」两段标题不在"
        at = text.find(NO_BODY_BADGE)
        assert at != -1, "徽章完全没进 prompt"
        assert start < at < end, (
            "徽章落在了「证据边界」那一段之外（位置 %d，区间 %d..%d）"
            % (at, start, end)
        )
        # 整段措辞都要在（模型要读到的是这句话，不是三个字）
        assert "未下载 PDF" in text[start:end]

    def test_有正文时prompt里不该出现那句话(self):
        """负控：证明模板**读字段**而不是把句子写死。

        若模板里硬编码了「本次只有元数据，没有正文」，
        那么即使真拿到了正文，prompt 也会骗模型说没有。
        """
        text = _resolved_breakdown_prompt(ps.summarize_text(DOC_WITH_BODY))
        start = text.find("**证据边界")
        end = text.find("【结构化摘要")
        assert start != -1 and end != -1
        at = text.find(HAS_BODY_BADGE)
        assert start < at < end, "有正文的徽章没落在「证据边界」那一段里"
        assert NO_BODY_BADGE not in text, (
            "模板把「没有正文」写死了 —— 拿到正文的那条路径会被反过来说没正文"
        )


# ═══════════════ ④ 真去拿正文（2026-10-04，用户拍板）═══════════════
#
# 上一笔只做到「如实说清没有正文」。用户拍板：现在就接 pdf_parser 拉全文。
# 下面三条守的是**这个决定本身**，不是实现细节：
#   · 链上必须有这一步（能力在仓里，链是断的）
#   · 页码必须有上限（引擎没有输入侧截断）
#   · prompt 必须以正文段为准（否则 extract 那句「没有正文」会反过来
#     覆盖掉已经拿到的全文 —— 这比不接更糟）


def _spec() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def _step(step_id: str) -> dict:
    return next(s for s in _spec()["steps"] if s["id"] == step_id)


class TestDeepReadActuallyFetchesTheBody:
    def test_链上必须有拉全文这一步(self):
        steps = {s["id"]: s for s in _spec()["steps"]}
        assert "fulltext" in steps, (
            "精读链没有拉全文这一步 ⇒ breakdown 拿到的仍然只有摘要"
        )
        ft = steps["fulltext"]
        assert ft.get("skill") == "pdf_parser", (
            "拉全文该用 pdf_parser（它已支持 source=url），实际接的是 %r"
            % ft.get("skill")
        )
        assert ft["params"]["source"] == "url"
        # 地址必须来自 extract 的 pdf_url，不是写死某篇论文
        assert "${steps.extract.result.pdf_url}" in str(ft["params"]["source_value"])

    def test_正文页码必须是写死的页码区间(self):
        """体积闸。引擎**只有输出侧**截断，没有输入侧截断。

        `workflows/tests/test_prompt_truncation.py` 那份只测 LLM 产出的
        max_tokens 截断，与「输入有多长」无关。
        真库 16 篇超过 MAX_FULLTEXT_CHARS(200000)，最长一篇 1,164,449 字符
        ⇒ pages 一旦放开成 "all"，整篇会原样灌进 prompt。

        ⚠ 这里查的是**字面量**，不是模板参数的默认值 —— 更强。
        模板参数会被路由层/model 直接改写
        （`tests/workflows/test_route_paper_reading.py` 证明声明了的键
        是能被模型填值的），所以「默认值安全」不等于「运行时安全」：
        模型只要填一个 all 就绕过去了。
        """
        pages = str(_step("fulltext")["params"]["pages"])
        assert "${" not in pages, (
            "pages 必须写死。做成模板参数 = 给了一个「被填成 all 就把 "
            "100 万字符灌进 prompt」的口子"
        )
        assert pages.lower() != "all", "pages 不能是 all（没有输入侧截断）"
        assert re.match(r"^\d+\s*-\s*\d+$", pages), (
            "pages 应为页码区间（如 1-10），收到 %r" % pages
        )

    def test_prompt必须以正文段为准(self, breakdown_prompt):
        """extract 的 evidence_scope 说的是**它自己那一步**。

        接了 fulltext 之后，prompt 里同时有两句关于「有没有正文」的话：
        extract 说「没有正文」，fulltext 段可能有全文。
        不说清「以哪句为准」，模型会拿前一句覆盖后一句 ——
        那就是「明明读到了正文，却按没有正文写」。

        ⚠ 2026-10-04 订正：原来钉的字面量是 `${steps.fulltext.result}`。
        插值点改成 `${steps.fulltext.result.body_text}` 之后，
        那个字符串**不再是**它的子串（后面多了 `.body_text`）⇒ 守卫红了。
        按**意图**重写，并且写得比原来**更强**：
        必须钉住插的是 `body_text` 这一支，而不是整个 result ——
        整个 result 里带着 `text`（含参考文献），回退过去等于把文献
        重新塞回证据里，那正是 2026-10-04 这一笔要治的缺陷。
        """
        assert "${steps.fulltext.result.body_text}" in breakdown_prompt, (
            "breakdown 必须插值 fulltext 的 body_text（已剔除参考文献的那一支）"
        )
        assert "${steps.fulltext.result.body_note}" in breakdown_prompt, (
            "必须把「剔掉了什么、剔在哪一页」一起送进 prompt —— "
            "只给正文不给边界，模型不知道少了东西"
        )
        assert "为准" in breakdown_prompt, (
            "prompt 必须说清两段证据以哪一段为准"
        )

    def test_prompt不许回退成插整个result(self, breakdown_prompt):
        """负控：整个 result 里有 `text`（含参考文献），插它就等于没切。"""
        import re

        whole = [m for m in re.findall(r"\$\{steps\.fulltext\.result\}", breakdown_prompt)]
        assert not whole, (
            "prompt 不许整段插值 ${steps.fulltext.result} —— "
            "那会把含参考文献的 text 原文重新送进证据：%d 处" % len(whole)
        )

    def test_正文真的进了prompt(self, arxiv_result):
        """端到端：真 extract（含 pdf_url）+ 真 fulltext result + 真 _resolve。

        ⚠ 2026-10-04 两次订正，都记下来：
        ① 夹具补上 `body_text` / `body_note` —— skill 契约长了两个字段，
           夹具是**过时的**，不是守卫本身有问题。
        ② 原来 `assert "text_only" in text` **是靠整个 dict 被转储进 prompt
           才成立的**（`text_source` 从没被模板显式插值过）。
           插值点改成 `body_text` 之后它真的红了 ——
           我第一版注释写「补上 body_text 后仍然成立」，那是**先断言后测量**，
           实测直接否掉了。
           ⇒ 没有删这条断言（删掉就是放松守卫），而是让 `text_source`
             **以更好的方式**继续成立：模板显式插它，并说清
             `text+ocr` 意味着数字可能有识别错误 ——
             这本来就该告诉模型（它正在被要求判断「表格里的具体数字」）。
        """
        ft_result = {
            "text": "\n--- Page 1 ---\n3. Experiments\nTable 1: NDCG@10\n"
                    "BM25 41.2 / DPR 43.9\n4. Ablations\nCandidate size matters.",
            "body_text": "\n--- Page 1 ---\n3. Experiments\nTable 1: NDCG@10\n"
                         "BM25 41.2 / DPR 43.9\n4. Ablations\nCandidate size matters.",
            "body_note": "第 1 页起是参考文献（共 0 字符），已从下面的正文证据里剔除。",
            "text_source": "text_only",
            "char_count": 118,
            "body_char_count": 118,
            "references_from_page": 1,
            "pages_total": 2,
        }
        text = _resolved_breakdown_prompt(arxiv_result, fulltext=ft_result)
        assert "NDCG@10" in text, "正文内容没进 prompt"
        # ⚠ 这条**不够**：`text_only` 也出现在模板那句括号解释里
        #   （「`text_only` = PDF 原生文本层…」），所以它**不证明**被插值了。
        #   变异台实测：删掉 `正文来源：${…text_source}` 整行，它照样绿。
        #   真正能判别的断言在下面那条 test_里。
        assert "text_only" in text
        # 且 extract 那句「没有正文」仍在（它对 extract 自己是准确的）
        assert NO_BODY_BADGE in text
        # 边界那句也要真的进 prompt（不是模板里写了但没解析出来）
        assert "已从下面的正文证据里剔除" in text, (
            "body_note 没进 prompt ⇒ 模型不知道正文少了参考文献那一段：%s"
            % text[:400]
        )

    def test_正文来源必须真的插值且说清OCR风险(self, arxiv_result):
        """`text_source` 必须**真的被插值**，不是靠模板里的括号解释撑住的。

        ⚠ 原先只有 `assert "text_only" in text`，而 `text_only` 这个字面量
        同时出现在模板的解释性文案里 ⇒ 那条断言删掉插值也照样成立
        （实测：删掉 `正文来源：` 整行，变异台给 GREEN）。
        这就是「端到端断言『X 出现在最终文本里』之前必须先问
        『X 是不是还在别处出现』」那条规矩的又一个实例。
        """
        ft_result = {
            "text": "\n--- Page 1 ---\n3. Experiments\nTable 1: NDCG@10\n",
            "body_text": "\n--- Page 1 ---\n3. Experiments\nTable 1: NDCG@10\n",
            "body_note": "没有识别到独立的参考文献小节，下面的证据包含解析到的全部内容。",
            "text_source": "text_only",
            "references_from_page": None,
        }
        text = _resolved_breakdown_prompt(arxiv_result, fulltext=ft_result)
        assert "正文来源：text_only" in text, (
            "text_source 没被插值（或标签变了）—— 模型看不到这页文本是原生还是 OCR：%s"
            % text[:400]
        )
        # 且必须说清 `text+ocr` 意味着数字可能被 OCR 认错。
        # 模型正在被要求判断「表格里的具体数字」，这一句不给就是在骗它。
        assert "text+ocr" in text and "识别错误" in text, (
            "必须说清 text+ocr 时数字与表格可能有识别错误：%s" % text[:400]
        )


# ═══════════════ 锁住刻意的不修 ═══════════════


def test_extract不许加会在默认路径上恒红的验收():
    spec = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    step = next(s for s in spec["steps"] if s["id"] == "extract")
    accept = step.get("accept") or {}
    blob = yaml.safe_dump(accept, allow_unicode=True) if accept else ""
    for banned in ("section_count", "sections"):
        assert banned not in blob, (
            "extract 的 section_count 在 arxiv_id 路径上恒为 0，"
            "拿它当验收条件 = 默认路径永远红"
        )
