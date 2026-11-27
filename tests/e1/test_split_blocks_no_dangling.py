"""正好 7 个汉字的整段，在放宽检索里**被静默丢弃**。

## 起因

`_split_blocks()` 切中文块，块长要求 `_MIN_BLOCK=4` ~ `_MAX_BLOCK=6`。
末块不足 4 字时，**原实现**是「并回上一块，没有上一块就 `break`」。

`n = 7` 是**唯一**会踩中后一支的长度：
`7 > _MAX_BLOCK(6)` ⇒ `size = 7 - 4 = 3 < 4`，而此时 `blocks` 还是空的，
「并回上一块」无处可并 ⇒ `break` ⇒ **返回 `[]`**。

后果：`_fts_query_relaxed()` 对这一整段**一条表达式都拼不出来**
⇒ 放宽腿**跳过这一段** ⇒ 界面上「没找到」，而这一段其实**根本没被检索过**。

合成库证明它确实该被检索（正文里就有这个连续短语）：

    修前  块=[]      表达式=''                命中 0 篇
    修后  块=['大模型推理加速']  表达式='"大 模 型 推 理 加" *'   命中 1 篇（p2，正文含该短语）

## ⚠⚠ 这一轮最重要的结论：**在你现在这个库上，修它是中性的**

真库（837 篇 / 51958 块）实测，修前修后**每一类查询的结果集完全相同**：

| 查询类别 | 修前 | 修后 | 说明 |
|---|---|---|---|
| 拉丁词（reinforcement / diffusion / …，13 条） | 相同 | 相同 | `"Reinf"* OR "orce"* OR "ment"*` 的并集 = 整词匹配集 |
| 中文 7 字 | 相同 | 相同 | 精确/桥接路已经覆盖，放宽腿轮不到 |
| 中文 13 字 | 相同 | 相同 | 同上 |
| 垃圾词 | 0 | 0 | 见下 |

所以这不是一个「用户现在能感觉到」的问题，是**结构性缺陷**：
那一段查询**从来没被检索过**，界面却报「没找到」——
在**别人的**库上（那里也许真有这么个连续短语）它就是实打实的漏检。

## ⚠⚠ 第二条结论：不要用「切成两块重叠」来修

第一版把 7 字切成**两块重叠**（4+4），真库 A/B 看着是纯赚：

    长序列建模方法  0 → 8
    小样本学习算法  0 → 16

**去看那 8 篇到底是什么才发现全是噪音**：

    小样本学习算法 → 8 篇全是「强化**学习算法**」，与小样本无关
    大模型推理加速 → 8 篇全是「大**模型**」，与推理加速无关
    完全不存在的词 → 5 篇含「完全/存在的」

3 字前缀 `"学 习 算" *` 在 51958 块里到处都有，而噪音门控阈值 3740 基本不拦。
⇒ 「给 8 篇不相关的、标着 ≈已放宽」比「老实说没找到」**更坏**：
用户会以为这批沾边，翻两篇才发现全不对。

本项目一直守「精度低的词比查不到更坏」，这里不能自己破例。
**最终选择：整段当一块。** 它要求 6 字连续出现，垃圾词打不中，
但这一段**至少走到了 FTS 那一层**，界面能如实说「没命中」。

## 顺带修掉的第二个形态：原实现在 9~12 字会产出**超长块**

`blocks` 非空时走「并回上一块」：`n=13` ⇒ 首块 6 字 + 末块 7 字并进去
= **单块 13 字**。而 `_fts_query_relaxed()` 把末字交给 `*`、其余逐字加引号
⇒ 13 字块要求 **12 字连续出现**。

改成**均分**（块数取「每块不超过 _MAX_BLOCK」所需的最少块数，再摊匀）
后 n=13 ⇒ 5+4+4。

## 判据形态

⚠ 量召回**必须调生产函数**（`_fts_query_relaxed`），不要手拼表达式。
我第一版手拼 `"%s" *` 而生产是 `" ".join(block[:-1]) + " *"`，
量出来全是 0，差点得出「修不修都一样」的错误结论。
"""
from __future__ import annotations

import math
import sqlite3
import sys
import textwrap
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from indexer import search as S  # noqa: E402


def _run(n: int) -> str:
    """造一个**每个位置字符都不同**的串。

    ⚠⚠ 第一版用 `"汉" * n` —— 所有字符相同，于是
      `blocks[-1][-1] == run[-1]` 这条断言**恒真**：
      末块不管截在哪里，最后一个字都是「汉」。
      变异「只返回首块就 return」因此打不红。
      判据要用**位置可区分**的串，否则它测的是「字符串相等」而不是「位置」。
    """
    return "".join(chr(0x4E00 + (i % 400)) for i in range(n))


def _no_hang(fn, where=None, *args, **kwargs):
    """跑 `fn(*args)`，**挂死就抛 AssertionError**，而不是让整个 pytest 静默卡住。

    ⚠⚠ 为什么每条判据都要包一层：只要实现里有一处循环不推进，
      **第一个用到它的用例就会挂死**，后面的用例一条都跑不到 ——
      整套判据「全绿还是全挂」全看运气，报告里什么信息都没有。
      变异测试里 S6/S8 都是这么被「抓到」的，但那靠的是**脚本的 timeout**，
      不是判据自己有牙齿。这里把挂死变成一条**指名道姓的失败**：

          n=13 处 _split_blocks 挂死（2.0s）—— 循环不推进

    ⚠ `where` 是**位置参数会被转发给 fn** 的，所以它必须在自己的 `*args` 之前
      单独声明（第一版写成 `_no_hang(fn, *a)`，结果标签被当参数传进
      `_split_blocks`，5 条判据集体 `TypeError`）。
    ⚠ SIGALRM 是 Unix-only。本项目只跑 macOS，但用 `hasattr` 兜住，
      免得哪天在 Windows 上直接 ImportError。
    """
    import signal
    if not hasattr(signal, "SIGALRM"):
        return fn(*args, **kwargs)

    def _boom(signum, frame):
        raise AssertionError(
            f"{where} 处 _split_blocks 挂死（{_LIMIT}s）—— 循环不推进")

    old = signal.signal(signal.SIGALRM, _boom)
    signal.setitimer(signal.ITIMER_REAL, _LIMIT)
    try:
        return fn(*args, **kwargs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


_LIMIT = 2.0


# ── 0. 结构类判据：死代码 ────────────────────────────────────
#
# 行为判据**原理上测不出死代码** —— 死代码不改行为，而上面每一条判据
# 都只看行为。所以「这个分支到底有没有被执行过」必须单独测。

def test_函数里不许有从不执行的行():
    """`_split_blocks` 函数体里，每一行可执行代码都必须真的被走到过。

    起因（2026-10-03 实测）：我给「7 字切不开」这一格写了一个
    `if k == 1 and left > _MAX_BLOCK:` 分支，外加一整段注释解释
    「7 字无论怎么切都不行」。而

        k = ceil(left / _MAX_BLOCK)
        k == 1            ⟺ left <= _MAX_BLOCK
        left > _MAX_BLOCK ⟺ left >= _MAX_BLOCK + 1

    两个条件**互斥** ⇒ 那条分支**一次都没执行过**。
    代价有两层，都不是「判据不够强」能解释的：
      1. 那半页注释描述的是一条不存在的路径 ⇒ 文档与现实分家；
      2. 两条变异测试（S2/S7）打在那行上时**判据全绿** ——
         改了等于没改，测试却在报告「覆盖良好」。

    实现：用 `ast` 精确取函数体语句的行区间（排除 docstring），
    再用 `sys.settrace` 收集真实行命中，两者相减。

    ⚠ 为什么用 `ast` 而不是 `co_lines()`：不可达的 `if` **体**根本没有字节码，
      `co_lines()` 里压根不列它 ⇒ 字节码法同样测不出来。必须按**源码行**查。
    """
    import ast
    import inspect
    import sys

    fn = S._split_blocks
    src = inspect.getsource(fn)
    tree = ast.parse(textwrap.dedent(src))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))

    body = node.body
    skip = set()
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        d = body[0]
        skip.update(range(d.lineno, (d.end_lineno or d.lineno) + 1))

    lines = src.splitlines()
    # ⚠⚠ `inspect.getsource` 抽出来的是**片段**，AST 给的行号从 1 开始；
    #   而 `sys.settrace` 的 `frame.f_lineno` 是**文件绝对行号**。
    #   两者直接相减会得到一整片假的「死行」（第一版就栽在这，
    #   报出 42~46、94~100 —— 94~100 明明每轮都执行）。
    #   `co_firstlineno` 就是这个偏移量：`def` 所在行的绝对行号。
    off = fn.__code__.co_firstlineno - 1

    candidates = set()
    for st in body:
        for ln in range(st.lineno, (st.end_lineno or st.lineno) + 1):
            if ln in skip:
                continue
            t = lines[ln - 1].strip()
            if t and not t.startswith("#"):
                candidates.add(off + ln)

    hits = set()
    code = fn.__code__

    def tracer(frame, event, arg):
        if event == "line" and frame.f_code is code:
            hits.add(frame.f_lineno)
        return tracer

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        # ⚠ 也要套 `_no_hang`：这条判据直接调 `fn`，实现里循环不推进时
        #   它会**第一个挂死**，整份报告里只剩一句 timeout，什么都看不出来。
        for n in range(1, 41):          # 覆盖两条分支：n<=6 走均分，n=7 走整段
            _no_hang(lambda: fn(_run(n)), n)
    finally:
        sys.settrace(old)

    dead = sorted(candidates - hits)
    # 报告要用**绝对行号**去索引 ⇒ 得读整个文件，不能用上面那个片段
    from pathlib import Path as _P
    abs_lines = _P(code.co_filename).read_text(encoding="utf-8").splitlines()
    assert not dead, (
        "这几行在 n=1..40 下**一次都没被执行过**（死代码）：\n"
        + "\n".join(f"  {ln}: {abs_lines[ln - 1].strip()}" for ln in dead)
        + "\n⇒ 注释和判据都可能在描述一条不存在的路径。"
          "死代码不改行为，所以行为判据**原理上测不出它**，只能靠这一条。"
    )


# ── 1. 纯函数层 ──────────────────────────────────────────────────

def test_七字整段不许从切块里消失():
    """核心断言：7 字是唯一会整段消失的长度。"""
    blocks = _no_hang(lambda: S._split_blocks("大模型推理加速"), "整句")
    assert blocks, "7 字整段被丢掉了 ⇒ 放宽腿跳过它，界面却报「没找到」"
    assert all(len(b) >= S._MIN_BLOCK for b in blocks), (
        f"块长不足 {S._MIN_BLOCK}：{blocks} —— 会退化成 2 字前缀，"
        f"而 _MIN_BLOCK 正是为了防这个（实测「模 型」命中 437 条，占全库一半）"
    )


def test_切不开的长度只发一块_不许切重叠():
    """`_MAX_BLOCK=6` / `_MIN_BLOCK=4` 下只有 7 字切不开。

    这一格**必须整段当一块**。切成两块重叠（4+4）会得到
    `"大 模 型" * OR "推 理 加" *` —— 3 字前缀在全库到处都有，
    实测「小样本学习算法」召回 16 篇**全是「强化学习算法」**，与查询无关。
    本项目守「精度低的词比查不到更坏」，这里不许用召回换噪音。
    """
    blocks = _no_hang(lambda: S._split_blocks(_run(7)), 7)
    assert len(blocks) == 1, f"7 字必须整段一块（切成多块会引入 3 字前缀噪音）：{blocks}"
    assert len(blocks[0]) == 7


def test_切不开的整段必须仍然拼得出表达式():
    """不变式的另一面：不消失 ≠ 能匹配上。

    整段 7 字会要求 6 字连续（`_fts_query_relaxed` 把末字交给 `*`），
    所以垃圾词打不中 —— 这是**特性**，见下一条真库守卫。
    """
    assert S._fts_query_relaxed("完全不存在的词"), (
        "7 字整段应拼出一条形如 `\"完 全 不 存 在 的\" *` 的表达式，"
        "而不是空字符串"
    )


def test_九字以上不许产出超长块():
    """原实现在 9~12 字并出单块超长块（n=13 ⇒ 13 字），要求 12 字连续、命中必为 0。"""
    for n in range(2 * S._MIN_BLOCK, 60):
        blocks = _no_hang(lambda: S._split_blocks(_run(n)), n)
        for b in blocks:
            assert S._MIN_BLOCK <= len(b) <= S._MAX_BLOCK, (
                f"n={n} 块长越界：{blocks}（要求 {S._MIN_BLOCK}~{S._MAX_BLOCK}）"
            )


def test_不得有缝隙且必须完整覆盖():
    """块之间**不允许**重叠（重叠会引入短前缀），也不允许有空洞或截断。

    这里与「允许重叠」的版本相反：不变量是 `''.join(blocks) == run`。
    """
    for n in range(S._MIN_BLOCK, 60):
        run = _run(n)
        blocks = _no_hang(lambda: S._split_blocks(run), n)
        assert "".join(blocks) == run, (
            f"n={n} 不是完整无重叠覆盖：{[len(b) for b in blocks]}"
        )


def test_循环必须严格推进_不许死循环():
    """每轮 `i` 必须前进，否则整个聊天线程会挂死。

    ⚠ 这是实测撞出来的：把 `i = pos` 删掉时判据**死循环**，
      探针跑满 20s 没有任何输出。块数上界就是「严格推进」的推论。

    ⚠⚠ 但**块数上界救不了另一种挂死**：把 `for j in range(k)` 改成
      `range(k - 1)` 时，各块长度之和小于 `left` ⇒ `pos` 没走到末尾
      ⇒ `while` 再转一轮 ⇒ 转出来的是 `[4, 5]` 这种**长度和不足**的序列，
      再转下去就永远转不完。
      也就是说**「均分之后 while 只跑一轮」是错的** —— 只有当
      `sum(size) == left` 时才成立，而这正是 `i = pos` 要保证的东西。
      一旦余数不摊（`size = base`），循环就会反复补尾。
    """
    for n in range(S._MIN_BLOCK, 200):
        blocks = _no_hang(lambda: S._split_blocks(_run(n)), n)
        assert len(blocks) <= math.ceil(n / S._MIN_BLOCK) + 1, (
            f"n={n} 产出 {len(blocks)} 块，超过「严格推进」给出的上界 ⇒ 循环不前进"
        )


# ── 2. 端到端：合成库（可测出的那一种情形）───────────────────

@pytest.fixture()
def synth():
    tmp = tempfile.mkdtemp()
    conn = sqlite3.connect(str(Path(tmp) / "papers.db"))
    conn.row_factory = sqlite3.Row
    from db.indexer.paper_schema import init_db
    init_db(conn)
    texts = {
        "p1": "本文研究大模型推理的效率问题，并讨论推理加速的工程实现",
        "p2": "大模型推理加速是本文主题，包含大量实验",   # ★ 7 字短语**连续出现**
        "p3": "一段完全无关的英文正文 about neural networks",
    }
    for pid, text in texts.items():
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) VALUES (?,?,?)",
                     (pid, "论文 " + pid, "{}"))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id,seq,section,text,tokens) VALUES (?,?,?,?,?)",
            (pid, 0, "Abstract", text, len(text) // 4))
        # ⚠ 必须过 cjk_segment()，与真实写入路径一致；
        #   写入侧不分词、查询侧按短语查，两边对不上就静默命中 0 条。
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (S.cjk_segment(text), cur.lastrowid, pid))
    conn.commit()
    yield conn
    conn.close()


def _relaxed_papers(conn, q):
    """调**生产函数**拿放宽表达式，再数它命中几篇。"""
    expr = S._fts_query_relaxed(q)
    if not expr:
        return 0, expr
    rows = conn.execute(
        "SELECT DISTINCT paper_id FROM chunks_fts WHERE chunks_fts MATCH ?",
        (expr,)).fetchall()
    return len(rows), expr


def test_库里真有该短语时必须能捞到(synth):
    """修前：表达式为空（整段被丢）⇒ 0 篇。修后：1 篇，且**是正确的那篇**。"""
    n, expr = _relaxed_papers(synth, "大模型推理加速")
    assert expr, "放宽表达式为空 —— 整段在切块阶段就没了"
    assert n >= 1, f"放宽腿捞不到任何论文（命中 {n} 篇），表达式：{expr}"


def test_合成夹具本身有效_不是怎么查都零(synth):
    """夹具自检：p2 的正文里确实**连续**出现那 7 个字。

    少了这一条，上面那条判据可能在测一个**空库**，
    或者在测一个「本就不该命中」的场景。
    """
    exact = S._fts_query("大模型推理加速")
    assert exact
    row = synth.execute(
        "SELECT paper_id FROM chunks_fts WHERE chunks_fts MATCH ?", (exact,)
    ).fetchall()
    assert [r[0] for r in row] == ["p2"], f"夹具里 7 字整句命中的是 {[r[0] for r in row]}"


def test_不连续出现时不许硬凑(synth):
    """★ 精度守卫：整段一块要求 6 字连续，正因为如此才不会硬凑。

    「完全不存在的词」是 7 字，放宽腿整段当一块 ⇒ 命中 0 篇。
    如果哪天有人把它改回切成两块重叠，这里会红 —— 那正是
    「0 → 5 篇不相关内容」的那个坑。
    """
    n, expr = _relaxed_papers(synth, "完全不存在的词")
    ids = [r["paper_id"] for r in synth.execute(
        "SELECT DISTINCT paper_id FROM chunks_fts WHERE chunks_fts MATCH ?",
        (expr,)).fetchall()]
    assert n == 0, (
        f"「完全不存在的词」捞到了 {n} 篇 {ids} —— "
        f"7 字切成多块会引入 3 字前缀噪音，界面就会拿不相关的论文冒充命中"
    )


# ── 3. 真库守卫（只验恒等式与「不引入噪音」）─────────────────

def test_真库上垃圾词仍然零命中(monkeypatch):
    """真库 837 篇 / 51958 块。「完全不存在的词」必须仍然 0 篇。"""
    db = ROOT / "memory_store" / "papers.db"
    if not db.exists():
        pytest.skip("真库不存在")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for q in ("完全不存在的词", "zzzqqqxyzzy完全不存在的词wwwvvv"):
            expr = S._fts_query_relaxed(q)
            assert expr, f"「{q}」的放宽表达式为空"
            n = conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                             (expr,)).fetchone()[0]
            assert n == 0, f"「{q}」在真库上命中 {n} 块 —— 这次改动引入了噪音"
    finally:
        conn.close()


# ⚠⚠⚴ 拉丁词只放宽成前缀 —— **别拿「恒等式」当判据**（2026-10-18 重写）
#
# ⚖ 三条断言各防一件具体的事。⚠ **但它们的「牙齿来源」不同，必须分清**，
#   否则会把「测到数据」误报成「测到代码」：
#
#   ① 形态锁   〔代码〕生产表达式必须逐字等于 `"q" *`
#   ② 放宽上限 〔代码〕生产表达式的命中不得超过整词前缀这条天花板
#   ③ 放大/截断 〔语料〕前缀相对精确的增幅、词干相对前缀的残渣占比
#
# ⚠⚠ ③ 是**语料属性**不是代码属性 —— 代码改坏不会让它红，只有语料漂移才会。
#   如实标出来，免得有人拿「③ 绿了」当「检索逻辑没问题」。
#   ⚖ 而①②之所以有牙，是因为它们**调生产函数 `_fts_query_relaxed`**
#   （`41669aff` 立下的规矩：量召回不许手拼表达式）——
#   ⚠⚠⚠ 重写的第一版**漏了这一条**，② 沦为纯数据测量、对代码零牙齿，已改正。
#
# ⚠ 特意**不写** `count('"q" *') >= count('"q"')`：那是**数学恒等式**，
#   前缀集恒含原词，永远为真 ⇒ 写了就是恒绿守卫，比没有更坏。
_LATIN_WORDS = ("reinforcement", "generalization", "regularization",
                "quantization", "calibration")

# ⚖ 阈值全部来自 2026-10-18 真库实测，留 6~10 倍余量：
#     ③a 放大比例实测 0.014% / 0.737% / 0.583% / 0.164% / 0.193%（最大 0.74%）
#     ③b 截断比例实测 0.0046% / 0 / 0.0052% / 0 / 0（最大 0.0052%）
_MAX_PREFIX_WIDENING = 0.05      # 5%   ≈ 实测最大值的 6.8 倍
_MAX_TRUNCATION_DEBRIS = 0.0005  # 0.05% ≈ 实测最大值的 9.6 倍


def test_拉丁词只放宽成前缀_不得重新切分():
    """`_fts_query_relaxed` 对拉丁词**只加前缀**，不得切成多块。

    ⚠⚠⚴ 这条判据的**原版前提是假的** —— 它断言「均分改动会切分长拉丁词」，
    ⛔ 而非 CJK 分支从诞生起就是 `parts.append('"%s" *' % run); continue`。

    实证（不是推断）：`git show 41669aff:indexer/search.py`（**判据诞生那一笔**，
    提交信息报 `tests/e1 438 passed`）里 `_fts_query_relaxed` 的循环体
    与今天的 `@1310-1325` **逐字相同** ⇒ 拉丁切分**从来没有存在过**。

    ⚠⚠⚠ 而原版的对照 `'"%s" *' % q[:-1]` 是**砍掉末字符的词干**，
    在数学上**恒为超集** ⇒ 等式只在「库里不存在任何被截断的拉丁词」时才成立。
    ⇒ 它当年绿是**因为库只有 51958 块**，不是因为判据对。
    库长到 1,082,337 块、全文回填带进 3 块抽取器截断残渣
    （实测命中词是 `Reinforcemen`，即 `reinforcement` 被砍在 `t` 之前；
      原文形如 `... Po Reinforcemen... distribution... IQL ...`）
    之后它才转红 —— **红得对，但原因与它声称的完全不是一回事**。

    ⚠ 原版失败文案写「切成多块后命中从 A 变成 B ⇒ 精度被放宽了」，
    而实测方向**相反**（43470 < 43472，放宽路命中**更少**）⇒
    **措辞与它实际比的东西对不上**。
    """
    for q in _LATIN_WORDS:
        expr = S._fts_query_relaxed(q)
        assert expr == '"%s" *' % q, (
            f"「{q}」放宽成了 {expr!r} —— 期望整词加前缀。"
            f"⚠ 若确实要恢复拉丁切分，请一并改这条判据与下面的两个上限，"
            f"⛔ 别让它们继续绿着描述另一个行为。"
        )


def test_生产表达式的命中不得超过整词前缀():
    """〔代码〕**调生产函数**量召回：放宽面不得超过「整词 + 前缀」这条天花板。

    ⚖ 为什么不用原版那个「等于词干」：词干恒为超集，等式不可满足（见上）。
    ⇒ 真正的天花板是**整词前缀** —— 切块式放宽会突破它，整词前缀不会。

    ⚠ 这条**有牙齿**：一旦拉丁切分被重新引入，`relaxed > ceiling` 当场判红。
    ⚠⚠ 第一版把表达式**自己手拼**，压根没调生产函数 ⇒ 对代码改坏零反应，
    只是一条数据测量。已按 `41669aff` 的规矩改回调生产函数。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.exists():
        pytest.skip("真库不存在")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

    def _n(q):
        return conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            (q,)).fetchone()[0]

    try:
        for q in _LATIN_WORDS:
            expr = S._fts_query_relaxed(q)
            relaxed = _n(expr)
            ceiling = _n('"%s" *' % q)
            assert relaxed <= ceiling, (
                f"「{q}」生产表达式 {expr!r} 命中 {relaxed} 块，"
                f"超过整词前缀天花板 {ceiling} 块 ⇒ 放宽面失控"
                f"（切分式放宽的特征）")
    finally:
        conn.close()


def test_语料侧_前缀放大与截断残渣都有限():
    """〔语料〕前缀相对精确的增幅、词干相对前缀的残渣占比，各有上限。

    ⚠⚠ **这一条量的是语料，不是代码** —— 代码改坏不会让它红，
    只有语料漂移（抽取器退化、正文回填带进脏块）才会。
    ⚗ 如实标成〔语料〕，别拿它当检索逻辑的证据。
    ⛔ 反过来也别拿它绿了当「检索没问题」—— 那正是原版判据栽的跟头。

    ⚠ 词干那半条把一件**数据质量**的事记在检索层的判据里，是有意的 ——
    ⛔ 因为原版判据正是被它顶红的：与其删掉信号，不如给它一个上限。

    ⚠ 实测的真凶（2026-10-18，全库 1,082,337 块里共 3 条）：
        reinforcement   2 条   命中词 `Reinforcemen`
        regularization  1 条
        其余三条查询    0 条
    ⚠ 这些块是**表格抽取残渣**（单元格里 `... Reinforcemen... distribution...`），
    与 slot 剖面里「真残骸约 1.29%」是同一族问题。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.exists():
        pytest.skip("真库不存在")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

    def _n(q):
        return conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            (q,)).fetchone()[0]

    try:
        for q in _LATIN_WORDS:
            exact = _n('"%s"' % q)
            prefix = _n('"%s" *' % q)
            stem = _n('"%s" *' % q[:-1])

            widen = (prefix - exact) / exact if exact else 0.0
            assert widen <= _MAX_PREFIX_WIDENING, (
                f"「{q}」前缀把召回从 {exact} 放大到 {prefix}"
                f"（+{widen:.2%}，上限 {_MAX_PREFIX_WIDENING:.2%}）"
                f"⇒ 语料里有大批以该词为前缀的畸形词")

            assert stem >= prefix, (
                f"「{q}」词干 {stem} < 整词前缀 {prefix} ⇒ "
                f"⚖ 度量前提反了：词干恒为超集，出现这个数说明量错了东西")
            debris = (stem - prefix) / prefix if prefix else 0.0
            assert debris <= _MAX_TRUNCATION_DEBRIS, (
                f"「{q}」词干比整词前缀多出 {stem - prefix} 块"
                f"（{debris:.4%}，上限 {_MAX_TRUNCATION_DEBRIS:.4%}）"
                f"⇒ 抽取器正在大面积把词截断在词中")
    finally:
        conn.close()
