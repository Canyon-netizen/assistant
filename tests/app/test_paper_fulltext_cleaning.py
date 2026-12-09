"""全文「读时清洗」的判据 —— `core/papertext` + `get_fulltext` 接线。

# 这批判据在钉什么（2026-10-06）

界面上「整篇」视图第一屏是转换器那五行水印，正文被切成 `ex-` / `isting`：

    Title: iARCS: Iterative Agentic RL for Controllable 3D Scene Generation
    URL Source: https://arxiv.org/pdf/2608.06161v1
    Published Time: 2026-08-06T15:30:21Z
    Number of Pages: 15
    Markdown Content:
    Synthetic 3D scene generation is increasingly used as a
    data source for computer vision and embodied AI, but ex-
    isting generators often optimize perceptual realism with-

根因不在渲染：`app/backend/library.py` 那条路是 `Path(p).read_text()`
**逐字返回**。`Markdown Content:` 这个分界线代码里早就认得
（`_txt_is_stub()` 用它数字符判残骸），只是从来没被用来切正文。

## 判据的形状：全部用**真文件的真实片段**做夹具

不是「构造一段看起来像的文本」，而是照抄 `2608.06161v1.txt` /
`2305.16291v1.txt` / bioRxiv 那篇的实际行。理由：本模块第一版就是靠
**看起来合理**的规则写出来的，三处当场塌在真数据上 ——
① 按行宽判续行（同篇行宽 55→106 不是常数、且是钟形分布）；
② 拿「行宽直方图有没有峰」当「这篇是不是硬换行」的闸门
   （markdown 中位 0.041 vs 非 markdown 0.046，**不可分**，
   按 0.15 卡 ⇒ 836 篇里 778 篇不清洗）；
③ 题录被并成一团（标题 76 字符 > 版心 59，被当成「满宽续行」）。

## 「不许丢内容」是这批判据里最强的一条

字符级比对（`collections.Counter`），只有**断词还原吃掉的连字符**
是预期内的差异。清洗只许让东西更好读，不许让它变少。
"""

from __future__ import annotations

import collections
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import papertext  # noqa: E402


def _body(r):
    if hasattr(r, "body"):
        return json.loads(bytes(r.body).decode())
    return r


# ── 夹具：真文件片段（逐行照抄，勿「简化」）─────────────────────────────

#: 转换器头部，五行一行不少 —— 少一行这条判据就测不到「整块被剥掉」
WATERMARK = (
    "Title: iARCS: Iterative Agentic RL for Controllable 3D Scene Generation\n"
    "\n"
    "URL Source: https://arxiv.org/pdf/2608.06161v1\n"
    "\n"
    "Published Time: 2026-08-06T15:30:21Z\n"
    "\n"
    "Number of Pages: 15\n"
    "\n"
    "Markdown Content:\n"
)

#: 硬换行正文。三个真实难点都在里面：
#: ① 题录（标题 76 字符 / 5 个作者 / 3 个机构）**每行都自成一格**，不是段落
#: ② 段落之间**没有空行**（1243 行只有 31 个空行）
#: ③ 图题跨 3 行、只有首行带 `Figure` 前缀
WRAPPED = """iARCS: Iterative Agentic RL for Controllable 3D Scene Generation
Saugat Adhikari1*
Ashok Prasad Neupane1*
Pramish Paudel3
Ajad Chhatkuli2,3
Danda Pani Paudel2,3
1Pulchowk Campus, IOE, Tribhuvan University, Lalitpur, Nepal
2NAAMII, Kathmandu, Nepal
3INSAIT, Sofia University “St. Kliment Ohridski”, Bulgaria
*Equal contribution
Figure 1. Qualitative results of iARCS under different reward-function
specifications. Across tasks, the generated scenes follow the
intended reward-driven constraints while preserving scene quality.
Abstract
Synthetic 3D scene generation is increasingly used as a
data source for computer vision and embodied AI, but ex-
isting generators often optimize perceptual realism with-
out reliably satisfying task-critical functional constraints.
1. Introduction
Synthetic 3D indoor scene generation is increasingly im-
portant, where large-scale and diverse training data are
essential but expensive to collect at scale.
"""

#: 参考文献里的**复姓**：还原成 `CallisonBurch` 比留着连字符糟得多
#: （真库第 876-877 行）。
REFS = """References
[1] Zixuan Bian, Ruohan Ren, Yue Yang, and Chris Callison-
Burch. Holodeck 2.0: Vision-language-guided 3d world gen-
eration with editing, 2025. 2, 3
"""


def _clean(text, **kw):
    return papertext.clean(WATERMARK + text, **kw)


#: 真库那篇的原件（只读）。它同时是「用户截图那篇」与
#: 「形态最难的一份」（无空行分段 + 图题 + 复姓 + 公式乘号 + 脚注星）。
#: 判据里凡是写「真文件」的，指的都是它。
REAL_TXT = str(ROOT / "memory_store" / "papers" / "2608.06161v1.txt")


def _unstar(text):
    """把渲染器用的转义还原掉。

    ⚠ 为什么需要它：字面星号会被标成 `\\*`（见 `TestLiteralStars`），
    所以「内容还在不在」这件事必须**先把转义还原**再比。
    直接拿原文片段去 `in` 清洗后的文本，命中的是转义形态，
    那条判据测的就不是「有没有丢内容」而是「转义做没做」——
    两件事混在一起，判红时不知道是哪一件坏了。
    """
    return str(text).replace("\\*", "*")


#: 判据自己用的页戳正则（不 import 私有名，判据与实现各写一遍——
#:   实现改了正则而判据也跟着改，两边会一起错）。
_ARXIV_STAMP_RE = re.compile(
    r"arXiv:\d{4}\.\d{4,5}v\d+\s*\[[a-z-]+(?:\.[A-Z]{2})?\]\s*\d{1,2}\s+"
    r"[A-Z][a-z]{2}\s+\d{4}")


def _real_text():
    """真库那份抽取件（`memory_store/papers/2608.06161v1.txt`）。

    ⚠⚠ **2026-10-22 改**：原来这里是 `assert os.path.isfile(...)`
    ⇒ ⇒ **没有真库的环境（CI / 新机器）上，这三条用例直接红**
    ⇒ ⇒ 红的原因是「环境缺东西」，而报告里长得跟「产品坏了」一样
    ⇒ ⇒ 那是 §2.6 那一族「**绿是局部的**」的**红**版本。

    ⇒ ⇒ 现在：**缺就 skip，并把话说明白**（不是静默跳过、也不是红）
    ⇒ ⇒ 并且这三条用例**挂了 `real_library` 标记**
    ⇒ ⇒ 没有真库的环境可以 `-m "not real_library"` 显式排除
    （`pytest.ini` 里那个标记 2026-07 就注册好了，一直没被用上）。
    """
    if not os.path.isfile(REAL_TXT):
        pytest.skip(
            "需要真库那份抽取件 %s —— ⚠ 真库不在本机（账本 D19）"
            "⇒ ⇒ **这一层没量**（不是「没问题」）" % REAL_TXT)
    return open(REAL_TXT, encoding="utf-8").read()


# ── 一、水印 ───────────────────────────────────────────────────────────

class TestPreambleStripped:
    def test_五行水印一个都不许出现在正文里(self):
        body = _clean(WRAPPED)["body"]
        for marker in ("Title: iARCS", "URL Source:", "Published Time:",
                       "Number of Pages:", "Markdown Content:"):
            assert marker not in body, f"水印还在正文里：{marker!r}\n{body[:200]}"

    def test_剥了水印必须如实报_true(self):
        assert _clean(WRAPPED)["preamble_stripped"] is True

    def test_没有标记的文件原样返回且不谎报(self):
        """⚠ 不能按行首猜「这几行像元信息」。

        猜错的代价是吃掉真正文的第一段，而且界面上完全看不出来
        （正文少了一节，标题照旧）。所以没有标记 ⇒ 一个字都不许少。
        """
        raw = ("Some Paper\n"
               "\n"
               "正文第一段没有句号所以还在续写\n"
               "第二行续写。\n")
        r = papertext.clean(raw)
        assert r["preamble_stripped"] is False
        a = collections.Counter(re.sub(r"\s+", "", raw))
        b = collections.Counter(re.sub(r"\s+", "", r["body"]))
        assert not (a - b), f"没有标记却丢了内容：{dict(a - b)}"
        assert "Some Paper" in r["body"], r["body"]

    def test_水印里的换行不会把第一段吃掉(self):
        """`Markdown Content:` 后面紧跟正文，中间**没有**空行。"""
        body = _unstar(_clean("iARCS: Some Title\nSaugat Adhikari1*\n")["body"])
        assert "Saugat Adhikari1*" in body
        assert "iARCS: Some Title" in body


# ── 二、不许丢内容（最强的一条）────────────────────────────────────────

class TestNoContentLoss:
    def test_除连字符外一个字符都不许少(self):
        """断词还原吃掉连字符是**预期内**的；其它任何字符丢失都是缺陷。"""
        for name, src in (("wrapped", WRAPPED), ("refs", REFS)):
            body = _clean(src)["body"]
            a = collections.Counter(re.sub(r"\s+", "", src))
            b = collections.Counter(re.sub(r"\s+", "", body))
            missing = a - b
            missing.pop("-", None)
            assert not missing, f"{name} 丢了内容：{dict(list(missing.items())[:10])}"

    def test_题录一个字都不许丢(self):
        body = _unstar(_clean(WRAPPED)["body"])
        for frag in ("Saugat Adhikari1*", "Pramish Paudel3", "Ajad Chhatkuli2,3",
                     "Danda Pani Paudel2,3", "1Pulchowk Campus, IOE, Tribhuvan "
                     "University, Lalitpur, Nepal", "2NAAMII, Kathmandu, Nepal",
                     "*Equal contribution"):
            assert frag in body, f"题录丢了：{frag!r}"

    def test_题录单独可取且与正文一致(self):
        r = _clean(WRAPPED)
        assert r["front_matter"].startswith("iARCS: Iterative Agentic RL")
        assert _unstar(r["front_matter"]) in _unstar(r["body"]), \
            "题录必须仍在正文里（不许悄悄挪走）"

    def test_参考文献一条都不许少(self):
        body = _clean(REFS)["body"]
        assert "[1] Zixuan Bian" in body and "[1]" in body
        assert "generation with editing, 2025. 2, 3" in body


# ── 三、合行：续行靠标点判，不靠行宽 ──────────────────────────────────

class TestUnwrap:
    def test_跨行的段落接回一行(self):
        body = _clean(WRAPPED)["body"]
        assert ("increasingly used as a data source for computer vision and "
                "embodied AI" in body), body[:600]

    def test_段首大写不许被并进上一段(self):
        """`…functional constraints.` + `1. Introduction` 是**两段**。

        判据写法不能是「行宽接近版心」—— 标题 76 字符比版心 59 还宽，
        会被当成满宽续行（第一版就是这么把题录并成一团的）。
        """
        blocks = [b for b in _clean(WRAPPED)["body"].split("\n\n") if b.strip()]
        heads = [b for b in blocks if b.strip() in ("Abstract", "1. Introduction")]
        assert heads == ["Abstract", "1. Introduction"], blocks[:8]

    def test_图题跨三行接成一块(self):
        body = _clean(WRAPPED)["body"]
        assert ("Figure 1. Qualitative results of iARCS under different "
                "reward-function specifications." in body), body[:400]

    def test_作者与机构各占一块(self):
        """5 个作者 + 3 个机构在原文里是 8 个独立短行，必须还是 8 块。"""
        blocks = [_unstar(b).strip() for b in _clean(WRAPPED)["body"].split("\n\n")]
        for name in ("Saugat Adhikari1*", "Ashok Prasad Neupane1*",
                     "Pramish Paudel3", "Ajad Chhatkuli2,3",
                     "Danda Pani Paudel2,3", "2NAAMII, Kathmandu, Nepal"):
            assert name in blocks, f"{name!r} 被并进了别的块：{blocks[:12]}"

    def test_行宽不是判据_窄版心也要合(self):
        """同一段文本，版心 59 与版心 30 两种形态都必须接回段落。

        真库里版心宽度从 30 到 130 都有（30-39 档 374 篇、90-99 档 40 篇），
        任何固定宽度阈值都会对大多数论文失效。
        """
        narrow = "Synthetic 3D scene generation is increasingly\nused as a\ndata source.\n"
        assert "increasingly used as a data source." in _clean(narrow)["body"]


# ── 四、断词还原：语义判据，不是长度判据 ──────────────────────────────

class TestDehyphenation:
    def test_断词被接回(self):
        body = _clean(WRAPPED)["body"]
        assert "existing generators" in body, body[:600]
        assert "importantly" in body or "important" in body
        for bad in ("ex-isting", "with-out", "im-portant"):
            assert bad not in body, f"断词没还原：{bad!r}"

    def test_行尾不再有连字符断词(self):
        body = _clean(WRAPPED)["body"]
        assert not re.search(r"[A-Za-z]-\n[a-z]", body), "还有断词没还原"

    def test_合法复合词保留连字符(self):
        body = _clean("The multi-\nagent system uses self-\nattention layers.\n")["body"]
        assert "multi-agent" in body, body
        assert "self-attention" in body, body

    def test_参考文献里的复姓不还原(self):
        """`Callison-` + `Burch.` 是**复姓**，不是断词。"""
        body = _clean(REFS)["body"]
        assert "Callison-Burch" in body, body
        assert "CallisonBurch" not in body, "复姓被当成断词还原了"


# ── 五、异形文件不许被误伤 ────────────────────────────────────────────

class TestOtherShapesUntouched:
    def test_markdown文档零损伤(self, ):
        """bioRxiv 那篇：`#` 标题 + `> ` 引用 + 空行分段，行数不该变。"""
        md = ("# Social Information Quality and Environmental\n"
              "\n"
              "## Valerii Chirkov 1,2,*\n"
              "\n"
              "> 4\n"
              "\n"
              "Institute for Theoretical Biology, Berlin, Germany 5\n"
              "\n"
              "Abstract\n"
              "\n"
              "We study collective foraging behavior in wild guppies.\n")
        r = _clean(md)
        heads = [b for b in r["body"].split("\n\n") if b.lstrip().startswith("#")]
        assert len(heads) == 2, heads
        assert r["body"].count(">") == 1, r["body"]
        for frag in ("Institute for Theoretical Biology", "wild guppies."):
            assert frag in r["body"], r["body"]
        # 连续空行不许被放大成段落间距（实测第一版每个空行都多出一个换行）
        assert "\n\n\n" not in r["body"], repr(r["body"])

    def test_目录不被并成一坨(self):
        """真库 2305.16291v1 开头 20 多行是目录。"""
        toc = "\n".join("- %d %s" % (i, n) for i, n in
                        enumerate(["Introduction", "Method", "Experiments",
                                   "Results", "Conclusion"], start=1))
        body = _clean(toc + "\n")["body"]
        blocks = [b.strip() for b in body.split("\n\n") if b.strip()]
        assert len(blocks) == 5, blocks
        assert blocks[0] == "- 1 Introduction", blocks[0]

    def test_列表项不被并行(self):
        md = "- first item that does not end in punctuation\ncontinued here\n- second item\n"
        blocks = [b.strip() for b in _clean(md)["body"].split("\n\n") if b.strip()]
        assert len(blocks) == 2, blocks

    def test_键值行不被并成一行(self):
        kv = 'title: "A Paper"\nscore: 8.0\ntags: ["x"]\n'
        body = _clean(kv)["body"]
        assert body.count("score:") == 1 and "title: \"A Paper\"\n" in body, body

    def test_记号行必须各自成块(self):
        """真库有 3,812 行形如 `key: value`，绝大多数是**记号/图例行**：

            DWM-TD3BC: TD3+BC with Diffusion World Model
            Policy: π_θ, dataset: D, SkillBank {G, {Sc…}

        合并它们会把公式搞乱 ⇒ 键值守卫必须留着。
        """
        src = ("Adviser: Professor Chi Jin\n"
               "DWM-TD3BC: TD3+BC with Diffusion World Model\n"
               "Policy: pi, dataset: D, SkillBank {G, {S}}\n")
        blocks = [b for b in _clean(src)["body"].split("\n\n") if b.strip()]
        assert len(blocks) == 3, blocks

    def test_断词后紧跟带冒号的行必须接回(self):
        """⚠ 键值守卫与断词还原**在文本上不可区分**，靠「上一行是否以 `-` 结尾」分开。

        真库实测被误伤 **116 处**，最典型就是用户第二次截图那一段：
            …iARCS uses a two-stage strat-
            egy: universal-reward pretraining to improve physical plausibility…
        `egy` 不是键名，它是 `strat-egy` 的后半截。
        """
        src = ("iARCS uses a two-stage strat-\n"
               "egy: universal-reward pretraining to improve physical plau-\n"
               "sibility and layout quality.\n")
        body = _clean(src)["body"]
        assert "two-stage strategy: universal-reward" in body, body
        assert not body.startswith("egy"), body

    def test_缩进代码块不被并进正文(self):
        code = "    return reward\n    if x < 0:\n        return 0\n"
        body = _clean(code)["body"]
        assert "return reward\nif x < 0:\nreturn 0" in body, body

    def test_抓取残骸原样返回(self):
        """208 字节的抓取残骸：`_txt_is_stub` 在上游挡住，但清洗本身不许瞎编。"""
        stub = ("Title: \nURL Source: https://arxiv.org/pdf/2607.29613v1\n"
                "Published Time: Mon, 03 Aug 2026 01:13:52 GMT\n"
                "Warning: This page maybe not yet fully loaded.\n"
                "Markdown Content:")
        r = papertext.clean(stub)
        assert r["body"] == "", repr(r["body"])
        assert r["preamble_stripped"] is True

    def test_空输入不炸(self):
        for v in (None, "", [], {}):
            r = papertext.clean(v)
            assert r["body"] == "", (v, r["body"])
        # bytes 走解码，不能变成 "b'...'" 这种 Python repr
        assert papertext.clean(b"hello world")["body"] == "hello world"


# ── 六、诊断量（只报告、不判定）───────────────────────────────────────

class TestDiagnostics:
    def test_版心宽度被量出来(self):
        # WRAPPED 只有 30 行，测不出宽度（要 60 行）—— 这正是它**只是诊断量**
        # 的理由之一：它量的是整篇的版心，短片段本来就量不出。
        r = papertext.clean(WATERMARK + (WRAPPED + "\n") * 4)
        assert isinstance(r["wrap_width"], int), r["wrap_width"]
        assert r["stats"]["joined"] > 0, r["stats"]
        assert r["stats"]["dehyphenated"] > 0, r["stats"]

    def test_版心宽度不参与判定(self, monkeypatch):
        """⚠ 这条是「`detect_wrap_width` 只是诊断量」这句话的判据。

        第一版拿它的结果当闸门（占比 ≥0.15 才合行），全库实测
        **836 篇里 778 篇因此不清洗**。现在它必须对 `body` 零影响 ——
        把它打成永远返回 `None`，`body` 必须**逐字节相同**。
        """
        raw = WATERMARK + (WRAPPED + "\n") * 4
        before = papertext.clean(raw)
        monkeypatch.setattr(papertext, "detect_wrap_width", lambda t: None)
        after = papertext.clean(raw)
        assert after["wrap_width"] is None
        assert after["body"] == before["body"], "版心宽度仍然在影响正文"

    def test_合入与断词的计数分开报(self):
        r = papertext.clean("multi-\nagent and ex-\nisting words\n")
        s = r["stats"]
        assert s["hyphens_kept"] >= 1 and s["hyphens_joined"] >= 1, s


# ── 五之二、字面星号（2026-10-06 用户截图第二轮）──────────────────────

class TestLiteralStars:
    """抽取件里的星号是**脚注星与公式乘号**，不是斜体标记。

    前端 `md()` 是一条成对替换（星号 + 内容 + 星号 → `<em>`），
    11 个字面星号会把**从第一个到全文末尾**全吞进斜体 ——
    用户在论文库里看到的是整篇斜体，连 `Abstract` 小节标题都是斜的。
    """

    def test_脚注星被转义(self):
        r = _clean("Saugat Adhikari1*\nAshok Prasad Neupane1*\n")
        assert r["body"].count("\\*") == 2, r["body"]
        assert "Adhikari1\\*" in r["body"], r["body"]

    def test_公式里的乘号被转义(self):
        r = _clean("reward = (dist - 3.0) + (alignment * 2.0) if visibility\n")
        assert "\\* 2.0" in r["body"], r["body"]

    def test_星号数为奇数的块整块转义(self):
        """`*Equal contribution` 这种行首星号：块里只有 1 个，配不成对。"""
        r = _clean("*Equal contribution\n")
        assert r["body"].startswith("\\*Equal"), r["body"]

    def test_成对的真斜体不许被转义(self):
        """转义只动「不可能是强调」的星号，成对的必须留给渲染器。"""
        r = _clean("This is *real italic* text.\n")
        assert "*real italic*" in r["body"], r["body"]
        assert "\\*" not in r["body"], r["body"]

    @pytest.mark.real_library
    # ⚠ 这条要**真库那份抽取件**（`memory_store/papers/2608.06161v1.txt`）
    # ⇒ 没有真库的环境**没量这一层**（skip 并说明白）⇒ 账本 D19 / D22-②
    def test_真文件里不许剩任何裸星号(self):
        """整篇斜体的充分条件就是「总星号数为奇数」。这条钉住充分条件。"""
        body = papertext.clean(_real_text())["body"]
        import re as _re
        bare = _re.findall(r"(?<!\\)\*", body)
        assert not bare, f"还有 {len(bare)} 个裸星号会参与斜体配对"
        assert body.count("\\*") >= 8, body[:200]


# ── 五之三、引用编号不许被当成表格行（2026-10-06 第二轮）────────────

class TestCitationIsNotDataRow:
    def test_句尾五个引用编号不许把句子劈成两段(self):
        """真库 2608.06161v1 第 39-40 行，逐字照抄。

        第一版的「数据行」判据数行里的数字个数，5 个引用编号 ≥ 3
        ⇒ 判成表格行 ⇒ 不合并 ⇒ 界面上这句话被劈成两段。
        """
        src = ("Synthetic 3D indoor scene generation is increasingly im-\n"
               "portant, where large-scale data are essential but expensive\n"
               "to collect and annotate in the real world [5, 10, 19, 33, 35].\n")
        body = _clean(src)["body"]
        assert ("essential but expensive to collect and annotate in the real "
                "world [5, 10, 19, 33, 35]." in body), body

    def test_真正的表格数据行仍然被挡住(self):
        src = "Colobj 0.412 0.387 0.455 0.402 0.431\n0.42 0.38 0.45\n"
        body = _clean(src)["body"]
        assert body.count("\n\n") == 1, body

    def test_长句子里带三个数字仍然要合并(self):
        """⚠ 「≥3 个数字就是数据行」会误杀**长正文句**。

        实测真库那种句子很常见（实验数字内联在句子里），长度常过 80：
            Our model reaches 95 accuracy on 10 seeds within 24 hours…
        ⇒ 行宽这道闸（`len(s) <= 80`）和「摘掉引用」是**两道独立的闸**，
        少任何一道都会把正文劈开。
        """
        long_sentence = ("Our model reaches 95 accuracy on 10 seeds within 24 hours "
                         "of training on a single node, averaged over 3 runs")
        assert len(long_sentence) > 80, len(long_sentence)
        src = long_sentence + "\nand the ablation confirms it.\n"
        body = _clean(src)["body"]
        assert "averaged over 3 runs and the ablation confirms it." in body, body


# ── 五之四、复合词表不许靠手抄（2026-10-06 第二轮）──────────────────

class TestCompoundTableIsDataDerived:
    def test_本次漏掉的词都必须在表里(self):
        """⚠ 这张表**手抄过一次**，漏了 11 个词（`language` / `weight` / `vertex`…），
        于是 `naturallanguage` 照样出现在界面上。

        ⇒ 这里逐个点名，不靠「表够大了」这种自查。
        """
        for w in ("language", "weight", "vertex", "configured", "correction",
                  "generated", "generation", "regularized", "varying",
                  "verified", "and"):
            assert w in papertext._COMPOUND_TAIL, f"复合词表漏了 {w!r}"

    @pytest.mark.real_library
    # ⚠ 这条要**真库那份抽取件**（`memory_store/papers/2608.06161v1.txt`）
    # ⇒ 没有真库的环境**没量这一层**（skip 并说明白）⇒ 账本 D19 / D22-②
    def test_真文件里那三处不许再连写成假词(self):
        body = papertext.clean(_real_text())["body"]
        for bad, good in (("naturallanguage", "natural-language"),
                          ("longhorizon", "long-horizon"),
                          ("highlevel", "high-level"),
                          ("selfdistillation", "self-distillation")):
            assert bad not in body, f"{bad!r} 还在（应还原成 {good!r}）"
        assert "natural-language" in body

    def test_去掉连字符才对的那些不许进表(self):
        """`pre-trained` 的真身是 `pretrained`。收进表就会变成 `pre-trained`。"""
        assert papertext.clean("a pre-\ntrained model\n")["body"] \
            .find("pretrained") >= 0
        assert papertext.clean("out-\nperforming it\n")["body"] \
            .find("outperforming") >= 0


# ── 七、接进 `get_fulltext`（真路由）───────────────────────────────────

_FILLER = ("深度神经网络在长序列建模上的表现说明注意力机制必须分层，"
           "而残差通路让梯度能穿过十几层不被吞掉。") * 30


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_db(conn)

    def add(pid, sections, chunk_texts=None):
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES (?,?,?)", (pid, "论文 " + pid, "{}"))
        # ⚠ 用 `is None` 判，不能用 `or`：`chunk_texts=[]` 是「这篇没有块」，
        # 用 `or` 会被默认值顶掉，于是「没有全文时行为不变」那条永远测不到
        # 它要测的那条路（第一版就写成了 `or`，用例假绿）。
        if chunk_texts is None:
            chunk_texts = [("这是 %s 小节的英文正文。" % s) * 4 for s in sections]
        for seq, (sec, text) in enumerate(zip(sections, chunk_texts)):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, sec, text, len(text) // 4))
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)", (text, cur.lastrowid, pid))
        conn.commit()

    def put_txt(pid, text):
        f = tmp_path / "papers" / ("%s.txt" % pid)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps({"local_txt": str(f), "dpr_txt": str(f)}), pid))
        conn.commit()
        return f

    from app.backend import library as L
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn, add, put_txt


def _pad(text):
    """补到真实长度：`_txt_is_stub` 用 <2000 字符判残骸，短夹具会掉进
    chunks 分支，于是 `.txt` 那条路一次都没被执行。"""
    return text.rstrip("\n") + "\n\n" + _FILLER + "\n"


class TestGetFulltextWired:
    def test_整篇视图不再带水印(self, lib):
        L, conn, add, put = lib
        add("p1", ["（前言）", "Abstract"])
        put("p1", _pad(WATERMARK + WRAPPED))
        got = _body(L.get_fulltext("p1"))
        assert got.get("status") == "ok", got
        assert got.get("source") == "dpr_txt", got
        for marker in ("URL Source:", "Markdown Content:", "Number of Pages:"):
            assert marker not in got["text"], marker
        assert "existing generators" in got["text"], got["text"][:400]

    def test_按小节取也干净_chunks那条路同样要洗(self, lib):
        """`?section=` 命中 chunks 时返回的是 **chunk 原文**，
        不洗就出现「整篇干净、小节还是碎的」。"""
        L, conn, add, put = lib
        wrapped = ("Synthetic 3D scene generation is increasingly used as a\n"
                   "data source for ex-\nisting generators.\n") * 8
        add("p1", ["Abstract"], chunk_texts=[wrapped])
        got = _body(L.get_fulltext("p1", "Abstract"))
        assert got.get("source") == "chunks", got
        assert got.get("section_missing") is False, got
        assert "ex-isting" not in got["text"], got["text"][:200]
        assert "existing" in got["text"], got["text"][:200]

    def test_两条路径字段集一致(self, lib):
        """CLAUDE.md：两条全文路径的字段集必须一致，否则界面整块消失。"""
        L, conn, add, put = lib
        add("p1", ["Abstract"], chunk_texts=["chunks 正文。" * 200])
        add("p2", ["Abstract"], chunk_texts=["chunks 正文。" * 200])
        put("p2", _pad(WATERMARK + WRAPPED))
        a = set(_body(L.get_fulltext("p1", "Abstract")))
        b = set(_body(L.get_fulltext("p2", "Abstract")))
        assert a == b, ("字段集不一致", sorted(a ^ b))

    def test_清洗只跑一次(self, lib, monkeypatch):
        """⚠ 洗两次会把**相邻两段**并成一段（第二遍看每行都「不以句末标点结尾」）。

        ⚠ 两条路径都要钉：第一版这条判据只请求了 .txt 那条路，
        于是「chunks 路洗两次」这个变异打进来时它是绿的（变异台 M12 实测）。
        """
        L, conn, add, put = lib
        add("p1", ["Abstract"], chunk_texts=[("Abstract\n" + WRAPPED) * 3])
        put("p1", _pad(WATERMARK + WRAPPED))
        calls = []
        real = L.papertext.clean
        monkeypatch.setattr(L.papertext, "clean",
                            lambda t: (calls.append(1), real(t))[1])
        for pid, sec in (("p1", None), ("p2", None), ("p1", "Abstract")):
            if pid == "p2":
                add("p2", ["Abstract"], chunk_texts=[("Abstract\n" + WRAPPED) * 3])
            _body(L.get_fulltext(pid, sec))
        assert len(calls) == 3, f"3 次请求调了 {len(calls)} 次 clean()"

    def test_截断标记按清洗后的长度算(self, lib, monkeypatch):
        """`chars/total_chars/truncated` 必须反映**返回给界面**的那份文本，
        否则界面上「全文（N 字符）」与实际显示的内容对不上。"""
        L, conn, add, put = lib
        add("p1", ["Abstract"])
        put("p1", _pad(WATERMARK + WRAPPED))
        got = _body(L.get_fulltext("p1"))
        assert got["chars"] == min(got["total_chars"], L.MAX_FULLTEXT_CHARS)
        assert got["chars"] == len(got["text"]), (got["chars"], len(got["text"]))
        assert got["truncated"] is (got["total_chars"] > L.MAX_FULLTEXT_CHARS)

    def test_找不到全文时行为不变(self, lib):
        L, conn, add, put = lib
        add("p1", ["Abstract"], chunk_texts=[])
        got = _body(L.get_fulltext("p1"))
        assert got.get("status") == "error", got


# ── 五、行尾悬空连字符：下一行大写/数字开头 ─────────────────────────────
#
# 2026-10-06 修 batch。起因：用户那篇的 `3D-` + `FRONT` 没合上，
# 而且**中间多了一个空行** —— 界面上「一个半截词独占一段」。
# 机制：①/③ 两条合并规则都要求「下一行小写开头」，大写续行双双落空，
# 掉进兜底分支「句子结束，另起一块」⇒ **清洗器自己造的缺陷**。
# 全库实测 929 处 / 233 篇（28% 的论文），不是个案。


class TestDanglingHyphenUpper:
    """`3D-` + `FRONT` 这类：合并，但**保留连字符**。"""

    def test_大写续行必须合成同一段(self):
        # 真库 2608.06161v1 第 151-152 行，逐字照抄
        got = _clean(
            "Figure 2. MiDiffusion trained on 3D-\n"
            "FRONT + iARCS-generated synthetic data. The augmented set-\n"
            "ting improves functional utility.\n"
        )["body"]
        assert "3D-FRONT + iARCS-generated" in got, got
        blocks = [b for b in got.split("\n\n") if b.strip()]
        assert len(blocks) == 1, f"不该被劈成 {len(blocks)} 段：{blocks}"

    def test_数字加字母的续行也要合(self):
        """`Qwen3-` + `8B`。⚠ 第一版写 `nxt[:1].isupper()`，对数字返回 False，
        于是自己把 `8B` 挡在门外（真库 87 处）。判据钉住这一点。"""
        got = _clean("we adopt the open model Qwen3-\n8B (Yang et al., 2025) as the\nbackbone here.\n")["body"]
        assert "Qwen3-8B (Yang et al., 2025)" in got, got

    def test_裸页码不许被合上去(self):
        """`capabil-` + `3` ⇒ `capabil-3` 是**凭空造词**。
        PDF 抽取器会在正文中间插孤零零的页码，必须让路。"""
        got = _clean(
            "the emerging capabil-\n"
            "3\n"
            "ities of the agent are studied next.\n"
        )["body"]
        assert "capabil-3" not in got, got
        assert "\n3\n" in got, f"页码行应独立成块：{got!r}"

    def test_下一行是标题时不许合(self):
        """真库 2607.24610v1：`…Solving Across Re-` + `# lated Zero -Sum Games`。
        合上去会把一个标题吞进上一段 —— 标题是结构性的，误伤代价远高于漏合。"""
        got = _clean(
            "Proposals for Certified Solving Across Re-\n"
            "# lated Zero -Sum Games\n"
            "Some body paragraph follows here.\n"
        )["body"]
        assert "# lated Zero -Sum Games" in got.split("\n\n"), got

    def test_下一行是引用行时不许合(self):
        """⚠ 夹具原来用的是 `> arXiv:2606.26883v1 [cs.DL] 25 Jun 2026`，
        后来那条**就是 arXiv 页边戳**，被 `strip_arxiv_stamp` 正确剔掉了
        （只剩一个光秃秃的 `>`）。⇒ 夹具不真实，换成真脚注。"""
        got = _clean(
            "trained on heterogeneous experi-\n"
            "> * Equal contribution. Corresponding author.\n"
            "and evaluated on the benchmark suite.\n"
        )["body"]
        blocks = _unstar(got).split("\n\n")
        assert any(b.startswith("> * Equal contribution") for b in blocks), blocks
        assert "experi-> *" not in _unstar(got), got

    def test_连字符一律保留_因为去与留不可分(self):
        """全库量过（`.cache/measure_upper_hyphen.py`）：535 处里
        保留才对的 `3D-FRONT` / `Qwen3-8B` / `2025-02-07` / `Callison-Burch.`
        与去掉才对的 `ALFWorld` / `ChatDev` **文本上不可分**。
        保留错了只是不够规范，去掉错了是造出假词 ⇒ 一律保留。"""
        got = _clean("we use the SceneVerse-\nDataset released last year.\n")["body"]
        assert "SceneVerse-Dataset" in got, got


# ── 六、编号式文献条目不是章节标题 ───────────────────────────────────────
#
# `_NUM_HEADING`（`^\d{1,2}(\.\d{1,2})*\.?\s+[A-Z]`）把
# `11. Dingjie, S., Chen, S., …: Milebench: Bench-` 判成「第 11 节」，
# 后果不是多一个标题，而是 `flush()` 清空 `buf` ⇒ 该文献的续行成孤儿。
# 全库 331 行 / 34 篇。


class TestBibEntryIsNotHeading:
    def test_文献条目不得被当标题(self):
        """真库 2606.28845v1 第 1045-1046 行。"""
        got = _clean(
            "References\n"
            "11. Dingjie, S., Chen, S., Chen, G.H., Yu, F., Wan, X., Wang, X.: Milebench: Bench-\n"
            "marking mllms in long context. In: Conference on Language Modeling (2024) 7\n"
        )["body"]
        assert "Milebench: Benchmarking mllms in long context" in got, got

    def test_真标题仍然是标题(self):
        """8,152 个真标题一个都不许被这条规则误伤。"""
        for h in ("2.1.1 Environment and Resource Dynamics 127",
                  "2.2.2 Agent Observations 196",
                  "1. Introduction"):
            assert papertext._is_heading(h), h

    def test_标题里带逗号的正文不许被误判成文献(self):
        """⚠ 这就是为什么判据**锚在行首**而不是数整行逗号：
        逗号 ≥3 在真库里命中 1,192 行，里面混着
        `4.1. Datasets and Implementation Details Datasets. We evaluate LaViD on
         ScanNet, Cityscapes, and NYU` —— 它是真的 4.1 节标题。"""
        h = ("4.1. Datasets and Implementation Details Datasets. We evaluate "
             "LaViD on ScanNet, Cityscapes, and NYU v2.")
        assert papertext._is_heading(h), h

    def test_方法小节的编号条目仍是标题(self):
        """`3. Budgeted Intervention: The intervention must be conser-`
        是真标题（正文折行到下一行是另一族问题，不在这里断言）。"""
        assert papertext._is_heading(
            "3. Budgeted Intervention: The intervention must be conservative.")


# ── 七、星号按「逐段配对」判，不按块内奇偶 ─────────────────────────────
#
# 奇偶判据假设「块内星号要么全配对、要么全不配对」。合行一旦改变块边界
# 就失效：`3D-FRONT* denotes … 3D-FRONT* indicate` 原本被断词段隔成两块、
# 各 1 个（奇数）⇒ 都转义；并进同一块后是 2 个（偶数）⇒ 不转义
# ⇒ 前端配成一对 `<em>` 横跨整段，**用户报的「整篇斜体」原样回来**。


class TestStarPairing:
    def test_同块两个脚注星都要转义(self):
        """本轮真实回归：真库 2608.06161v1 正文里的两处 3D-FRONT*。"""
        got = _clean(
            "Here, 3D-FRONT* denotes the subset of scenes. Lower FID relative "
            "to 3D-FRONT* indicates recovery of diversity.\n"
        )["body"]
        assert got.count("\\*") == 2, got
        assert "3D-FRONT*" in _unstar(got)

    def test_真斜体必须原样保留(self):
        got = _clean("This is *real italic* text in the source.\n")["body"]
        assert "\\*" not in got, got
        assert "*real italic*" in got, got

    def test_粗体必须原样保留(self):
        got = _clean("A **bold claim** and *an em* together.\n")["body"]
        assert "\\*" not in got, got

    def test_公式乘号必须转义(self):
        """⚠ 前后**都**贴空白的星（`alignment * 2.0`）形态上配不成对。
        第一版算出了 literal 角色却在配对循环里漏掉它 ⇒ 静默不转义，
        判据当场抓住。"""
        got = _clean("reward = (dist - 3.0) + (alignment * 2.0) if visible\n")["body"]
        assert "\\* 2.0" in got, got
        assert "alignment * 2.0" in _unstar(got), "转义不能吃掉星号本身"

    def test_转义不许吃掉星号(self):
        """题录那两行：`Saugat Adhikari1*`。第一版的输出是
        `Saugat Adhikari1\\` —— 星号被**丢掉**，内容凭空少了一个字符。
        「一个字符都不许丢」是这批判据里最强的一条。"""
        got = _clean("Saugat Adhikari1*\nAshok Prasad Neupane1*\n")["body"]
        assert "Saugat Adhikari1\\*" in got, got
        assert "Saugat Adhikari1*" in _unstar(got)
        assert got.count("*") == 2, f"星号数量必须守恒：{got!r}"

    @pytest.mark.real_library
    # ⚠ 这条要**真库那份抽取件**（`memory_store/papers/2608.06161v1.txt`）
    # ⇒ 没有真库的环境**没量这一层**（skip 并说明白）⇒ 账本 D19 / D22-②
    def test_真文件里不许剩任何裸星号(self):
        got = papertext.clean(_real_text())["body"]
        bare = re.findall(r"(?<!\\)\*", got)
        assert not bare, f"还有 {len(bare)} 个裸星号会参与斜体配对：{bare[:6]}"


# ── 八、arXiv 竖排页边戳 ───────────────────────────────────────────────
#
# arXiv 每页 PDF 左边那行竖着的 `arXiv:2607.23792v2 [cs.NI] 31 Jul 2026`，
# 抽取器把它当正文拉了出来。全库 810 篇**各 1 处**。
# 它不是「脏一点」：真库 2607.23792v2 第 58 行里它**卡在词中间**，
# 把 `communication` 劈成 `communi-` + 戳 + `cation.`。


class TestArxivStamp:
    #: 真库 2607.23792v2 第 58 行，逐字照抄（含后面拖着的图题）
    REAL_SPLICE = (
        "We develop a scalable simulation environment that mod-els realistic "
        "multi-lane highway traffic with partial observ-ability and limited "
        "Vehicle-to-Vehicle (V2V) communi-arXiv:2607.23792v2 [cs.NI] 31 Jul 2026 "
        "Fig. 1. Flowchart of the proposed GNN-based MARL framework.\n"
        "\n"
        "cation. Simulation results demonstrate that GNNs mitigate shock-waves.\n"
    )

    def test_页戳必须从正文里消失(self):
        got = _clean("trained on this benchmark.\n")["body"]
        assert not re.search(r"arXiv:\d{4}\.\d{4,5}v", got), got

    def test_独立成行的页戳(self):
        """769/810 处是独占一行。不在 `_unwrap` 之前剔掉的话，
        这一行前后会各插一个空行，白白多一个段落。"""
        body = _clean(
            "evaluate on this benchmark.\n"
            "\n"
            "arXiv:2510.18483v1  [cs.AI]  21 Oct 2025\n"
            "\n"
            "the results follow.\n"
        )["body"]
        assert "arXiv:" not in body, body
        assert "21 Oct 2025" not in body, body

    def test_卡在词中间的页戳(self):
        """真库现场。判据只要求「页戳消失」，
        **不**要求 communication 被接回去——那是熔行损伤，
        逐行修复原理上看不见（见 `scripts/papers/reextract_pdfs.py` 的说明）。"""
        got = _clean(self.REAL_SPLICE)["body"]
        assert "arXiv:2607.23792v2" not in got, got
        assert "[cs.NI]" not in got, got

    def test_正文里正常引用_arXiv_编号不许被删(self):
        """负控：正则要求「学科分类码 + 日期」齐全才认定是页戳。
        正文里写 `see arXiv:2607.23792v2 for details` 不该被误删。"""
        got = _clean(
            "An earlier version appears at arXiv:2607.23792v2 and is worth reading.\n"
        )["body"]
        assert "arXiv:2607.23792v2" in got, got

    def test_学科分类的连字符形式(self):
        """`math.CO` / `cs.AI` / `eess.SP` 都合法，学科码可含连字符。"""
        text, n = papertext.strip_arxiv_stamp("x arXiv:2501.00001v1 [math.CO] 3 Jan 2025 y")
        assert n == 1, (n, text)
        assert "math.CO" not in text, text

    def test_全库每篇的页戳都被清干净(self):
        """在真库上跑一遍。⚠ 只抽 40 篇：判据要快，
        全库扫描留给 `.cache/measure_inline_hyphen.py`。"""
        d = ROOT / "memory_store" / "papers"
        names = sorted(p.name for p in d.glob("*.txt"))[:40]
        dirty = []
        for name in names:
            raw = (d / name).read_text(encoding="utf-8", errors="replace")
            if _ARXIV_STAMP_RE.search(papertext.clean(raw)["body"]):
                dirty.append(name)
        assert not dirty, f"这些文件的正文里还留着页戳：{dirty[:5]}"


# ── 九、markdown 结构不许被清洗器拆散 ─────────────────────────────────
#
# `_unwrap` 是为**硬换行散文**设计的（上一行无句末标点 + 下一行大写 ⇒ 另起一块）。
# markdown 表格的每一行都满足那个条件 ⇒ 每行成一段 ⇒ 行间全插空行 ⇒ 表格散架。
# 起因：pandoc 从 LaTeX 转出来的参数表（`scripts/papers/extract_latex_source.py` 产出）。


class TestMarkdownStructureKept:
    #: pandoc commonmark_x 的真实产物（2607.23792v2 的参数表）
    REAL_TABLE = (
        "| **Parameter**         | **Symbol** | **Value** |\n"
        "|:----------------------|:----------:|:---------:|\n"
        "| Reward weight (speed) |  $\\alpha$  |    1.0    |\n"
        "| Penalty (variance)    |  $\\beta$   |    2.0    |\n"
    )

    def test_表格行不许被插空行(self):
        got = _clean(self.REAL_TABLE + "\nsome prose after.\n")["body"]
        blocks = got.split("\n\n")
        tbl = [b for b in blocks if b.startswith("|")][0]
        assert "\n\n" not in tbl, f"表格被劈开了：{tbl!r}"
        assert tbl.count("\n") == 3, tbl

    def test_表头粗体不许被转义(self):
        """⚠ 这一条是被变异台逼出来的：`\\*\\*Value\\*\\*`。
        配对算法里我给 width≥2 的「闭」加过一个 `nxt is not None`，
        于是**一对粗体里最后那个 `**`（后面什么都没有）**被判成字面量。"""
        got = _clean(self.REAL_TABLE + "\nprose.\n")["body"]
        assert "**Value**" in got, got
        assert "\\*\\*" not in got, got

    def test_行内公式不许被表格保护误吞(self):
        got = _clean(self.REAL_TABLE + "\nprose.\n")["body"]
        assert "$\\alpha$" in got, got

    def test_数据行不许被当表格(self):
        """真库里有满屏竖线的**数据行**（表格内容被拍平成竖线分隔的样子）。
        只看「以 `|` 开头且结尾」就会把它们整段冻结。
        ⇒ 判据必须要求**下一行是分隔行**。

        ⚠⚠ 夹具必须是「像表格行 + **没有分隔行**」的形状。
        第一版用的是 `Policy: π_θ, dataset: D, …` —— 它**不以 `|` 开头也不以 `|` 结尾**，
        放不宽松都匹配不上 `_TABLE_ROW`，判据因此测不出任何东西
        （变异台 M14 当场抓到：5 条全绿）。
        """
        # ⚠ 第三版夹具才真正命中 `_TABLE_ROW`：前两版的行**不以 `|` 结尾**
        #   （`…↓`），放不宽松都匹配不上，判据测不到任何东西（变异台 M14 抓到）。
        got = _clean("| Colobj | Colscene | Rout |\n"
                     "| 0.738 | 0.612 | 0.590 |\n")["body"]
        # 没有分隔行 ⇒ 不是表格 ⇒ 走正常合行 ⇒ 两行各自成块（中间有空行）
        assert "\n\n" in got, f"像表格的数据行被当成表格冻结了：{got!r}"

    def test_散文里的竖线仍然正常合行(self):
        """别为了保护表格把普通行也冻结了。"""
        got = _clean("a | b\nc | d\n")["body"]
        assert got.count("\n\n") == 0, f"普通行不该被拆：{got!r}"
