"""守卫：中文查询「其实没被检索」这件事必须被说出来，且不许说错机制。

## 要害在哪（2026-10-06 实测，打的是产品真路径 `/api/papers`）

31 句真实的科研中文问句（`.cache/probe/measure_zh_unbridged.py`）：

    桥接为空                 22 / 31 (71%)
    0 命中                   20 / 31 (65%)
    桥接为空 **且** 0 命中     20 / 31 (65%)

**近三分之二的中文提问根本没能被检索**，而界面上它们与「库里真的没有
这篇论文」长得一模一样（`emptyStateKind` 判 `no-results`，标题「没搜到」）。

机制：`chunks_fts` 的 tokenizer 是 `unicode61`，**写入侧不分词**；
分字发生在**查询侧**，`_fts_query` 把每个汉字用空格隔开再整体加引号：

    怎么复现这个结果  →  "怎 么 复 现 这 个 结 果"

=「这 8 个字必须**连续**出现在同一块里」。库里是英文论文。

## 本文件钉四件事

1. `zh_unbridged` 判别函数本身（含**中英混合的反例**）
2. 三个响应出口都带这个键（正常 / 降级 / `/search`）
3. **不新增 `papers_state` 枚举值** —— 改用新键，别动既有的值域
4. ⚠ **跨语言守卫**：界面文案里点名的中文术语**必须真的在词表里**。
   这是本项目反复栽的那一族的最后一块：不把人指到不存在的说法。
   文案在 JS、词表在 Python，没有这道守卫的话，删掉一个词
   用户就会照着一个已经失效的例子去改写查询。
"""
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REAL_DB = Path(os.environ.get("ASSISTANT_TEST_REAL_PAPERS_DB", str(ROOT / "memory_store" / "papers.db")))
LIBRARY = (ROOT / "app/backend/library.py").read_text(encoding="utf-8")
SERVER = (ROOT / "app/backend/server.py").read_text(encoding="utf-8")
PAPERS_JS = (ROOT / "app/frontend/js/papers.js").read_text(encoding="utf-8")


def _code_only(text: str) -> str:
    """剥掉整行注释。

    ⚠ 这不是洁癖，是**判据自己的命**：本文件里写过一句注释
    「必须在 `if retr is not None:` 之外初始化」，而下面那条判别顺序的
    用例就是全文搜 `if retr is not None:` —— 不剥注释的话它先搜到
    **自己那行注释**，判据把自己的说明判成了代码。
    （`test_zh_bridge_traceable.py:41` 记的是同一族：它的 docstring 里
    写着 `_zh_note` 的字面量，全文搜会把自己判红。）
    """
    return "\n".join(ln for ln in text.splitlines()
                     if not ln.lstrip().startswith("#"))


# ── 1. 判别函数 ─────────────────────────────────────────────────

@pytest.mark.parametrize("q,want,why", [
    ("怎么复现这个结果", True, "纯中文、零桥接"),
    ("怎么复现", True, ""),
    ("的了吗", True, "全是汉字"),
    ("超参数", True, "零桥接但**有命中**（见下面那条 total>0 的前端守卫）"),
    ("实验设置", False, "桥接上了"),
    ("注意力机制", False, "桥接上了"),
    ("attention 怎么调", False, "混合：拉丁词照样能搜，不能说没被检索"),
    ("fine-tune 怎么微调", False, "混合"),
    ("attention mechanism", False, "纯英文"),
    ("", False, "空串"),
])
def test_判别函数(q, want, why):
    from indexer.search import zh_query_unsearchable
    assert zh_query_unsearchable(q) is want, \
        "q=%r 判成 %s（期望 %s）：%s" % (q, zh_query_unsearchable(q), want, why)


def test_零桥接不等于没有拉丁词():
    """「桥接为空」**不能**顶替「这次 FTS 手里没有拉丁词」。

    `attention 怎么调` 桥接为空，但 `attention` 是能搜的 ——
    拿 `zh_bridge is None` 顶替会对它谎报「没被检索」，
    那是**反方向**的谎报，比原来的更难发现。
    """
    from indexer.search import _scan_bridge, zh_query_unsearchable
    assert _scan_bridge("attention 怎么调")[0] == [], "前提变了：这条该重写"
    assert zh_query_unsearchable("attention 怎么调") is False


def test_切词与检索表达式同源():
    """`_query_runs` 与 `_fts_query` 必须用同一份切法。

    两处不同步 ⇒ 判别式会对**实际搜得到**的混合查询说「没被检索」。
    这条钉住「同一个模块级函数」这个事实，而不只是行为碰巧一致。
    """
    from indexer import search
    src = (ROOT / "indexer/search.py").read_text(encoding="utf-8")
    assert "def _query_runs(" in src, "切词逻辑没有被抽出来"
    body = src.split("def _fts_query(", 1)[1].split("\ndef ", 1)[0]
    assert "_query_runs(query)" in body, \
        "_fts_query 没有走 _query_runs —— 两处切法会漂"
    assert search._query_runs("attention 怎么调") == ["attention", "怎么调"]


def test_fts_query_表达式逐字未变():
    """抽 `_query_runs` 之后，真实表达式必须一模一样。"""
    from indexer.search import _fts_query
    assert _fts_query("怎么复现这个结果") == '"怎 么 复 现 这 个 结 果"'
    assert _fts_query("attention mechanism") == '"attention" OR "mechanism"'
    # 顺序敏感的那条：[:8] 截断必须在去停用词**之后**
    assert _fts_query(
        "How do I fine-tune a large language model with reinforcement learning?"
    ) == ('"fine-tune" OR "large" OR "language" OR "model" '
          'OR "reinforcement" OR "learning"')


# ── 2. 三个出口都带键 ────────────────────────────────────────────

def test_列表响应带_zh_unbridged():
    assert '"zh_unbridged": zh_unbridged' in LIBRARY, \
        "GET /api/papers 的响应体里没有 zh_unbridged"


def test_降级信封也带_zh_unbridged():
    """与 `zh_bridge` 同一纪律：键恒在，调用方不用「键不存在」去推断。

    ⚠ 范围**只含列表接口**的三个降级出口，按 `limit=lim` 认。
      `library.py` 里还有第四个降级出口属于 **BibTeX 导出**（用
      `limit=cap_n`），本轮**刻意没给它加这个键** ——
      加一个没有任何消费方读的键，正是本项目在治的
      「字段写好了没人消费」。BibTeX 那条路要改得连同
      `exportHeadText` 一起改，那是另一笔。
    """
    lines = _code_only(LIBRARY).splitlines()
    degraded = [i for i, ln in enumerate(lines)
                if "match=None" in ln and "limit=lim" in ln]
    assert len(degraded) == 3, \
        "列表接口的降级出口应该有三处，实际 %d 处：%s" % (
            len(degraded), [lines[i].strip()[:50] for i in degraded])
    for i in degraded:
        # ⚠ 必须看**调用块**而不是单行：`zh_unbridged=False` 后面跟着一段
        #   说明为什么降级时给 False，它在 `match=None` 那行的**下面**。
        #   逐行断言会让这条判据只在该键恰好与 zh_bridge 同一行时才成立 ——
        #   而那正是排版，不是契约。
        block = "\n".join(lines[i:i + 10])
        assert "zh_unbridged=False" in block, \
            "降级信封少了 zh_unbridged 键：%s" % lines[i].strip()[:70]


def test_search_也带_zh_unbridged():
    assert '"zh_unbridged": zh_unbridged' in SERVER, \
        "/search 响应体里没有 zh_unbridged"
    assert "zh_query_unsearchable" in SERVER, \
        "/search 没有去问「这次 FTS 手里有没有拉丁词」"


def test_降级路径不会因初始化缺失而崩():
    """`/search` 里 `zh_unbridged` 必须在 `if retr is not None:` 之外初始化。

    放在里面的话 `retr is None` 那条路会 NameError —— 而那正是
    「压根没装检索器」的降级场景，故障会在降级时被降级本身引发。
    """
    body = _code_only(SERVER).split('zh_bridge = ""', 1)[-1]
    init = body.index("zh_unbridged = False")
    guard = body.index("if retr is not None")
    assert init < guard, "初始化写在检索块内部了"


# ── 3. 不新增状态枚举值 ──────────────────────────────────────────

def test_papers_state_值域没有被动():
    """改用新键补区分，**不动** `papers_state` 的取值集合。

    理由与 CLAUDE.md 记的那次同源：多处在断 status 字符串，
    新增值会被未知的消费方落进 `else` 分支（实测 `workflows_api.py:380`
    落进 "ok"、`workflow-client.js:340` 落进「❌ 失败」）。
    """
    known = {"no_db", "empty", "no_index", "error", "ok"}
    found = set(re.findall(r'papers_state\s*=\s*"([a-z_]+)"', SERVER))
    assert found <= known, "papers_state 出现了新取值：%s" % (found - known)
    # 反向钉住：新键不得被拿来改写旧键的赋值
    assert not re.search(r"papers_state\s*=\s*.*zh_unbridged", SERVER), \
        "不许借新键改 papers_state 的值域"


# ── 4. 跨语言守卫：文案点名的术语必须真在词表里 ──────────────────

def _zh_unbridged_copy_block() -> str:
    i = PAPERS_JS.find("if (kind === 'zh-unbridged')")
    assert i >= 0, "papers.js 里没有 zh-unbridged 这个空态分支"
    j = PAPERS_JS.find("if (kind === 'no-results')", i)
    assert j > i, "zh-unbridged 分支后面没有 no-results，块切不出来"
    return PAPERS_JS[i:j]


def test_文案点名的术语都在词表里():
    """⚠ 这条是本文件存在的主要理由之一。

    文案里写着「例如带「过拟合」「数据泄漏」这类术语」——
    那两个词要是从 `_ZH_EN_TERMS` 里删了，用户照着改写查询，
    换来的还是同一个逐字短语，等于被指到一条不存在的路。
    """
    block = _zh_unbridged_copy_block()
    # ⚠ 必须先剥注释：docstring 式注释里也有「」，它们不是文案。
    #   不断的话注释里的词会混进判据（断言范围要正好等于它声称的范围）。
    code = "\n".join(ln for ln in block.splitlines()
                     if not ln.lstrip().startswith("//"))
    named = set(re.findall(r"「([^」]+)」", code))
    assert named, \
        "文案里一个「」都没解析到 —— 正则或文案改了，守卫会静默失效"

    from skills.research.arxiv_search import _ZH_EN_TERMS
    missing = sorted(t for t in named if t not in _ZH_EN_TERMS)
    assert not missing, \
        "文案点名了词表里没有的术语 %s —— 用户照着改写还是搜不到" % missing


def test_文案不许无条件承诺换个说法():
    """「换个说法」若单独出现而不带成立条件，就是本轮在治的那个假建议。"""
    block = _zh_unbridged_copy_block()
    code = "\n".join(ln for ln in block.splitlines()
                     if not ln.lstrip().startswith("//"))
    if "换个说法" in code:
        assert "只有在能换出术语时才有用" in code, \
            "说了「换个说法」却没给它成立的条件 —— 对纯中文必然无效"
    assert "英文关键词" in code, \
        "没有给一个真能用的下一步"


def test_no_results_补上了机制的后果():
    """「中文按字分段」是对的，漏的是「要求字字连续」这个后果。

    不补这句，用户读到「换个说法或去掉条件再试」，
    而对纯中文换个说法改的还是同一个逐字短语。
    """
    i = PAPERS_JS.find("if (kind === 'no-results')")
    assert i >= 0, "papers.js 里没有 no-results 分支"
    block = PAPERS_JS[i:i + 1200]
    code = "\n".join(ln for ln in block.splitlines()
                     if not ln.lstrip().startswith("//"))
    assert "连续出现" in code, \
        "no-results 的机制描述缺了「要求字字连续」这个后果"


# ── 5. 端到端：真起路由，键真的出现在响应里 ─────────────────────

def _list_papers_real_db(q):
    import app.backend.library as lib
    real = REAL_DB
    orig = lib.db_path
    lib.db_path = lambda: real
    try:
        r = lib.list_papers(q=q, limit=3)
    finally:
        lib.db_path = orig
    if hasattr(r, "body"):                       # JSONResponse 分支
        r = json.loads(bytes(r.body).decode("utf-8"))
    return r


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_中文零桥接查询会说没被检索():
    r = _list_papers_real_db("怎么复现这个结果")
    assert "zh_unbridged" in r, "响应里没有 zh_unbridged 键"
    assert r["zh_unbridged"] is True, \
        "这句实测桥接为空且全是汉字，应当被标出来，实际 %r" % r.get("zh_unbridged")
    assert r["total"] == 0, \
        "前提变了（total=%s），这条用例要重写" % r.get("total")


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_英文查询不被标成没被检索():
    r = _list_papers_real_db("attention mechanism")
    assert r["zh_unbridged"] is False, \
        "英文查询被标成「没被检索」—— 那是反方向的谎报"


@pytest.mark.skipif(
    not REAL_DB.exists(),
    reason="需要 memory_store/papers.db")
def test_端到端_桥接成功的中文不被标成没被检索():
    r = _list_papers_real_db("注意力机制")
    assert r["zh_bridge"] == "注意力机制"
    assert r["zh_unbridged"] is False, \
        "桥接成功了还说「没被检索」"
    assert r["total"] > 0
