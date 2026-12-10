"""区分纯中文短语和含可用术语的检索，并守住原有状态值。"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = (ROOT / "app/backend/server.py").read_text(encoding="utf-8")


# ── 1. 判别函数 ─────────────────────────────────────────────────

@pytest.mark.parametrize("q,want,why", [
    ("怎么复现这个结果", True, "纯中文、零桥接"),
    ("怎么复现", True, ""),
    ("的了吗", True, "全是汉字"),
    ("超参数", True, "纯中文可能在库里有原文匹配"),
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


# ── 2. 不新增状态枚举值 ──────────────────────────────────────────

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
