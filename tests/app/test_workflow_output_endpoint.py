"""tests/app/test_workflow_output_endpoint.py — 工作流产出的读取端点。

背景（2026-10-02 实测）
----------------------
`workflows/engine.py:90-99` 的 `WorkflowRun.summary()` 一直序列化着
`steps[].output_path`，引擎也一直把产出写成 `.md` 落在
`data_root()/workflow_runs/` 下。而前端**从来不读它** ——
实测 `js/workflow-client.js` 全文 `output_path` 出现 0 次。
后果：跑一次 `paper_deep_read`，用户只看到一串步骤状态，
真正的 `breakdown.md` 躺在磁盘上，界面零入口（本仓库实测 99 份）。

补的 `GET /api/workflows/output` 是这条链的最后一环。
**它同时是一个新的安全面**：`path` 来自 query string，
不做包含校验就等于给了调用方一个读任意文件的口子。

⚠ 本文件不启动真服务器，直接调注册在 FastAPI 上的那个协程
  （和 C7 其它端点一样通过 `register_*` 挂载）。断言的是**行为**，
  不是「代码里有没有那个 if」。
"""
import sys
import asyncio
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    """拿到 /api/workflows/output 的协程，并把数据根指到 tmp。

    ⚠ 必须 monkeypatch `core.paths.data_root`（在**调用时**才解析的函数），
    而不是设 ASSISTANT_DATA_DIR：端点内部 `from core.paths import data_root`
    在函数体里执行，模块已加载的话设环境变量对已导入的模块无效 ——
    这类隔离写错方向会让用例去写真库。
    """
    import core.paths as cp

    sandbox = tmp_path / "data"
    (sandbox / "workflow_runs").mkdir(parents=True)
    monkeypatch.setattr(cp, "data_root", lambda: sandbox)
    return sandbox, _load_endpoint()


def _load_endpoint():
    """从 C7 的 register 函数里抠出那个协程。"""
    from app.backend import workflows_api as c7

    captured = {}

    class _App:
        def get(self, path):
            def deco(fn):
                captured[path] = fn
                return fn
            return deco

        def post(self, path):
            def deco(fn):
                captured[path] = fn
                return fn
            return deco

        # 保存定义新增 PUT，装置须允许注册它，输出路径断言保持不变。
        put = post

    c7.register_workflow_routes(_App())
    assert "/api/workflows/output" in captured, (
        f"没找到这个端点，注册了：{sorted(captured)}"
    )
    return captured["/api/workflows/output"]


def _call(fn, **kw):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        fn(**kw)
    )


# ────────────────────────── 正常路径 ──────────────────────────


def test_能读到自己产目录下的文件(endpoint):
    sandbox, fn = endpoint
    f = sandbox / "workflow_runs" / "paper_deep_read-20260101-000000" / "breakdown.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# 论文深读\n\n① 动机 ② 方法", encoding="utf-8")

    r = _call(fn, path=str(f))
    assert r["status"] == "ok", r
    assert "① 动机" in r["content"]
    assert r["name"] == "breakdown.md"


# ────────────────────────── 越界必须拒绝 ──────────────────────────


def test_绝对路径在产出目录之外_拒绝(endpoint):
    sandbox, fn = endpoint
    secret = sandbox / "papers.db"
    secret.write_text("不该被读到的内容", encoding="utf-8")
    r = _call(fn, path=str(secret))
    assert r["status"] == "error"
    assert "不该被读到" not in str(r.get("content") or ""), "越界读到了文件内容！"


def test_系统文件_拒绝(endpoint):
    """`/etc/passwd` 这类要挡住 —— 端点要的是 workflow_runs 里的产出，
    没有任何理由让它能读系统文件。"""
    _sandbox, fn = endpoint
    r = _call(fn, path="/etc/passwd")
    assert r["status"] == "error"
    assert "content" not in r


@pytest.mark.parametrize("bad", ["", "   "])
def test_空path_拒绝(endpoint, bad):
    _sandbox, fn = endpoint
    assert _call(fn, path=bad)["status"] == "error"


def test_同前缀的兄弟目录_拒绝(endpoint, tmp_path, monkeypatch):
    """`workflow_runs_evil/` 这种同前缀目录必须挡住。

    这就是**为什么用 is_relative_to 而不是 str.startswith**：
    `startswith(str(root))` 会把 `/…/workflow_runs_evil/x.md` 判成在里面。
    """
    import core.paths as cp

    # exist_ok=True：endpoint fixture 已经建过 <tmp>/data/workflow_runs 了
    sandbox = tmp_path / "data"
    (sandbox / "workflow_runs").mkdir(parents=True, exist_ok=True)
    evil = sandbox / "workflow_runs_evil"
    evil.mkdir(parents=True, exist_ok=True)
    (evil / "x.md").write_text("越界内容", encoding="utf-8")
    monkeypatch.setattr(cp, "data_root", lambda: sandbox)
    fn = _load_endpoint()

    r = _call(fn, path=str(evil / "x.md"))
    assert r["status"] == "error", f"同前缀兄弟目录被放进来了：{r}"
    assert "越界内容" not in str(r.get("content") or "")


def test_目录本身_拒绝且说清原因(endpoint):
    """只给文件，不给目录（否则能当目录浏览器用）。

    ⚠ 这里断的是**错误文案**，不是 status：拿掉 `is_file()` 那道闸之后，
    `read_text` 对目录会抛 IsADirectoryError，被同一个 `except OSError`
    兜住，**status 仍然是 error** —— 只断 status 的话这是个等价变异，
    守卫抓不住（第一版就漏了）。
    文案要分开，是因为「不是普通文件」和「读不出来」对用户是两件事：
    前者是他点错了，后者是文件有问题。
    """
    sandbox, fn = endpoint
    d = sandbox / "workflow_runs" / "some-run"
    d.mkdir(parents=True, exist_ok=True)
    r = _call(fn, path=str(d))
    assert r["status"] == "error"
    assert "不是普通文件" in r["error"], (
        f"目录应当被明确挡在「不是普通文件」这一步，实际：{r['error']}"
    )


def test_不存在的路径_说清是路径问题(endpoint):
    sandbox, fn = endpoint
    r = _call(fn, path=str(sandbox / "workflow_runs" / "nope.md"))
    assert r["status"] == "error"
    assert "不存在" in r["error"], r["error"]
