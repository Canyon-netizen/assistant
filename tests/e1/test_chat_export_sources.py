"""导出聊天时**出处（sources）必须一起导出**（缺陷 D7 的行为判据）。

## 为什么必须有这个测试

链路上游那截全是好的：`retrieve_sources_detailed()` 认真构造 sources
（含 `n` / `title` / `paper_id` / `snippet` / `match` / `source`），
`chat.py` 把它跟消息一起落盘（`extra = {"sources": sources}`），
界面上 `papers.js` 也把每条来源画成可点的卡片。

而 `app/backend/export.py` 的 `to_markdown()` / `to_html()` **只读
`content`**，`sources` 整个字段没被碰过。后果不是报错，是一份**看起来
完好、实则残缺**的导出文件：正文里 `[3]` 角标在，出处列表没有，
读的人（可能是三个月后的自己，可能是组里其他人）无从查证。
这类失效不会让任何既有测试变红 —— 导出本来就没有出处相关的用例。

所以本文件只做一件事：**把「出处确实出现在导出文本里」钉成断言**，
两条导出路径（md / html）都钉。纯函数测试，不碰数据库。

## 判据的强度说明

本文件**不满足于「没抛异常」**。每条正常路径的用例都断言导出文本里
**出现了具体的出处字段值**（标题、paper_id、片段…）。
理由：降级写法的 `try/except: pass` 同样能让「不抛异常」变绿，
而缺陷 D7 的本质是「出处没出现」，不是「崩了」。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.export import export_session, to_html, to_markdown  # noqa: E402


# ── 样例：一段正常会话 ──────────────────────────────────────────
#
# 字段名与取值全部照抄 app/backend/chat.py retrieve_sources_detailed()
# 的真实产物，不是照想象编的。

def _source(i: int, **over: Any) -> Dict[str, Any]:
    src = {
        "n": i,
        "paper_id": f"dpr_{i:03d}",
        "title": f"论文中文标题{i}",
        "title_en": f"English Title {i}",
        "section": f"Section {i}",
        "snippet": f"这是第 {i} 篇的片段正文。",
        "score": 1.5,
        "match": "exact",
        "exact_hits": 12,
        "source": f"/data/papers/paper_{i}.pdf",
        "dropped_refs": 0,
    }
    src.update(over)
    return src


def _session(sources: Any, content: str = "结论见 [1]。", **msg: Any) -> Dict[str, Any]:
    m: Dict[str, Any] = {
        "role": "assistant",
        "ts": "2026-10-02T10:31:00",
        "content": content,
    }
    m["sources"] = sources
    m.update(msg)
    return {
        "id": "s1",
        "title": "导出用例会话",
        "messages": [
            {"role": "user", "content": "注意力机制的核心是什么？"},
            m,
        ],
    }


# 两条路径一起参数化：md 和 html 是同构的，只修一条就是漏。
def _both(session: Dict[str, Any]) -> List[tuple]:
    return [("md", to_markdown(session)), ("html", to_html(session))]


# ── 正常 sources：出处必须真的在文本里 ──────────────────────────

def test_正常sources_出处出现在导出文本里():
    """★ 缺陷 D7 的正面判据：正文有 [1] 时，导出里必须查得到它指的是谁。"""
    session = _session([_source(1), _source(2)], content="见 [1] 与 [2]。")
    for fmt, out in _both(session):
        for needle in (
            "论文中文标题1",     # title
            "dpr_001",          # paper_id
            "Section 1",        # section
            "这是第 1 篇的片段正文。",  # snippet
            "/data/papers/paper_1.pdf",  # source
        ):
            assert needle in out, f"{fmt} 导出里缺出处字段 {needle!r}"
        assert "论文中文标题2" in out, f"{fmt} 第二条出处丢了"


def test_匹配类型要看得懂():
    """`match=relaxed` 是「悄悄放宽匹配」的信号，界面上会画 ≈。

    导出是给人读的文档，只丢一个裸值 `relaxed` 等于把这件事藏起来了。
    """
    session = _session([_source(1, match="relaxed")])
    for fmt, out in _both(session):
        assert "relaxed" in out, f"{fmt} 丢了 match 值"
        assert "只命中了部分词" in out, f"{fmt} 没有把 relaxed 讲成人话"


def test_导出端点用的_export_session_也带出处():
    """路由走的是 `export_session()`，不是 `to_markdown()`。

    只测内部函数可能测不到线上那条路。
    """
    session = _session([_source(1)])
    for fmt in ("md", "markdown", "html"):
        content, ext, _media = export_session(session, fmt)
        assert "论文中文标题1" in content, f"export_session({fmt}) 的导出丢了出处"
        assert "dpr_001" in content, f"export_session({fmt}) 的导出丢了 paper_id"
        assert ext in (".md", ".html")


# ── 编号：角标与出处必须对得上 ──────────────────────────────────

def test_编号从1开始且与数组顺序一致():
    """生产路径上 `n` 恒等于 `i+1`（chat.py:701），导出不能自己加偏移。"""
    session = _session([_source(1), _source(2), _source(3)],
                       content="[1][2][3] 三个来源。")
    md = to_markdown(session)
    positions = [md.index(f"论文中文标题{i}") for i in (1, 2, 3)]
    assert positions == sorted(positions), f"出处顺序与编号不一致：{positions}"
    for i in (1, 2, 3):
        assert f"- **[{i}]** 《论文中文标题{i}》" in md, (
            f"Markdown 里 [{i}] 没有对上「论文中文标题{i}」"
        )


def test_n与数组下标不一致时_沿用n不重排():
    """★ 编号冲突时以 `s["n"]` 为准 —— 理由写在这里，不在实现里。

    正文里的 `[n]` 是模型照着注入块的头写的，而那个头就是同一个 `s["n"]`
    （`chat.py: build_context_text()`: `head = f"[{s['n']}]"`）。
    按下标重排 = 把角标和它指的那条出处错位，比乱序更糟。
    界面也早就这么定了（`papers.js:2760`「序号沿用原值不重排」）。

    所以 `n=[2,1]` 的 sources，导出必须是 `[2]` 在前、`[1]` 在后。
    """
    session = _session(
        [_source(2, title="标号为二的论文"), _source(1, title="标号为一的论文")],
        content="见 [2] 与 [1]。",
    )
    md = to_markdown(session)
    # ⚠ 必须断言**编号与标题的配对**，不能只断言两个编号都出现了、
    # 或两个标题的先后顺序 —— 那两种写法在「按下标重排」下照样全绿
    # （变异 M3 实测踩过：13/11 个用例都红，唯独这条是绿的）。
    # 重排后标签变成 [1]→二、[2]→一，配对一断就露馅。
    assert "- **[2]** 《标号为二的论文》" in md, (
        f"[2] 没有对上「标号为二的论文」，编号被按下标重排了：\n{md}"
    )
    assert "- **[1]** 《标号为一的论文》" in md, (
        f"[1] 没有对上「标号为一的论文」：\n{md}"
    )
    assert md.index("标号为二的论文") < md.index("标号为一的论文"), (
        f"导出连数组顺序都没保住：\n{md}"
    )

    html = to_html(session)
    assert '<span class="src-n">[2]</span> 《标号为二的论文》' in html, (
        f"html 路径把 [2] 配到了别的条目上：\n{html}"
    )
    assert '<span class="src-n">[1]</span> 《标号为一的论文》' in html, (
        f"html 路径把 [1] 配到了别的条目上：\n{html}"
    )


def test_n缺失或非法_退回下标但条目一条都不丢():
    """`n` 取不到 / 不是正整数时退回 `i+1`。

    退回下标是为了让编号还能用（两条空号角标谁也分不开）；
    但**绝不能因此把条目丢掉** —— 丢了就等于回到缺陷 D7。
    """
    session = _session(
        [
            {"title": "没有 n 字段的论文"},
            {"n": None, "title": "n 是 null 的论文"},
            {"n": "abc", "title": "n 不是数字的论文"},
            {"n": 0, "title": "n 是零的论文"},
        ],
        content="见 [1][2][3][4]。",
    )
    for fmt, out in _both(session):
        for title in ("没有 n 字段的论文", "n 是 null 的论文",
                      "n 不是数字的论文", "n 是零的论文"):
            assert title in out, f"{fmt} 丢了条目 {title!r}（退回下标≠丢弃条目）"
        for i in (1, 2, 3, 4):
            assert f"[{i}]" in out, f"{fmt} 缺 [{i}] 号角标"


# ── 降级：缺 / 空 / None / 结构未知 ─────────────────────────────

def test_sources缺失_不崩():
    """字段整个不存在（老会话、别处的构造）⇒ 不许抛。"""
    session = _session([_source(1)])
    del session["messages"][1]["sources"]
    for fmt, out in _both(session):
        assert "导出用例会话" in out, f"{fmt} 基本导出都坏了"


def test_sources为空_不崩且不编造出处():
    session = _session([])
    for fmt, out in _both(session):
        assert "论文中文标题" not in out, f"{fmt} 凭空造了出处"
        assert "dpr_0" not in out, f"{fmt} 凭空造了 paper_id"


def test_sources为None_不崩():
    session = _session(None)
    for fmt, out in _both(session):
        assert "论文中文标题" not in out, f"{fmt} 凭空造了出处"
        assert "导出用例会话" in out


def test_sources结构未知_降级不崩():
    """`sources` 是 dict / 字符串 / 数字 —— 全都不是 list。"""
    for bad in ({"n": 1, "title": "x"}, "论文标题", 42, object()):
        session = _session(bad)
        for fmt, out in _both(session):
            assert "导出用例会话" in out, f"{fmt} 对 {type(bad).__name__} 直接崩了"


def test_sources里混进非dict条目_保留编号不静默丢弃():
    """★ 认不出的条目要**留在列表里**，只标明认不出。

    静默丢掉的话，正文的 `[2]` 就成了悬空角标 ——
    `papers.js:2753` 修的正是这个（3 条来源第 2 条字段空 ⇒ 界面只剩 [1] [3]，
    用户分不清是这条丢了还是模型多引了一个）。科研场景里这是最不该含糊的含糊。
    """
    session = _session(
        [_source(1), "不是 dict", None, 42],
        content="见 [1][2][3][4]。",
    )
    for fmt, out in _both(session):
        assert "论文中文标题1" in out, f"{fmt} 正常条目丢了"
        for i in (2, 3, 4):
            assert f"[{i}]" in out, (
                f"{fmt} 悄悄丢掉了第 {i} 条 ⇒ 正文角标 [i] 悬空"
            )
        assert "结构异常" in out, f"{fmt} 没标明哪条认不出"


def test_正文有角标但没sources_必须说清():
    """降级不能是**静默**的：否则读的人看到的还是那个悬空的 [3]。

    和「没修」在读的人眼里完全同形 —— 而这正是本缺陷的形态。
    """
    session = _session([], content="模型答了一段带 [3] 的话。")
    for fmt, out in _both(session):
        assert "[3]" in out, f"{fmt} 正文角标被吞了"
        assert "出处记录" in out, f"{fmt} 没告诉读者出处丢了（静默降级 = 没修）"


def test_没有角标也没有sources_不啰嗦():
    """没有角标就没什么要解释的，别给每条消息都贴警告。"""
    session = _session(None, content="这条回答里没有引用角标。")
    for fmt, out in _both(session):
        assert "出处记录" not in out, f"{fmt} 对无角标的回答也贴了警告"


# ── 不编造：没有的字段就不出现 ──────────────────────────────────

def test_sources里没有的字段不填占位符():
    """★ 只渲染 sources 里**真有的**字段，缺就整项不出现。

    填「无 / N/A / 未知」这类占位符，会让读的人以为「有值但读不出来」，
    和「这条本来就没这个字段」混成同一种含糊 —— 方向刚好反了。
    """
    session = _session([{"n": 1, "title": "只有一个标题的论文"}],
                       content="见 [1]。")
    for fmt, out in _both(session):
        assert "只有一个标题的论文" in out, f"{fmt} 连标题都没渲染"
        for absent in ("paper_id", "文件：", "Section", "摘要：", "匹配："):
            assert absent not in out, (
                f"{fmt} 给不存在的字段 {absent!r} 编了占位符"
            )


def test_空字符串字段与空snippet不占位():
    session = _session([{"n": 1, "title": "T1", "section": "",
                         "paper_id": "", "snippet": "   ",
                         "match": "", "source": ""}])
    for fmt, out in _both(session):
        assert "T1" in out, f"{fmt} 标题丢了"
        assert "paper_id" not in out, f"{fmt} 把空 paper_id 渲染出来了"
        assert "摘要" not in out, f"{fmt} 把空 snippet 渲染出来了"
        assert "匹配" not in out, f"{fmt} 把空 match 渲染出来了"


# ── 转义：论文元数据是外部数据 ──────────────────────────────────

def test_html导出_标题里的标签不能注入():
    """`title` / `section` / `paper_id` 来自论文元数据，是外部数据。

    导出是**单文件自包含 HTML**，双击就在浏览器里打开 ——
    裸 `<script>` 落地就是执行。`snippet` 同样是从 PDF 抽出来的外部文本。
    """
    evil = '<script>alert("xss")</script>'
    session = _session(
        [_source(1, title=evil, title_en=evil, section=evil,
                 paper_id='a"onmouseover="alert(1)', source=evil,
                 snippet=evil)]
    )
    html = to_html(session)
    assert "<script>" not in html, "导出 HTML 里出现了裸 <script>，存在注入面"
    assert "onmouseover=\"alert" not in html, "属性被引号断开了"
    assert "&lt;script&gt;" in html, "恶意标签没有转义成实体"


def test_markdown导出_标题里的标签不能注入():
    """`.md` 也要防：导出后大概率被某个 markdown 渲染器打开，
    而 CommonMark 默认**允许**内联裸 HTML。"""
    session = _session(
        [_source(1, title="<script>alert(1)</script>",
                 section="*斜体*与[链接](http://evil.example)",
                 snippet="<img src=x onerror=alert(1)>")]
    )
    md = to_markdown(session)
    assert "<script>" not in md, "markdown 里出现了裸 <script>"
    assert "&lt;script&gt;" in md, "markdown 里没有把标签转义成实体"
    # 结构注入：标题里的 * [ ] 不得把这一行改造成强调 / 链接
    assert "[链接](http://evil.example)" not in md, "标题里的链接语法没被转义"
    assert "\\[链接\\]" in md, "markdown 结构字符没转义"


def test_外部数据里的换行不能撑坏结构():
    """`title` 里的换行会把「一个字段一行」的列表撑开，
    顺带把后面的 `---` 分隔线顶掉位。"""
    session = _session([_source(1, title="标题第一行\n## 伪造的二级标题",
                                 section="章节\n- 伪造的列表项")])
    md = to_markdown(session)
    assert "\n## 伪造的二级标题" not in md, "标题里的换行原样漏进了结构位置"
    assert "标题第一行 ## 伪造的二级标题" in md, "换行没有被压成单行"


# ── 落位：出处要贴在**它自己那条**消息下面 ──────────────────────

def test_两条消息的出处各自独立不串号():
    """sources 是**逐消息**的。挂在会话末尾或只渲染第一条，
    「哪段话引用了哪篇」就对不上了 —— 而这正是出处存在的理由。"""
    session = {
        "id": "s2",
        "title": "两轮问答",
        "messages": [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "ts": "2026-10-02T10:00:00",
             "content": "第一轮答案 [1]。",
             "sources": [_source(1, title="第一轮的出处")]},
            {"role": "user", "content": "第二轮"},
            {"role": "assistant", "ts": "2026-10-02T10:05:00",
             "content": "第二轮答案 [1]。",
             "sources": [_source(1, title="第二轮的出处")]},
        ],
    }
    for fmt, out in _both(session):
        assert out.count("第一轮的出处") == 1, f"{fmt} 第一轮出处丢了或重复了"
        assert out.count("第二轮的出处") == 1, f"{fmt} 第二轮出处丢了或重复了"
        # 出处块必须夹在它自己的正文之后、下一条消息之前
        assert out.index("第一轮答案") < out.index("第一轮的出处")
        assert out.index("第一轮的出处") < out.index("第二轮答案")
        assert out.index("第二轮答案") < out.index("第二轮的出处")


# ── 没碰过的老行为不能被这次修复带坏 ────────────────────────────

def test_既有导出结构没被改坏():
    """角色小标题、消息正文、HTML 骨架都还在。"""
    session = _session([_source(1)])
    md = to_markdown(session)
    assert md.startswith("# 导出用例会话"), md[:80]
    assert "## 用户" in md and "## 助手" in md
    assert "注意力机制的核心是什么？" in md
    assert "---" in md

    html = to_html(session)
    assert html.startswith("<!DOCTYPE html>")
    assert html.rstrip().endswith("</body></html>")
    assert "<style>" in html, "单文件自包含的属性被破坏了"
    assert 'class="msg assistant"' in html


def test_没有messages的会话不崩():
    for session in ({}, {"title": "空会话"}, {"title": "", "messages": None}):
        for fmt, out in _both(session):
            assert out, f"{fmt} 对 {session!r} 返回了空文本"
