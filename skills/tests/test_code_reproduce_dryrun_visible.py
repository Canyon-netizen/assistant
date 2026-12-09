"""code_reproduce 干跑：不能「一个命令都没跑」却显示成 ✅ 跑完了。

## 缺陷（2026-10-04 实测）

`repro_bench.yaml` 的 `run_repro` 步传 `dry_run: "${dry_run}"`，
而模板头部规则②写着「**`dry_run` 默认 true**。跑别人的代码是危险动作，
第一趟必须是干跑」。

`skills/code_reproduce.run_steps`（`:433`）返回：

    {"dry_run": True, "steps": [2 条], "executed": 0,
     "failed": None, "log_path": "…", "errors": []}

引擎的 `_classify_result` 看不到任何错误信号，而 `steps` 是非空 list
（有产出）⇒ 判 **ok** ⇒ 步骤行画 ✅。

实测对照（`.cache/probe/mvs_probe_repro_dryrun.py`）：

    dry_run=True  → ok       executed=0 / steps=2   ← 假绿灯
    dry_run=False → partial（`第 1 步失败：… exit 127`）  这一侧本来就是好的

**零故障即可触发** —— 默认参数就是干跑。

## 第二层更严重：字符串开关让「真跑」关不掉

界面上每个参数输入框交出来的都是**字符串**，而
`bool("false") is True`（非空字符串都是真）
⇒ 用户在界面上把 `dry_run` 改成 `false`，`if dry_run:` 仍为真
⇒ **「我明明点了真跑，系统还是只打印命令」**，
而 `run_repro` 是 `on_error: skip` 那一族的一步，
`on_error` 只管异常、干跑不抛异常 ⇒ **没有任何一层说这件事**。

同款实现见 `skills/research/benchmark_runner.py::_as_bool` ——
那边三个开关（`validate_only` / `execute` / `dry_run`）已踩过同样的形态。

## 为什么判 partial 而不是 failed

干跑是模板**明确设计**的合法模式，用户靠它先看步骤清单再决定放不放行。
判 failed 那是把用户的安全选择渲染成故障
（与本项目 `d5fae41`「用户主动停止不能显示成请求失败」同族）。
"""
import pytest

from skills.research.code_reproduce import _as_bool, run, run_steps, build_steps
from workflows.engine import _classify_result, _result_error_signals

ENV = {"kind": "pip", "file": "requirements.txt",
       "install_cmd": "python -m pip install -r requirements.txt"}


def _steps():
    return build_steps(ENV, ".", venv=False,
                       run_command="python train.py --epochs 1")


# ═════════════ ① _as_bool：重点测「关」的那一侧 ═════════════
#
# ⚠ 第一版判据全测 "true" 方向，变异台把 `dry_run = _as_bool(dry_run)`
#   整行删掉后**照样全绿** —— 因为 `bool("true") is True`，
#   原生就判对。陷阱只在 `bool("false") is True` 上显形。
#   ⇒ 「非空字符串都是真」这个坑**只在关的那一侧显形**。

@pytest.mark.parametrize("raw", ["", "0", "false", "False", "FALSE",
                                 "no", "off", "None", "null", "  false  "])
def test_falsey字符串一律判假(raw):
    assert _as_bool(raw) is False
    # 钉住前提：证明原生 bool 确实判错，否则本用例恒绿
    assert bool(raw) is (raw.strip() != ""), \
        "前提不成立：原生 bool(%r) 不再 truthy，本用例失去意义" % raw


@pytest.mark.parametrize("raw", ["1", "true", "True", "TRUE", "yes", "on", " x "])
def test_truthy字符串一律判真(raw):
    assert _as_bool(raw) is True


def test_真布尔原样透传():
    assert _as_bool(True) is True
    assert _as_bool(False) is False


# ═════════════ ② 干跑：判 partial、且说清「没执行」 ═════════════


def test_干跑判partial而不是ok(tmp_path):
    r = run_steps(_steps(), workdir=str(tmp_path), dry_run=True)
    state, msg = _classify_result(r)
    assert state == "partial", \
        "一条命令都没跑却判 %r —— 界面上就是绿勾" % state
    assert "干跑" in msg and "未执行" in msg, \
        "partial 的原因必须说清「没跑」，而不是含糊的 %r" % msg


def test_干跑必须说清没改动任何文件(tmp_path):
    r = run_steps(_steps(), workdir=str(tmp_path), dry_run=True)
    sigs = " ".join(_result_error_signals(r))
    assert "未执行任何命令" in sigs, sigs
    assert "仅保存清单日志" in sigs, sigs


def test_干跑时executed与dry_run_only必须诚实(tmp_path):
    r = run_steps(_steps(), workdir=str(tmp_path), dry_run=True)
    assert r["executed"] == 0
    assert r["executed_runs"] == 0
    assert r["dry_run_only"] is True
    assert r["dry_run"] is True
    assert len(r["steps"]) >= 1, "清单也不能是空的 —— 那是另一种没产出"
    # ⚠ 这条对「把 executed_runs/dry_run_only 写死」那个变异**没有判别力**
    #   （干跑时它们必然是 0 / True，写死值天然成立）。
    #   抓那个变异的是下面 `test_真跑成功判ok且dry_run_only为假`。


def test_干跑的日志文件仍要落盘(tmp_path):
    """干跑**不是**失败：清单与日志是它的交付物，必须还在。"""
    r = run_steps(_steps(), workdir=str(tmp_path), dry_run=True)
    from pathlib import Path
    p = Path(r["log_path"])
    assert p.exists(), "干跑却没写日志：%s" % r["log_path"]
    assert "pip install" in p.read_text(encoding="utf-8")


# ═════════════ ③ 真跑失败：不许多报「未执行任何命令」 ═════════════


def test_真跑失败时不追加干跑噪音(tmp_path):
    """第一条就失败时 `executed` 也是 0，但那是**失败**不是干跑。

    ⚠ 两种形态都 `executed == 0`，而界面该说的话不一样：
       干跑说「没执行是你选的」，失败说「执行了但第 1 步挂了」。

    ⚠ **这条没有判别力，如实标注**：它守的是不变式
       「真跑失败时不许说『未执行任何命令』」，
       而实现上 `if dry_run and not failed:` 与 `if dry_run:`
       在**所有真实形态下都等价**（不执行就不会失败）
       ⇒ 任何针对这行的变异都切不到有差异的分支。
       留着是因为这条不变式本身值得钉：将来若有人把条件放宽成
       `if executed == 0:`（错误但直觉的写法），本条会红。
    """
    steps = [{"cmd": "exit 3", "why": "必然失败"}]
    r = run_steps(steps, workdir=str(tmp_path), dry_run=False)
    assert r["executed"] == 0
    assert r["failed"], "命令失败了 failed 却是空的"
    assert "error" in r, "失败必须抬到顶层"
    assert "未执行任何命令" not in " ".join(_result_error_signals(r)), \
        "真跑失败却报「未执行任何命令」—— 两件不同的事说成了一件：%s" % r
    assert r["dry_run_only"] is False


def test_真跑成功判ok且dry_run_only为假(tmp_path):
    steps = [{"cmd": "echo hi", "why": "必然成功"}]
    r = run_steps(steps, workdir=str(tmp_path), dry_run=False)
    assert r["executed"] == 1, r
    assert r["executed_runs"] == 1
    assert r["failed"] is None
    assert r["dry_run_only"] is False
    state, msg = _classify_result(r)
    assert state == "ok", "真跑成功了却判 %r：%s" % (state, msg)


# ═════════════ ④ 端到端：界面字符串从 run() 那一层进来 ═════════════


def test_界面填false必须真跑(tmp_path):
    """★ 这一条是本笔最要紧的：**关**的那一侧。

    界面上把 `dry_run` 填成 `false` 得到的���**字符串** `"false"`。
    不归一化的话 `if dry_run:` 仍为真 ⇒ 用户点的「真跑」变成干跑。
    """
    steps = [{"cmd": "echo hi", "why": "必然成功"}]
    # 直接打 run_steps 这一层：run() 会先做环境探测，
    # 探测通过后同样落到 run_steps。
    r = run_steps(steps, workdir=str(tmp_path), dry_run="false")
    assert r["executed"] == 1, \
        "dry_run='false' 却一条都没跑 —— 用户点的「真跑」被当成了干跑"
    assert r["dry_run"] is False
    assert r["dry_run_only"] is False
    assert _classify_result(r)[0] == "ok"


def test_界面填true必须干跑(tmp_path):
    r = run_steps(_steps(), workdir=str(tmp_path), dry_run="true")
    assert r["executed"] == 0
    assert r["dry_run"] is True
    assert _classify_result(r)[0] == "partial"


def test_run入口也要归一化(tmp_path):
    """`run(action="run")` 是模板真正调用的那一层。

    ⚠ 只测 `run_steps` 是不够的：`run_reproduce` 内部还有一处
      `if dry_run` 的传递路径，漏了它用户照样关不掉。
    """
    env = {"kind": "pip", "file": "requirements.txt",
           "install_cmd": "python -m pip install -r requirements.txt"}
    r = run(action="run", repo_url="", workdir=str(tmp_path), env=env,
            dry_run="true", venv=False, run_command="echo hi",
            step_timeout=30)
    assert r["executed"] == 0, r
    assert r["dry_run"] is True, \
        "run() 这一层没归一化 —— dry_run='true' 传下去被翻成别的"
    assert _classify_result(r)[0] == "partial"


def test_run入口干跑与真跑可分(tmp_path):
    env = {"kind": "pip", "file": "requirements.txt",
           "install_cmd": "exit 7"}  # 本地确定性失败，不受 pip 网络检查或超时影响。
    dry = run(action="run", repo_url="", workdir=str(tmp_path), env=env,
              dry_run="true", venv=False, run_command="echo hi", step_timeout=30)
    wet = run(action="run", repo_url="", workdir=str(tmp_path), env=env,
              dry_run="false", venv=False, run_command="echo hi", step_timeout=30)
    assert dry["dry_run"] is True and wet["dry_run"] is False
    assert dry["executed"] == 0
    assert len(dry["steps"]) >= 1
    assert dry["repository"]["state"] == wet["repository"]["state"] == "unverified"
    assert wet["failed"]["returncode"] == 7  # 无来源的本地调用确实执行了安装命令。
    # ⚠ 真跑那一步（本地安装命令退出 7）必须 `dry_run_only=False`。
    #   少了这一条，本用例对「把 dry_run_only 写死成 True」那个变异
    #   **没有判别力** —— 干跑侧两个值天然就是 0/True，写死也对。
    assert wet["dry_run_only"] is False, \
        "真跑了却报 dry_run_only=True：%s" % wet.get("dry_run_only")
    assert "dry_run" in wet
    assert _classify_result(dry)[0] == "partial"

