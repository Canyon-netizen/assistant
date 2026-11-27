# -*- coding: utf-8 -*-
r"""变异自测：把 diffuse 标签退回去，缺陷必须复活。

与 test_exact_match_diffuse.py **分文件**（本文件自己会改源码）。

**必须变红的是日常回归**，本文件只负责确认「把修复退回去，回归真的会红」。

⚠ 变异点的症状必须**先跑一遍拿到**，不能从「代码看起来会怎样」推。
   本文件的两个变异点症状都是实测出来的，见各条的 MUTATION 表注。
"""
import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "indexer", "search.py")
BAK = SRC + ".pre_diffuse_mutant"
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_diffuse")

# (tag, [(锚点, 替换)], 说明)
# 症状是实测的，不是推的：
#   1. 退回二分标签 → 800 块库里 700 块含 "a" 的查询重新标成 exact
#   2. 标签阈值改回带下界 → 100 块库里 10 块含 "a"（10%）重新标成 exact
#      （实测：_noise_limit(100) = max(60, 7) = 60，10 < 60 判「够好了」）
MUTATIONS = [
    (
        "revert_to_binary_label",
        [(
            """        exact_hits, exact_limit = self._exact_match_facts(query)
        # 统计失败时 exact_hits == 0，此时**不**改标签（保守）
        discriminating = exact_hits <= exact_limit if exact_hits else True""",
            """        exact_hits, exact_limit = 0, 0
        discriminating = True""",
        )],
        "退回 2026-10-02 之前的两分标签：只区分 exact / relaxed",
    ),
    (
        "label_limit_with_floor",
        [(
            # ⚠⚠ 2026-10-18：锚点跟着 `_label_noise_limit` 的实现一起改名了。
            # ⛔ 本文件所有变异都是**按字面文本 str.replace** 打进去的
            # ⇒ 生产代码哪怕只是**等价重构**，锚点不跟着改就会**静默变成空操作**。
            # ✅ 好在本台架自带自检（`assert old in text`），
            #    所以它是**当场响亮地红**，而不是悄悄失去牙齿 ——
            #    ⚖ 这正是「每条控制都要能指出一个让它的状态翻转的操作」的价值。
            # ⚖ 记一笔：这一条是我自己踩的，而教训半小时前才刚写进记忆
            #    「等价改写也会破坏按字面文本建夹具的下游」。
            "    return max(1, int(n * _LABEL_NOISE_CAPTURE_RATIO))",
            "    return _noise_limit(n)",
        )],
        "标签阈值共用带 60 下界的 _noise_limit —— 小库上标签直接失效",
    ),
]


# 本次运行开始时的源码原文 —— 还原正确性的判据。
# 刻意不依赖磁盘上的 .bak：还原完成后 .bak 会被删掉，
# 而「还原后拿到的不是它」正是那个静默还原 bug 的症状。
_PRISTINE = None

def _backup():
    """**每次都重新快照**，绝不复用磁盘上已有的那份。

    ⚠ 2026-10-03 修的真 bug。原文是::

        if not os.path.isfile(BAK):
            shutil.copy2(SRC, BAK)

    意思是「已有 .bak 就不更新」，于是**上一次运行残留的 .bak 成了本次的
    还原点**。实测后果：磁盘上留着 `indexer/search.py.pre_diffuse_mutant`
    （存的是当天 08:56 的旧源码），此后**每跑一次 `pytest tests/indexer`
    就把 indexer/search.py 覆盖回那个旧版本** —— 新写的功能被静默还原，
    而 git status 只显示一条与测试毫不相干的 modified。

    这不是理论风险：本轮加「英文停用词」时改的就是 search.py，
    跑完 indexer 套件发现改动没了，追查了两轮才定位到这里。

    崩溃保护不受影响：每次运行都会先落一份当次快照，
    进程被 kill / 断电时磁盘上仍有 pristine 副本可自愈。
    """
    global _PRISTINE
    with open(SRC, encoding="utf-8") as f:
        _PRISTINE = f.read()
    shutil.copy2(SRC, BAK)
    return BAK


def _restore():
    """还原，并**逐字复验**真的还原回去了。

    刻意不用 ``shutil.copy2(BAK, SRC)``：copy 失败时 SRC 可能已经是
    半个文件，而「看起来调用过了」没有任何保证。读出来比一遍更可靠，
    出错时能明确报「还原失败」而不是留个坏文件给后面的用例。
    """
    if not os.path.isfile(BAK):
        return
    pristine = _PRISTINE
    assert pristine, "本轮没做过备份，无法判断还原是否正确"
    with open(SRC, "w", encoding="utf-8") as f:
        f.write(pristine)
    with open(SRC, encoding="utf-8") as f:
        if f.read() != pristine:
            raise AssertionError("%s 还原失败：内容与快照不一致")
    # 还原已完成，快照没有用途了。留着会成为下一次运行的还原点
    # （那正是 2026-10-03 踩到的静默还原 bug）。
    if os.path.isfile(BAK):
        os.remove(BAK)


@pytest.fixture
def mutant_env():
    _backup()
    try:
        yield
    finally:
        _restore()


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    name = "mutant_diffuse_%s" % tag
    path = os.path.join(TMP, "%s.py" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        # ⚠ 必须还原：pytest 一个目录一个进程，泄漏会污染同进程后续用例
        sys.modules.pop(name, None)
    return mod


def _probe(mod, tmp_path, total, common_in, rare_in, query="a"):
    """在给定模块上跑一遍「造库 → 检索 → 看标签」。"""
    db = str(tmp_path / ("m_%d_%d.db" % (total, common_in)))
    if not os.path.exists(db):
        import sqlite3
        con = sqlite3.connect(db)
        con.executescript("""
            CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                text TEXT, section TEXT, tokens INTEGER);
        """)
        con.execute("INSERT INTO papers VALUES ('p1','t')")
        rows = []
        for i in range(total):
            if i < common_in:
                body = "the common a token appears in chunk %d" % i
            elif i < common_in + rare_in:
                body = "rare controllable term in chunk %d" % i
            else:
                body = "filler sentence %d with unique xyzzy%d" % (i, i)
            rows.append(("p1", i, body, "S%d" % i))
        con.executemany("INSERT INTO chunks (paper_id,seq,text,section,tokens)"
                        " VALUES (?,?,?,?,?)",
                        [(p, s, t, sec, len(t) // 4) for p, s, t, sec in rows])
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                    "text, chunk_id UNINDEXED, paper_id UNINDEXED)")
        con.executemany("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                        "VALUES (?,?,?)",
                        [(mod.cjk_segment(t), i + 1, "p1")
                         for i, (_p, _s, t, _sec) in enumerate(rows)])
        con.commit()
        con.close()

    r = mod.PaperRetriever(db_path=db)
    r._embed_query = lambda q: None
    return [h["match"] for h in r.retrieve(query, top_k=5)]


def test_负控_原版两个场景都判diffuse(mutant_env, tmp_path):
    """未变异时必须 diffuse —— 否则后面的红没有意义。"""
    with open(SRC, encoding="utf-8") as f:
        mod = _load("pristine", f.read())
    big = _probe(mod, tmp_path, 800, 700, 12)
    small = _probe(mod, tmp_path, 100, 10, 3)
    assert all(m == "diffuse" for m in big), \
        "负控就红了：800 块库 87.5%% 命中竟标成 %s" % big
    assert all(m == "diffuse" for m in small), \
        "负控就红了：100 块库 10%% 命中竟标成 %s" % small


def test_负控_特异词仍是exact(mutant_env, tmp_path):
    with open(SRC, encoding="utf-8") as f:
        mod = _load("pristine2", f.read())
    tags = _probe(mod, tmp_path, 800, 700, 12, query="controllable")
    assert all(m == "exact" for m in tags), \
        "负控就红了：特异词被降级成 %s" % tags


@pytest.mark.parametrize("tag,edits,desc", MUTATIONS,
                         ids=[m[0] for m in MUTATIONS])
def test_变异_每个都让对应场景退回exact(mutant_env, tmp_path, tag, edits, desc):
    """每个变异都必须让它**对应**的那个场景退回 exact。

    ⚠ 每个变异配它自己要用的场景：共用一个场景等于只测了一个。
       第一个变异影响大库，第二个只影响小库（下界 60 恰好在真库 864 块上
       与比例 62 一致，所以只有小库能分开它们）。
    """
    with open(SRC, encoding="utf-8") as f:
        text = f.read()
    for old, new in edits:
        assert old in text, "锚点找不到，变异没打进去：%r" % old[:60]
        text = text.replace(old, new, 1)
    for old, _new in edits:
        assert old not in text, "变异体没生效：%r 仍在源码里" % old[:60]

    mod = _load(tag, text)
    if tag == "revert_to_binary_label":
        probe = _probe(mod, tmp_path, 800, 700, 12)
    else:
        probe = _probe(mod, tmp_path, 100, 10, 3)
    assert all(m == "exact" for m in probe), \
        ("变异没生效：%s 之后场景仍是 %s，回归抓不住它" % (desc, probe))


def test_源码完整性_变异后已还原(mutant_env):
    """跑完必须复验源码：`.bak` 还原失败的话，后面所有用例都在测变异体。"""
    with open(SRC, encoding="utf-8") as f:
        after = f.read()
    with open(BAK, encoding="utf-8") as f:
        pristine = f.read()
    assert after == pristine, "indexer/search.py 没还原成功"
    assert "diffuse" in after, "还原后的源码里找不到 diffuse 标签"


def test_bak快照本身没被污染(mutant_env):
    """负控快照必须不带变异，否则它永远绿，正是它存在的目的所反对的。"""
    snap = _PRISTINE
    assert snap, "本轮没做过备份，无法判断快照是否被污染"
    assert "diffuse" in snap, "`.pre_diffuse_mutant` 快照已被污染，删掉重开"
