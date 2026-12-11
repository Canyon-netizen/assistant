"""工作流的**进行中状态通道**（`on_step` + 状态端点 + async 模式）。

## 为什么要它

`POST /api/workflows/{name}/run` 是**阻塞**的
（`await asyncio.to_thread(...)`），而实测耗时：

    repro_bench 默认配置（dry_run）     27.1s
    benchmark_runner 真跑一格（20 题）  ≈ 600s

⇒ 前端在等整个响应时**没有任何东西可以看**。这个空白正是两样东西的
共同来源：「用户以为卡死 → 重启 → 丢结果」，以及假进度条
（`8e96c82` 之前那种写死 10/25/45% 的）。

⇒ 这条通道不是「让进度条更好看」，是**把「后端知道」变成「界面能看见」**。

## 这个文件守的四条，每一条都对应一个真实的假绿灯

1. **收尾必须再发布一次。** `run.status` 的最终汇总在循环**之后**，
   而循环内的 `on_step` 只在每步跑完时触发 ⇒ 最后一次发布看到的
   永远是 `status: "running"`。实测：HTTP 已返回 200、`report` 步
   是 `ok / 18427ms`，而状态端点仍报 `running`。
   ⇒ 前端会轮询到天荒地老。**这条是本文件最重要的一条。**
2. **回调不得抛穿。** 进度上报是辅助功能，它坏了不能变成
   「工作流跑不起来」。
3. **查不到 ≠ 报错。** 状态端点对未知 run_id 返回
   `{"status": "unknown", "reason": ...}` 而不是 404 ——
   前端要区分「这次运行不存在（可能重启过）」与「还没开始」。
4. **注册表必须有上界。** 它是个只增不减的字典。

⚠ 本文件**不启动真服务器**，直接调注册在 FastAPI 上的协程
  （与 `tests/app/test_workflow_output_endpoint.py` 同一套抠取法）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.engine import run_workflow          # noqa: E402


class FakeLLM:
    def chat(self, system=None, user=None, **kw):
        return "步骤产出"


def _wf(tmp_path: Path, body: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    p = tmp_path / "wf.yaml"
    p.write_text("name: t\ndescription: d\nsteps:\n" + body, encoding="utf-8")
    return p


_THREE_STEPS = (
    "  - id: a\n    prompt: 写 A\n"
    "  - id: b\n    prompt: 写 B\n    depends_on: [a]\n"
    "  - id: c\n    prompt: 写 C\n    depends_on: [b]\n"
)


def _call(fn, **kw):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(fn(**kw))
    finally:
        loop.close()


# ═════════════ ① 引擎的 on_step 回调 ═════════════


def test_每跑完一步发布一次(tmp_path):
    """次数对得上 ⇒ 前端看到的状态是真的在动，不是心跳。

    ⚠ 精确次数是 `步数 + 1`：每步跑完一次，**收尾后再一次**。
      少了收尾那一次，轮询就永远停在「运行中」（见下面那条）。
    """
    seen = []
    p = _wf(tmp_path, _THREE_STEPS)
    run = run_workflow(str(p), llm=FakeLLM(),
                       outputs_dir=str(tmp_path / "out"),
                       on_step=lambda r: seen.append(r.status))
    assert len(seen) == len(run.steps) + 1, seen
    assert run.status in ("ok", "partial")


def test_最后一次发布必须是终态而不是running(tmp_path):
    """⚠⚠⚠ 本文件最重要的一条。

    `run.status` 的汇总（`partial` / `ok`）在循环**之后**才赋值。
    没有「收尾再发布一次」，最后一次 `on_step` 看到的
    **一定是 `running`** —— 哪怕 run 其实早就结束了。

    实测（`.runtime/probe_progress.py`）：run 已返回 HTTP 200、
    `report` 步是 `ok / 18427ms`，而状态端点仍报 `status: "running"`。
    ⇒ 前端轮询永远不会停。**这正是本功能要治的那个病。**
    """
    seen = []
    p = _wf(tmp_path, _THREE_STEPS)
    run = run_workflow(str(p), llm=FakeLLM(),
                       outputs_dir=str(tmp_path / "out"),
                       on_step=lambda r: seen.append(r.status))
    assert seen, "回调一次都没被调用"
    assert seen[-1] == run.status, (
        "最后一次发布的状态是 %r，而 run 的终态是 %r ⇒ 前端会永远停在"
        "「运行中」。收尾处少了一次发布。" % (seen[-1], run.status))
    assert seen[-1] != "running", "run 已结束却仍发布 running"


def test_中途发布能看到已完成的步骤(tmp_path):
    """发布点必须落在 `ctx["steps"]` 更新**之后**，
    否则前端拿到的是「这一步还没开始」。

    ⚠ 判据只查**循环内**的那几次发布（收尾那次当然全部都完成了），
      否则「最后一步已完成」会掩盖住发布点放错位置。
    """
    快照 = []
    p = _wf(tmp_path, _THREE_STEPS)
    run_workflow(str(p), llm=FakeLLM(), outputs_dir=str(tmp_path / "out"),
                 on_step=lambda r: 快照.append({s.id: s.status for s in r.steps}))
    assert len(快照) >= 3, 快照
    第一次 = 快照[0]
    assert 第一次.get("a") in ("ok", "failed", "partial", "skipped"), (
        "第一步跑完后发布的状态里，a 还不是终态 ⇒ 发布点放早了，"
        "前端会先看到「没跑」再看到「跑了」，两次都是真的但顺序是假的")


def test_回调抛异常不会打断run(tmp_path):
    """进度上报是辅助功能，它坏了不能变成「工作流跑不起来」。"""
    调用 = []

    def 坏回调(r):
        调用.append(1)
        raise RuntimeError("进度上报炸了")

    p = _wf(tmp_path, _THREE_STEPS)
    run = run_workflow(str(p), llm=FakeLLM(),
                       outputs_dir=str(tmp_path / "out"), on_step=坏回调)
    assert run.status in ("ok", "partial"), run.status
    assert len(调用) >= 4, "抛异常之后回调就再没被调过 ⇒ 后续步骤没跑"


def test_不传on_step时行为完全不变(tmp_path):
    """这是**新增能力**不是替换：不传回调的老调用方必须不受影响。"""
    p = _wf(tmp_path, _THREE_STEPS)
    run = run_workflow(str(p), llm=FakeLLM(), outputs_dir=str(tmp_path / "out"))
    assert run.status == "ok"
    assert [s.status for s in run.steps] == ["ok", "ok", "ok"]


# ═════════════ ② 状态注册表与状态端点 ═════════════


def _c7():
    from app.backend import workflows_api as c7
    return c7


def _routes():
    """抠出注册在 app 上的工作流路由协程。"""
    c7 = _c7()
    captured = {}

    class _App:
        def get(self, path):
            return lambda fn: (captured.__setitem__(path, fn), fn)[1]

        def post(self, path):
            return lambda fn: (captured.__setitem__(path, fn), fn)[1]

        # 新增定义保存使用 PUT；进度测试的装置也须支持注册该 HTTP 方法。
        put = post

    c7.register_workflow_routes(_App())
    return captured


@pytest.fixture(autouse=True)
def _清注册表():
    c7 = _c7()
    for d in (c7._RUN_PROGRESS, c7._RUN_ORDER,
              c7._RUN_T0, c7._RUN_TASK_T0):
        d.clear()
    yield
    for d in (c7._RUN_PROGRESS, c7._RUN_ORDER,
              c7._RUN_T0, c7._RUN_TASK_T0):
        d.clear()


class _FakeRun:
    def __init__(self, status="running", steps=()):
        self.name = "repro_bench"
        self.status = status
        self.started_at = "2026-10-07T00:00:00"
        self.steps = list(steps)


class _FakeStep:
    def __init__(self, sid, status="ok", ms=1200, err="", warn=""):
        self.id, self.status, self.elapsed_ms = sid, status, ms
        self.error, self.warning = err, warn


def test_状态端点存在且能报出每一步():
    routes = _routes()
    assert "/api/workflows/runs/{run_id}" in routes, sorted(routes)
    fn = routes["/api/workflows/runs/{run_id}"]

    c7 = _c7()
    c7._RUN_T0["r1"] = 0
    c7._publish_progress("r1", _FakeRun(steps=[
        _FakeStep("find_repo", "ok", 300),
        _FakeStep("report", "ok", 10730),
    ]))

    r = _call(fn, run_id="r1")
    assert r["status"] == "running"
    步 = {s["id"]: s for s in r["steps"]}
    assert 步["report"]["status"] == "ok"
    assert 步["report"]["elapsed_ms"] == 10730


def test_查不到时返回unknown加原因而不是报错():
    """⚠ 不能抛 404：前端的通用错误分支会把 404 吞成一句「请求失败」，
    用户看不出「这条运行不存在」和「还没开始」的差别。"""
    fn = _routes()["/api/workflows/runs/{run_id}"]
    r = _call(fn, run_id="压根没这条")
    assert r["status"] == "unknown", r
    assert r.get("reason"), "没有 reason ⇒ 前端只能说「未知原因」"


def test_端点返回的是拷贝不是内部对象():
    """引擎线程还在往同一个对象上写。返回内部 dict 的话，
    调用方一个 append 就能污染别人的状态快照。"""
    c7 = _c7()
    c7._RUN_T0["r2"] = 0
    c7._publish_progress("r2", _FakeRun(steps=[_FakeStep("a")]))
    fn = _routes()["/api/workflows/runs/{run_id}"]

    r = _call(fn, run_id="r2")
    r["steps"].append({"id": "伪造的", "status": "ok"})
    r["status"] = "ok"

    again = _call(fn, run_id="r2")
    assert [s["id"] for s in again["steps"]] == ["a"], again
    assert again["status"] == "running"


def test_注册表有上界不是只增不减():
    """这是个内存字典。没人清它 ⇒ 跑 1000 次工作流就留 1000 份快照。"""
    c7 = _c7()
    上界 = c7._RUN_MAX
    for i in range(上界 + 25):
        c7._RUN_T0["r%d" % i] = 0
        c7._publish_progress("r%d" % i, _FakeRun())
    assert len(c7._RUN_PROGRESS) <= 上界, len(c7._RUN_PROGRESS)
    # 最新的必须还在，被丢的是最旧的
    assert "r%d" % (上界 + 24) in c7._RUN_PROGRESS
    assert "r0" not in c7._RUN_PROGRESS


def test_发布本身抛异常也不能炸():
    """替身给一个连 `steps` 属性都没有的对象 ——
    上报失败必须被吞掉，否则「工作流跑不起来」。"""
    c7 = _c7()

    class 半残:
        pass

    c7._publish_progress("r3", 半残())       # 不抛就算过


def test_错误上报会让前端看得见():
    """⚠ 后台任务的异常**不会传到任何人**，而前端正在按
    「status 变成非 running 就收工」的逻辑轮询。
    不发这一条 ⇒ 前端一直显示「运行中」⇒ 又一个假绿灯。"""
    c7 = _c7()
    c7._RUN_TASK_T0["r4"] = 0
    c7._publish_error("r4", "请求处理失败，请稍后重试")
    snap = c7._RUN_PROGRESS["r4"]
    assert snap["status"] == "failed"
    assert snap["error"] == "请求处理失败，请稍后重试"
