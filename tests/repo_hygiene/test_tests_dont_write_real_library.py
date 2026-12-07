#!/usr/bin/env python3
# tests/repo_hygiene/test_tests_dont_write_real_library.py
#
# 被测对象：tests/conftest.py 的数据重定向
#
# ── 起因（2026-10-01 实测）──
# `tests/workflows/test_paper_ingest_hold_flow.py` 的
# `test_挂起_确认_执行_完整往返` 用 tmp 造的合成 PDF 跑 `paper_ingest` 工作流，
# 而该工作流的 index 步骤**不传 db_path**
# （`workflows/templates/paper_ingest.yaml:36-40`），
# `skills/paper_indexer._db_path(None)` 于是回落到
# `core.paths.data_path("papers.db")` —— **用户的真实论文库**。
#
# 现场：真实库 868 篇里有 34 篇是测试残留，标题是合成 PDF 的填充文本
# 「Retrieval Augmented Generation Survey dense retrieval augmented generation ...」，
# pdf_path 指向 /private/var/folders/.../mcode-sandbox/.../tmpXXXX/paper.pdf，
# added_at 散布 34 个时间点 —— **每跑一次那个测试就往用户库里塞一篇**。
#
# `db/__init__.py` 的注释早就写明了这个坑，但注释挡不住没读它的人。
# 这里钉的是**结构性修复**（conftest 把数据根整体重定向到临时目录），
# 而不是「记得给每个测试传 db_path」这种纪律要求 —— 后者必然复发。
"""测试不得写入用户的真实论文库。"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _resolve_real_db() -> Path:
    """真库路径走 `resource_root()` 而不是 `data_root()`。

    后者读 ASSISTANT_DATA_DIR，而 conftest 已把它指向沙箱 —— 拿它算出来的
    会**是沙箱**，守卫就变成拿沙箱跟自己比，永远发现不了真问题。
    `resource_root()` 不看环境变量，与 conftest 的 `real_library_db` fixture
    同源，两处不会各算一份而漂移。
    """
    from core.paths import resource_root
    return resource_root() / "memory_store" / "papers.db"


REAL_DB = _resolve_real_db()

# 已知会经工作流落到默认库的测试模块 —— 它们是这条 bug 的现场
KNOWN_OFFENDERS = ["tests/workflows/test_paper_ingest_hold_flow.py"]


def _count(db: Path):
    if not db.is_file():
        return None
    con = sqlite3.connect(str(db))
    try:
        return con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    except sqlite3.Error:
        return None
    finally:
        con.close()


@pytest.mark.real_library
def test_真实库存在_否则本文件的前置不成立():
    """负控：本文件所有断言的前提是「有一个**可观测的**真库」。

    真库不存在时下面全都会 vacuous 地通过 —— 那正是要避免的。

    ⚠⚠ **2026-10-22 补（实测）**：原来这里**只判 `REAL_DB.is_file()`**
    ⇒ ⇒ **一个 0 字节的空文件就能让它变绿** ⇒ ⇒ 那就是**假绿灯**：
    「真库存在」变绿了，而下面那条行为级守卫只能靠「读不出条数」来报红。

    ⚖ **现场（2026-10-22）**：`scripts/probes/probe_leg_quality.py` 默认连
    `resource_root()/memory_store/papers.db` ⇒ **sqlite 连一个不存在的路径会把它创建出来**
    ⇒ ⇒ 当天就在仓库根造出了一个 **0 字节**的 `memory_store/papers.db`
    ⇒ ⇒ 而 `memory_store/` 正是本文件眼里「真库」的所在 ⇒ ⇒ 负控被喂饱了。

    ⇒ ⇒ 现在要求它**真的是一个库**（读得出 `papers` 表的条数），
    而**不是**「那个路径上有个文件」。

    ⚠⚠ **2026-10-22 再补（本轮）**：本机**根本没有真库**（真库在另一台
    926 GiB 的机器上，见账本 D19）⇒ ⇒ 这条判据此前在本机是**红**的，
    而红的原因**不是产品坏了**，是「这台机器没有那个环境」
    ⇒ ⇒ 这正是账本 §2.6 第六类「**假红**」：红/绿由跑在哪台机器决定。

    ⚖ **照仓里既有的口径**（`tests/app/backend/test_papers_library_structure_real_library.py`
    等三处都这么写）：**没有真库 ⇒ 明确说「这一层没量」并跳过**，
    ⛔ **不是**假装绿、也不是报一个会被误读成产品缺陷的红。

    ⚠⚠ **但牙齿必须留着**（这是上一轮刚加固的地方）：
    - 「**路径上根本没有这个文件**」⇒ **跳过**（这台机器没这一层，不是「没问题」）；
    - 「**文件在、但它不是一个可读的库**」（0 字节 / 坏文件）⇒ **必须红**
      ⇒ ⇒ 绝不能因为「读不出条数」就跳过 ⇒ 那会把上一轮堵上的假绿灯又打开。
    """
    if not REAL_DB.exists():
        pytest.skip(
            "本机没有真库（%s 不存在）⇒ 这一层**没量**（不是「没问题」）"
            "；真库在另一台机器上，见账本 D19" % REAL_DB)
    assert REAL_DB.is_file(), (
        "找不到真实论文库 %s；要么它被移走了，要么本文件已经失去意义" % REAL_DB)
    assert _count(REAL_DB) is not None, (
        "%s **在，但它不是一个可读的库**（读不出 papers 表的条数）—— "
        "⚠ 最可能是**一个 0 字节的空文件**（实测：连一个不存在的库路径的脚本会把它创建出来）"
        "⇒ ⇒ 负控不能只判「文件在不在」：**空文件不是真库**" % REAL_DB)


def test_默认库已重定向到沙箱():
    """conftest 必须在**导入期**改好 —— `db._DEFAULT_DB` 是模块级求值的。"""
    import db
    sandbox = (ROOT / ".cache" / "pytest-sandbox").resolve()
    assert sandbox in Path(db._DEFAULT_DB).resolve().parents or \
        Path(db._DEFAULT_DB).resolve() == sandbox, \
        "db._DEFAULT_DB 仍指向真实库 %r —— conftest 的重定向没生效" % db._DEFAULT_DB


def test_data_root已重定向():
    from core.paths import data_root
    assert ".cache" in str(data_root()), \
        "data_root() 仍是 %r，测试会写真实数据目录" % data_root()


def test_环境变量已就位():
    """用 setdefault 保护外部显式设置，但两个变量必须都有值。"""
    for var in ("ASSISTANT_DATA_DIR", "PAPERS_DB"):
        assert os.environ.get(var), "%s 未设置" % var


def test_real_library_db_fixture不返回沙箱(real_library_db):
    """fixture 叫「真实库」，就必须真的是真库。

    它一度写成 `data_root() / "papers.db"`，而 `data_root()` 读的正是
    conftest 刚设好的 ASSISTANT_DATA_DIR —— 返回的是**沙箱**。
    守卫于是拿沙箱跟自己比，永远发现不了真问题，却还占着一个
    "real" 的名字。这条钉住它：拿到的路径不得落在沙箱里。
    """
    sandbox = (ROOT / ".cache" / "pytest-sandbox").resolve()
    got = Path(real_library_db).resolve()
    assert sandbox not in got.parents and got != sandbox, (
        "real_library_db 返回了沙箱路径 %s —— 守卫会拿沙箱跟自己比，"
        "等于没有守卫" % got)
    assert got == REAL_DB, (
        "fixture 与本文件的 REAL_DB 算出了两个路径（%s vs %s）—— "
        "同一份真库路径必须收敛到一处，否则必然漂移" % (got, REAL_DB))


@pytest.mark.real_library
def test_跑完已知肇事测试真实库不变():
    """**行为级**守卫：在子进程里真跑一遍那些测试，看真库条数。

    只断言「环境变量设了」不够 —— 那证明不了重定向真的拦住了写入。

    ⚠⚠ **2026-10-22（本轮）**：本机**没有真库** ⇒ ⇒ 此前这条在本机是**红**的，
    而红的原因**不是产品坏了**，是「这台机器没有那个环境」
    ⇒ ⇒ 照仓里既有口径（另外三处真库守卫都这么写）：**没有真库 ⇒ 跳过并说清楚**。
    ⚠⚠ **但「文件在、却不是可读的库」仍必须红**（0 字节 ⇒ 负控被喂饱 ⇒ 必须报出来）。
    """
    if not REAL_DB.exists():
        pytest.skip(
            "本机没有真库（%s 不存在）⇒ 这一层**没量**（不是「没问题」）" % REAL_DB)
    before = _count(REAL_DB)
    assert before is not None, (
        "真库 %s 在，但读不出 papers 表的条数 —— 前提不成立"
        "（⚠ 最可能是 0 字节空文件）" % REAL_DB)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run(
        [sys.executable, "-m", "pytest", *KNOWN_OFFENDERS,
         "-q", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=600, cwd=str(ROOT), env=env)
    after = _count(REAL_DB)
    assert p.returncode == 0, \
        "肇事测试自己跑挂了，先修它：\n%s" % p.stdout[-2000:]
    assert after == before, (
        "跑完 %s，真实论文库从 %d 篇变成 %d 篇 —— 测试在写用户的库！\n"
        "根因通常是某条链路没传 db_path，回落到 "
        "core.paths.data_path('papers.db')。"
        % (KNOWN_OFFENDERS, before, after))
