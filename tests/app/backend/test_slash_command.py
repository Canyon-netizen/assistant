"""斜杠命令：把 skills/ 里躺着的 90+ 个 skill 真正接到对话上。

背景：前端有一堆「⚡ /arxiv_search xxx」的按钮，但后端从来没有一处解析斜杠命令
——"/arxiv_search xxx" 被原样当成聊天消息发给 LLM，点「使用」等于什么都没发生
（2026-09-30 定位）。这里钉住新链路的行为。

注意：这个文件属于 tests/app/，必须和 tests/ 分进程跑（CLAUDE.md 记录过
test_skill_auto.py 的全局 mock 泄漏会让一把梭的数字完全不可信）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.backend import chat  # noqa: E402


# ──────────────────── parse_slash_command ────────────────────


@pytest.mark.parametrize("msg,expected", [
    ("/arxiv_search RAG", ("arxiv_search", "RAG")),
    ("  /citation_check  见 https://x  ", ("citation_check", "见 https://x")),
    ("/pdf_parser", ("pdf_parser", "")),
    ("/risk_var.var_stresstest x", ("risk_var.var_stresstest", "x")),
    ("/budget.create_plan 存钱", ("budget.create_plan", "存钱")),
])
def test_parse_recognizes_commands(msg, expected):
    assert chat.parse_slash_command(msg) == expected


@pytest.mark.parametrize("msg", [
    "帮我搜一下论文",          # 普通中文
    "",                        # 空
    "   ",                     # 空白
    "/tmp/foo",                # 路径不是命令（tmp 不是 skill，但这是"像命令"的输入）
    "看这个：/arxiv_search",    # 斜杠不在开头
    "line1\n/arxiv_search",    # 多行
])
def test_parse_rejects_non_commands(msg):
    # /tmp/foo 会返回 ("tmp", "/foo") —— 它"像"一个命令名，交给注册表去判 not_found
    # 才对（静默当成聊天消息会让用户看不到"命令名打错了"）。这里只断言不含空格的
    # 纯文本一律返回 None。
    if msg in ("/tmp/foo",):
        assert chat.parse_slash_command(msg) == ("tmp", "/foo")
    else:
        assert chat.parse_slash_command(msg) is None


def test_parse_does_not_need_registry():
    """解析阶段不许碰注册表 —— 否则每条普通消息都会把 90 个模块全 import 一遍。"""
    # 没有 monkeypatch：真调一次，证明它不会去扫描
    assert chat.parse_slash_command("你好") is None


# ──────────────────── _build_slash_payload ────────────────────


class _Reg:
    def __init__(self, meta):
        self._meta = meta

    def get_metadata(self, name):
        return self._meta.get(name, {})


_META = {
    "arxiv_search": {"inputs": {"query": {"required": True},
                                 "max_results": {"required": False}}},
    "citation_check": {"inputs": {"text": {"required": True},
                                  "context": {"required": False}}},
    "pdf_parser": {"inputs": {"source": {"required": True},
                              "source_value": {"required": True},
                              "pages": {"required": False}}},
    "paper_summarizer": {"inputs": {"text": {"required": False},
                                    "path": {"required": False},
                                    "arxiv_id": {"required": False}}},
}


@pytest.mark.parametrize("name,args,expected", [
    # 唯一必填 → 路由过去
    ("arxiv_search", "RAG 综述", {"query": "RAG 综述"}),
    ("citation_check", "见 https://arxiv.org/abs/1706.03762",
     {"text": "见 https://arxiv.org/abs/1706.03762"}),
    # 没有必填 → 按偏好顺序挑（path 优先于 query？见 _SLASH_ARG_PREFERENCE）
    ("paper_summarizer", "/tmp/p.pdf", {"path": "/tmp/p.pdf"}),
    # 多个必填且给了 key=value → 显式指定
    ("pdf_parser", "source=url source_value=https://a/b.pdf",
     {"source": "url", "source_value": "https://a/b.pdf"}),
    # key=value 带类型
    ("pdf_parser", "source=url source_value=https://a/b.pdf pages=3",
     {"source": "url", "source_value": "https://a/b.pdf", "pages": 3}),
    ("pdf_parser", "a=true", {"a": True}),
    # 空参数
    ("arxiv_search", "", {}),
    ("arxiv_search", "   ", {}),
    # 没有 metadata 的 skill → 退回 query
    ("unknown_skill", "随便什么", {"query": "随便什么"}),
])
def test_build_payload(name, args, expected):
    assert chat._build_slash_payload(_Reg(_META), name, args) == expected


def test_build_payload_keeps_value_with_spaces_intact():
    """值里有空格/斜杠时不能被拆开 —— 引文核查的输入天然就是一句话。"""
    out = chat._build_slash_payload(_Reg(_META), "citation_check",
                                    "Vaswani et al. 2017 提出了 Transformer")
    assert out == {"text": "Vaswani et al. 2017 提出了 Transformer"}


# ──────────────────── Markdown 渲染 ────────────────────


def test_render_list_as_table():
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A Paper", "authors": "X", "year": 2024, "url": "http://a"},
    ])
    assert "| 标题 | 作者 | 年份 | 链接 |" in md
    assert "---" in md
    assert "A Paper" in md


def test_render_switches_to_list_when_cells_are_long():
    """摘要这种长文本不能进表格。

    浏览器实测（2026-09-30）：5 列表格 + 160 字符摘要，在 630px 宽的气泡里
    摘要列被压到一个字宽，整块没法读。所以带长文本时改渲染成一条一块。
    """
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "AR-RAG", "abstract": "长摘要" * 60, "year": 2025},
    ])
    assert "| " not in md, "长文本时不该再出表格"
    assert "**1. AR-RAG**" in md
    assert "**摘要**" in md


def test_render_list_mode_does_not_duplicate_title():
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "AR-RAG", "abstract": "长摘要" * 60},
    ])
    assert md.count("AR-RAG") == 1, f"标题重复出现了：{md[:200]}"


def test_render_short_cells_stay_a_table():
    """短字段（年份/被引/分类）进表格仍然最清楚，别一刀切改成列表。"""
    md = chat._render_skill_markdown("x", [
        {"title": "A", "year": 2024, "category": "cs.CL", "count": 12},
    ])
    assert "| 标题 | 年份 | 类别 | 数量 |" in md
    assert "**1. " not in md


def test_render_escapes_pipe_so_table_survives():
    """摘要里出现 | 会把 Markdown 表格劈成两半。"""
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A|B", "abstract": "x|y"},
    ])
    rows = [l for l in md.splitlines() if l.startswith("| ")]
    assert len(rows) == 3                       # 表头 + 分隔行 + 1 行数据
    for line in rows:
        # 2 列的表：3 个结构性竖线；数据行里多出来的竖线必须已被转义
        unescaped = line.count("|") - line.count("\\|")
        assert unescaped == 3, f"竖线没转义好：{line!r}"
    assert "A\\|B" in md and "x\\|y" in md


def test_render_truncates_long_abstract():
    md = chat._render_skill_markdown("arxiv_search", [{"abstract": "长" * 5000}])
    assert "…" in md
    assert len(md) < 1000


def test_render_limits_rows_and_says_so():
    md = chat._render_skill_markdown("arxiv_search",
                                     [{"title": f"p{i}"} for i in range(30)])
    assert "共 30 条" in md
    assert "前 8 条" in md


def test_render_error_dict():
    md = chat._render_skill_markdown("x", {"error": "boom"})
    assert "执行失败" in md and "boom" in md


def test_render_empty():
    assert chat._render_skill_markdown("x", []) == "（没有结果）"
    assert chat._render_skill_markdown("x", None) == "（无输出）"


# ── 降级告警必须真的出现在界面上（2026-10-04）──────────────────
#
# 为什么这组判据存在：`enrichment_warning` 这个键
# `grep -rn` 实测**只有一处写入 + 一条测试读**，产品里零消费方。
# skill 算好了「S2 被限流、这次没按引用数过滤」，
# 渲染层的列筛选只看 `_SKILL_FIELD_LABELS`，它不在里面 ⇒ 被丢掉。
# ⇒ 算对了也等于没说。这与 `msg.error` 是同一族（见
#   `tests/app/backend/test_skill_failure_reason.py`）。

WARN = "S2 限流，没按引用数过滤"


def test_render_列表里的降级告警要出现在界面上():
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A", "year": 2024, "enrichment_warning": WARN},
        {"title": "B", "year": 2023, "enrichment_warning": WARN},
    ])
    assert WARN in md, "降级告警被渲染层丢掉了：%r" % md
    # 重复 20 遍横幅既占地方又让人以为有 20 个问题
    assert md.count("S2 限流") == 1, "同一句告警重复了 %d 次" % md.count("S2 限流")


def test_render_告警必须在最上面且与表格隔开():
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A", "arxiv_id": "2301.00001", "enrichment_warning": WARN},
    ])
    assert md.lstrip().startswith(">"), "告警不在开头：%r" % md[:80]
    # ⚠ 第一版横幅末尾少了 \n\n，表格首行被粘进引用块：
    #     `> ⚠️ …原始命中| arXiv ID | 标题 |`
    #   这条只有看**输出**才发现得了，看代码是看不出来的。
    assert "\n\n|" in md, "告警与表格之间没有空行，整块会被当成一行：%r" % md


def test_render_没有告警时不得凭空多一条():
    md = chat._render_skill_markdown("arxiv_search", [{"title": "A", "year": 2024}])
    assert "⚠" not in md
    assert not md.lstrip().startswith(">")


def test_render_告警键不得占掉一列表格():
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A", "arxiv_id": "2301.00001", "enrichment_warning": WARN},
    ])
    head = md.splitlines()[2]        # 跳过横幅 + 空行
    assert head.startswith("| ") and head.endswith(" |"), head
    assert "enrichment_warning" not in head, "告警混进表头了：%r" % head


def test_render_宽松模式不许把降级说明当成一条结果():
    """变异「渲染层不摘 `*_warning`」唯一能被断到的地方。

    为什么表头那条断不到：`cols` 是 `[k for k in keys if k in _SKILL_FIELD_LABELS]`
    筛出来的，而 `enrichment_warning` 本来就不在白名单里
    ⇒ 摘不摘，表头都一样。**一个守卫扣在永远不会变的量上。**

    真正会变的是「没有已知字段」那条兜底路径：
    它取 `next((str(v) for v in it.values() if v), "(空)")` 当标题 ——
    不摘的话，**降级说明就会被当成一条结果**显示出来。
    所以夹具把告警键**放在前面**（dict 保序），摘与不摘的差别才显出来。
    """
    md = chat._render_skill_markdown("x", [
        {"enrichment_warning": "请注意：本次结果未经筛选", "weird": "真正的结果"},
    ])
    assert "- 真正的结果" in md, "宽松模式把告警当成了条目：%r" % md
    for line in md.splitlines():
        if line.startswith("- "):
            assert "请注意" not in line, "降级说明被渲染成了一条结果：%r" % line


def test_render_长文本列表模式下告警同样要出现():
    """三条返回路径（表格 / 长文本列表 / 无已知字段）都要带横幅。"""
    md = chat._render_skill_markdown("arxiv_search", [
        {"title": "A", "abstract": "很长" * 60, "enrichment_warning": WARN},
    ])
    assert WARN in md and md.lstrip().startswith(">")


def test_render_无已知字段的宽松模式也要带横幅():
    md = chat._render_skill_markdown("x", [{"weird": "v", "enrichment_warning": WARN}])
    assert WARN in md and md.lstrip().startswith(">")
    assert "- v" in md


def test_render_告警不得自己转义_转义是前端整段做的():
    """⚠ 这一条第一版写反了，而且是我自己写的。

    我先写的是「告警内容要转义」，跑出来红：
        '> ⚠️ <img src=x onerror=alert(1)>'
    然后去看 `_md_escape` —— 它只转义 `\\` `|` 和换行，**不转义 HTML**。

    去读下游才看清：`chat.js:731` 是 `let h = escapeHtml(text);`
    —— markdown 渲染器**先对整段输入转义**，再跑它自己的转换。
    ⇒ 整条链本来就安全，后端再转一次是**双重转义**，
      气泡里会显示字面量 `&lt;img` —— 那是在破坏显示，
      而不是一个"更安全"的产品。

    ⇒ 所以后端该守的不变量是**反的**：**别自己转义**，
      把这个决定留给唯一的转义点。
    """
    md = chat._render_skill_markdown("x", [
        {"title": "A", "enrichment_warning": "<img src=x onerror=alert(1)>"}])
    assert "&lt;img" not in md, (
        "后端提前转义了 —— 下游 chat.js:731 会对整段再转义一次，"
        "气泡里会显示字面量 &lt;img：%r" % md)
    assert "<img" in md, "后端把原文改掉了：前端那一转义就没得转了"
    # 真正验「不漏标签」的地方在渲染层，见
    # app/frontend/tests/papers_ui.test.mjs 的
    # 「★ 上下文必须转义，不能把原文里的标签当 HTML 注进去」


def test_收集告警_只认后缀且去重保序():
    got = chat._collect_skill_warnings([
        {"a_warning": "一号"}, {"b_warning": "二号"}, {"a_warning": "一号"},
        {"title": "不是告警"}, {"c_warning": ""}, "非 dict",
    ])
    assert got == ["一号", "二号"], got



def test_render_nested_dict_does_not_crash():
    """嵌套 dict 必须能渲染 —— 曾经在这里有个变量名笔误（kk vs kkk），
    抛 NameError 把整次成功的 skill 执行报成了失败。"""
    md = chat._render_skill_markdown("citation_check", {
        "valid": True,
        "stats": {"total": 1, "errors": 0},
        "issues": [{"type": "x", "msg": "y"}],
    })
    assert "统计" in md
    assert "合计=1" in md          # total 走了中文标签，不是原样 total=1
    assert "问题" in md


def test_render_never_raises():
    """任何形状都不能让渲染抛出去。"""

    class Weird:
        def __str__(self):
            raise RuntimeError("炸了")

        def __repr__(self):
            return "<Weird>"

    md = chat._render_skill_markdown("x", {"valid": Weird()})
    assert isinstance(md, str) and md


def test_render_list_value_joins_instead_of_repr():
    """arXiv 的 authors 是字符串数组。直接 str() 会显示成
    `['Michael Fuest', 'Pingchuan Ma', ...]`（浏览器实测踩到过）。"""
    md = chat._render_skill_markdown("arxiv_search", [{
        "title": "X", "authors": ["Michael Fuest", "Pingchuan Ma"], "year": 2024,
    }])
    assert "['" not in md and "']" not in md
    assert "Michael Fuest、Pingchuan Ma" in md


def test_flatten_is_deterministic_for_sets():
    """集合渲染顺序必须稳定，否则同一条结果每次刷新长得不一样。"""
    a = chat._flatten({"b", "a", "c"})
    b = chat._flatten({"c", "a", "b"})
    assert a == b == "a、b、c"


# ──────────────────── run_slash_command ────────────────────


def test_run_unknown_skill_lists_alternatives(monkeypatch):
    class R:
        def list_skills(self):
            return ["arxiv_search", "arxiv_daily"]

        def dispatch(self, *a, **k):
            raise AssertionError("不该被调用")

    monkeypatch.setattr(chat, "_skill_registry", lambda: R())
    out = chat.run_slash_command("arxivxx", "x")
    assert out["ok"] is False
    assert "没有这个技能" in out["error"]
    assert "arxiv_daily" in out["error"]      # 给得是可选项，不是干巴巴一句


def test_run_skill_error_becomes_error_dict(monkeypatch):
    class R:
        def list_skills(self):
            return ["x"]

        def dispatch(self, *a, **k):
            return {"error": "TypeError: boom"}

    monkeypatch.setattr(chat, "_skill_registry", lambda: R())
    out = chat.run_slash_command("x", "y")
    assert out["ok"] is False and "boom" in out["error"]


def test_run_skill_exception_never_propagates(monkeypatch):
    class R:
        def list_skills(self):
            return ["x"]

        def dispatch(self, *a, **k):
            raise RuntimeError("内部炸了")

    monkeypatch.setattr(chat, "_skill_registry", lambda: R())
    out = chat.run_slash_command("x", "y")
    assert out["ok"] is False and "手动重试" in out["error"]
    assert "RuntimeError" not in out["error"] and "内部炸了" not in out["error"]


def test_run_registry_unavailable(monkeypatch):
    monkeypatch.setattr(chat, "_skill_registry", lambda: None)
    out = chat.run_slash_command("x", "y")
    assert out["ok"] is False and "不可用" in out["error"]


def test_run_success_shape(monkeypatch):
    class R:
        def list_skills(self):
            return ["x"]

        def get_metadata(self, name):
            return {"inputs": {"query": {"required": True}}}

        def dispatch(self, name, payload):
            assert payload == {"query": "hello"}
            return {"result": [{"title": "T", "year": 2025}]}

    monkeypatch.setattr(chat, "_skill_registry", lambda: R())
    out = chat.run_slash_command("x", "hello")
    assert out["ok"] is True
    assert out["name"] == "x" and out["args"] == "hello"
    assert "T" in out["markdown"]
    assert isinstance(out["ms"], int)


# ──────────────────── 上下文注入 ────────────────────


def test_skill_context_tells_model_not_to_invent():
    """注入文本必须明确禁止模型补充结果里没有的文献 —— 这是幻觉最高发处。"""
    txt = chat.build_skill_context("arxiv_search", "RAG", "| a | b |")
    assert "不要补充" in txt
    assert "不要编" in txt
    assert "/arxiv_search" in txt
    assert "RAG" in txt


def test_skill_context_truncates_huge_results():
    """超长结果必须截断并明说 —— pdf_parser 能吐出整篇论文，全量塞进去
    会瞬间吃掉整个上下文窗口，模型随后开始复读。"""
    huge = {f"字段{i}": "长" * 900 for i in range(30)}
    txt = chat.build_skill_context("pdf_parser", "x", huge)
    assert len(txt) < chat.SKILL_RESULT_CONTEXT_CHARS + 500
    assert "已截断" in txt


def test_skill_context_keeps_normal_size_intact():
    """别把正常结果也截了 —— 论文摘要本来就长。"""
    normal = [{"title": f"p{i}", "abstract": "摘要" * 50} for i in range(8)]
    txt = chat.build_skill_context("arxiv_search", "RAG", normal)
    assert "已截断" not in txt
    assert "p0" in txt


# ──────────────────── 技能目录注入系统提示 ────────────────────


def test_catalog_lists_research_skills(monkeypatch):
    class R:
        def list_skills(self):
            return ["arxiv_search", "pdf_parser", "stock_quote", "risk_var.var"]

        def category_for(self, name):
            return "research" if name in ("arxiv_search", "pdf_parser") else "finance"

    monkeypatch.setattr(chat, "_skill_registry", lambda: R())
    txt = chat.build_skill_catalog_prompt()
    assert "/arxiv_search" in txt and "/pdf_parser" in txt
    # 带点的子 skill 不该出现在目录里（用户不会去敲 risk_var.var_stresstest）
    assert "risk_var.var" not in txt
    # 必须是 research 优先
    assert "stock_quote" not in txt
    # 明确告诉模型它自己调不了
    assert "不要假装" in txt


def test_catalog_degrades_quietly(monkeypatch):
    monkeypatch.setattr(chat, "_skill_registry", lambda: None)
    assert chat.build_skill_catalog_prompt() == ""

    class Boom:
        def list_skills(self):
            raise RuntimeError("炸")

    monkeypatch.setattr(chat, "_skill_registry", lambda: Boom())
    assert chat.build_skill_catalog_prompt() == ""


# ──────────────────── 真实注册表：这是本轮修的核心 ────────────────────


def test_real_registry_is_not_empty():
    """回归测试：server.py 曾经用 get_router_registry()，注册表永远是空的，
    /api/skills/list 恒为 0 个。任何让注册表退回空实现的改动都会让这条红。"""
    from skills.router_registry import init_router_registry
    reg = init_router_registry()
    names = reg.list_skills()
    assert len(names) > 30, f"注册表只有 {len(names)} 个 skill，明显没扫描"


@pytest.mark.parametrize("name", [
    "arxiv_search", "semantic_scholar", "paper_summarizer", "pdf_parser",
    "citation_check", "bibtex_manager", "paper_review", "citation_network",
])
def test_paper_skills_are_registered(name):
    from skills.router_registry import init_router_registry
    reg = init_router_registry()
    assert name in reg.list_skills(), f"{name} 没注册 —— /{name} 会返回 not_found"
    meta = reg.get_metadata(name) or {}
    assert meta.get("description"), f"{name} 缺 description，前端面板会是空的"


# ──────────────────── dict 分支的截断（2026-10-04 加）────────────────────
#
# 缺陷：`_render_skill_markdown_impl` 的 dict 分支**遍历全部键、标量完全不截断**。
# `max_chars`（默认 3000）只在最后 `str(result)[:max_chars]` 那个兜底里用到了。
#
# 实测（探针 .cache/probe/mvs_probe_bubble_size.py）：
#     单字段 50 万字符              → 渲染出 **500013** 字符进气泡
#     纯标量兜底分支 10 万字符      → 3008（截住了）
#     list 分支 30 条 × 500 字摘要  → 3403（截住了）
# ⇒ dict 是唯一一条不封顶的路，而 `test_runner` 把 `stdout[:10000]` 整个塞进去。


def test_单字段五十万字符不得原样进气泡():
    md = chat._render_skill_markdown("demo", {"stdout": "y" * 500000})
    assert len(md) < 2000, f"渲染出 {len(md)} 字符，气泡会炸：" + md[:200]


def test_截断必须明说丢了多少():
    """静默截断会让「只报了一个错」和「报了一百个错只给你看六个」长得一样。"""
    md = chat._render_skill_markdown("demo", {"stdout": "y" * 500000})
    assert "已截断" in md, "截断了却不说：" + md[:200]
    m = re.search(r"已截断 (\d+) 字符", md)
    assert m, "没说出丢了多少：" + md[:200]
    assert int(m.group(1)) > 400000, "报出来的截断量对不上：" + m.group(0)


def test_必须头尾都留_尾部结论不能丢():
    """⚠ 这条是本轮最关键的一条。

    工具输出的**结论几乎都在尾部**。实测一次失败的 pytest：
        '.F        [100%]\n==== FAILURES ====…\n1 failed, 1 passed in 0.01s'
        └──── 头部全是进度点 ────┘└──── 尾部才是失败与汇总 ────┘
    只留头部 ⇒ 用户看到一排点，一个有用信息都没有。

    ⚠ 尾部夹具**故意写长**（≈300 字符的 traceback 形态）：
      变异台有一条「头尾七三开」。尾巴太短的话 30% 也装得下，
      那条变异就测不出东西（rc=0）—— 夹具必须短到**能分辨**。
    """
    head = ".F" + " " * 60 + "[100%]\n"
    tail = ("=== FAILURES ===\n"
            "___________________________________ test_bad ______\n"
            + "tests/test_fail.py:5: in test_bad\n"
            + "    assert 1 == 2\n"
            + "E   assert 1 == 2\n" * 12
            + "=== short test summary info ===\n"
            "FAILED tests/test_fail.py::test_bad - assert 1 == 2\n"
            "1 failed, 1 passed in 0.01s\n")
    assert len(tail) > 280, "尾部夹具要够长才分辨得出七三开，实得 %d" % len(tail)
    raw = head + "X" * 9000 + tail
    md = chat._render_skill_markdown("demo", {"stdout": raw})
    assert "[100%]" in md, "头部丢了"
    assert "1 failed, 1 passed" in md, "**尾部结论被截掉了** —— 头部截断不是可接受的"
    assert "test_bad" in md, "失败用例名丢了"
    assert "short test summary" in md, "尾部只保住了一小截，结论段落被切开了"
    assert len(md) < 2000, len(md)


def test_嵌套dict里的长值也要截():
    raw = {"meta": {"raw": "z" * 200000}}
    md = chat._render_skill_markdown("demo", raw)
    assert len(md) < 2000, f"嵌套值没截，渲染出 {len(md)} 字符"
    assert "已截断" in md, md[:200]


def test_字段多时总长仍受max_chars约束():
    """字段都不长但字段多 —— 实测有 20+ 字段的 skill。"""
    md = chat._render_skill_markdown(
        "demo", {"字段%d" % i: "长" * 500 for i in range(30)}, max_chars=3000)
    assert len(md) < 3500, len(md)
    assert "已截断" in md, md[:200]


def test_短字段逐字不变():
    """正常路径不能被这条改动碰到。"""
    raw = {"success": True, "count": 3, "summary": "正常", "message": "ok"}
    md = chat._render_skill_markdown("demo", raw)
    assert "已截断" not in md, md
    assert "success" in md and "3" in md and "正常" in md, md


def test_截断用词与既有约定一致():
    """⚠ 既有约定是「已截断」（chat.py 的上下文截断与
    test_skill_context_truncates_huge_results 都在用这个词）。

    我第一版写成「已截去」⇒ 那条既有判据当场红。是对齐约定，不是改判据。

    扫**可执行语句**（剥 docstring → 块注释 → `#` 行注释）：
    本函数上方那段解释「为什么改成已截断」的注释里就写着「已截去」三个字，
    连注释一起扫会逼人抹掉现场记录。变异台给这三步各配一条。
    """
    src = Path(chat.__file__).read_text(encoding="utf-8")
    body = re.sub(r'"""[\s\S]*?"""', "", src)
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    body = re.sub(r"#[^\n]*", "", body)
    assert "已截去" not in body, "可执行语句里又用回「已截去」了 —— 与既有约定不一致"


def test_字段上限边界两侧行为一致():
    """阈值两侧的行为，不是阈值的字面值。

    ⚠ 这里**不写** `assert _SKILL_FIELD_MAX == 600` ——
      那是把常量抄进判据（CLAUDE.md 的「不变量不抄常量」），
      换个阈值就会红，而那不是缺陷。阈值是待真机核验的**估计**（注释里写了）。
      真正要守的是「到阈值就截、不到就不截」这个**转折点存在**。
    """
    limit = chat._SKILL_FIELD_MAX
    assert "已截断" not in chat._render_skill_markdown("demo", {"k": "y" * limit})
    assert "已截断" in chat._render_skill_markdown("demo", {"k": "y" * (limit + 1)})
    # 头尾两半都要在 —— 只在头尾之间加一个哨兵就能看出切在哪
    md = chat._render_skill_markdown(
        "demo", {"k": "H" * limit + "@@@MIDDLE@@@" + "T" * limit})
    assert "H" in md and "T" in md, "头尾都没保住"
    assert "@@@MIDDLE@@@" not in md, "中间那段没被切掉，截断没生效"
