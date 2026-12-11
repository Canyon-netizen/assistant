"""「这篇讲了什么」被报成降级——系统在正常工作时告诉用户它坏了。

## 起因（2026-10-03 只读真库实测，2305.16291v1 与 2607.01525v1）

单篇问答里，作用域内检索 0 命中时会退回 `paper_overview`（标题/摘要/引言），
并打上 `scoped_fallback` 标成**降级**，界面如实说：

    在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇

但对「**这篇讲了什么 / 摘要 / 总结一下 / 这篇的贡献是什么**」这一类，
开篇**恰恰就是正确答案** —— 摘要和贡献本来就写在摘要和引言里。

实测（改之前）：

| 提问 | 返回 | 标记 |
|---|---|---|
| 这篇讲了什么 | 4 段 | `scoped_fallback` ← 什么都没坏 |
| 摘要 | 4 段 | `scoped_fallback` |
| 总结一下 | 4 段 | `scoped_fallback` |
| 这篇的贡献是什么 | 4 段 | `scoped_fallback` |

⇒ 用户在**正常使用**时被反复告知「系统没找到」。这是本项目最该消灭的
一类含糊：**把正确说成故障**。

## 改法

新增 `scoped_overview`（与 `scoped_fallback` **互斥**），触发词
`_WANTS_OVERVIEW` 放在 `indexer/search.py`（与 `_WANTS_REFERENCES` /
`_WANTS_MORE` 同族）。**返回的内容一个字都没变**，只有 status 标记不同 ——
所以触发词判错的后果只是措辞略松，不会给错内容。

## ⚠ 本文件最要紧的一条是「投递」

`scoped_overview` 是在 `state == ok` 时挂的，和 `scoped_fallback` 一样。
而 `stream_chat_response` 里发 `local_search_status` 事件的条件是白名单：

    state not in (ok, skipped) or diffuse or scoped_fallback or scoped_exhausted

**忘了把 `scoped_overview` 加进去，载荷就算对了也永远发不出去** ——
这正是 `scoped_fallback` 自己踩过的同一个坑（见 chat.py 2219 行的注释）。
所以下面第 3 组用 **AST** 查那个 `if` 的条件里到底有没有这个字段，
而不是 grep 源码（grep 会匹配到注释，而那段注释里就写着这个词）。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as C  # noqa: E402
import indexer.search as S  # noqa: E402

pytestmark = pytest.mark.usefixtures("paper_database_for_retrieval")


OVERVIEW_QS = ["这篇讲了什么", "摘要", "总结一下", "这篇的贡献是什么",
               "介绍一下这篇", "本文的核心思想", "概括一下本文", "abstract",
               "what is this paper about", "summarize this paper"]

# ⚠ 这一组**绝不能**被标成「这一句问的就是整篇」：
#   退回开篇对它们是真的降级（实测「结论是什么」3 篇全降级）。
#   标成「这就是你要的」就是骗人 —— 用户要的段落一个都没给。
DEGRADE_QS = ["结论是什么", "它用了什么方法", "这篇的局限性在哪",
              "这个模型怎么训练的", "实验部分讲了什么", "结论是怎么得出的",
              "总结一下实验结果", "介绍 related work"]


# ── 1. 触发词表本身 ──────────────────────────────────────────────

def _strip_py_comments(src: str) -> str:
    """剥掉 `#` 行注释与三引号文档串，**保留**正则字符串字面量。

    ⚠ 为什么需要：触发词表是用**裸字符串字面量**拼出来的正则，
    判据要看到字面量里的内容、不能看到解释它的注释。
    ⚠ docstring 也要剥 —— `_WANTS_OVERVIEW` 的 docstring 里
      整段整段地列着「方法/贡献」这些词当作反面例子。
    """
    import re as _re
    src = _re.sub(r'"""[\s\S]*?"""', '""', src)
    src = _re.sub(r"(^|[^:])#.*$", r"\1", src, flags=_re.M)
    return src


@pytest.mark.parametrize("q", OVERVIEW_QS)
def test_整篇型提问必须被认出来(q):
    assert S._WANTS_OVERVIEW.search(q), f"「{q}」没被认成「问的是整篇」"


@pytest.mark.parametrize("q", DEGRADE_QS)
def test_具体小节型提问不许被认成整篇(q):
    assert not S._WANTS_OVERVIEW.search(q), (
        f"「{q}」被误判成「问的是整篇」—— 退回开篇对它是真降级，"
        f"标成 overview 等于骗用户说这就是答案"
    )


def test_触发词表不许为提高命中率而膨胀():
    """元判据：守住「我们选择不收」。

    这些词在中文提问里出现频率很高，但它们指的是**具体小节**，
    退回开篇对它们是真的降级。`.*` 兜底或顺手加词会让上面那条守卫失效。
    """
    src = Path(S.__file__).read_text(encoding="utf-8")
    block = src[src.index("_WANTS_OVERVIEW = re.compile("):]
    block = block[:block.index("\n\nclass ")] if "\n\nclass " in block else block[:2000]
    # ⚠⚠ 2026-10-04 **必须剥注释再查**。
    #
    #   第一版直接把源码当触发词表，于是我在下面加的这条注释
    #   ——「⚠ 只放宽「核心」这一个前缀：**「核心结论 / 核心方法」不许进来**」——
    #   里的「结论」被判成了触发词，整条守卫判红。
    #
    #   讽刺的是：那条注释**正是在说明「核心结论」不许进来**，
    #   守卫却因为它被写出来而拒绝这次改动。守卫因此**禁止了
    #   讨论它要禁止的东西** —— 以后谁想说明白为什么不能加，就加不进来。
    #
    #   ⇒ 与「注释里写一句 `body.section = ...` 就能让判据变绿」
    #     是同一个洞的**反方向**：那里注释能造绿，这里注释能造红。
    block = _strip_py_comments(block)
    for banned in ("结论", "实验设置", "局限性", "数据集", "消融", "基线",
                   "方法是什么", ".*"):
        assert banned not in block, (
            f"_WANTS_OVERVIEW 里出现了「{banned}」—— "
            f"要么是具体小节名（退回开篇是真降级），要么是 `.*` 兜底"
        )


def test_触发词识别坏掉时聊天模块不能挂():
    """`_wants_overview` 整段包 try/except 就是为了这个。

    ⚠ 第一版只把 `import` 包进去，`.search()` 在外面 ——
      于是 `indexer` 里那个属性被换成 `None` 时直接 AttributeError 冒到聊天。
      判据第一次跑就红了（它自己写的意图与实现不符）。
      两种坏法都要覆盖：import 失败、属性损坏。
    """
    assert C._wants_overview("摘要") is True, "正常路径必须认得出来"

    real = S._WANTS_OVERVIEW
    try:
        S._WANTS_OVERVIEW = None                      # 属性损坏
        assert C._wants_overview("摘要") is False
        S._WANTS_OVERVIEW = "不是正则"                  # 类型也不对
        assert C._wants_overview("摘要") is False
    finally:
        S._WANTS_OVERVIEW = real
    assert C._wants_overview("摘要") is True, "兜底必须真的兜住了，不是把功能改坏"

    # import 本身失败：让 indexer.search 抛
    import builtins
    real_import = builtins.__import__

    def _boom(name, *a, **k):
        if name == "indexer.search":
            raise ImportError("模拟 indexer 不可用")
        return real_import(name, *a, **k)

    builtins.__import__ = _boom
    try:
        assert C._wants_overview("摘要") is False
    finally:
        builtins.__import__ = real_import


# ── 2. 端到端：三种情况必须分得开 ────────────────────────────────

@pytest.mark.parametrize("q", OVERVIEW_QS)
def test_整篇型提问退回开篇时标overview而不是降级(q, monkeypatch):
    srcs, st = _run_scoped(monkeypatch, q, n_hits=0)
    assert len(srcs) > 0, "开篇必须真的返回内容 —— 只换措辞不改内容"
    assert st.get("scoped_overview") is True, f"「{q}」应标 overview"
    assert "scoped_fallback" not in st, "两个标记必须互斥"
    assert st["state"] == C.RETR_OK
    # 措辞不能说「没找到」—— 那样等于在正常使用时报故障
    assert "没找到" not in st.get("reason", ""), (
        f"「{q}」的措辞里出现了「没找到」：{st.get('reason')!r}"
    )


@pytest.mark.parametrize("q", DEGRADE_QS)
def test_具体小节型提问仍标降级(q, monkeypatch):
    srcs, st = _run_scoped(monkeypatch, q, n_hits=0)
    assert len(srcs) > 0
    assert st.get("scoped_fallback") is True, f"「{q}」应仍是降级"
    assert "scoped_overview" not in st, "两个标记必须互斥"
    assert "没找到" in st.get("reason", ""), (
        f"「{q}」是真空级，措辞必须继续说「没找到」，实际 {st.get('reason')!r}"
    )


def test_检索本来就有命中时两个标记都不打(monkeypatch):
    srcs, st = _run_scoped(monkeypatch, "摘要", n_hits=4)
    assert len(srcs) == 4
    assert "scoped_fallback" not in st and "scoped_overview" not in st, (
        "没有退回开篇就不该带任何降级/整篇标记"
    )


# ── 3. ★ 投递：SSE 白名单里必须有它（AST 查，不 grep）───────────

def _sse_condition_fields() -> set:
    """取出「这次检索有没有话要说」这条规则读到的字段名。

    ⚠ 2026-10-03 改锚点（判据意图一个字没动：白名单不许丢字段）。

    原来在 `stream_chat_response` 里找 `if (rstat.get(..) or ..)` 那个
    `ast.If`，再从它的 `BoolOp` 里取字段名。生产代码这一笔把规则抽成了
    `needs_local_search_notice(rstat)` —— 调用点变成
    `if needs_local_search_notice(rstat):`，`test` 是 `ast.Call` 不是
    `ast.BoolOp`，于是定位失败、报「判据本身失效」。

    ⇒ 锚点从**调用点的表达式**换成**规则的定义处**。规则在哪儿定义
      比它在哪儿被调用更本质：调用点可以换地方，定义不会。
    ⇒ 并补上另一半：调用点**必须真的调它**，否则规则定义了也没人用
      （这正是 `scoped_fallback` 当年踩的坑的形状）。
    """
    tree = ast.parse(Path(C.__file__).read_text(encoding="utf-8"))

    fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))
        and n.name == "needs_local_search_notice")
    names: set = set()
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) \
                and sub.func.attr == "get" and sub.args \
                and isinstance(sub.args[0], ast.Constant) \
                and isinstance(sub.args[0].value, str):
            names.add(sub.args[0].value)

    # 调用点必须调这一份，而不是自己再抄一遍条件
    stream = next(
        n for n in ast.walk(tree)
        if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))
        and n.name == "stream_chat_response")
    assert any(
        isinstance(n, ast.If) and isinstance(n.test, ast.Call)
        and getattr(n.test.func, "id", "") == "needs_local_search_notice"
        for n in ast.walk(stream)
    ), ("流式那一支没有调 needs_local_search_notice(rstat) —— "
        "规则可能已经被复制到第二处，两处迟早会漂移")
    return names


def test_sse投递白名单里必须有_scoped_overview():
    """载荷算对了但事件发不出去 = 死代码。

    `scoped_fallback` 踩过一次：`state==='ok'` 时白名单没列它，
    界面那两条提示从来没执行过。`scoped_overview` 走的是同一条路。
    """
    fields = _sse_condition_fields()
    assert fields, "没找到那条 `if` —— AST 定位失败，判据本身失效了"
    assert "scoped_overview" in fields, (
        f"SSE 白名单里没有 scoped_overview（现有：{sorted(fields)}）"
        f" ⇒ 载荷算对了但事件永远发不出去，界面那行是死代码"
    )


@pytest.mark.parametrize("f", ["scoped_fallback", "scoped_exhausted", "diffuse"])
def test_sse投递白名单里原有的三个不许被弄丢(f):
    """改这条白名单时最容易顺手删掉旧字段 —— 那会让旧的三条提示全变死代码。"""
    assert f in _sse_condition_fields(), f"白名单里丢了 {f}"


def test_找不对论文时仍然是空态且不说谎(monkeypatch):
    """`scoped_overview` 绝不能顺手把「这篇不在库里」也解释成「给开篇」。

    ## 2026-10-04 这条判据被改强了（不是改弱）

    原文断言 `st["state"] == C.RETR_EMPTY`，理由写的是
    「不存在的论文 `paper_overview` 返回空 ⇒ 仍走 `RETR_EMPTY`，**说「库里没有」**」。

    ⚠⚠ 那句「说『库里没有』」**当时就是错的**：`RETR_EMPTY` 的前端 label 是
    「本地论文库已检索，没有命中」—— 恰恰是**谎报**（那一篇根本没有检索范围）。
    判据绿是因为**状态常量对上了**，不是因为话说的对。
    （`indexer/search.py:581` 的 docstring 早就写明「调用方需要从『0 条』里分清
    『这篇不在库里』和『这篇里没有对应段落』」，而调用方一直没兑现。）

    ⇒ 现在那篇不存在的论文报 `RETR_SCOPE_MISSING`，理由是「库里没有这一篇」——
    **这才是本条 docstring 当初声称在做的事**。

    改的方向是**加断言**而不是减断言：旧版 3 条 → 新版 5 条，
    原本守的两条（`srcs == []`、`scoped_overview` 不在）原样保留。
    """
    srcs, st = _run_scoped(monkeypatch, "摘要", n_hits=0, overview_empty=True)
    assert srcs == []
    # ★ 现在要求点名具体状态，而不是「某个不是 ok 的状态」
    assert st["state"] == C.RETR_SCOPE_MISSING, (
        "库里没有这一篇却没报 scope_missing —— 用户会看到什么：%r" % st)
    assert "scoped_overview" not in st
    # ★ 追加：措辞里不许出现「已检索」。这一条正是本条判据的**本意**，
    #   旧版从来没直接断言过它（只间接依赖状态常量）。
    assert "已检索" not in (st.get("reason") or ""), \
        "对一篇不存在的论文说「已检索」是谎报：%r" % st.get("reason")


# ── 工具 ─────────────────────────────────────────────────────────

class _FakeRetriever:
    def __init__(self, n_hits: int, overview: list):
        self._n = n_hits
        self._overview = overview

    def retrieve(self, query, top_k=None, paper_scope="", section="",
                 exclude_chunks=None):
        if self._n <= 0:
            return []
        return [{"chunk_id": f"c{i}", "paper_id": "P", "title": "T",
                 "section": "Introduction", "text": "body", "score": 10 - i}
                for i in range(self._n)]

    def paper_overview(self, paper_id, top_k, exclude_chunks=None):
        return list(self._overview)

    def index_status(self):
        return {"ok": True}

    def scope_diagnosis(self, paper_id):
        """⚠⚠ 2026-10-04 必须跟着 `chat.py` 的调用面一起长。

        `retrieve_sources_detailed` 的作用域分支现在会调它来分清
        「这篇不在库里」/「这篇没有正文」。**替身漏了这个方法会怎样？**

            AttributeError 直接从 chat.py 冒出去 ⇒ 整条作用域路径崩掉

        —— 而症状看起来像「本判据自己坏了」，报错完全指不到真正的原因
        （同一个文件里 `:300` 那条注释记的就是上一轮同族的事：
        替身只收 `db_path` 会 TypeError，现象却表现为「检索退化」）。

        语义跟着**本文件的场景**走：`_run_scoped(overview_empty=True)`
        模拟的是「论文不在库里」，所以报 `missing`。
        ⚠ 别为了让断言原样通过而报 `ok` —— 那是**换一个场景**去测，
        测的就不是本条判据声称的那件事了。
        """
        if self._overview:
            return {"state": "ok", "chunks": len(self._overview), "near": []}
        return {"state": "missing", "chunks": 0, "near": []}


def _run_scoped(monkeypatch, query, n_hits, overview_empty=False):
    """受控地跑一遍 `retrieve_sources_detailed` 的作用域路径。"""
    overview = [] if overview_empty else [
        {"chunk_id": f"o{i}", "paper_id": "P", "title": "T",
         "section": "Abstract", "text": "abstract body", "score": 5 - i}
        for i in range(3)
    ]
    fake = _FakeRetriever(n_hits, overview)
    # ⚠ 2026-10-04：同 `test_search_status_metrics.py` 那处 ——
    #   `chat.py` 建检索器时现在会传 `embed_model=`（读 `config.llm.embed_model`），
    #   替身只收 `db_path` 会 TypeError，症状却表现为「检索退化」，
    #   报错完全指不到真正的原因（`test_具体小节型提问仍标降级` 那批）。
    monkeypatch.setattr(S, "PaperRetriever",
                        lambda db_path="", embed_model="bge-m3": fake)
    return C.retrieve_sources_detailed(query, top_k=4, paper_id="P")
