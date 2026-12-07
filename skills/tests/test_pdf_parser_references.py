r"""pdf_parser 必须把参考文献从「正文证据」里切出来，并说清切了什么。

这个文件守的是什么
------------------

2026-10-04 实测（5 篇真实 arXiv 论文，探针
`.cache/probe/probe_refsplit_on_pdf.py`）：**5 篇的 References 全部
落在第 9-10 页**，而精读链的窗口正好是 `pages: "1-10"`
⇒ 该窗口里被剔掉的文献占 **1.9% ~ 23.9%**（均值 **9.9%**，
最高 11891 字符 / 23.9%，是 BERT 那篇）。

而 `paper_deep_read` 的 breakdown prompt 明确要求模型判断
「表格里的具体数字 / 训练配置 / 可复现性细节」。
**引文条目里的年份、卷号、页码、会议名与实验数字长得一模一样**
⇒ 模型没有任何办法把两者分开，只能靠「看起来像数字」来判断。

修法：`pdf_parser` 在 text 路径上多给三个字段
（`body_text` / `body_char_count` / `references_from_page` / `body_note`），
模板把 `body_text` 当证据、把 `body_note` 当边界声明。

⚠ **这份判据自己逼出了实现的一个真缺陷**（不是「测出来」，是断言顶出来的）：
初版实现把切点记成**页**下标、丢弃 `chunks[:cut_page]`，于是
「文献起始那一页」**整页**被丢，同页在 References 标题之上的正文一起没了。
5 篇真实 PDF 探针**抓不到**它 —— 那 5 篇的 References 都在页首，页级≡行级。
是 `test_切掉的正好是文献那一段` 造了一份「正文与文献同页」的 PDF 才暴露的。
页级口径在 5 篇上比行级多删 **5394 个字符**。

⚠ 口径更正一处：此前记的「平均 13.8% / 最高 24.0%」是**页级**算的，
混进了同页正文；行级真值见上。

# 四条不能省的语义

① **「没找到参考文献」与「找到了但没敢切」必须措辞不同**。
   混成一句就是在骗模型：前者证据是完整的，后者证据是完整的但**差点被截**。
② **宁可多给证据，也不要因为误判把正文删掉**。切掉是**静默**的
   （模型只是看不到那段），留着是**可见**的。所以有两个安全阀：
   切完正文为空 ⇒ 不切；剔除比例超 70% ⇒ 不切。
③ **不许在本文件另抄一份参考文献正则**。用 `core.sections.is_reference_section`
   ——与索引侧同一份。它在 5/5 篇真实 PDF 上定位到正确页（探针
   `.cache/probe/probe_ref_detector_on_pdf.py`），切点又被**独立写的**第二份
   正则 5/5 认同（`.cache/probe/probe_refsplit_on_pdf.py`）。
④ **四种结局（切成 / 没找到 / 切完为空 / 超安全阀）必须恰好命中一种措辞**。
   只认两种等于给第三种留了洞 —— 把一种情况说成另一种，正是本改动要治的病。

跑法（必须分进程，本仓有已知 mock 泄漏）：
    python3 -m pytest skills/tests/test_pdf_parser_references.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import pdf_parser as pp  # noqa: E402


# ── 造 PDF 的小工具（现造，不往仓库里塞二进制夹具）──────────────────

BODY_P1 = "\n".join([
    "1 Introduction",
    "Recurrent networks compute sequentially, so the path length between an input state",
    "and an output state limits the parallelism available during training. Attention",
    "removes that dependency by making every position attend to every other position",
    "directly, so wall clock cost becomes independent of the distance between the two",
    "positions. We show this single substitution is enough to reach the translation",
    "quality of the best previously reported models on the same corpus and the same",
    "tokenizer. Table 1 reports BLEU 28.4 on the WMT14 test set for the base setup.",
])
BODY_P2 = "\n".join([
    "4 Results",
    "On the WMT14 test set our model reaches BLEU 28.4 with a 6-layer encoder and a",
    "6-layer decoder, both with 512 hidden units. Ablation: removing multi-head",
    "attention drops BLEU to 24.1, and replacing positional embeddings with recurrent",
    "positions costs a further 1.6 points. Training used 3.5 days on 8 GPUs running",
    "the base model with batch size 2048 per node, and every run used the same order.",
])
REFS_P2 = (
    "References\n"
    "[1] Vaswani, A. et al. Attention is all you need. NeurIPS, 2017, pp. 5998-6008.\n"
    "[2] Devlin, J. et al. BERT. NAACL, 2019, vol. 2019, pp. 4171-4186.\n"
    "[3] Brown, T. et al. Language models are few-shot learners. NeurIPS, 2020, pp. 1877-1901.\n"
)

# 夹具的正文/文献比例必须**接近真实论文**，否则安全阀会替测试做决定：
# 初版正文只有 7 行、文献 4 行 ⇒ 文献占 75% ⇒ 越过 70% 阀 ⇒
# 6 条「应该切成」的断言全部红在一句「安全阀」上。
# 真实 5 篇实测是 13.8%（均）/ 24.0%（最高，ResNet）。下面这版约 19%。


def _make_pdf(path: Path, pages: list[str]) -> Path:
    """一页一段，逐行写下去（现造，不往仓库里塞二进制夹具）。

    ⚠ 写着玩似的行距会让文字落到页面可视矩形之外，`get_text` 未必捞得到
    ⇒ 夹具自己坏掉时，上面所有「没切」的断言都会**假绿**。
    行数上限由下面 `TestTheGuardItself.test_判据真的造出了PDF` 兜住。
    """
    import fitz

    doc = fitz.open()
    for body in pages:
        page = doc.new_page(width=612, height=792)  # US Letter
        y = 50.0
        for line in body.splitlines():
            if y > 760:  # 放不下就换页，免得写出可视区外
                page = doc.new_page(width=612, height=792)
                y = 50.0
            page.insert_text((40, y), line, fontsize=9)
            y += 11.0
    doc.save(str(path))
    doc.close()
    return path


def _parse(path: Path, **kw):
    r = pp.run(source="file_path", source_value=str(path), pages=kw.pop("pages", "all"),
               extract=["text"], **kw)
    assert "error" not in r, r.get("error")
    return r


@pytest.fixture
def with_refs(tmp_path):
    return _make_pdf(tmp_path / "refs.pdf", [BODY_P1, BODY_P2 + "\n" + REFS_P2])


@pytest.fixture
def no_refs(tmp_path):
    return _make_pdf(tmp_path / "norefs.pdf", [BODY_P1, BODY_P2])


# ═══════════════ ① 有参考文献：切掉且说清 ═══════════════


class TestReferencesAreCutOut:
    def test_正文里不再有参考文献(self, with_refs):
        r = _parse(with_refs)
        assert r["references_from_page"] == 2, r["references_from_page"]
        assert "Vaswani" not in r["body_text"], "参考文献条目还在正文证据里"
        assert "[1]" not in r["body_text"]
        # ⚠ 但 `text` 必须**原样保留** —— 不能静默删数据
        assert "Vaswani" in r["text"], "text 被改动了（应保留全文供别的调用方用）"

    def test_切掉的正好是文献那一段(self, with_refs):
        r = _parse(with_refs)
        assert r["body_char_count"] == len(r["body_text"])
        assert r["body_char_count"] < r["char_count"]
        # 正文证据里必须还留着**自己的**实验数字
        assert "BLEU 28.4" in r["body_text"]
        assert "batch size 2048" in r["body_text"]

    def test_连标题行本身也被切掉(self, with_refs):
        """切点必须落在 References **标题行**上，标题不能留在正文证据里。

        少切一行（`cut_line = k` 写成 `k + 1`）时，`Vaswani` 那些照样不在
        `body_text` 里，字符数也照样变小 ⇒ 上面两条断言**抓不到**。
        所以这里按「正文里不该再有任何一个文献小节标题」来判。
        """
        from core.sections import is_reference_section
        r = _parse(with_refs)
        leftover = [ln.strip() for ln in r["body_text"].splitlines()
                    if ln.strip() and is_reference_section(ln.strip())]
        assert not leftover, "正文证据里还留着文献小节标题：%r" % leftover

    def test_note要说清切了什么和后果(self, with_refs):
        """只给正文不给边界 ⇒ 模型不知道少了东西。"""
        note = _parse(with_refs)["body_note"]
        assert "第 2 页" in note, "必须点名从第几页起是文献：%s" % note
        assert "已从" in note and "剔除" in note, note
        # 后果：引文里的数字不是本文的数字 —— 这句是这条改动的**全部意义**
        assert "不是这篇论文的数字" in note, (
            "必须说清引文里的年份/卷号/页码不是这篇论文的数字，否则模型无从分辨：%s" % note
        )

    def test_note给出找不到时也要给出路(self, with_refs):
        """正文被切掉后若需要文末附录内容，模型该知道去哪儿找不到。"""
        assert "未获取到" in _parse(with_refs)["body_note"]


# ═══════════════ ② 三种结果必须彼此可分 ═══════════════


class TestTheThreeOutcomesAreDistinguishable:
    def test_没有参考文献时逐位等于全文(self, no_refs):
        r = _parse(no_refs)
        assert r["references_from_page"] is None
        assert r["body_text"] == r["text"], "没有文献时 body_text 必须与 text 逐位相同"
        assert "没有识别到" in r["body_note"], r["body_note"]
        assert "不是这篇论文的数字" not in r["body_note"], (
            "没切任何东西时不该说「已剔除」—— 那是把一种情况说成另一种：%s" % r["body_note"]
        )

    def test_切完正文为空时不切且说明是误判(self, tmp_path):
        """整份文档只有一页、而那页就是文献表 ⇒ 交空证据比交含文献的证据坏得多。

        ⚠ 这条用例**曾经是假绿**：它只断言「没有剔除」+「误判」，
        而**两条**不同的分支（切完为空 / 剔除比例过大）说的都是这两句
        ⇒ 「切完为空」那个安全阀是**死代码**（chunk 恒以 `--- Page N ---`
        开头 ⇒ body 恒非空）时，它照样绿。
        所以下面必须按**理由**断言，不按共用的措辞断言。
        """
        only_refs = _make_pdf(tmp_path / "only.pdf", [REFS_P2])
        r = _parse(only_refs)
        assert r["references_from_page"] is None, "不该把「找到但没切」说成「找到了」"
        assert r["body_text"] == r["text"], "切完为空时必须交全文"
        assert "正文就空了" in r["body_note"], (
            "必须按「正文被切空了」这个理由说，而不是别的理由：%s" % r["body_note"]
        )
        assert "安全阀" not in r["body_note"], (
            "被「比例过大」那条分支接住了 ⇒ 「切完为空」那个安全阀是死代码：%s" % r["body_note"]
        )
        assert "没有剔除" in r["body_note"], r["body_note"]
        # ⚠ 三种结果的措辞必须互不相同 —— 混成一句就是在骗模型
        assert "没有识别到" not in r["body_note"], (
            "「找到了但没敢切」被写成了「没找到」：%s" % r["body_note"]
        )

    def test_剔除比例过大时不切(self, tmp_path):
        """安全阀：切掉 >70% 就交全文。

        真实论文上不会触发（5 篇实测远低于此），所以这里**构造**出来，
        钉住「这个阀真的存在」而不是「它恰好没触发」。
        """
        many_refs = "\n".join("[%d] Author, A. Title here. Venue, 20%02d, pp. 1-9." % (i, i)
                              for i in range(60))
        p = _make_pdf(tmp_path / "huge.pdf", [BODY_P1, "References\n" + many_refs])
        r = _parse(p)
        assert r["references_from_page"] is None, "超安全阀时不该切成"
        assert r["body_text"] == r["text"]
        assert "安全阀" in r["body_note"], r["body_note"]


# ═══════════════ ③ 负控：不该切的一律不切 ═══════════════


class TestWhatMustNotBeCut:
    @pytest.mark.parametrize("heading", [
        "Reference Architecture",        # 以 Reference 开头但不是文献（既有守卫记的陷阱）
        "References and Further Reading",  # 既有守卫钉住的一条
        "3 Experimental Results",        # 含 Results 但不是 References
        "5 Related Work",
    ])
    def test_这些小节名不触发切割(self, tmp_path, heading):
        p = _make_pdf(tmp_path / "x.pdf", [BODY_P1, heading + "\nsome text here\n"])
        r = _parse(p)
        assert r["references_from_page"] is None, heading
        assert r["body_text"] == r["text"], heading


# ═══════════════ ④ 所有分支都得切 ═══════════════


class TestEveryBranchCuts:
    """少一个分支就少一处「有的路切了有的路没切」—— 那是本项目反复治的那族。

    `pdf_parser.run` 的 text 路径有四个分支：OCR 成功 / OCR 抛错回退 /
    需要 OCR 但没装引擎 / 不需要 OCR；再加 `ocr="off"` 一条。
    上一版只给**其中三条**赋值了切分用的 chunks，第四条拿不到。

    ⚠ 初版这个类名是**名不副实**的：只走了 2 条（`ocr="off"` 与
    「不需要 OCR」）。`ocr="force"` 在**本机没装 OCR 引擎**时走的是
    「需要 OCR 但没装引擎」那条 ⇒ OCR 成功与 OCR 抛错两条**从没被验过**。
    下面两条用 monkeypatch 把它们强制走出来，否则这个类名又在骗人。
    """

    @pytest.mark.parametrize("ocr", ["off", "auto", "force"])
    def test_每种ocr模式都切且字段齐全(self, with_refs, ocr):
        r = pp.run(source="file_path", source_value=str(with_refs),
                   pages="all", extract=["text"], ocr=ocr)
        assert "error" not in r, r.get("error")
        for key in ("text", "body_text", "body_note",
                    "references_from_page", "body_char_count"):
            assert key in r, "%s 模式下缺 %r —— 模板插值它，缺了就是 «未解析:»" % (ocr, key)
        # 四种结局（切成 / 没找到 / 切完为空 / 超安全阀）必须**恰好命中一种措辞**。
        # 初版这条只认「切成」和「没找到」两种，于是第三种结局落在
        # 「两个字段都在却没有结论」里——把一种情况说成另一种，正是本改动要治的病。
        markers = ("已从", "没有识别到", "正文就空了", "安全阀")
        hits = [m for m in markers if m in r["body_note"]]
        assert len(hits) == 1, (
            "%s 模式下 body_note 命中 %d 种结局措辞 %s，必须恰好一种：%s"
            % (ocr, len(hits), hits, r["body_note"])
        )
        # 且「切成」与「不切」必须由 `references_from_page` 一致地表达出来
        assert (r["references_from_page"] is not None) == (hits == ["已从"]), (
            "%s 模式下 references_from_page=%r 与措辞 %s 说的不是同一件事：%s"
            % (ocr, r["references_from_page"], hits, r["body_note"])
        )
        assert r["body_char_count"] == len(r["body_text"])
        # ⚠ `body_text` 必须是**非空**的。
        # 变异台实测：某条分支若忘了给切分用的 chunks，`_split_references` 收到
        # `[]` ⇒ 交出 `body_text=""` + 一句「没有识别到参考文献」。
        # 而模板会把那个空串**原样插进 prompt**，`body_note` 还在说
        # 「没有识别到」⇒ 模型拿到空证据，外加一句**撒谎**的边界声明。
        # 「字段齐全」与「措辞唯一」都拦不住它（那正是 M9 的实测结果）。
        assert r["body_text"].strip(), (
            "%s 模式下 body_text 是空的 —— 模板会把它原样插进 prompt，"
            "而 body_note 还在说「没有识别到参考文献」，那是撒谎" % ocr
        )
        assert r["body_note"].strip(), "%s 模式下 body_note 是空的" % ocr

    def test_OCR成功那条分支也切(self, with_refs, monkeypatch):
        """OCR 成功时 `out["text"]` 用的是 `final_chunks`，不是 `chunks`。"""
        monkeypatch.setattr(pp, "_detect_ocr_engines",
                            lambda: {"preferred": "tesseract", "engines": ["tesseract"]})
        monkeypatch.setattr(pp, "_ocr_page_texts",
                            lambda *a, **k: {i: "OCR TEXT" for i in k.get("pages", [0, 1])})
        r = pp.run(source="file_path", source_value=str(with_refs),
                   pages="all", extract=["text"], ocr="force")
        assert "error" not in r, r.get("error")
        assert r["text_source"] == "text+ocr", (
            "没走到 OCR 成功那条分支（text_source=%r）—— 这条判据会空转"
            % r["text_source"]
        )
        for key in ("body_text", "body_note", "references_from_page", "body_char_count"):
            assert key in r, "OCR 成功分支缺 %r" % key

    def test_OCR抛错回退那条分支也切(self, with_refs, monkeypatch):
        """引擎在、但 OCR 抛 RuntimeError ⇒ 落回 `chunks`，那条也得切。"""
        def _boom(*a, **k):
            raise RuntimeError("OCR 引擎炸了")
        monkeypatch.setattr(pp, "_detect_ocr_engines",
                            lambda: {"preferred": "tesseract", "engines": ["tesseract"]})
        monkeypatch.setattr(pp, "_ocr_page_texts", _boom)
        r = pp.run(source="file_path", source_value=str(with_refs),
                   pages="all", extract=["text"], ocr="force")
        assert "error" not in r, r.get("error")
        assert "OCR 引擎炸了" in r.get("warning", ""), (
            "没走到 OCR 抛错回退那条分支（warning=%r）—— 这条判据会空转"
            % r.get("warning")
        )
        for key in ("body_text", "body_note", "references_from_page", "body_char_count"):
            assert key in r, "OCR 回退分支缺 %r" % key

    def test_失败形态不许假装切过(self, tmp_path):
        """不是 PDF / 页码全越界 那两条路**不该**返回切分字段。

        返回一个 `body_note` 说「没有识别到参考文献」在那种情况下是**撒谎** ——
        文档根本没解析出来，谈不上有没有文献。
        """
        fake = tmp_path / "not.pdf"
        fake.write_bytes(b"this is definitely not a pdf")
        r = pp.run(source="file_path", source_value=str(fake), pages="all", extract=["text"])
        assert "error" in r
        assert "body_note" not in r, "失败形态不该带 body_note：%r" % r.get("body_note")

        real = _make_pdf(tmp_path / "ok.pdf", [BODY_P1])
        r2 = pp.run(source="file_path", source_value=str(real),
                    pages="50-60", extract=["text"])
        assert "error" in r2
        assert "body_note" not in r2, "页码全越界不该带 body_note"


# ═══════════════ ⑤ 判据自己 ═══════════════


class TestTheGuardItself:
    def test_被测函数是生产实现不是副本(self):
        assert pp._split_references.__module__ == "skills.research.pdf_parser"
        assert pp.run.__module__ == "skills.research.pdf_parser"

    def test_判据真的造出了PDF(self, with_refs, no_refs):
        """夹具自己坏掉时，上面所有「没切」都会假绿。"""
        for p in (with_refs, no_refs):
            assert p.read_bytes()[:5] == b"%PDF-", p
            assert p.stat().st_size > 0
        # 且带文献那份真的能被解析出文献（证明造对了形状）
        assert "Vaswani" in _parse(with_refs)["text"]
        assert "Vaswani" not in _parse(no_refs)["text"]

    def test_夹具的文献比例落在真实区间(self, with_refs):
        """把**夹具本身**钉在真实论文的形状上。

        初版正文只有 7 行、文献 4 行 ⇒ 文献占 **75%** ⇒ 越过 70% 安全阀
        ⇒ 6 条「应该切成」的断言全红在一句「安全阀」上。
        真实 5 篇实测：均值 13.8%、最高 24.0%（ResNet）。
        不钉这一条，夹具就会**静默**漂进安全阀那边，把 ① 类用例变成空转。
        """
        r = _parse(with_refs)
        ref_chars = r["char_count"] - r["body_char_count"]
        ratio = ref_chars / r["char_count"]
        assert 0.10 <= ratio <= 0.40, (
            "夹具文献占 %.1f%%，不在真实区间（13.8%% 均 / 24.0%% 最高）—— "
            "越过 70%% 会让安全阀替测试做决定" % (100 * ratio)
        )


# ═══════════════ ⑥ 声明与实现对得上 ═══════════════


class TestDeclaredMatchesImpl:
    """`skills/research/pdf_parser.yaml` 的 `output_schema` 以前**一个正文字段都没声明**。

    漏的还不止这次的四个：`text` / `char_count` / `text_source` /
    `pages_total` / `pages_parsed` 全部没写，而 `paper_deep_read` 的 prompt
    正逐个插值它们 ⇒ 声明与实现长期对不上，而且没有任何判据看得见。
    """

    def _schema(self):
        import yaml
        y = ROOT / "skills" / "research" / "pdf_parser.yaml"
        return yaml.safe_load(y.read_text(encoding="utf-8"))

    def test_模板插值的字段必须在output_schema里声明(self):
        """少一个声明，就是「引擎/未来的人以为它不存在」的那一类坑。"""
        tpl = (ROOT / "workflows" / "templates" / "paper_deep_read.yaml")
        text = tpl.read_text(encoding="utf-8")
        used = set()
        marker = "${steps.fulltext.result."
        i = 0
        while True:
            i = text.find(marker, i)
            if i < 0:
                break
            j = i + len(marker)
            k = j
            while k < len(text) and (text[k].isalnum() or text[k] == "_"):
                k += 1
            if k > j:
                used.add(text[j:k])
            i = k
        assert used, "模板里一个 ${steps.fulltext.result.X} 都没找到 —— 取法坏了"
        declared = set(self._schema()["output_schema"]["properties"])
        missing = used - declared
        assert not missing, (
            "模板插值了 %s，但 output_schema 没声明 —— 声明与实现对不上：%s"
            % (sorted(used), sorted(missing))
        )

    def test_yaml版本必须与SKILL_VERSION一致(self):
        assert str(self._schema()["version"]) == pp.SKILL_VERSION, (
            "yaml 写 %r、代码写 %r —— 两处对不上，下游按哪个算版本都会错"
            % (self._schema()["version"], pp.SKILL_VERSION)
        )
