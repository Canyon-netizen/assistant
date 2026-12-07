"""CCF A 类判定 —— 判据。

## 语料从哪来

`.cache/ccf/venue_samples.json`：2026-10-06 从三个源各抓数百条**真实**
venue 字符串（arXiv 的 comment/journal_ref、Crossref 的 container-title、
OpenAlex 的 source display_name）。本文件里的每条正例负例都是那份采样里
**逐字抄下来**的，不是编的 —— 编出来的语料只会验证「我以为长什么样」。

## 这组判据真正在防什么

不是「能不能认出 CVPR」，而是三件具体的事：

1. **半份名单比没有更糟** —— 名单必须来自官方 PDF 且带完整性自证；
   实测解析器曾经把**人机交互与普适计算整个方向**（CSCW/CHI/UbiComp/UIST）
   截断掉，而自证一条没报。这里钉住每个方向都有代表。
2. **别给 B 类挂 A 类标签** —— 语料里全是「长得极像 A」的陷阱：
   ICCVW（ICCV 的 workshop）、Findings of ACL（不含 NAACL 也撞 ACL 别名）、
   IJCAI（第七版已降级，全称却完整包含期刊 AI 的别名）、
   ICME（撞 ACMMM 的 Multimedia）、ECIR（撞 SIGIR 的 Information Retrieval）。
3. **自由散文里的缩写不是 venue** —— arXiv comment 里真实出现过
   「**TIT** is the first pure Transformer-based backbone…」。

## 变异台

`.cache/ccf/mutate_ccf.py`：注入 6 个变异，逐个验本文件会变红。
"""
from __future__ import annotations

import re

import pytest

from core import ccf_venues as M
from core.ccf_data import CCF_A_CONF, CCF_A_JOURNAL, CCF_EDITION

# ══════════════════════════════════════════════════════════════════════
# 真实语料（逐字取自 .cache/ccf/venue_samples.json）
# ══════════════════════════════════════════════════════════════════════

# (原文, 期望命中的简称或 None)
# 来源列说明这条是哪个源真实产出过的。
POSITIVE = [
    # ── OpenAlex 的 source display_name（最干净的一批）───────────────
    ("IEEE/CVF Conference on Computer Vision and Pattern Recognition (CVPR)", "CVPR"),
    ("IEEE/CVF International Conference on Computer Vision (ICCV)", "ICCV"),
    ("International ACM SIGIR Conference on Research and Development in Information Retrieval (SIGIR)", "SIGIR"),
    # 真实来源用 `&`，CCF 全称里写的是 `and` —— 不做展开就对不上
    ("ACM SIGKDD International Conference on Knowledge Discovery & Data Mining (KDD)", "SIGKDD"),
    ("Proceedings of the AAAI Conference on Artificial Intelligence", "AAAI"),
    ("Annual Meeting of the Association for Computational Linguistics (ACL)", "ACL"),
    ("ACM International Conference on Architectural Support for Programming Languages and Operating Systems (ASPLOS)", "ASPLOS"),
    ("ACM International Conference on Multimedia (ACM MM)", "ACMMM"),
    ("ACM Transactions on Information Systems", "TOIS"),
    ("ACM Transactions on Computer Systems", "TOCS"),
    ("IEEE Transactions on Pattern Analysis and Machine Intelligence", "TPAMI"),
    ("IEEE Transactions on Image Processing", "TIP"),
    ("International Journal of Computer Vision", "IJCV"),
    # ── arXiv 的 comment / journal_ref（自由散文，最难）────────────
    ("Advances in Neural Information Processing Systems 27, pages 3320-3328. Dec. 2014", "NeurIPS"),
    ("Advances in Neural Information Processing Systems 33, 2087-2097 (2020)", "NeurIPS"),
    ("NeurIPS 2024", "NeurIPS"),
    ("Proceedings of the 37th International Conference on Machine Learning, PMLR 119:104-114, 2020", "ICML"),
    ("The Twelfth International Conference on Learning Representations (ICLR 2024)", "ICLR"),
    ("Journal of Machine Learning Research 22(77) (2021) 1-14;", "JMLR"),
    # ── 下面三条是「包装前缀」型：匹配器第一版就是在这上面判红的 ────
    ("Proceedings of the 41st International Conference on Machine Learning", "ICML"),
    ("2023 IEEE Symposium on Foundations of Computer Science", "FOCS"),
    ("International Conference on Learning Representations (ICLR 2025)", "ICLR"),
]

NEGATIVE = [
    # ── workshop：CCF 目录明写不计入 ───────────────────────────────
    ("IEEE/CVF International Conference on Computer Vision Workshops (ICCVW)", "ICCVW 是 ICCV 的 workshop"),
    ("CVPR Workshop on Computer Vision for Augmented and Virtual Reality, Long Beach, CA, 2019", "CVPR 的 workshop"),
    ("NeurIPS Workshop on Socially Responsible Language Modelling Research 2024", "NeurIPS 的 workshop"),
    ("ICLR 2024 Workshop on Large Language Model (LLM) Agents, 2024", "ICLR 的 workshop"),
    ("AAAI 2026 Workshop on New Frontiers in Information Retrieval", "两重陷阱：workshop + 撞 SIGIR 别名"),
    ("1st Workshop on Goal Specifications for Reinforcement Learning, ICML 2018, Stockholm, Sweden, 2018", "ICML 的 workshop"),
    ("Proceedings of the 2025 ACM CHI Workshop on Human-AI Interaction for Augmented Reasoning", "CHI 的 workshop"),
    ("Proceedings of BigScience Episode #5 -- Workshop on Challenges & Perspectives in Creating Large Language Models, pages 84-94, Association for Computational Linguistics", "ACL 名下 workshop"),
    # ── 真·不是 A 类，但字符串里完整含 A 类全称 ────────────────────
    ("Findings of the Association for Computational Linguistics: NAACL", "短文集 + B 类；不含 NAACL 也照样撞 ACL 别名"),
    ("The 2023 Conference on Empirical Methods in Natural Language Processing", "EMNLP 是 B 类"),
    ("International Joint Conference on Artificial Intelligence", "第七版已降到 B 类；全称含期刊 AI 的别名"),
    ("ACM International Conference on Web Search and Data Mining (WSDM)", "WSDM 是 B 类"),
    # ── 撞泛用词的 ────────────────────────────────────────────────
    ("2023 IEEE International Conference on Multimedia and Expo (ICME), Brisbane, Australia, 2023, pp. 510-515", "撞 ACMMM 的 Multimedia"),
    ("Advances in Information Retrieval, ECIR 2026. Lecture Notes in Computer Science, vol. 16485, pp. 458-473. Springer, Cham (2026)", "撞 SIGIR 的 Information Retrieval"),
    # ── 长得像但确实不是 ──────────────────────────────────────────
    ("ICONIP 2020: Neural Information Processing", "与 NeurIPS 只差一个 Systems，不能算"),
    ("2020 International Joint Conference on Neural Networks (IJCNN), Glasgow, United Kingdom, 2020, pp. 1-8", "IJCNN 不是 A"),
    ("2019 International Conference on Artificial Neural Networks (ICANN)", "ICANN 不是 A"),
    ("IEEE Transactions on Neural Networks and Learning Systems", "TNNLS 是 B 类期刊"),
    ("Proceedings of the 2023 IEEE International Symposium on Mixed and Augmented Reality (ISMAR), pp. 1201-1210", "ISMAR 不是 A"),
    ("2022 International Joint Conference on Neural Networks (IJCNN)", "同上"),
    ("Journal of Network and Computer Applications, Volume 236, April 2025, 104116", "无"),
    ("Journal of Signal Processing Systems, (2016), 1-10", "无"),
    ("Foundations and Trends in Machine Learning: Vol. 18, No. 2-3, pp 224-384 (2025)", "与 FOCS 的 Foundations of Computer Science 只差两个词"),
    ("Reinforcement Learning Journal, 2024, Volume 3, pages 1427-1440", "无"),
    ("Expert Systems with Applications, 174 (2021), Elsevier", "无"),
    ("Communications Physics 9, 44 (2026)", "无"),
    ("Transformer and Inductor Design Handbook", "Crossref 大量书名，无"),
    ("Journal for Language Technology and Computational Linguistics, 37, 1-13 (2024)", "无"),
    ("IEEE Transactions on Audio, Speech and Language Processing (2025)", "无"),
    ("ACM Symposium on Access Control Models and Technologies (SACMAT)", "撞不开任何 A 类安全会议"),
    ("Proceedings of the 2024 Joint International Conference on Computational Linguistics, Language Resources and Evaluation (LREC-COLING 2024)", "LREC/COLING 是 B 类"),
]

# 短键地雷：两三个字符的键在正常句子里到处都是
SHORT_KEY_TRAPS = [
    ("Science", "SC（Science China）是 A 类期刊，但 'Science' 里就藏着 SC"),
    ("AI", "AI 期刊的简称就是 'AI'，两字符，不能按子串撞"),
    ("arXiv (Cornell University)", "源名，不是期刊"),
    ("Lecture notes in computer science", "书系，不是会议"),
    ("Springer eBooks", "出版社，不是期刊"),
    ("Microsoft Research Technical Report", "MICRO 会议是 A 类，但 MICRO 会藏在 Microsoft 里"),
    ("Journal of Computer Science and Technology", "Science 结尾，会被 FOCS 的碎片 token 撞上"),
]


@pytest.mark.parametrize("text,expect", POSITIVE, ids=lambda x: x[:48])
def test_真实来源文本能认出_a_类(text, expect):
    hit = M.match_ccf_a(text)
    assert hit is not None, f"没认出 {expect!r}：{text!r}"
    assert hit["venue"] == expect, (
        f"认错了：期望 {expect!r}，实际 {hit['venue']!r}（命中 {hit['matched_on']!r}）")


@pytest.mark.parametrize("text,why", NEGATIVE, ids=lambda x: x[:48])
def test_不是_a_类的不得被挂标签(text, why):
    hit = M.match_ccf_a(text)
    assert hit is None, f"误判成 {hit!r} —— {why}：{text!r}"


@pytest.mark.parametrize("text,why", SHORT_KEY_TRAPS, ids=lambda x: x[:48])
def test_短键不得在正常句子里撞车(text, why):
    hit = M.match_ccf_a(text)
    assert hit is None, f"误判成 {hit!r} —— {why}"


def test_自由散文里的缩写不算_venue():
    """真实 arXiv comment：「TIT is the first pure Transformer-based backbone…」

    TIT 是 CCF A 类期刊，但这里它是句子里一个普通缩写，不挨着年份、
    不在括号里、也不是整段 ⇒ 不能据此打「TIT 是本刊」的标签。
    """
    text = ("As far as we know, TIT is the first pure Transformer-based "
            "backbone for deep online and offline RL, and it also …")
    assert M.match_ccf_a(text) is None


def test_缩写紧挨年份时才算_venue():
    """同一个缩写，挨着年份就算 —— 上一条的正控。"""
    hit = M.match_ccf_a("TIT 2024")
    assert hit and hit["venue"] == "TIT"


# ── 合成用例（不是真实语料）──────────────────────────────────────────
# 下面两条测的是**规则本身**而不是数据特性，真实语料里挑不出能区分的
# 输入，所以明确构造并注明，免得后人以为这也是实测样本。


def test_和号写法_不带缩写时也要认出_kdd():
    """真实来源里 `&` 写法确实存在（OpenAlex/Crossref 都会这么给）。

    ⚠ 这里**刻意不带 "(KDD)"**：括号里的缩写能单独命中，会把这条判据
    变成同义反复 —— 删掉 `&`→`and` 展开它照样绿（实测踩过）。
    """
    text = "ACM SIGKDD Conference on Knowledge Discovery & Data Mining"
    hit = M.match_ccf_a(text)
    assert hit and hit["venue"] == "SIGKDD", hit


def test_多个_a_类会议同时出现时取最长的那个():
    """`first ≠ longest` 且**指向不同会议**时，才算真的在测「取最长」。

    真实语料里 first 与 longest 确实有 20 处不同，但那些情形两者指向
    **同一场会**（换写法不改结论），拿它们当判据等于没测。
    """
    text = ("Symposium on Security and Privacy; Conference on Computer Vision "
            "and Pattern Recognition")
    hit = M.match_ccf_a(text)
    assert hit and hit["venue"] == "CVPR", hit


# ══════════════════════════════════════════════════════════════════════
# 名单本身（半份名单比没有更糟）
# ══════════════════════════════════════════════════════════════════════


def test_名单版本是第七版():
    assert "第七版" in CCF_EDITION, CCF_EDITION


def test_每个方向都有代表_否则自证抓不住整类丢失():
    """实测解析器曾把人机交互整个方向截断掉，而当时自证一条没报。

    这里把「每个 CCF 分类至少有一个 A 类条目在场」钉住。
    """
    from scripts.release.gen_ccf_venues import MUST_INCLUDE_PER_CATEGORY
    got = {e["abbr"] for e in CCF_A_CONF} | {e["abbr"] for e in CCF_A_JOURNAL}
    missing = {cat: a for cat, a in MUST_INCLUDE_PER_CATEGORY.items() if a not in got}
    assert not missing, f"这些方向在名单里一个代表都没有：{missing}"


def test_人机交互那四个必须在场():
    """它们曾经整体消失，且消失时自证是绿的。"""
    got = {e["abbr"] for e in CCF_A_CONF}
    for a in ("CSCW", "CHI", "UbiComp", "UIST"):
        assert a in got, f"{a} 不在 A 类会议名单里（人机交互与普适计算整类疑似丢失）"


def test_第七版的两处变动已生效():
    """网上中文资料（2022 版）在这两条上都与现行版相反。"""
    got = {e["abbr"] for e in CCF_A_CONF} | {e["abbr"] for e in CCF_A_JOURNAL}
    assert "ICLR" in got, "ICLR 已在第七版进入 A 类"
    assert "IJCAI" not in got, "IJCAI 已在第七版降出 A 类"


def test_自证能识破缺条目的假名单():
    """MUST_INCLUDE 是负向清单 —— 它的能力要用「真的缺一条」来验。

    只断言「名单里都有 MUST_INCLUDE 的条目」是同义反复，永远为真。
    """
    from scripts.release.release import gen_ccf_venues as G
    text = _ccf_text()
    # 掐掉人机交互那个方向（CHI 那一节整节删掉）
    crippled = re.sub(r"（人机交互与普适计算）\s*一、A 类.*?"
                      r"(?=（交叉/综合/新兴）)", "", text, flags=re.S)
    assert crippled != text, "构造失败：没掐掉任何内容"
    with pytest.raises(SystemExit) as e:
        G.parse(crippled)
    assert "人机交互" in str(e.value), str(e.value)


def _ccf_text() -> str:
    from pathlib import Path
    p = Path(__file__).resolve().parents[3] / ".cache/ccf/ccf7.txt"
    if not p.exists():
        pytest.skip("官方 PDF 文本不在 .cache/ccf/ccf7.txt，跳过解析器级判据")
    return p.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
# annotate / 过滤
# ══════════════════════════════════════════════════════════════════════


def test_annotate_按字段可信度取第一个命中的():
    rows = M.annotate([
        {"source": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
         "comment": "NeurIPS 2024"},
    ])
    # source（出版方登记）优先于 comment（作者自述）
    assert rows[0]["ccf"]["venue"] == "TPAMI"
    assert rows[0]["ccf"]["from_field"] == "source"
    assert rows[0]["ccf"]["confidence"] == "记录在案"


def test_annotate_comment_命中要说清是作者自述():
    rows = M.annotate([{"source": "arXiv", "comment": "NeurIPS 2024"}])
    assert rows[0]["ccf"]["venue"] == "NeurIPS"
    assert rows[0]["ccf"]["from_field"] == "comment"
    # 预印本只是「作者自述已录用」，不是「已见刊」—— 界面措辞要分开
    assert rows[0]["ccf"]["confidence"] == "作者自述"


def test_annotate_认不出时给_none_不猜():
    rows = M.annotate([{"source": "Expert Systems with Applications"}])
    assert rows[0]["ccf"] is None


def test_标题不进判定_避免把提及当发表():
    """"我们复现了 CVPR 2023 的方法" 里出现会议名 ≠ 发表于它。"""
    rows = M.annotate([{"title": "Revisiting CVPR 2023: a reanalysis"}])
    assert rows[0]["ccf"] is None


def test_ccf_a_only_必须报出丢了几条():
    rows = M.annotate([
        {"source": "IEEE Transactions on Pattern Analysis and Machine Intelligence"},
        {"source": "Expert Systems with Applications"},
        {"source": "arXiv (Cornell University)"},
        {"source": "ACM Transactions on Information Systems"},
    ])
    kept, dropped = M.ccf_a_only(rows)
    assert len(kept) == 2
    # 「10 条里只剩 2 条」不说出去，用户会以为搜索只找到 2 篇
    assert dropped == 2


def test_过滤不改原列表():
    rows = [{"source": "Nature"}]
    kept, dropped = M.ccf_a_only(rows)
    assert kept == [] and dropped == 1
    assert rows == [{"source": "Nature"}], "过滤不该就地改调用方的列表"


def test_空输入不炸():
    assert M.match_ccf_a("") is None
    assert M.match_ccf_a(None) is None
    assert M.annotate([]) == []
    assert M.ccf_a_only([]) == ([], 0)


def test_describe_说得清版本():
    d = M.describe()
    assert "会议" in d and "期刊" in d and "第七版" in d


# ══════════════════════════════════════════════════════════════════════
# 接线
#
# ⚠ 为什么要单独一节：上面测的全是纯函数，**闸门恒放行时它们照样全绿**
#   （2026-10-06 在中文源那批判据上踩过同一次）。所以下面每个用例都
#   真的穿过 provider / run() / search_web / 端点，只验纯函数的等于没验。
# ══════════════════════════════════════════════════════════════════════


class Test接线:
    def test_parse_entry_取出_comment_与_journal_ref(self):
        """`_parse_entry` 是 venue 信号的第一道闸门，它原本**一条判据都没有**。

        ⚠ 上面 Test接线 的第一个用例 monkeypatch 掉了 `arxiv_search.run`，
          于是压根走不到解析器 —— 实测「arXiv 不再透出 comment」这个变异
          因此判红失败。判据要能红，就得真的过一遍解析器。

        语料是 2026-10-06 从 arXiv API 真实取回的条目（namespace 与元素名
        逐字照抄，只有正文换成最短形式）。
        """
        import xml.etree.ElementTree as ET
        from skills.research.arxiv_search import NS, _parse_entry
        feed = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1909.07807v3</id>
    <title>Comment on &quot;Ground state of a bosonic massive charged particle&quot;</title>
    <summary>We improve the presentation.</summary>
    <author><name>A. Author</name></author>
    <published>2019-09-17T00:00:00Z</published>
    <link href="https://arxiv.org/pdf/1909.07807v3" title="pdf" type="application/pdf"/>
    <category term="hep-th" scheme="http://arxiv.org/schemas/atom"/>
    <arxiv:comment>This is a comment on article arXiv:1807.02838 [hep-th];
 overall presentation improved, accepted for publication in EPJ Plus</arxiv:comment>
    <arxiv:journal_ref>Eur. Phys. J. Plus (2020) 135 (02):174</arxiv:journal_ref>
  </entry>
</feed>"""
        root = ET.fromstring(feed)
        # 传的是 <entry>，不是 <feed> 根 —— _parse_entry 要的是 entry 元素
        p = _parse_entry(root.find('atom:entry', NS))
        assert "accepted for publication in EPJ Plus" in p["comment"]
        assert p["journal_ref"] == "Eur. Phys. J. Plus (2020) 135 (02):174"

    def test_parse_entry_缺这两个字段时给空串而非_报错(self):
        """arXiv 上约 10% 的条目没有 comment —— 不能因此整条解析失败。"""
        import xml.etree.ElementTree as ET
        from skills.research.arxiv_search import NS, _parse_entry
        feed = """<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2601.00001v1</id>
    <title>No comment here</title><summary>s</summary>
    <author><name>A</name></author><published>2026-01-01T00:00:00Z</published>
  </entry></feed>"""
        root = ET.fromstring(feed)
        # 传的是 <entry>，不是 <feed> 根 —— _parse_entry 要的是 entry 元素
        p = _parse_entry(root.find('atom:entry', NS))
        assert p["comment"] == "" and p["journal_ref"] == ""

    def test_parse_entry_不产出_venue_键(self):
        """`venue` 会让 paper_to_bibtex 改判 entry_type（misc→article）。

        实测这里若顺手塞了 venue，既有 bibtex 输出就变了 —— 一个
        「CCF 徽章」的改动不该顺带改掉别的语义。
        """
        import xml.etree.ElementTree as ET
        from skills.research.arxiv_search import NS, _parse_entry, paper_to_bibtex
        feed = """<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry><id>http://arxiv.org/abs/2601.00002v1</id><title>T</title>
  <summary>s</summary><author><name>A</name></author>
  <published>2026-01-01T00:00:00Z</published>
  <arxiv:comment>NeurIPS 2024</arxiv:comment></entry></feed>"""
        root = ET.fromstring(feed)
        # 传的是 <entry>，不是 <feed> 根 —— _parse_entry 要的是 entry 元素
        p = _parse_entry(root.find('atom:entry', NS))
        assert "venue" not in p
        assert paper_to_bibtex(p).startswith("@misc")

    def test_arxiv_provider_把_comment_透出来(self, monkeypatch):
        """默认源就是 arxiv。它不带 comment ⇒ 整个功能对默认用户恒为空。"""
        from skills.network import web_search as W

        def fake_run(query, max_results, **kw):
            # title/abstract 必须带上 query 的词元 —— `_arxiv` 里有
            # 相关性闸门，否则这里会在进 CCF 逻辑之前就 raise。
            return [{"title": "On transformer models",
                     "arxiv_id": "2601.00001",
                     "arxiv_url": "https://arxiv.org/abs/2601.00001",
                     "abstract": "we study transformer models",
                     "comment": "NeurIPS 2024", "journal_ref": ""}]

        import skills.research.arxiv_search as ar
        monkeypatch.setattr(ar, "run", fake_run)
        rows = W._arxiv("transformer", 5)
        assert rows[0]["comment"] == "NeurIPS 2024"
        # 透出来还不够，必须被打上徽章
        rows = M.annotate(rows)
        assert rows[0]["ccf"]["venue"] == "NeurIPS"
        assert rows[0]["ccf"]["from_field"] == "comment"

    def test_run_关掉过滤时也照常打徽章(self, monkeypatch):
        from skills.network import web_search as W

        def fake(query, max_results, **kw):
            return [{"title": "T", "url": "https://arxiv.org/abs/2601.00002",
                     "snippet": "", "source": "arXiv",
                     "comment": "ICCV 2025", "journal_ref": ""}]

        monkeypatch.setitem(W.PROVIDERS, "arxiv", fake)
        out = W.run(W.WebSearchInput(query="x", provider="arxiv"))
        assert out.ok and out.results
        assert out.results[0]["ccf"]["venue"] == "ICCV"
        assert out.ccf_filtered_out == 0

    def test_run_打开过滤时只留_a_类并报出丢了多少(self, monkeypatch):
        from skills.network import web_search as W

        def fake(query, max_results, **kw):
            return [
                {"title": "A", "url": "https://arxiv.org/abs/1", "snippet": "",
                 "source": "arXiv", "comment": "CVPR 2024", "journal_ref": ""},
                {"title": "B", "url": "https://arxiv.org/abs/2", "snippet": "",
                 "source": "arXiv", "comment": "some tech report",
                 "journal_ref": ""},
                {"title": "C", "url": "https://arxiv.org/abs/3", "snippet": "",
                 "source": "arXiv", "comment": "", "journal_ref": ""},
            ]

        monkeypatch.setitem(W.PROVIDERS, "arxiv", fake)
        out = W.run(W.WebSearchInput(query="x", provider="arxiv", ccf_only=True))
        assert out.ok
        assert [r["title"] for r in out.results] == ["A"]
        # 丢了 2 条不说出去 → 用户以为只搜到 1 篇
        assert out.ccf_filtered_out == 2
        # note 说清依据；条数由 ccf_filtered_out 单独承载（前端拼成一行）
        assert "作者自述" in out.ccf_note
        assert "不是正式见刊记录" in out.ccf_note

    def test_全被过滤掉时不能报成没搜到结果(self, monkeypatch):
        """源明明返回了 3 条，是本功能的闸门挡掉的。

        说成「没有匹配到结果」会把排查方向整个带偏（去查网络 / API key）。
        """
        from skills.network import web_search as W

        def fake(query, max_results, **kw):
            return [{"title": f"x{i}", "url": f"https://arxiv.org/abs/{i}",
                     "snippet": "", "source": "arXiv", "comment": "tech report",
                     "journal_ref": ""} for i in range(3)]

        monkeypatch.setitem(W.PROVIDERS, "arxiv", fake)
        out = W.run(W.WebSearchInput(query="x", provider="arxiv", ccf_only=True))
        assert not out.ok
        assert "没有一条能确认是 CCF A 类" in out.error
        assert "没有匹配到结果" not in out.error
        assert out.ccf_filtered_out == 3

    def test_search_web_把_ccf_only_传给_skill(self, monkeypatch):
        from app.backend import chat as C

        seen = {}

        def fake_run(inp):
            seen["ccf_only"] = inp.ccf_only
            seen["provider"] = inp.provider
            return W_ok()

        import skills.network.web_search as W
        monkeypatch.setattr(W, "run", fake_run)
        C.search_web("x", provider="arxiv", ccf_only=True)
        assert seen["ccf_only"] is True
        C.search_web("x", provider="arxiv", ccf_only=False)
        assert seen["ccf_only"] is False

    def test_search_web_把徽章与过滤数原样带出来(self, monkeypatch):
        from app.backend import chat as C
        import skills.network.web_search as W
        monkeypatch.setattr(W, "run", lambda inp: W_ok(ccf={"venue": "CVPR",
                                                           "kind": "会议",
                                                           "from_field": "source",
                                                           "confidence": "记录在案"},
                                                      dropped=4))
        p = C.search_web("x", provider="arxiv")
        assert p["results"][0]["ccf"]["venue"] == "CVPR"
        assert p["ccf_filtered_out"] == 4
        assert p["ccf_note"]

    def test_api_search_端点只认真布尔(self, monkeypatch):
        """字符串 "false" 在 Python 里是 truthy ⇒ 会把「关」当成「开」。

        ⚠ 早先这里写的是 `assert got != "missing" or status == "error"` ——
          那近乎同义反复：两个分支几乎必有一个成立，判据永远绿。
          真断言只能落在**下游收到什么**，也就是 skill 收到的 ccf_only。
        """
        import skills.network.web_search as W
        from fastapi.testclient import TestClient
        from app.backend.server import create_app
        seen = []

        def fake_run(inp):
            seen.append(inp.ccf_only)
            return W_ok()

        monkeypatch.setattr(W, "run", fake_run)
        client = TestClient(create_app())
        client.post("/api/search", json={"query": "x", "ccf_only": True})
        client.post("/api/search", json={"query": "x", "ccf_only": False})
        client.post("/api/search", json={"query": "x", "ccf_only": "false"})
        client.post("/api/search", json={"query": "x", "ccf_only": "true"})
        client.post("/api/search", json={"query": "x", "ccf_only": 1})
        client.post("/api/search", json={"query": "x"})
        assert seen == [True, False, False, False, False, False], seen

    def test_api_search_端点确实把开关接进去了(self, monkeypatch):
        from fastapi.testclient import TestClient
        from app.backend.server import create_app
        import skills.network.web_search as W
        seen = {}

        def fake_run(inp):
            seen["ccf_only"] = inp.ccf_only
            return W_ok()

        monkeypatch.setattr(W, "run", fake_run)
        client = TestClient(create_app())
        client.post("/api/search", json={"query": "x", "ccf_only": True})
        assert seen["ccf_only"] is True


def W_ok(ccf=None, dropped=0, note="CCF 判定依据：x"):
    from skills.network.web_search import WebSearchOutput
    return WebSearchOutput(
        results=[{"title": "T", "url": "https://arxiv.org/abs/2601.1",
                  "snippet": "s", "source": "arXiv", "ccf": ccf}],
        provider_used="arxiv", total_ms=12, ok=True, error="",
        ccf_filtered_out=dropped, ccf_note=note)