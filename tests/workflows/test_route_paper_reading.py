"""论文精读（paper_deep_read）路由层的真实行为钉桩。

## 为什么要这个文件

`workflows/auto_route.py` + `workflows/compose.py` 的护栏已经被
`test_auto_route.py` / `test_compose.py` 覆盖过，但那些用例用的是**假模板**。
本文件用 `workflows/templates/` 里的真实模板（含 paper_deep_read.yaml），
回答一个从没被问过的问题：

    科研用户真的用自然语言说「帮我精读一下这篇论文」时，
    系统到底会不会走到 paper_deep_read？走过去 arxiv_id 抽对没有？
    没给 ID 时会不会拿默认值去精读一篇完全无关的论文？

## 锁的是「路由层」，不是「执行层」

* 路由层 = 选不选这个模板 / params 抽对没有 / 要不要挂起确认
* 执行层 = skill 跑不跑得通（paper_summarizer / paper_review 能不能拿到论文）

**本文件完全不碰执行层**：LLM 是 `FakeLLM`（预设 JSON 字符串），不联网、
不调真模型、不跑 skill。执行层的真模型验证由另一轮负责。

## 已确认的 bug（断言现状，不修）

本文件如实断言当前行为。凡是注释里写了「⚠ 这是 bug」的用例，
锁的是**现状**而不是期望 —— 修 bug 时这条用例会失败，那是预期的。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.auto_route import build_candidates, route  # noqa: E402
from workflows.compose import (  # noqa: E402
    SRC_DEFAULT, SRC_MODEL, build_plan, clear_pending, confirm_plan, hold_plan,
)
from workflows.library import TemplateLibrary  # noqa: E402

TEMPLATES_DIR = _ROOT / "workflows" / "templates"


@pytest.fixture(autouse=True)
def _clean_pending():
    """hold_plan/confirm_plan 写的是模块级全局 _pending。

    本文件有两条用例会真挂起计划，不清就会漏到
    tests/workflows/test_compose_confirm.py 的 pending_count 断言上。
    """
    clear_pending()
    yield
    clear_pending()


# ──────────────────── 离线夹具 ────────────────────

class FakeLLM:
    """按预设返回内容，并记录收到的 system/user 供断言。"""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def chat(self, system: str = "", user: str = "", **kw):
        self.calls.append({"system": system, "user": user})
        return self.reply


@pytest.fixture(scope="module")
def templates():
    """真实的 8 个内置模板（读 YAML，磁盘上，不联网）。

    ⚠ 2026-10-03：原来是 6。新增的是 `repro_bench`（实验复现类，
    `ca49d5d` 加的）—— **加模板时漏跑了这个目录**，fixture 挂了导致
    本模块 70 条用例集体 error，而不是「失败」。
    ⇒ 分目录跑还不够，**目录清单本身也得全**：
    `tests/workflows/` 不在 CLAUDE.md 的回归基线里，一直被漏。

    数量断言的用意不是数数，是「加模板后下面的路由断言要重新核对」。

    ## 核对的结果：现有 70 条**证明不了**「repro_bench 不抢路由」

    路由是 LLM 判准制（`auto_route.route` → `build_candidates` 把模板描述
    喂给模型选），而本模块 70 条断言都用 `_ok(name, conf)` **预先指定了
    模型选哪个模板** ⇒ 它们测的是「模型选完之后引擎怎么用」，
    **不测「模型会不会选错」**。

    所以下面另加了两条结构性判据（`test_每个模板都真的进候选列表` /
    `test_两个experiment模板必须能被区分`）来补这个盲区，
    但「模型实际会选哪个」仍然没有判据 —— 那需要真 LLM。
    """
    # B-019-3 新增 experiment_report：本地材料整理；下方只检验路由器收到候选，
    # 预设模型回复仍不证明模型会正确选择新模板。实际报告执行另有真实引擎验收。
    lib = TemplateLibrary()
    n = lib.load_from_directory(str(TEMPLATES_DIR))
    sources = list(TEMPLATES_DIR.glob('*.yaml'))
    expected = {yaml.safe_load(p.read_text())['name'] for p in sources}
    assert len(expected) == len(sources), "内置模板名称不能重复覆盖"
    assert n == len(sources) and {t.name for t in lib.list()} == expected, "所有真实模板须成功加载"
    return lib.list()


def _ok(name, conf, params=None, reason="r"):
    """模拟路由器模型「判准放行」的输出。"""
    return json.dumps({"use_workflow": True, "name": name,
                       "params": params or {}, "confidence": conf,
                       "reason": reason}, ensure_ascii=False)


def _no_workflow(conf=0.9, reason="不该编排"):
    return json.dumps({"use_workflow": False, "name": None, "params": {},
                       "confidence": conf, "reason": reason}, ensure_ascii=False)


def _route(message, templates, reply, **kw):
    llm = FakeLLM(reply)
    d = route(message, templates, llm, **kw)
    return d, llm


def _item(plan_obj, key):
    """从 Plan.items 里按 key 取那一项（取不到返回 None）。"""
    for i in plan_obj.items:
        if i.key == key:
            return i
    return None


# ════════════════════════════════════════════════════════
# 场景 1：说了 ID —— 最正常的一条路
# ════════════════════════════════════════════════════════

class TestWithArxivId:
    MSG = "帮我精读一下 arxiv 1706.03762 这篇论文"

    def test_routes_to_paper_deep_read(self, templates):
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        assert d.use_workflow is True
        assert d.name == "paper_deep_read"
        assert d.confidence == pytest.approx(0.92)

    def test_arxiv_id_extracted_verbatim(self, templates):
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        assert d.params["arxiv_id"] == "1706.03762"
        # 其余两个参数由模板默认值兜上
        assert d.params["focus"] == "全部"
        assert d.params["max_chars"] == 8000

    def test_does_not_ask_for_confirmation_when_confident(self, templates):
        """置信度够 + 用户真的说了这个 ID → 直接执行，不挂起。

        刻意传 message：这是 chat.py 的真实调用方式
        （`build_plan(decision, _tpls, message=message)`）。
        不传就只能靠「值等不等于默认值」猜 —— 而模板默认值恰好就是
        1706.03762，会把「用户真要读这一篇」误判成「模型编的」而多问一次。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        p = build_plan(d, templates, message=self.MSG)
        assert p.needs_confirmation is False, \
            "用户明确说了 ID 还被拦，是误拦"
        assert p.usable is True
        assert p.template == "paper_deep_read"

    def test_extraction_is_100pct_model_driven(self, templates):
        """⚠ 重要事实：route() 自己**不抽** arxiv ID。

        消息里的 ID 只是被原样拼进提示词，真正填进 params 的全靠模型输出。
        模型抽错或漏抽，路由层没有任何兜底去正则捞一遍。
        """
        _, llm = _route(self.MSG, templates, _ok("paper_deep_read", 0.92, {}))
        user = llm.calls[0]["user"]
        assert "1706.03762" in user, "原消息应完整进提示词"
        # 提示词里给了 paper_deep_read 的完整声明（含 arxiv_id 默认值）
        assert '"name": "paper_deep_read"' in user
        assert '"arxiv_id"' in user


# ════════════════════════════════════════════════════════
# 场景 1b：ID 带前缀 / 带版本号 —— 模板注释明说「不带 arXiv: 前缀」
# ════════════════════════════════════════════════════════

class TestArxivIdForm:
    """paper_deep_read.yaml 的 description 写着「不带 arXiv: 前缀」。

    但**没有任何一层代码执行这条约定**。实测（2026-10-01）：
    _sanitize_params() 只做「key 收敛 + 默认值兜底」，不碰 value 的内容。
    下面每一条都锁现状。

    ⚠ 这是 bug（中等）：用户和模型都极容易带前缀/带版本号。
    带前缀的值会一路传给 paper_summarizer 的 arxiv_id 参数，
    能否解析取决于 skill 内部（执行层，本文件不验证）。
    """

    MSG = "帮我精读一下这篇论文"

    @pytest.mark.parametrize("raw,kept", [
        ("1706.03762", "1706.03762"),
        ("arXiv:1706.03762", "arXiv:1706.03762"),      # ⚠ 原样透传
        ("arxiv:1706.03762", "arxiv:1706.03762"),      # ⚠ 原样透传
        ("1706.03762v5", "1706.03762v5"),              # ⚠ 版本号不剥
        ("https://arxiv.org/abs/1706.03762",
         "https://arxiv.org/abs/1706.03762"),          # ⚠ 整条 URL 原样透传
        (" 1706.03762 ", " 1706.03762 "),              # ⚠ 首尾空格不 strip
    ])
    def test_id_form_is_never_normalised(self, templates, raw, kept):
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": raw}))
        assert d.params["arxiv_id"] == kept

    def test_non_string_id_passes_through_untouched(self, templates):
        """⚠ 模型把 ID 写成数字时，浮点化会丢末位（1706.03762 → 1706.03762 变 1706.0376…）。

        注意 Python 字面量里 1706.03762 本身就是近似值，这里只锁「不转换、
        不校验、不过滤」这个事实。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": 1706.03762}))
        assert isinstance(d.params["arxiv_id"], float)

    def test_empty_string_id_is_not_replaced_by_default(self, templates):
        """⚠ 这是 bug（中等）：空串不是 None，`_sanitize_params` 的
        `raw[k] is not None` 判不出来，于是空串**原样**传给 skill。

        模板本该用默认值的场合反而用了空串。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": ""}))
        assert d.params["arxiv_id"] == ""

    def test_explicit_none_falls_back_to_default(self, templates):
        """对照组：None 会被默认值兜住（这是唯一被兜住的一种）。"""
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": None}))
        assert d.params["arxiv_id"] == "1706.03762"


# ════════════════════════════════════════════════════════
# 场景 2：没给 arXiv ID —— 本次最危险的发现
# ════════════════════════════════════════════════════════

class TestNoArxivIdGiven:
    MSG = "帮我精读一下这篇"

    def test_silently_defaults_to_attention_paper(self, templates):
        """⚠⚠ 这是最危险的一条：**静默拿默认值精读一篇完全无关的论文**。

        现象：用户说「帮我精读一下这篇」，模型判准 paper_deep_read 且置信度
        0.92（够高），但没给 arxiv_id —— `_sanitize_params` 用模板默认值
        1706.03762（Attention Is All You Need）补上，于是系统**直接执行**，
        对着一篇跟用户八竿子打不着的论文做了完整精读流程。

        严重程度：高。影响：用户说「精读这篇」得到一份 Attention 的四维拆解，
        界面上还显示「已编排工作流 · paper_deep_read · 置信度 0.92」+ 绿色成功态。
        """
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read", 0.92, {}))
        assert d.use_workflow is True
        assert d.name == "paper_deep_read"
        assert d.params["arxiv_id"] == "1706.03762"

    def test_default_paper_is_not_asked_to_confirm(self, templates):
        """回归钉（2026-10-01 修复）。

        原断言是 `needs_confirmation is False` —— 那把 B1 这个 bug 钉住了：
        用户没给 ID、模型只填了模板默认值（Attention Is All You Need），
        系统照样跑完整条精读，界面显示「置信度 0.92」+ 绿成功。

        现在模板给 subject 参数标了 `required`，主体参数靠默认值兜着
        就必须挂起让用户确认。`usable` 仍为 True —— 计划本身没坏，
        只是不能闷头跑。
        """
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read", 0.92, {}))
        p = build_plan(d, templates, message=self.MSG)
        assert p.needs_confirmation is True, \
            "用户没给 ID 时静默精读默认那篇论文，是 B1"
        assert p.missing_required == ["arxiv_id"]
        assert p.usable is True
        # 原因必须写给人看，不能只是个布尔
        assert "没有从你的话里提取到" in (p.fallback or "")

    def test_plan_does_mark_the_value_as_default(self, templates):
        """唯一还看得见的一处：`build_plan` 会把来源标成 `default`。

        这是现状里**唯一**的提示，但它挡不住执行（chat.py 的执行分支只看
        `decision.use_workflow`，不看 item.source）。
        """
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read", 0.92, {}))
        p = build_plan(d, templates)
        assert _item(p, "arxiv_id").value == "1706.03762"
        assert _item(p, "arxiv_id").source == SRC_DEFAULT

    def test_no_plan_asks_the_user_which_paper(self, templates):
        """无论默认值、无论来源标注，计划里**没有任何字段**
        能告诉模型「用户其实没说是哪一篇」。
        三项参数全是 default：arxiv_id / focus / max_chars。"""
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read", 0.92, {}))
        p = build_plan(d, templates)
        assert all(i.source == SRC_DEFAULT for i in p.items)

    def test_low_confidence_version_does_get_held(self, templates):
        """对照组：同样的「没给 ID」，模型只给 0.35 置信度时会挂起。

        于是出现一个荒谬的不对称：**越自信越危险** ——
        模型越确信该走精读，越不会问用户「哪一篇」。
        """
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read", 0.35, {}))
        p = build_plan(d, templates)
        assert d.use_workflow is False
        assert p.needs_confirmation is True
        assert p.usable is True
        # 挂起时 arxiv_id 仍然显示为默认值 —— 用户看得到自己没指定
        assert _item(p, "arxiv_id").source == SRC_DEFAULT


# ════════════════════════════════════════════════════════
# 场景 3：贴的是 PDF 路径 / 本地论文，不是 arXiv ID
# ════════════════════════════════════════════════════════

class TestLocalPdfInsteadOfId:
    PATH_MSG = "帮我精读一下 /Users/me/papers/diffusion_survey.pdf"

    def test_paper_deep_read_template_cannot_accept_a_path(self, templates):
        """先说事实：paper_deep_read 的 params 里**没有** path / file 之类。

        三个键 arxiv_id / focus / max_chars，全是给 arXiv ID 用的。
        也就是说用户贴本地 PDF 时，这个模板**在参数层面就不适用**。
        """
        d, llm = _route(self.PATH_MSG, templates,
                        _ok("paper_deep_read", 0.88, {}))
        user = llm.calls[0]["user"]
        seg = user[user.find('"name": "paper_deep_read"'):]
        seg = seg[:seg.find('"name": "paper_ingest"')]
        assert '"path"' not in seg and '"file"' not in seg
        assert set(d.params) == {"arxiv_id", "focus", "max_chars"}

    def test_local_pdf_still_hard_fits_the_arxiv_template(self, templates):
        """⚠ 这是 bug（高）：路由层**没有任何**「这条消息不适合本模板」的检查。

        模型选 paper_deep_read → 照跑，且因为消息里没有可抽的 arXiv ID，
        `arxiv_id` 落回默认 1706.03762。也就是「帮我精读我本地这篇 PDF」
        会被执行成「精读 Attention Is All You Need」。

        `chat.py` 里有个 `_looks_like_path_or_url()` 能识别路径，但那只服务
        **斜杠命令**的参数投递，route() 根本拿不到它。
        """
        d, _ = _route(self.PATH_MSG, templates,
                      _ok("paper_deep_read", 0.88, {}))
        assert d.use_workflow is True
        assert d.name == "paper_deep_read"
        assert d.params["arxiv_id"] == "1706.03762"

    def test_ingest_template_takes_a_path_but_still_does_not_read(self, templates):
        """paper_ingest 收本地 PDF 路径了，但它**入库不精读**。

        2026-10-01 之前这条断言是 `set(d.params) == {"query"}`，钉的是
        「paper_ingest 接不住本地文件」这个**证据**。现在 paper_ingest 改成了
        真正的入库模板（paper_indexer skill），`pdf_paths` 成了它的一等参数，
        那个证据不再成立 —— 但它当时要说明的**缺口依然真实**：
        「本地 PDF → 精读」这条路 6 个内置模板里仍然没有任何一个覆盖。
        （这是路由层的缺口；本地库检索走的是 chat.py 的 retrieve_sources，
        不经过 route()。）

        所以这里更新证据、保留缺口，别让模板重构把这个缺口顺手抹掉。
        """
        d, _ = _route(self.PATH_MSG, templates,
                      _ok("paper_ingest", 0.88, {}))
        assert d.name == "paper_ingest"
        assert "pdf_paths" in d.params
        # 缺口仍在，且要断得准：**收 arxiv_id 的（= 会精读单篇的）只有
        # paper_deep_read，而它不收本地 PDF 路径**。
        # 注意不能写成「没有模板收 pdf_paths」—— method_contrast 也收
        # （它拿本地 PDF 抽指标表），那不是精读。
        deep_readers = [t.name for t in templates
                        if "arxiv_id" in (getattr(t, "spec", {}) or {})
                        .get("params", {})]
        assert deep_readers == ["paper_deep_read"]
        spec = next(t for t in templates if t.name == "paper_deep_read").spec
        assert "pdf_paths" not in (spec.get("params") or {}), \
            "paper_deep_read 若开始收本地 PDF 路径，请在这里补它的路由断言"

    def test_route_has_no_path_awareness_at_all(self, templates):
        """锁一个结构性事实：route() 对路径/URL/附件**零感知**。

        消息里有没有路径，对 route() 没有任何区别 —— 它既不拦，也不改道。
        """
        with_path, _ = _route(self.PATH_MSG, templates,
                              _ok("paper_deep_read", 0.88, {}))
        without_path, _ = _route("帮我精读一下这篇论文", templates,
                                 _ok("paper_deep_read", 0.88, {}))
        assert with_path.to_dict() == without_path.to_dict()


# ════════════════════════════════════════════════════════
# 场景 4：「精读」+「2024 年的扩散模型论文」—— 一句话里两种意图
# ════════════════════════════════════════════════════════

class TestAmbiguousIntent:
    MSG = "帮我精读一下这篇 2024 年的扩散模型论文"

    @pytest.mark.parametrize("name", [
        "paper_deep_read", "daily_paper_digest", "literature_map",
        "method_contrast", "citation_audit", "paper_ingest",
    ])
    def test_any_candidate_wins_at_equal_confidence(self, templates, name):
        """⚠ 结构性事实：route() 对「一句话里的混合意图」**没有任何仲裁**。

        同一句话、同样 0.9 置信度，模型选哪个模板 route() 就走哪个 ——
        连唯一带 arXiv ID 参数的 paper_deep_read 和走 arXiv 检索的
        daily_paper_digest 都会被同样放行，route() 不做任何区分。

        于是「精读」落到 daily_paper_digest（检索+摘要多篇）、
        落到 literature_map（领域全貌扫描）都能正常执行，用户看不出差别。
        """
        d, _ = _route(self.MSG, templates, _ok(name, 0.9, {}))
        assert d.use_workflow is True
        assert d.name == name
        assert d.fallback is None

    def test_mixed_intent_into_digest_gets_default_topic(self, templates):
        """混合意图落到 daily_paper_digest 时，用户明说的「扩散模型」也可能丢。

        模型没给 topic → 模板默认值 "machine learning" 补上。
        与场景 2 是同一个「默认值静默顶掉用户真实意图」的病根，
        只是这次丢的是主题而不是论文。
        """
        d, _ = _route(self.MSG, templates, _ok("daily_paper_digest", 0.9, {}))
        assert d.params["topic"] == "machine learning"

    def test_confidence_is_the_only_tiebreaker(self, templates):
        """回归钉（2026-10-01 修复）。

        原断言是「0.61 执行、0.59 挂起」—— 那把 B2 钉住了：
        挂不挂起纯看模型有多自信，与「参数是不是真的」无关，
        于是**越自信越危险**（0.92 闷头跑，0.35 反而问用户）。

        现在置信度不再���唯一判据：主体参数靠默认值兜着时，
        0.61 和 0.59 都会挂起 —— 判据换成了「用户到底说了什么」。
        置信度低仍然挂起（那一条没退化），两者是 or 的关系。
        """
        hi, _ = _route(self.MSG, templates,
                       _ok("paper_deep_read", 0.61, {}))
        lo, _ = _route(self.MSG, templates,
                       _ok("paper_deep_read", 0.59, {}))
        assert build_plan(hi, templates, message=self.MSG).needs_confirmation is True
        assert build_plan(lo, templates, message=self.MSG).needs_confirmation is True
        # 对照：置信度低这一条判据本身没被削弱
        with_id, _ = _route(self.MSG, templates,
                            _ok("paper_deep_read", 0.59, {"arxiv_id": "1706.03762"}))
        assert build_plan(with_id, templates, message=self.MSG).needs_confirmation is True


# ════════════════════════════════════════════════════════
# 场景 5：低置信挂起路径对 paper_deep_read 是否成立
# ════════════════════════════════════════════════════════

class TestLowConfidenceHold:
    MSG = "帮我精读一下这篇论文"

    def test_hold_path_is_reachable_for_paper_deep_read(self, templates):
        """成立。tentative_name + tentative_params 让挂起路径真的能走到。"""
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.35,
                          {"arxiv_id": "2401.12345", "focus": "实验设计"}))
        assert d.use_workflow is False
        assert d.name is None, "判准不放行时 name 必须是 None"
        assert d.tentative_name == "paper_deep_read"
        assert d.tentative_params["arxiv_id"] == "2401.12345"

    def test_held_items_show_arxiv_id_with_source(self, templates):
        """挂起时 arxiv_id **在** items 里，且标了来源 —— 用户能看到是哪一篇。

        这是「用户得看到『我要精读的是哪一篇』才可能确认」这条要求的答案：
        满足。label 退化成英文 key（见下一条）。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.35, {"arxiv_id": "2401.12345"}))
        p = build_plan(d, templates)
        it = _item(p, "arxiv_id")
        assert it is not None
        assert it.value == "2401.12345"
        assert it.source == SRC_MODEL
        assert it.editable is True, "挂起时必须可改，否则用户没法纠正 ID"

    def test_held_plan_is_confirmable_end_to_end(self, templates):
        """挂起 → 确认 → 拿到可执行参数，整条链在 paper_deep_read 上成立。"""
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.35, {"arxiv_id": "2401.12345"}))
        p = build_plan(d, templates)
        pid = hold_plan(p)
        got = confirm_plan(pid)
        assert got["template"] == "paper_deep_read"
        assert got["params"]["arxiv_id"] == "2401.12345"

    def test_user_can_override_arxiv_id_at_confirm_time(self, templates):
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.35, {"arxiv_id": "1706.03762"}))
        p = build_plan(d, templates)
        pid = hold_plan(p)
        got = confirm_plan(pid, {"arxiv_id": "2401.99999"})
        assert got["params"]["arxiv_id"] == "2401.99999"

    def test_param_label_degrades_to_english_key(self, templates):
        """⚠ 这是 bug（低，界面可读性）：`arxiv_id` 的 label 显示成 `arxiv_id`。

        `_param_label()` 会取 description 括号前的中文主干，长度超 12 就退回 key。
        「要精读的论文 arXiv ID」正好 13 字 → 整条退回 key，
        于是精读计划的参数区里三个标签全是英文裸 key。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.35, {"arxiv_id": "2401.12345"}))
        p = build_plan(d, templates)
        assert _item(p, "arxiv_id").label == "arxiv_id"
        assert _item(p, "focus").label == "focus"
        assert _item(p, "max_chars").label == "max_chars"

    def test_hallucinated_name_never_becomes_tentative(self, templates):
        """幻觉模板名 + 低置信度：不进 tentative，直接按幻觉处理。

        顺序上校验先于阈值判断（auto_route.py 里 `name not in known` 在
        `conf < min_confidence` 之前），所以挂起路径只对**真实存在**的
        模板名开放。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deepread", 0.3, {"arxiv_id": "1"}))
        p = build_plan(d, templates)
        assert d.tentative_name is None
        assert d.hallucinated_name == "paper_deepread"
        assert p.template is None
        assert p.usable is False
        assert p.needs_confirmation is False
        assert "paper_deepread" in p.hallucinated_name

    def test_hallucinated_name_with_high_confidence_same_outcome(self, templates):
        d, _ = _route(self.MSG, templates, _ok("paper_deep_read_v2", 0.95, {}))
        p = build_plan(d, templates)
        assert p.usable is False
        assert p.hallucinated_name == "paper_deep_read_v2"


# ════════════════════════════════════════════════════════
# 场景 6：路由前置护栏对「精读」类短句的影响
# ════════════════════════════════════════════════════════

class TestPreRouteGuards:
    """`_MIN_SUBSTANTIVE_LEN = 6` + 寒暄正则，在调 LLM 之前就拦。

    科研用户在对话框里敲的往往很短，这里锁住分界线。
    """

    @pytest.mark.parametrize("msg,llm_called", [
        ("精读", False),           # 2 字
        ("帮我读", False),          # 3 字
        ("精读这篇", False),        # 4 字
        ("读一下这篇", False),      # 5 字
        ("帮我读一下", False),      # 5 字
        ("帮我读这篇", False),      # 5 字
        ("读这篇论文", False),      # 5 字
        ("帮我读一下这篇", True),   # 7 字 —— 补两个字才够线
        ("精读这篇论文", True),     # 6 字 —— 刚好过线
        ("帮我精读这篇", True),      # 6 字
        ("帮我精读一下这篇", True),   # 8 字
    ])
    def test_length_guard_boundary(self, templates, msg, llm_called):
        """⚠ 这是 bug（中等）：≤5 字的「精读」类短句**连模型都不调**。

        「精读这篇」是科研用户非常自然的一句，却因为 4 < 6 直接不编排。
        用户看到的是普通对话里模型自己瞎答，没有任何解释。
        """
        d, llm = _route(msg, templates, _ok("paper_deep_read", 0.99, {}))
        assert len(llm.calls) == (1 if llm_called else 0)
        assert d.use_workflow is llm_called
        if not llm_called:
            assert d.fallback == "消息过短或属于寒暄，没有可编排的任务"
            assert d.name is None

    def test_gate_is_reasoning_mode_max_only(self):
        """锁一个前置事实：整条自动路由只在 reasoning_mode == "max" 时尝试。

        不是 route() 内部的判据，而是 chat.py 的调用门禁 ——
        默认档（default）下，用户说「帮我精读一下这篇论文」**根本不会**
        走到 route()，也就永远不会出现本文档记录的任何行为。
        """
        from app.backend.chat import resolve_reasoning

        assert resolve_reasoning("max") == "max"
        assert resolve_reasoning("ultra") == "max", "旧三档的 ultra 映射到 max"
        assert resolve_reasoning("default") != "max"
        assert resolve_reasoning("high") != "max"
        assert resolve_reasoning("off") != "max"
        assert resolve_reasoning(None) != "max"


# ════════════════════════════════════════════════════════
# 场景 7：模型抽风时的降级
# ════════════════════════════════════════════════════════

class TestDegradation:
    MSG = "帮我精读一下这篇论文"

    @pytest.mark.parametrize("params", [
        [1, 2],            # 列表
        "1706.03762",       # 字符串
        None,               # null
        "  ",               # 空白串
    ])
    def test_non_dict_params_all_fall_back_to_defaults(self, templates, params):
        """params 不是 dict → 整包丢弃，全用默认值。

        于是「模型抽风」和「模型说『用户没给 ID』」在结果上**完全一样**：
        都是 arxiv_id=1706.03762。故障不可区分。
        """
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92, params))
        assert d.params["arxiv_id"] == "1706.03762"

    def test_extra_keys_are_dropped(self, templates):
        d, _ = _route(self.MSG, templates,
                      _ok("paper_deep_read", 0.92,
                          {"arxiv_id": "2401.1", "path": "/tmp/a.pdf", "evil": 1}))
        assert "path" not in d.params
        assert "evil" not in d.params
        assert set(d.params) == {"arxiv_id", "focus", "max_chars"}

    def test_model_says_no_workflow(self, templates):
        d, _ = _route(self.MSG, templates, _no_workflow(0.9))
        assert d.use_workflow is False
        assert d.name is None
        p = build_plan(d, templates)
        assert p.template is None
        assert p.usable is False
        assert p.needs_confirmation is False, "明确说不编排时不该再挂起"

    def test_use_workflow_true_but_name_null_is_downgraded(self, templates):
        """⚠ 模型说「要编排」但没给名字 → 判准不放行，且**不留任何模板线索**。

        与幻觉名不同，这里连 hallucinated_name 都是 None，
        界面上只能看到「本次未走工作流编排」，无从判断模型当时想干什么。
        """
        reply = json.dumps({"use_workflow": True, "name": None, "params": {},
                            "confidence": 0.95, "reason": "r"})
        d, _ = _route(self.MSG, templates, reply)
        assert d.use_workflow is False
        assert d.hallucinated_name is None
        p = build_plan(d, templates)
        assert p.template is None
        assert p.hallucinated_name is None

    def test_malformed_json_falls_back_without_calling_again(self, templates):
        llm = FakeLLM("我觉得应该走 paper_deep_read")
        d = route(self.MSG, templates, llm)
        assert d.use_workflow is False
        assert d.fallback == "路由模型输出不是合法 JSON"
        assert len(llm.calls) == 1, "解析失败不应重试第二次"

    def test_llm_raising_exception_is_swallowed(self, templates):
        """路由器炸了 → 退回普通对话，不影响用户提问。"""
        class Boom:
            def chat(self, *a, **kw):
                raise RuntimeError("ollama 挂了")

        d = route(self.MSG, templates, Boom())
        assert d.use_workflow is False
        assert "路由判断异常" in d.fallback

    def test_no_llm_means_no_routing(self, templates):
        d = route(self.MSG, templates, None)
        assert d.use_workflow is False
        assert d.fallback == "没有可用的 LLM，无法判断"


# ════════════════════════════════════════════════════════
# 场景 8：候选列表本身 —— 6 个模板里跟「读论文」沾边的都有谁
# ════════════════════════════════════════════════════════

class TestCandidateSet:
    def test_all_six_templates_reach_the_router_prompt(self, templates):
        d, llm = _route("帮我精读一下这篇论文", templates,
                        _ok("paper_deep_read", 0.9, {}))
        user = llm.calls[0]["user"]
        for t in templates:
            assert '"name": "%s"' % t.name in user, "%s 没进候选" % t.name

    def test_three_templates_mention_reading(self, templates):
        """精读意图的候选竞争者：paper_deep_read（单篇）/ paper_ingest（入库）/
        daily_paper_digest（多篇摘要）。模型要在这三者之间选，route() 不仲裁。

        断的是「这三个模板都进了候选」，不是描述的具体措辞 ——
        paper_ingest 的 description 在 2026-10-01 从
        「搜索论文、下载 PDF 到 workspace、建立索引」改成了
        「把本地已有的 PDF 论文建索引入库…（不下载，需要你先把 PDF 放好）」：
        仓库里从来没有下载能力，旧措辞是本轮一直在消灭的那种做不到的承诺。
        """
        d, llm = _route("帮我精读一下这篇论文", templates,
                        _ok("paper_deep_read", 0.9, {}))
        user = llm.calls[0]["user"]
        assert "单篇论文精读" in user
        assert "把本地已有的 PDF 论文建索引入库" in user
        assert "搜索指定主题的最新论文并生成摘要" in user
        # 入库模板不得再对外承诺下载
        assert "下载 PDF 到 workspace" not in user

    def test_only_paper_deep_read_has_arxiv_id_param(self, templates):
        """6 个模板里只有 paper_deep_read 收 arxiv_id ——
        别的模板想深挖单篇论文都没有对应的参数入口。"""
        holders = [t.name for t in templates
                   if "arxiv_id" in (getattr(t, "spec", {}) or {})
                   .get("params", {})]
        assert holders == ["paper_deep_read"]

    def test_default_arxiv_id_is_attention_paper(self, templates):
        """钉住默认值的具体身份：它就是 1706.03762。

        场景 2 的 bug 之所以严重，正是因为这个默认值是全世界最有名的那篇 ——
        用户拿到一份言之凿凿的「四维拆解」时，完全看不出它读的根本不是
        自己说的那篇。
        """
        d, _ = _route("帮我精读一下这篇", templates,
                      _ok("paper_deep_read", 0.92, {}))
        assert d.params["arxiv_id"] == "1706.03762"


# ════════════════════════════════════════════════════════
# 回归（2026-10-01）：required 主体参数的确认判据
#
# 这组是 B1/B2 的正向锁：值有没有出现在**用户原话里**才是判据，
# 不是「值等不等于默认值」也不是「模型有多自信」。
# ════════════════════════════════════════════════════════


class TestRequiredSubjectParam:
    """没有 message 时只能退回弱判断；那会多问一句，但不会漏拦。"""

    def test_用户原话里有这个ID_不拦(self, templates):
        msg = "帮我精读一下 arxiv 1706.03762 这篇论文"
        d, _ = _route(msg, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        p = build_plan(d, templates, message=msg)
        assert p.needs_confirmation is False
        assert p.missing_required == []

    def test_用户原话里没有这个ID_拦(self, templates):
        """B1 复现：用户只说「精读一下这篇」，模型填了模板默认值。"""
        msg = "帮我精读一下这篇"
        d, _ = _route(msg, templates,
                      _ok("paper_deep_read", 0.92,
                          {"arxiv_id": "1706.03762", "focus": "全部"}))
        p = build_plan(d, templates, message=msg)
        assert p.needs_confirmation is True
        assert p.missing_required == ["arxiv_id"]

    def test_置信度高也不能绕过(self, templates):
        """越自信越危险 —— 0.99 同样得拦。"""
        msg = "帮我精读一下这篇"
        d, _ = _route(msg, templates,
                      _ok("paper_deep_read", 0.99, {"arxiv_id": "1706.03762"}))
        assert build_plan(d, templates, message=msg).needs_confirmation is True

    def test_没有message时保守拦截_宁可多问一句(self, templates):
        """拿不到原话就只能退回「值==默认值」的弱判断。
        代价是多问一次，方向是安全的；反过来（默认放行）会漏拦。"""
        d, _ = _route("帮我精读一下 arxiv 1706.03762", templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        assert build_plan(d, templates).needs_confirmation is True

    def test_非required参数靠默认值_不拦(self, templates):
        """literature_map 的 max_results/workdir/bib_out 默认是正常调参，
        不能因为它们靠默认值兜就把用户拦下来。"""
        msg = "帮我调研扩散模型的可控生成"
        d, _ = _route(msg, templates,
                      _ok("literature_map", 0.9,
                          {"topic": "扩散模型可控生成", "max_results": 8}))
        p = build_plan(d, templates, message=msg)
        assert p.needs_confirmation is False
        assert p.missing_required == []

    def test_literature_map_缺topic_拦(self, templates):
        msg = "帮我看看最近有什么新论文"
        d, _ = _route(msg, templates,
                      _ok("literature_map", 0.9, {"max_results": 8}))
        p = build_plan(d, templates, message=msg)
        assert p.needs_confirmation is True
        assert p.missing_required == ["topic"]

    def test_兜底原因不能以分号开头(self, templates):
        """`plan.fallback or ""` + 「；…」会在没有原文时拼出「；arxiv_id…」，
        界面上凭空多个分号。"""
        msg = "帮我精读一下这篇"
        d, _ = _route(msg, templates,
                      _ok("paper_deep_read", 0.92, {"arxiv_id": "1706.03762"}))
        p = build_plan(d, templates, message=msg)
        assert not (p.fallback or "").startswith("；")

    def test_required标记必须透传到items(self, templates):
        """前端/排查都靠它；不透传等于这个机制没生效。"""
        d, _ = _route("帮我调研扩散模型", templates,
                      _ok("literature_map", 0.9, {"topic": "扩散模型"}))
        p = build_plan(d, templates, message="帮我调研扩散模型")
        by_key = {it.key: it for it in p.items}
        assert by_key["topic"].required is True
        assert by_key["max_results"].required is False
        assert by_key["topic"].to_dict()["required"] is True


# ══════════════════════════════════════════════════════════════
# 加模板带来的盲区：现有用例**证明不了**新模板不抢路由
# ══════════════════════════════════════════════════════════════
#
# `repro_bench`（`ca49d5d` 加的实验复现模板）与 `method_contrast`
# **category 都是 `experiment`，语义也相邻**：
#     method_contrast  比论文里**已经有的**表格
#     repro_bench      把代码**跑起来** + 跑自己的 benchmark
# 「复现这篇论文的数字」这句话，两边都能沾边。
#
# 而本模块 70 条断言都用 `_ok(name, conf)` 预先指定了模型选哪个，
# 所以它们全绿**不等于**路由没被影响 —— 那是两个问题。
# 下面两条只能锁结构，锁不住「模型实际会选哪个」。

class TestNewTemplateDoesNotHijackRouting:

    def test_每个模板都真的进候选列表(self, templates):
        """模板没进候选 = 路由器根本看不见它 = 静默不可达。

        这类失效本项目吃过好几次（组件没挂、端点没调用方）。"""
        cands = build_candidates(templates)
        names = {c["name"] for c in cands}
        for t in templates:
            assert t.name in names, f"模板 {t.name} 没进候选列表（路由器看不见它）"
        assert "repro_bench" in names

    def test_每个候选都必须有非空描述(self, templates):
        """描述为空 ⇒ 模型无从判断，只能瞎猜或永不选它。"""
        for c in build_candidates(templates):
            assert (c.get("description") or "").strip(), \
                f"模板 {c['name']} 的 description 是空的 —— 路由器没得依据"

    def test_两个experiment模板必须能被区分(self, templates):
        """同 category + 语义相邻 ⇒ 给模型的材料必须能区分它们。

        判据只到**结构**这一层（描述不同、步骤构成不同）。
        **「模型实际会选哪个」这里没有判据** —— 那需要真 LLM。

        ⚠ 第一版我用关键词猜（`'对照' in desc` / `'复现' in desc`），
        结果两条都红 —— `method_contrast` 的实际描述是
        「方法对比：两路文献检索 → 本地 PDF 指标表归一化对比 → …」，
        一个关键词都没有。**凭印象写断言 = 判据与现实脱钩。**"""
        by = {c["name"]: c for c in build_candidates(templates)}
        mc, rb = by["method_contrast"], by["repro_bench"]
        assert mc["description"] != rb["description"], \
            "两个 experiment 模板描述相同，模型无从区分"
        assert len(rb["description"]) >= 20, \
            "复现模板的描述太短，模型分不出它和方法对照的差别"
        # 更结构的一条：两者做的**动作**必须不同
        # （一个读 PDF 表格，一个真的跑代码 + 跑 benchmark）
        assert mc["step_types"] != rb["step_types"], \
            f"两个模板的步骤构成相同：{mc['step_types']} vs {rb['step_types']}"

    def test_候选里不能出现引擎跑不了的步骤类型(self, templates):
        """模型会看到全部候选；若某个候选含未实现的步骤类型，
        模型仍可能选中它，然后引擎在**加载期**才报错 ——
        用户已经等了一次 LLM 才拿到失败。"""
        from workflows.engine import _IMPLEMENTED_STEP_TYPES
        ok_types = set(_IMPLEMENTED_STEP_TYPES) | {None}
        for c in build_candidates(templates):
            for t in c["step_types"]:
                assert t in ok_types, (
                    f"模板 {c['name']} 含引擎未实现的步骤类型 {t!r}，"
                    f"已实现的是 {sorted(x for x in _IMPLEMENTED_STEP_TYPES)}")
