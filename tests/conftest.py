"""tests/ 专属 fixture。

⚠ 数据隔离与断网闸门**已经上移到仓库根的 `conftest.py`**（2026-10-02）。

原因：pytest 的 conftest.py 只对它自己所在目录及子目录生效。
隔离原先只写在这个文件里，于是另外 7 个测试目录
（`skills/tests` `memory/tests` `agents/tests` `agents/designer/tests`
`agents/bridge/tests` `workflows/tests` `app/tests`）
**全都在沙箱外跑**。实测代价见根 conftest.py 的说明。
现在根 conftest 对所有目录生效，本文件只留 `tests/` 自己要用的 fixture。

下面这段事故记录保留原样，因为它解释了「为什么是结构性修复而不是纪律」。

事故记录（2026-10-01，原文）
----------------------------
起因是实测发现的污染：`tests/workflows/test_paper_ingest_hold_flow.py` 的
`test_挂起_确认_执行_完整往返` 用 tmp 造的合成 PDF 跑 `paper_ingest` 工作流，
而该工作流的 index 步骤**不传 `db_path`**（见
`workflows/templates/paper_ingest.yaml:36-40`），
`skills/paper_indexer._db_path(None)` 于是回落到
`core.paths.data_path("papers.db")` —— **用户的真实论文库**。

现场：真实库里 868 篇有 34 篇是测试残留，标题形如
「Retrieval Augmented Generation Survey dense retrieval augmented generation ...」
（合成 PDF 的填充文本），`pdf_path` 指向
`/private/var/folders/.../mcode-sandbox/.../tmpXXXX/paper.pdf`，
`added_at` 从 09-30 18:42 到 10-01 02:40 散布 34 个时间点 ——
**每跑一次那个测试就往用户的库里塞一篇**，而且完全无声。

`db/__init__.py` 的注释其实早就写明了这个坑
（「connect() 无参调用照样读写 <cwd>/memory_store/papers.db」），
但注释挡不住一个没读注释的人。

**为什么统一兜底，而不是逐个测试去修**：
「记得给每个测试传 db_path」是纪律问题，必然复发。
把数据根整体重定向才是结构性修复 —— 任何**现在**和**将来**忘了传参的测试
都只会写到临时目录。
"""
import os
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@pytest.fixture(autouse=True)
def _no_op(request):
    """无操作 fixture 占位，避免 conftest 修改 sys.modules 拖慢测试。"""
    yield


_MISSING = object()


@pytest.fixture(autouse=True)
def _restore_papers_db_path():
    """每条用例前后还原 `app.backend.chat._papers_db_path`（2026-10-06）。

    ## 为什么必须有这条

    全仓有 **13 处**直接写模块属性来换库：

        C._papers_db_path = lambda: Path(db_path)

    分布：`test_scoped_fallback_sections.py` 9 处 ·
    `test_query_paper_ids.py` 2 处 ·
    `test_section_scope.py` / `test_scope_honesty.py` 各 1 处。

    这种写法**永远不会被还原**（`monkeypatch.setattr` 才会），
    于是**同一次 pytest 会话里排在后面的用例看到一个 tmp 库**。

    实测症状（2026-10-06，`tests/app/backend` 目录内合跑）：

        tests/app/backend/test_chat_sync_search_status.py::
            test_regenerate_响应体带检索状态
        FAILED  assert 'empty' in ('no_db', 'no_index', 'error')

    那条用例的 docstring 写的是「**库不存在时**」，
    而它拿到的 `state` 是 `empty` + 「本地论文库已检索」 ——
    因为上一条用例的 tmp 库还挂着。**单跑那个文件是 19 passed**，
    合跑就红 ⇒ 这正是本仓库反复治的那族「合跑才红、分跑就绿」。

    ⚠ 这条红**不是**最近改出来的：把当轮所有改动 `git stash` 掉，
      同一批合跑**照样红**。它一直绿在「按目录分进程跑」的习惯后面。

    ## 为什么在 `tests/conftest.py` 而不是逐个改那 13 处

    「记得还原」是纪律，必然复发。autouse 兜底是结构性修复：
    任何**现在**和**将来**直接赋值的测试都自动被兜住。

    ## 这里**确实** import 了 `app.backend.chat`（第一版刻意没 import，
    ## 结果被自己的判据判红）

    那个 import 实测 **0.204s，且只付一次**（Python 有模块缓存），
    对整个 pytest 会话可忽略。

    第一版的毛病是「懒」：只在 `sys.modules` 里已经有它时才快照。
    而有些用例是**在用例体内**才 import 的 ⇒ 快照动作发生在 import **之前**
    ⇒ 无从区分「模块自己的定义」与「用例写的覆盖」。
    当时的修法是「属性原本不存在就 pop」，而 `_papers_db_path`
    **恰恰是 `chat.py:878` 的模块级函数** ——
    pop 把它连同模块自己的定义一起删了，下一条用例直接
    `AttributeError: module 'app.backend.chat' has no attribute '_papers_db_path'`。

    ⇒ 教训：**「这个值是谁写的」在不 import 的前提下无法判定。**
      与其猜「原来有没有」，不如在 setup 时 import 一次拿真值 ——
      0.2s 换掉一整类「还原成了错的东西」。
    """
    try:
        import app.backend.chat as mod
    except Exception:            # pragma: no cover —— 聊天后端起不来时不该拖垮别的测试
        yield
        return
    saved = mod.__dict__.get("_papers_db_path", _MISSING)
    try:
        yield
    finally:
        if saved is _MISSING:
            mod.__dict__.pop("_papers_db_path", None)
        else:
            mod._papers_db_path = saved


@pytest.fixture(scope="session")
def real_library_db() -> Path:
    """**用户的真实论文库**路径，仅供「别碰它」的守卫测试使用。

    ⚠ 这里**必须**用 `resource_root()` 而不是 `data_root()`：
    根 conftest 把 `ASSISTANT_DATA_DIR` 指向了沙箱，而 `data_root()` 读的
    就是那个环境变量 —— 用它算出来的会**是沙箱路径**，守卫于是拿沙箱跟
    自己比，永远发现不了真问题（而且名字还叫「真实库」，极具误导性）。
    `resource_root()` 不看环境变量，开发态恒等于项目根，所以
    `<resource_root()>/memory_store/papers.db` 才是真库。
    """
    from core.paths import resource_root
    return resource_root() / "memory_store" / "papers.db"


@pytest.fixture(scope="session")
def real_library_evidence(real_library_db: Path) -> Path:
    """选择只读的真实语料。PAPERS_DB 继续由产品测试用于临时库。"""
    override = os.environ.get("NEXUS_TEST_LIBRARY_DB")
    selected = Path(override).expanduser() if override is not None else real_library_db
    if not selected.is_file() or selected.stat().st_size == 0:
        if override is not None:
            pytest.fail(f"NEXUS_TEST_LIBRARY_DB 未指定有效的非空文件：{selected}", pytrace=False)
        pytest.skip("真实论文库未提供或是空文件，可用 NEXUS_TEST_LIBRARY_DB 指定快照")
    source = selected.resolve()
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            has_papers = conn.execute("SELECT 1 FROM papers LIMIT 1").fetchone()
            conn.execute("SELECT 1 FROM chunks LIMIT 0")
    except sqlite3.Error as exc:
        pytest.fail(f"真实论文库快照无效（{source}）：{exc}", pytrace=False)
    if not has_papers:
        pytest.fail(f"真实论文库快照没有论文：{source}", pytrace=False)
    return source


@pytest.fixture(scope="session")
def real_library_snapshot(real_library_evidence: Path, tmp_path_factory) -> Iterator[Path]:
    """通过 SQLite 备份取得含 WAL 提交的临时副本，产品入口只打开副本。"""
    snapshot_dir = tmp_path_factory.mktemp("real-library")
    snapshot = snapshot_dir / "papers.db"
    uri = real_library_evidence.as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as source:
            with closing(sqlite3.connect(snapshot)) as destination:
                source.backup(destination)
        yield snapshot
    finally:
        shutil.rmtree(snapshot_dir, ignore_errors=True)


@pytest.fixture
def real_library_runtime(real_library_snapshot, tmp_path, monkeypatch) -> Path:
    """让生产检索入口选择论文快照，其他运行状态保存在测试目录。"""
    from app.backend import chat

    monkeypatch.setattr(chat, "_papers_db_path", lambda: real_library_snapshot)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(real_library_snapshot))
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
    return real_library_snapshot


# ── embedding 后端的失败记忆：**每条测试之间必须清干净（2026-10-07） ──
#
# ⚠⚠ 写在共享 conftest 而不是判据文件里，是因为踩到的**不是某一个测试的错**：
#
# `core.embed_limits` 加了进程级失败记忆（`_FAIL_STREAK`，给「后端挂了
# 不要逐篇重探」用）。它是**模块级共享状态**，而 pytest 在同一个进程里
# 跑所有测试 ⇒ 一条测试记下的失败会**漏进后面所有测试**。
#
# 实测现场：`tests/core/test_embed_limits.py::test_embed_one_returns_backend_wording_on_failure`
# **单跑绿、整目录红**。根因是它在另一条测试留下的记忆上撞了短路：
#     guard_backend(base) → BackendShortCircuit
#     （它压根没走到发请求那一步，拿不到后端原话）
#
# ⇒ 这是「**测试顺序决定结论**」的又一例，与本文件开头那段 `papers.db`
#   污染事故同族：那次的代价是脏数据进真库，这次的代价是**判据在说谎**
#   （单跑绿 ≠ 没问题，只 ≠ 单跑时没问题）。
#
# ⚠ 为什么不能只在 `test_embed_failfast.py` 里用 `autouse` 清：
#   那样只护住了**我自己写的那些**。下一个写判据的人不会知道有这摊
#   进程级状态，于是又会踩一次 —— 而踩的人不会怀疑「我上一条测试」，
#   只会怀疑被红的那一条。⇒ 兜底必须放在**所有人都会经过**的地方。
@pytest.fixture(autouse=True)
def _reset_embed_backend_failure_memory():
    """每条测试前后都清空 embedding 后端的失败记忆。

    autouse ⇒ 对 `tests/` 下所有测试生效，无需各自声明。
    清不掉的测试会表现为「单跑绿、整目录红」，且**极难定位**
    （症状在 A，红的却是 B）。
    """
    from core import embed_limits
    embed_limits.clear_backend_failures()
    yield
    embed_limits.clear_backend_failures()
