r"""前端判据里「用固定字符数切源码」的窗口清单，必须与本文件写出来的完全一致。

## 起因（2026-10-04）

`app/frontend/tests/excerpts_panel.test.mjs` 有一处这样的判据：

    const open = PAPERS_JS.slice(PAPERS_JS.indexOf('function openPaper'),
                                 PAPERS_JS.indexOf('function openPaper') + 3000);
    assert.match(open, /loadExcerpts\(\)/, 'openPaper 没调 loadExcerpts');

那天我给 `openPaper` 加了一段解释**为什么 `ftName` 必须在开头清**的注释
（约 500 字符），`loadExcerpts()` 就被推出了那个 3000 字符窗口，
`打开详情时要把摘录拉回来` 变红。

**那次红与被测行为完全无关** —— 摘录照样在拉，`loadExcerpts()` 好好地在那儿。
只有人读报告时才会把它读成「我把功能改坏了」。

⇒ 那个 `+ 3000` **不是精度，是悬崖**：任何人往那个函数里正常加一段注释就断。
⇒ 当时的正确处理是**修守卫**（改成按结构切到下一个同级函数），
  **不是**把注释删短、也不是把 3000 改成 3500。

## 这条测试钉的是什么

不是「这些窗口必须被修掉」—— 那是可以分批做的清理，不是缺陷。
钉的是**清单不许与现实分家**：

1. 实测出来的「哪些文件、各有几个多大��窗口」必须等于 EXPECTED_WINDOWS
2. 每个文件必须在 `app/frontend/tests/` 下真实存在

于是：谁修掉了某处窗口 → 第 1 条红 → 他必须回来把清单更新掉；
谁新增了一处窗口 → 第 1 条红 → 新窗口会被登记进来，不会变成没人知道的悬崖。

## 为什么清单按「窗口大小」而不是「行号」登记

第一版登记的是 `(行号, 大小)`，结果**第一次跑就红**——
而红的不是产品，是我在 `papers_import_truth.test.mjs` 上方加了几行注释，
行号全体平移。

⇒ 行号是个**与被测性质无关**的量：别人在文件上方正常加个注释就会让本守卫变红。
⇒ 改成登记「这个文件里有哪几个大小的窗口」。它对无关编辑免疫，
  又仍然能抓到**新增 / 删除 / 改小**这三类真变化。

## 剥注释：必须用状态机，两条正则都不行（2026-10-04 实测踩过）

第一版用两条正则，**量错了**：

    先剥字符串（把 '...' 换成 ""）→ 再剥注释
    ⇒ 注释里一个撇号（`// don't do this`）被当成字符串起点，
      一路吃到下一个撇号 —— 中间跨过大段**真代码**
      ⇒ `paper_figures_ui.test.mjs` 整文件从清单里消失（假阴性）
      ⇒ `library_search_sort.test.mjs` 两处只剩一处

    先剥注释 → 再剥字符串
    ⇒ 字符串里的 `//`（比如 URL `https://x`）被当成行注释，
      后半行真代码被吃掉 —— **同一个坑，反方向**

⇒ 只能逐字符走状态机（下面 `_strip`）。另配一条自测盯住它，
   因为「测量口径悄悄失效」的失败形态是**清单恒空**，而那看起来像「问题都修完了」。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "app/frontend/tests"

# .slice(<x>, <x> + N)  —— 反向引用保证两边是**同一个**变量
WINDOW_RE = re.compile(
    r"\.slice\(\s*([A-Za-z_$][\w$.\[\]']*)\s*,\s*\1\s*\+\s*(\d{2,})\s*\)"
)
# ⚠ 2026-10-04 补第二种形态：**回看**窗口 `.slice(<x> - N)`
#   第一版只抓上面那个，于是 `paper_scope_qa.test.mjs` 的
#   `CHAT.slice(CHAT.indexOf('window.Chat = Chat') - 3000)` 完全隐形 ——
#   而它**当场就咬了我**：给 chat.js 加 150 字符注释就把
#   `setPaperScope` 推出窗口，判红，而被测行为毫无变化。
#   ⇒ 「登记过了」不等于「登记全了」，要按**形态**枚举而不是按印象。
BACK_RE = re.compile(
    r"\.slice\(\s*([A-Za-z_$][\w$.\[\]']*(?:\([^()]*\))?)\s*-\s*(\d{2,})\s*\)"
)


def _strip(src: str) -> str:
    """剥掉注释，**保留行数**（用空格顶替，保证按行定位仍然对得上）。

    逐字符走状态机，处理四种嵌套：字符串 / 模板串 / 行注释 / 块注释 /
    **正则字面量**。

    ## 2026-10-04 实测：漏了正则字面量会让本守卫**静默漏测**

    第一版状态机不认 `/.../`。于是 `const re = /don't/;` 里的 `'` 被当成
    字符串起点，一路吃到下一个 `'` —— 中间跨过大段真代码，且**再也不出来**。

        实测 papers_ui.test.mjs：' 出现 4029 次、" 793 次、` 379 次（全是奇数）
        ⇒ 扫描器在文件中部进了字符串状态，EOF 时仍未退出
        ⇒ 追加到文件末尾的变异 `const _v = src.slice(k, k + 777);` **看不见**
        ⇒ 守卫仍然报「7 passed」

    ⚠ **那比没有守卫更糟**：它宣称「清单与现实一致」，而现实里刚加了一处窗口。
    ⇒ 两道保险：
      ① 认正则字面量（用「前一个非空白字符」判断 `/` 是除号还是正则开头）
      ② 退出时**检查状态**：还在字符串或块注释里就**抛错**，
         宁可让守卫当场炸，也不让它安静地少报。
    """
    out: list[str] = []
    i, n = 0, len(src)
    quote: str | None = None
    in_block = False
    # 紧跟在这些字符后面的 `/` 是**正则开头**，不是除号
    REGEX_PREV = set("(,=:[!&|?{};+-*%~^<>")
    prev_code = ""      # 上一个非空白、且不在注释/字符串里的字符
    while i < n:
        c = src[i]
        if in_block:
            if c == "*" and i + 1 < n and src[i + 1] == "/":
                out.append("  "); i += 2; in_block = False
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
            continue
        if quote is not None:
            if c == "\\":
                out.append("  "); i += 2
                continue
            out.append("\n" if c == "\n" else " ")
            if c == quote:
                quote = None
            i += 1
            continue
        # ── 不在字符串、不在块注释里 ──
        if c in "\"'`":
            quote = c
            out.append(" ")
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                out.append(" "); i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            out.append("  "); i += 2; in_block = True
            continue
        if c == "/":
            # 正则字面量 vs 除号：看前一个有意义字符
            if prev_code == "" or prev_code in REGEX_PREV:
                out.append(" "); i += 1
                while i < n:
                    if src[i] == "\\":
                        out.append("  "); i += 2
                        continue
                    if src[i] == "[":
                        # 字符类里 `]` 后面那个 `/` 才结束，正则里的 `/` 不算
                        out.append(" "); i += 1
                        while i < n and src[i] != "]":
                            out.append("\n" if src[i] == "\n" else " ")
                            if src[i] == "\\":
                                out.append(" "); i += 1
                            i += 1
                        if i < n:
                            out.append(" "); i += 1
                        continue
                    if src[i] == "\n":     # 正则不跨行 ⇒ 到行尾还没闭合 = 猜错了
                        break
                    out.append(" "); i += 1
                    if src[i - 1] == "/":
                        break
                continue
            out.append(c); i += 1
            prev_code = c
            continue
        out.append(c)
        if not c.isspace():
            prev_code = c
        i += 1

    if quote is not None or in_block:
        raise AssertionError(
            "剥注释结束时状态没收干净（quote=%r in_block=%r）——"
            "扫描器在文件某处进了字符串/块注释就没出来，"
            "后半截会被整段吃掉 ⇒ 它会**静默漏测**。"
            "先修 _strip，别改清单。" % (quote, in_block))
    return "".join(out)


def measure() -> dict[str, list[str]]:
    """实测：文件名 -> 窗口大小列表。

    两种形态都收（顺序 + 回看），用前缀区分：
      · `+900`  = `.slice(i, i + 900)`      正向
      · `-3000` = `.slice(x - 3000)`        回看
    合成一个列表，同一文件里两种形态混排。
    """
    out: dict[str, list[str]] = {}
    for f in sorted(TESTS.glob("*.mjs")):
        src = _strip(f.read_text(encoding="utf-8"))
        sizes = ["+" + m.group(2) for m in WINDOW_RE.finditer(src)]
        sizes += ["-" + m.group(2) for m in BACK_RE.finditer(src)]
        if sizes:
            out[f.name] = sorted(sizes, key=lambda s: (s[0], int(s[1:])))
    return out


# ⚠ 这份清单是**剥注释 + 认正则字面量之后实测抄下来的**。
#   2026-10-04 量过三轮才稳：
#     ① 直接 grep `\.slice(.*+ [0-9]{3,})`  ⇒ 14 文件 / 21 处（**含注释里的 6 处**）
#     ② 两条正则剥注释（先剥字符串）    ⇒ 10 文件 / 13 处（**少报**：扫描器被
#                                        正则里的撇号带进字符串状态出不来）
#     ③ 状态机 + 正则字面量 + 退出查状态 ⇒ **13 文件 / 19 处**（真值）
#   `excerpts_panel` 不在表里是对的：它那处 `+ 420` 现在只存在于注释。
#
# ⚠ 2026-10-04 再补第二种形态（**回看**窗口 `.slice(x - N)`）之后又变了。
#   当天就咬了我一次：`paper_scope_qa.test.mjs` 的
#   `CHAT.slice(CHAT.indexOf('window.Chat = Chat') - 3000)`
#   在第一版清单里**完全隐形**（只抓 `x + N`），
#   而给 chat.js 加 150 字符注释就把 `setPaperScope` 推出了那个窗口，
#   判红 —— 而被测行为毫无变化。
#   ⇒ **「已经登记过」不等于「登记全了」**：要按**形态**枚举，不是按印象。
#     下面带 `-` 的就是回看窗口。
EXPECTED_WINDOWS: dict[str, list[str]] = {
    "citation_chain.test.mjs": ["+900"],
    # ⚠ 2026-10-04 新增：`named_section_banner.test.mjs` 里有两处
    # 「从 `if (payload.scoped_named_section)` 起往后读 900 字符」的窗口。
    # ⚠⚠ 那两处是**故意**的固定行数：它们要确认「横幅分支里没有误挂
    #   告警色 / 有渲染 reason / 有渲染 hint」——而那几行是紧挨着的，
    #   换成一个随结构走的正则就等于让它和被测代码同步演化。
    #   ⇒ 登记进来（守卫的规矩：新增窗口必须登记，它是没人知道的悬崖）。
    "named_section_banner.test.mjs": ["+900", "+900"],
    "cite_jump_section.test.mjs": ["+200"],
    "input_history.test.mjs": ["+400", "+900", "+900"],
    "library_search_sort.test.mjs": ["+400", "+900"],
    "paper_figures_ui.test.mjs": ["+400", "+400"],
    "paper_scope_qa.test.mjs": ["+700"],
    "papers_empty_state_truth.test.mjs": ["+900"],
    "papers_import_and_mode.test.mjs": ["+500", "+900", "+1200", "+2000"],
    "papers_import_truth.test.mjs": ["+600"],
    # ⚠ 2026-10-21 新增：`papers_pull_last_run.test.mjs` 里那处 `+400`
    #   是「静态文案不许预判历史」那条判据的**取样窗口**：
    #   它要确认 `id="papers-pull-status"` 那一行**之后**的 400 字符里
    #   **没有**「还没有拉取过」这个历史断言。
    #   为什么是固定窗口而不是随结构走：那条判据要防的是
    #   **有人在静态 HTML 里偷偷写回一句预判历史的话** ⇒
    #   取样范围必须**紧贴那一行**（放宽到全文 ⇒ 别处出现同名字符串
    #   也会误判；收窄到几十字符 ⇒ 换行改写就漏掉）。
    #   ⇒ 登记进来 = 承认它是已知的悬崖：改它要知道自己在改取样范围。
    "papers_pull_last_run.test.mjs": ["+400"],
    "papers_ui.test.mjs": ["+900"],
    # ⚠ 2026-10-06 新增：`fulltext_math_delivery.test.mjs` 里那处 `+420`
    #   是**诊断窗口**，而且**只在失败分支跑**（`if (!disp.length)` 里）——
    #   承重的 `assert.ok(disp.length > 0, ...)` 在它外面。
    #   ⇒ 它不承载任何判据职责，载荷是改坏时才有人看的「面板正文段前 420 字符」。
    #   为什么还是登记而不是把窗口改成随结构走：那个分支的用途就是
    #   **让人眼直接看到原始 HTML**，一换成正则挑段落，诊断信息本身
    #   就跟着被测代码演化了 ⇒ 正是「判据与产品共用同一份手抄」的变体。
    #   登记进来 = 承认它是已知的悬崖：改了它要知道自己在改诊断输出。
    "fulltext_math_delivery.test.mjs": ["+420"],
    # ⚠⚠ 2026-10-06 补登记：这两个文件是**守卫自己红了好几笔**才发现的。
    #
    # 上一笔更新这份清单的是 `4737df4`，而这两个文件后来又被
    # `5f4758f`（关键词检索的补救命令）和 `4dbf85e`（中文查询被误判）
    # 各加了固定字符窗口 —— **改了没登记**。
    #
    # ⇒ 守卫红灯的原文是「新增了一处窗口 ⇒ 登记进来（它是一根没人知道的悬崖）」，
    #   而它自己已经红了很久没人处理 —— 这正是本仓库反复治的那族：
    #   **清单与现实分家**。CLAUDE.md 里那条「文档与现实不会悄悄分家」
    #   在这里的对应物就是这个 EXPECTED_WINDOWS。
    #
    # 现在把窗口按实测登记（守卫的规矩就是登记，而不是删掉窗口），
    # 于是它们从「没人知道的悬崖」变成「已知的悬崖」。
    "papers_vector_remedy.test.mjs": ["+1400", "+1400", "+1400", "+1600"],
    "papers_zh_unbridged.test.mjs": ["+40"],
    # ⚠ 补上回看形态之后**第一次出现**的文件：第一版清单里它完全隐形。
    "session_export_ui.test.mjs": ["-4000"],
    # ⚠ 2026-10-06 删掉 `web_search_started.test.mjs` 的 `["+420"]` 条目**整条**
    #   （第一版我把它改成 `[]`，守卫照样判红 —— 因为 `measure()` 对
    #    「一个窗口都没有」的文件是**不收录**而不是收录空列表。
    #    又一次：文本改对了不等于契约对上了。）
    #   另一笔提交 `d1bc769`（显示 tok/s 与首字延迟）重写了这个判据，
    #   那处 420 字符窗口被**正当地删掉了** —— 文件里的注释现在写着
    #   「原来这里截的是**固定 420 字符窗口**」。
    #   ⇒ 按守卫自己的规矩「修掉了某处窗口 ⇒ 从清单删掉对应条目」处理。
    #   ⚠ 这是**第二次**登记这类漂移（前一次是 `papers_vector_remedy` /
    #     `papers_zh_unbridged` 改了没登记）。同一个坑踩两遍说明：
    #     「改了前端判据要记得回头改清单」这条约定，靠人记是不可靠的。
    "web_search_test_button.test.mjs": ["+6000"],
}


def test_窗口清单与实测一致():
    measured = measure()
    assert measured == EXPECTED_WINDOWS, (
        "前端判据里的「固定字符窗口」清单与实测不一致。\n"
        "  · 修掉了某处窗口 ⇒ 从 EXPECTED_WINDOWS 删掉对应条目\n"
        "  · 新增了一处窗口 ⇒ 登记进来（它是一根没人知道的悬崖）\n"
        "实测：%r" % (measured,)
    )


def test_清单里的文件都真实存在():
    for name in EXPECTED_WINDOWS:
        assert (TESTS / name).exists(), "清单里的 %s 不存在" % name


def test_剥注释状态机_注释里的撇号不吃掉后面真代码():
    """第一版就是栽在这：注释里的 `'` 被当字符串起点，跨行吃掉真代码。"""
    sample = "// don't touch\nvar a = src.slice(i, i + 900);\n"
    got = WINDOW_RE.findall(_strip(sample))
    assert len(got) == 1, "剥完只剩 %d 处窗口，应当是 1" % len(got)


def test_剥注释状态机_字符串里的双斜杠不吃掉后面真代码():
    """反方向的同一个坑：URL 里的 `//` 被当行注释。"""
    sample = 'var u = "https://example.com";\nvar a = src.slice(i, i + 900);\n'
    got = WINDOW_RE.findall(_strip(sample))
    assert len(got) == 1, "剥完只剩 %d 处窗口，应当是 1" % len(got)


def test_剥注释状态机_保留行数():
    """按行定位要成立，行数就不能被吃掉。"""
    sample = "/* a\nb\nc */\nvar x = 1;\n"
    assert _strip(sample).count("\n") == sample.count("\n")


def test_剥注释状态机_块注释里的窗口不算数():
    """excerpts_panel 里那处 +420 现在只在注释里，不该被量进去。"""
    p = TESTS / "excerpts_panel.test.mjs"
    assert "fn.slice(i, i + 420)" in p.read_text(encoding="utf-8"), (
        "用例前提变了：那处 +420 已不在注释里了，"
        "本用例失去意义，也该把它登记进 EXPECTED_WINDOWS")
    assert "+420" not in measure().get("excerpts_panel.test.mjs", [])


def test_变量对变量的偏移才算窗口_j加10是定位终点():
    """`.slice(i, j + 10)` 里 j 来自另一个 indexOf，那是**定位终点**不是窗口。"""
    assert not WINDOW_RE.search("CHAT_JS.slice(i, j + 10)")
    assert not WINDOW_RE.search("CHAT_JS.slice(i, k + 1234)")
    assert WINDOW_RE.search("CHAT_JS.slice(i, i + 1234)")
