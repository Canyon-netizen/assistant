"""benchmark_runner 的布尔开关必须认字符串 —— `bool("false") is True`。

为什么这一族要单独守：界面上**每一个**参数输入框交出来的都是字符串。
`repro_bench.yaml` 的三个开关（validate_only / execute / dry_run）都要
经过界面的手，而 Python 里非空字符串全为真。

实测（`.cache/probe/mvs_probe_bench_nothing.py` 四形态对照，修前）：

    形态                          引擎判   matrix  results  total_runs
    validate_only='true' (字符串)      ok        0        0        2
    validate_only='false'(字符串)      ok        0        0        2   ← 逐项相同
    validate_only=False  (真布尔)   partial      2        2        2

用户照模板参数描述「要真跑矩阵必须显式改成 false」改完，
**行为与不改一模一样** —— 那是一句兑现不了的承诺。
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from skills.research.benchmark_runner import _as_bool, run

METRICS = "accuracy,f1"   # ⚠ 与 `",".join(cell["metrics"])` 一致：逗号后**无空格**



# ────────────────────────── _as_bool 本身 ──────────────────────────

@pytest.mark.parametrize("raw", ["", "0", "false", "False", "FALSE",
                                 "no", "off", "None", "null", "  false  "])
def test_falsey字符串一律判假(raw):
    """这些写法在界面上都表示「关」。原生 bool() 全判 True。"""
    assert _as_bool(raw) is False, \
        "_as_bool(%r) 判成真 —— 界面上填这个值就等于没改" % raw
    # 钉住前提：证明原生 bool 确实会判错（否则本用例是恒绿）
    assert bool(raw) is (raw.strip() != ""), \
        "前提不成立：原生 bool(%r) 不再是 truthy，本用例失去意义" % raw


@pytest.mark.parametrize("raw", ["1", "true", "True", "TRUE", "yes", "on", " x "])
def test_truthy字符串一律判真(raw):
    assert _as_bool(raw) is True, "_as_bool(%r) 判成假" % raw


def test_真布尔原样透传():
    """已经是 bool 的不能再被当成字符串处理。"""
    assert _as_bool(True) is True
    assert _as_bool(False) is False


# ────────────────────────── 端到端：run() 认不认 ──────────────────────────

def _cfg(tmp_path):
    p = tmp_path / "bench.yaml"
    p.write_text(
        "name: t\n"
        "models:\n"
        "  - id: m1\n"
        "    provider: openai\n"
        "  - id: m2\n"
        "    provider: openai\n"
        # ⚠⚠⚠ 2026-10-07 第二次改这里：任务名先后被改过两次，两次都是错的。
        #
        #   第一次（`t1` → `bare`）：因为那一版把 `task` 当 `--mode` 传。
        #     那是**把「评测集」和「检索条件」接在一起**：
        #       task = paper/code/math（questions.jsonl 的 type）
        #       mode = bare/rag/tools（裸模型 / 带检索 / 带工具）
        #     「换个基准跑一遍」与「换个检索条件跑一遍」根本不是一回事。
        #   现在：task 回到 `paper`（真实存在的 type），
        #     检索条件由 `modes` 这一条独立的轴承担。
        "tasks:\n"
        "  - id: paper\n"
        "    split: test\n"
        "metrics: [accuracy, f1]\n"
        "baseline: m1\n",
        encoding="utf-8")
    return p


def _runs(tmp_path):
    """造结果目录。

    ⚠⚠ 2026-10-07：**文件名与内容格式都换了**。
      旧：`{model}__{task}.json`，内容是 `{"metrics": {...}}`。
      新：`{task}__{model}__{mode}.jsonl`，内容是**逐题一行**（真 runner 的契约）。
    ⚠⚠ 第三次改：三段命名。少一段 mode ⇒ 同一模型同一评测集在 bare/rag 下
      写进同一文件、后一次覆盖前一次 ⇒ 「带检索」那列显示的是裸模型成绩，
      **而这正是本项目唯一要证明的东西**。
    ⇒ 旧格式永远读不到新产物、新格式也不被旧读取器认 ——
      两边完全不相交，这也是原来「跑完了却一格都读不到」的根因。
    """
    r = tmp_path / "runs"
    r.mkdir()
    for n in ("paper__m1__bare", "paper__m2__bare"):
        (r / f"{n}.jsonl").write_text(
            '{"qid":"a","score":1.0,"latency_ms":100}\n'
            '{"qid":"b","score":1.0,"latency_ms":100}\n',
            encoding="utf-8")
    return r


def _fingerprint(r):
    """只取「跑没跑」的形状字段 —— 行为是否相同看这几项就够了。"""
    return (len(r["matrix"]), len(r["results"]), r["total_runs"],
            r["executed_runs"], r["validated_only"])


def test_字符串false与真布尔False行为完全一致(tmp_path):
    """这是本判据的核心一条：改成 `false` 必须真的改成假。"""
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    by_str = run(config=str(cfg), validate_only="false", results_dir=str(runs))
    by_bool = run(config=str(cfg), validate_only=False, results_dir=str(runs))
    assert _fingerprint(by_str) == _fingerprint(by_bool), (
        "字符串 'false' 与真布尔 False 行为不同：\n"
        "  字符串 → %s\n  布尔   → %s" % (_fingerprint(by_str), _fingerprint(by_bool)))
    # 自证「确实收集到了」—— 否则上式可能两边都空，蒙对
    assert len(by_str["matrix"]) == 2 and len(by_str["results"]) == 2


def test_字符串true与真布尔True行为完全一致(tmp_path):
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    by_str = run(config=str(cfg), validate_only="true", results_dir=str(runs))
    by_bool = run(config=str(cfg), validate_only=True, results_dir=str(runs))
    assert _fingerprint(by_str) == _fingerprint(by_bool)


def test_两串不得相同(tmp_path):
    """反向自证：不能把 `_as_bool` 写成「一律判真」或「一律判假」蒙混。"""
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    a = run(config=str(cfg), validate_only="true", results_dir=str(runs))
    b = run(config=str(cfg), validate_only="false", results_dir=str(runs))
    assert _fingerprint(a) != _fingerprint(b), \
        "validate_only 的 'true' 与 'false' 行为相同 —— 开关根本没生效"


def test_字符串execute真起进程(tmp_path, monkeypatch):
    """`execute="true"` 必须真的起进程，不能被当成假。"""
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="false", execute="true",
            dry_run="false", results_dir=str(runs))
    assert len(calls) == 2, \
        "execute='true' + dry_run='false' 却只起了 %d 个进程" % len(calls)
    assert r["executed_runs"] == 2 and r["validated_only"] is False


def test_字符串dry_run_true不真跑(tmp_path, monkeypatch):
    """`dry_run="true"` 只打印，不能真起进程，也不能算执行过。"""
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="false", execute="true",
            dry_run="true", results_dir=str(runs))
    assert calls == [], "dry_run='true' 却真起了进程"
    assert r["executed_runs"] == 0 and r["validated_only"] is True


# ────────── 「关」的那一侧：这一族真正的价值所在 ──────────
#
# ⚠ 下面三条是变异台逼出来的（第一版只有 "true" 方向的用例，4/9 未命中）。
#   原因很直白：`bool("true") is True` —— **"true" 方向原生 bool 恰好判对**，
#   所以去掉 `_as_bool` 归一化也照样绿。
#   而 `bool("false") is True` —— **"false" 方向原生 bool 判错**，
#   用户在界面上把开关关掉却关不掉。
#   ⇒ 「非空字符串都是真」这个陷阱只在**关**的那一侧显形。
#   ⇒ 只测开的那一侧，等于没测。

def test_字符串execute_false必须真的不执行(tmp_path, monkeypatch):
    """用户在界面上把 execute 关掉，就必须真的不执行。"""
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="false", execute="false",
            dry_run="false", results_dir=str(runs))
    assert calls == [], \
        "execute='false' 却起了 %d 个进程 —— 界面上的开关没生效" % len(calls)
    assert r["executed_runs"] == 0 and r["validated_only"] is True


def test_字符串dry_run_false必须真执行(tmp_path, monkeypatch):
    """`dry_run="false"` 才真跑。同样是「关」的那一侧。"""
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="false", execute="true",
            dry_run="false", results_dir=str(runs))
    assert len(calls) == 2, \
        "dry_run='false' + execute='true' 应当真跑，却只起了 %d 个进程" % len(calls)
    assert r["executed_runs"] == 2 and r["validated_only"] is False


def test_开关全关时什么都不发生(tmp_path, monkeypatch):
    """最贴近「用户什么都没改」的一条：三个开关都关，一格都不碰。

    ⚠ 这正是 `repro_bench.yaml` 的默认形态（execute=false、
      dry_run 虽是 true 但无意义，因为 execute 已经关），
      也是那条假绿灯最初的样子：从这里必须能看出「没跑」。
    """
    from workflows.engine import _classify_result
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="true", execute="false",
            dry_run="true", results_dir=str(runs))
    assert calls == []
    assert r["executed_runs"] == 0
    assert r["total_runs"] == 2, "配置确实声明了 2 格"
    assert _classify_result(r)[0] == "partial", \
        "默认形态下一格没跑却判 ok —— 界面上就是绿勾"


def test_三个开关同时用字符串(tmp_path, monkeypatch):
    """界面上真实会发生的样子：三个全是字符串，一次跑通。"""
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802
            calls.append(cmd)
            # ⚠⚠ 2026-10-07 改：原来这里 `return None`。
            #   `2f6de7f` 让 `benchmark_runner.run()` 开始读
            #   `proc.returncode`（把子进程失败记进 `errors`，
            #   否则「一格都没跑成」会被判成 ok）——
            #   而 `subprocess.run` **真实地**永远返回
            #   `CompletedProcess`，从不返回 None。
            #   ⇒ 替身返回 None 是不真实的双，判红的是它。
            #
            # ⚠ 不改生产代码去迁就这个替身：那里若写成
            #   `getattr(proc, 'returncode', 0)`，
            #   「读不到退出码」就会被当成**成功** ——
            #   那正是本项目反复治的假绿灯。
            return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", _FakeProc.run)
    cfg, runs = _cfg(tmp_path), _runs(tmp_path)
    r = run(config=str(cfg), validate_only="false", execute="true",
            dry_run="false", results_dir=str(runs))
    assert len(calls) == r["total_runs"] == 2
    # ⚠⚠ 2026-10-07 改了这里钉的命令形状（原地说明为什么）：
    #   原来钉的是 `python -m benchmarks.run_one --model … --task … --metrics …`
    #   —— 而 **`benchmarks.run_one` 这个模块从来不存在**。
    #   现在接的是真存在的 `benchmarks.baselines.runner`。
    # ⚠ 下标别凭印象写：模块名在 [2]，
    #   第一版写成 [1] 判红 —— 那是判据自己写错，不是命令拼错。
    cmd = calls[0]
    # ⚠⚠ 2026-10-07 改了 `cmd[0]` 的期望值。**原断言钉的是缺陷本身。**
    #
    #   原来断言 `cmd[0] == "python"` —— 而 `"python"` 是**裸名**。
    #   本机 PATH 里没有它（只有 `python3` 与 `.venv/bin/python`），
    #   ⇒ `Popen` 直接抛 `FileNotFoundError`，异常逃出 `run()`，
    #     再被工作流的 `on_error: skip` 静默吃掉。
    #   `2f6de7f` 把它改成 `sys.executable`。
    #
    # ⇒ 现在断言的是**真实解释器路径**，并额外要求它是绝对路径
    #   ——「恰好本机有个 python 在 PATH 上」不该是这个判据的通过条件。
    assert cmd[0] == sys.executable, \
        "命令用的是 %r，应该是 sys.executable（%r）—— 裸 \"python\" " \
        "在很多机器上不存在，失败会伪装成『步骤被跳过』" % (cmd[0], sys.executable)
    assert os.path.isabs(cmd[0]), \
        "解释器不是绝对路径，仍可能被 PATH 里的另一个 python 顶掉：%r" % (cmd[0],)
    assert cmd[1] == "-m" and cmd[2] == "benchmarks.baselines.runner", \
        "命令形状不对（指向的模块必须真能 import）：%r" % (cmd,)
    # ⚠⚠⚠ 2026-10-07 **第二次**改这条断言（原地说明为什么，因为它
    #   前后两次都是「钉错了东西」）：
    #
    #   原来：`assert "--model" not in cmd`，理由写的是
    #   「runner._make_llm 见到 --model 就绕开 app 真实配置去打 11434」。
    #   —— **那个理由是真的**（`_make_llm` 原来写成
    #      `if args.base_url or args.model:`），但**修法选错了**：
    #      我选择「不传 --model」，而正确修法是把 `args.model` 从
    #      runner 的分流条件里拿掉（现已改成 `args.base_url or args.api_key:`）。
    #
    #   「不传」这条禁令的代价：模型名成了只能当文件名后缀的东西，
    #   于是我顺手把 `task` 硬塞去当 `--mode` ——
    #   **把「评测集」和「检索条件」接在了一起**，既有配置全被拒。
    #   ⇒ 禁令只说了「不许」，没说「为什么」，它活下来之后
    #     反而把我引到了另一条歧路上。
    #
    # ⇒ 现在断言的是**正确的不变量**：
    #   · `--model` 要在（它是矩阵的一轴，且结果表按它分列）
    #   · 连接参数一个都不许由 skill 塞进去（`--base-url` / `--api-key`）
    #   · `--task` 与 `--mode` 是**两个不同的东西**，不许混
    # 真正验「`--model` 不改连接」的是
    # `tests/benchmarks/test_benchmark_runner_execute.py::test_runner侧_只给model不劫持连接`
    # （它真调 `_make_llm`，本条只管命令形状）。
    assert "--model" in cmd, \
        "模型名是矩阵的一轴，必须进命令（它也是结果表的一列）：%r" % (cmd,)
    assert cmd[cmd.index("--model") + 1] == "m1", cmd
    assert "--base-url" not in cmd and "--api-key" not in cmd, \
        "连接参数一律来自 app 真实配置，skill 不许自己指定：%r" % (cmd,)
    # ⚠ task 与 mode 是两条独立的轴：
    #   task = 评测集（paper/code/math）  mode = 检索条件（bare/rag/tools）
    # 混起来「换个基准」与「换个检索条件」就成了一回事。
    assert "--task" in cmd and cmd[cmd.index("--task") + 1] == "paper", \
        "--task 必须透传评测集名：%r" % (cmd,)
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "bare", \
        "--mode 是不给 modes 时的默认（裸模型）：%r" % (cmd,)
    assert "--out" in cmd, "必须显式给 --out，否则产物落不到结果目录：%r" % (cmd,)
    out = Path(cmd[cmd.index("--out") + 1])
    # ⚠⚠ 三段命名：少一段 mode ⇒ bare/rag 两格写进同一文件、
    #   后一次覆盖前一次 ⇒ 「带检索」那列显示的是裸模型的成绩。
    assert out.name == "paper__m1__bare.jsonl", \
        "结果文件名与 collect_results 查找的约定不一致（写 %r）：%r" % (out.name, cmd)


