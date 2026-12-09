"""tests/skills/test_benchmark_runner_execute.py

守卫：`benchmark_runner` 的 **execute 路径**不许「绿着跑完了、一格都没跑成」。

## 为什么单独立一个文件（既有的只管校验器）

`tests/skills/test_benchmark_runner_validator.py` 覆盖的是 `validate_config`
的**坏输入**。而执行路径（`run(execute=True)`）**一条判据都没有** ——
所以下面那个缺陷能长期活着。

## 缺陷（2026-10-07 实测复现）

原实现三行：

```python
cmd = ["python", "-m", "benchmarks.run_one", ...]      # ⚠ ①
subprocess.run(cmd, timeout=timeout_s,
               check=False, capture_output=True)          # ⚠ ②
...
really_executed = len(matrix) if (execute and not dry_run) else 0   # ⚠ ③
```

① `"python"` 是裸名，本机 PATH 里没有 ⇒ `Popen` 抛 `FileNotFoundError`。
② `benchmarks.run_one` **不存在**（`benchmarks/` 顶层只有 `__init__.py` 与 `gate.py`）；
   而 `check=False` + `capture_output=True` 让失败既不抛、输出也丢掉。
③ 一个**叫「真的执行了」的字段，却完全不看有没有成功** ——
   只要开关是开的就直接填矩阵长度。

⇒ 两种**都是静默**的失败，而且**哪一种取决于机器**：

| 环境 | 走哪条 | 用户看到 |
|---|---|---|
| 没有 `python` | ① 抛异常 | 工作流 `on_error: skip` ⇒ **步骤被静默跳过** |
| 有 `python` | ②③ | `errors=[]` ⇒ 引擎判 **ok** ⇒ 步骤行画 `[OK]` |

⚠ 与 2026-10-04 修的「`validate_only=True` 一格没跑却判 ok」**同族但不同形态**：
那条守 validate 形状，**`execute=True` 这条路一直没有守卫**。

## 本文件钉四件事

1. 解释器必须是 `sys.executable`，不能是裸 `"python"`
2. 子进程失败必须**进 `errors`**（引擎的 `_ERROR_KEYS` 之一）
3. **`really_executed` 数真的成功的格**，不是矩阵长度
4. 负控：全部成功时 `really_executed` 等于矩阵长度（不是恒 0）
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research.benchmark_runner import run  # noqa: E402

#: 一份**能过校验**的最小配置 —— 上一版探针就是死在这儿
#: （`provider` 必填），导致根本没走到执行路径，结论是假的。
CFG = """
name: probe
models:
  - id: model-a
    provider: local
  - id: model-b
    provider: local
tasks:
  - id: task-x
    split: test
metrics:
  - accuracy
"""


@pytest.fixture()
def cfg_path(tmp_path):
    p = tmp_path / "bench.yaml"
    p.write_text(CFG, encoding="utf-8")
    return p


def _run(cfg_path, tmp_path, **kw):
    return run(config=str(cfg_path), results_dir=str(tmp_path / "runs"),
               validate_only=False, **kw)


def test_全格失败时errors必须有东西(cfg_path, tmp_path):
    """⚠ 核心：用户明确要求「真跑」，而一格都没跑成 ⇒ 必须报错。

    实测：本机没有 `python` ⇒ 原实现抛 `FileNotFoundError`；
    就算有 `python`，`check=False` 也会把「模块不存在」完全吞掉。
    两种情况下 `errors` 都是空的（或直接抛异常）⇒ 引擎判 ok。
    """
    d = _run(cfg_path, tmp_path, execute=True, dry_run=False)
    assert d["errors"], (
        "4 格全部没跑成却没有 errors ⇒ 引擎会判 ok，步骤行画 ✅"
    )
    assert any("benchmarks" in e or "run_one" in e or "退出码" in e
               for e in d["errors"]), \
        "报错没说清是哪一格、为什么：%s" % d["errors"]


def test_really_executed数的是成功格不是矩阵长度(cfg_path, tmp_path):
    """⚠⚠ 钉住那个「叫『真的执行了』却只看开关」的字段。

    ⚠ 它在返回值里的键名是 `executed_runs`（局部变量才叫 `really_executed`），
    而 `validated_only = really_executed == 0` 是**从它派生的**
    ⇒ 两个键一起在骗，必须一起钉。
    """
    d = _run(cfg_path, tmp_path, execute=True, dry_run=False)
    assert d["executed_runs"] < d["total_runs"], (
        "4 格全失败却报 executed_runs=%d（= total_runs=%d）—— "
        "这个字段没在数成功，只在数开关"
        % (d["executed_runs"], d["total_runs"])
    )
    assert d["executed_runs"] >= 0, "失败格数不该超过矩阵长度"
    assert d["validated_only"] is True, (
        "4 格全失败却报 validated_only=%r —— 它是从 executed_runs 派生的，"
        "上游说谎它就一起说谎" % (d["validated_only"],)
    )


def test_解释器必须是sys_executable(cfg_path, tmp_path, monkeypatch):
    """⚠ 裸 `"python"` 在本机不存在 ⇒ `Popen` 直接抛，异常逃出 `run()`。

    而模板那一步带 `on_error: skip` ⇒ 用户只看到「步骤被跳过」，
    **看不到「因为解释器名字不对」**。
    """
    seen = {}

    def fake_run(cmd, **kw):
        seen["exe"] = cmd[0]
        return subprocess.CompletedProcess(cmd, 1, "", "No module named x")

    monkeypatch.setattr(subprocess, "run", fake_run)
    _run(cfg_path, tmp_path, execute=True, dry_run=False)
    assert seen.get("exe") == sys.executable, (
        "解释器用的是 %r，应该是 sys.executable（%r）—— "
        "裸 \"python\" 在很多机器上不存在，失败会伪装成『步骤被跳过』"
        % (seen.get("exe"), sys.executable)
    )


def test_负控_全成功时really_executed等于矩阵长度(cfg_path, tmp_path, monkeypatch):
    """⚠ 负控：修法不是把 `really_executed` 打成恒 0。

    全成功时它必须等于矩阵长度，否则「真的跑了多少」这个字段
    就从「说谎」变成「一律说没跑」—— 那也是另一种不诚实。
    """
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    d = _run(cfg_path, tmp_path, execute=True, dry_run=False)
    assert d["executed_runs"] == d["total_runs"], (
        "全部成功却报 executed_runs=%d（应为 %d）"
        % (d["executed_runs"], d["total_runs"])
    )
    assert not any("退出码" in e for e in d["errors"]), \
        "全部成功却报了执行错误：%s" % d["errors"]


def test_起进程失败也要报而不是逃出去(cfg_path, tmp_path, monkeypatch):
    """⚠ `Popen` 阶段抛异常（解释器没了/权限）必须被捕获并报出来。

    逃出去的后果不是「报错」而是工作流 `on_error: skip` ——
    用户看到的是「这一步被跳过」，**指向的原因不是真正那个原因**。
    """
    def boom(cmd, **kw):
        raise FileNotFoundError(2, "No such file or directory", "python")

    monkeypatch.setattr(subprocess, "run", boom)
    d = _run(cfg_path, tmp_path, execute=True, dry_run=False)
    assert d["errors"], "起进程失败却什么都没报"
    assert any("起不了进程" in e for e in d["errors"]), \
        "没把「起不了进程」这件事说出来：%s" % d["errors"]
    assert d["executed_runs"] == 0, \
        "一格都没起来却报 executed_runs=%d" % d["executed_runs"]


def test_dry_run不冒充执行过(cfg_path, tmp_path):
    """⚠ `dry_run=True` 只 print 命令，一个进程都没起 ⇒ 必须是 0。"""
    d = _run(cfg_path, tmp_path, execute=True, dry_run=True)
    assert d["executed_runs"] == 0, (
        "dry_run 报 executed_runs=%d —— 只打印命令不算跑过"
        % d["executed_runs"]
    )


# ─────────────────────────────────────────────────────────────────────
# ⚠⚠⚠ 2026-10-07 补：上面 6 条**全部**打在 `execute=True` 那一支上 ——
# 也就是我上一笔**改过**的那一半。改的那半被守住了，没改的那半没人跑。
#
# 真实缺陷：`n_failed` 只在 `if execute:` 块末尾赋值，却被下面两处
# **无条件**引用 ⇒ `execute=False` 时 `UnboundLocalError`。
# 而 `execute=False` 是 `repro_bench.yaml` 里 `bench_execute` 的**默认值**
# ⇒ 模板跑默认配置就炸 ⇒ 炸出去被 `on_error: skip` 接住 ⇒ 步骤静默跳过。
#
# ⚠ 教训（这才是这组判据真正的价值）：
#   **守卫只覆盖被修改的行，不覆盖修改的副作用。**
#   副作用落在没改过的代码路径上，而那条路径上「没有守卫」这件事本身
#   是**上一笔修好了才变成真的** —— 改之前它是死代码，没人跑得到。
#
# ⇒ 所以下面这组要守的是「**不抛**」，不是某个具体字段的值。
#    抛异常这件事本身就能通过 `on_error: skip` 伪装成「步骤被跳过」。
# ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kwargs", [
    {},                                        # ⚠ 模板默认值就是这组
    {"execute": False},                        # bench_execute 默认 false
    {"execute": "false"},                      # ⚠ 界面上来的就是字符串
    {"execute": ""},                           # ⚠ 同上，空串
    {"execute": "0"},
    {"validate_only": False},                  # 只展开矩阵不执行
    {"validate_only": False, "execute": False},
    {"execute": False, "dry_run": False},      # 两个开关都关着
], ids=["默认", "execute=False", "execute=字符串false", "execute=空串",
        "execute=0", "只validate", "两个都关", "execute与dry_run都关"])
def test_不执行时必须正常返回而不是抛(cfg_path, tmp_path, kwargs):
    """⚠ 核心：`execute=False` 这条路不许抛任何异常。

    抛了的后果不是「报错」而是工作流 `on_error: skip` ⇒
    用户看到「这一步被跳过」，**指向的原因不是真正那个原因**。
    """
    try:
        d = run(config=str(cfg_path), results_dir=str(tmp_path / "runs"),
                **kwargs)
    except Exception as e:                       # noqa: BLE001
        pytest.fail(
            "%r 这组参数让 run() 抛了 %s: %s —— "
            "模板默认值就是 execute=False，抛出去会被 on_error: skip "
            "静默吃掉，用户只看到『步骤被跳过』"
            % (kwargs, type(e).__name__, e))
    assert d["executed_runs"] == 0, (
        "没执行却报 executed_runs=%d" % d["executed_runs"]
    )
    assert d["validated_only"] is True, \
        "没执行却报 validated_only=%r" % (d["validated_only"],)


def test_不执行时不该出现执行类报错(cfg_path, tmp_path):
    """⚠ 负控：`execute=False` 时**不该**有「退出码」「起不了进程」这类错。

    反过来也成立：这条钉住的是「别为了修上面那条而给不执行的路径
    也塞一条假错」—— 那会把「没跑」渲染成「跑失败了」，
    同样是**故障指向了用户没做的那件事**。
    """
    d = run(config=str(cfg_path), results_dir=str(tmp_path / "runs"),
            execute=False, validate_only=False)
    assert not any("退出码" in e or "起不了进程" in e for e in d["errors"]), \
        "execute=False 却报了执行错误：%s" % d["errors"]
    assert not any("run_one" in e for e in d["errors"]), \
        "execute=False 却提到 benchmarks.run_one：%s" % d["errors"]
