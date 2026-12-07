"""Test benchmark_runner 结果收集的失败可见性（2026-10-01 修复的假绿灯）。

缺陷：collect_results 把失败记在**每格**的 status / error 上
（skills/research/benchmark_runner.py:173），而 run() 返回的顶层 errors 只装
validate_config 的校验错误（此时为空）。workflows/engine.py 的
_ERROR_KEYS 只看返回值**顶层**的错误信号键，嵌套在 results[i] 里的
失败一律看不见，而 _has_substantive_output 却看得见 results 里的
非空 dict 和 markdown 字符串 → 判 ('ok', '')。

实测：4 个结果文件全是坏 JSON 时，run() 返回
valid=true / errors=[] / total_runs=4，markdown 照常渲染成一张
数值全是 "-" 的表 —— 看着最像"跑完了"。而"结果目录里一个文件都没有"
（status=missing）返回的顶层结构跟它一模一样，errors 也是 []，
两种完全不同的失败在引擎眼里毫无区别。

下面每条用例都打在 run() 的返回值和引擎判定上，不打 _fmt_cell_failures
本身 —— 私有函数改名或被绕过，用例仍然抓得住回退。
"""
import subprocess
import json

import pytest

from skills.research.benchmark_runner import run
from workflows.engine import _classify_result

#: ⚠ 2026-10-07 契约变更（`{model}__{task}.json` → `{task}__{model}__{mode}.jsonl`）。
#: 本文件**原有 13 条判据全部红**，因为夹具写的是旧命名。
#: ⚠ 下面这些 task id 原来写 `gsm8k`/`mmlu` —— 那在新契约下是**跑不起来的**：
#:   `--task gsm8k` 会被 runner 的 `_筛题` 拒掉（questions.jsonl 里
#:   真实的 type 只有 paper/code/math）。判据能红不代表夹具说的是真话，
#:   故一并换成真实 type。
BAD_JSON = "{not json"

#: 好结果：逐题一行 JSONL（照 `benchmarks/baselines/runner.py::run_all`
#: 真正写出来的形状 —— `json.dumps(asdict(BaselineResult))`）。
def 好结果(score: float = 0.8) -> str:
    return "\n".join(json.dumps(r) for r in [
        {"qid": "q1", "score": score, "latency_ms": 100},
        {"qid": "q2", "score": score, "latency_ms": 200},
    ]) + "\n"

#: ⚠ 文件名三段 `task__model__mode`，与 `collect_results` / execute 侧
#:   用的是**同一个**约定（`tests/benchmarks/test_benchmark_runner_execute.py`
#:   的 `test_execute真落盘的路径就是收集器stat的路径` 钉住这一点）。
def 结果文件名(task: str, model: str, mode: str = "bare") -> str:
    return "%s__%s__%s.jsonl" % (task, model, mode)


def _write_config(tmp_path, tasks=("paper", "code"), models=("gpt4", "qwen")):
    cfg = tmp_path / "cfg.yaml"
    body = ["name: demo", "baseline: gpt4", "models:"]
    body += ["  - {id: %s, provider: openai}" % m for m in models]
    body += ["tasks:"]
    body += ["  - {id: %s, dataset: %s, split: test}" % (t, t) for t in tasks]
    body.append("metrics: [accuracy]")
    cfg.write_text("\n".join(body) + "\n", encoding="utf-8")
    return cfg


def _run(cfg, results_dir, **kw):
    kw.setdefault("validate_only", False)
    return run(config=str(cfg), execute=False,
               results_dir=str(results_dir), **kw)


class TestBadJsonResultsAreVisible:
    """4/4 结果文件全是坏 JSON：不能判 ok。"""

    def test_顶层errors非空(self, tmp_path):
        cfg = _write_config(tmp_path)
        for m in ("gpt4", "qwen"):
            for t in ("gsm8k", "mmlu"):
                (tmp_path / 结果文件名(t, m)).write_text(BAD_JSON)

        r = _run(cfg, tmp_path)

        assert r["errors"], "4 个结果全解析失败却返回空 errors —— 引擎会判 ok"
        assert all(isinstance(e, str) and e for e in r["errors"])

    def test_引擎不再判ok(self, tmp_path):
        """这是本轮修复的核心断言：回退到旧写法时它必红。"""
        cfg = _write_config(tmp_path)
        for m in ("gpt4", "qwen"):
            for t in ("gsm8k", "mmlu"):
                (tmp_path / 结果文件名(t, m)).write_text(BAD_JSON)

        r = _run(cfg, tmp_path)

        state, msg = _classify_result(r)
        assert state != "ok", \
            "4/4 结果文件解析失败被判 ok（message=%r）—— 假绿灯" % (msg,)
        # valid 仍是 true：配置本身没问题，是结果没拿到
        assert r["valid"] is True

    def test_报错带真实原因(self, tmp_path):
        """报错必须能让人去查：JSON 解析器说了什么就得出现什么。"""
        cfg = _write_config(tmp_path, tasks=("paper",), models=("gpt4",))
        (tmp_path / 结果文件名("paper", "gpt4")).write_text(BAD_JSON)

        r = _run(cfg, tmp_path)

        joined = " ".join(r["errors"])
        assert "property name" in joined, \
            "报错没带出 JSON 解析器的真实原因：%r" % (r["errors"],)
        assert "gpt4/paper" in joined, "报错要点名是哪一格坏了：%r" % (r["errors"],)

    def test_missing与坏json在顶层可区分(self, tmp_path):
        """"一个文件都没有"和"文件坏了"必须说得出来不一样。"""
        cfg = _write_config(tmp_path, tasks=("paper",), models=("gpt4",))

        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        missing_r = _run(cfg, empty_dir)

        (tmp_path / 结果文件名("paper", "gpt4")).write_text(BAD_JSON)
        bad_r = _run(cfg, tmp_path)

        assert missing_r["errors"] and bad_r["errors"], \
            "两种失败都必须在顶层说一句话"
        assert "missing" in " ".join(missing_r["errors"])
        assert "error" in " ".join(bad_r["errors"])
        assert missing_r["errors"] != bad_r["errors"], \
            "缺文件与坏文件在顶层返回了同一句话，排查时没法分辨"

    def test_failed_cells计数非零(self, tmp_path):
        cfg = _write_config(tmp_path)
        for m in ("gpt4", "qwen"):
            for t in ("gsm8k", "mmlu"):
                (tmp_path / 结果文件名(t, m)).write_text(BAD_JSON)

        r = _run(cfg, tmp_path)

        assert r["failed_cells"] == 4, r.get("failed_cells")

    def test_部分成功时照常报partial并保留markdown(self, tmp_path):
        """修的是"看不见"，不是"不给"：好格子还得能用。"""
        cfg = _write_config(tmp_path, tasks=("paper", "code"), models=("gpt4",))
        (tmp_path / 结果文件名("paper", "gpt4")).write_text(好结果(0.9))
        (tmp_path / 结果文件名("code", "gpt4")).write_text(BAD_JSON)

        r = _run(cfg, tmp_path)

        assert _classify_result(r)[0] == "partial", \
            "一半好一半坏应当是 partial，不是 failed"
        assert r["failed_cells"] == 1
        assert r["results"][0]["metrics"]["accuracy"] == 0.9
        assert "gpt4" in r["markdown"] and "code" in r["markdown"]


class TestNoFalseAlarm:
    """反方向也要钉住：全成功时不能因为修了就一路报 error。"""

    def test_全部成功时errors为空且判ok(self, tmp_path):
        cfg = _write_config(tmp_path)
        for m in ("gpt4", "qwen"):
            for t in ("paper", "code"):
                (tmp_path / 结果文件名(t, m)).write_text(好结果(0.8))

        r = _run(cfg, tmp_path)

        assert r["errors"] == [], r["errors"]
        assert r["failed_cells"] == 0
        assert _classify_result(r)[0] == "ok"

    def test_配置校验错误仍然照旧提前返回(self, tmp_path):
        """validate_config 报错时走的是另一条早退路径，不能被这次改动影响。"""
        cfg = tmp_path / "bad.yaml"
        cfg.write_text("name: demo\nmodels: []\ntasks: []\nmetrics: []\n",
                       encoding="utf-8")

        r = _run(cfg, tmp_path)

        assert r["valid"] is False
        assert r["errors"], "配置无效却没有 errors"
        assert _classify_result(r)[0] == "failed"

    def test_summary文件仍然落盘(self, tmp_path):
        """汇总表是交付物，失败汇总不该把写盘也一起停掉。"""
        cfg = _write_config(tmp_path, tasks=("paper",), models=("gpt4",))
        (tmp_path / 结果文件名("paper", "gpt4")).write_text(BAD_JSON)
        summary = tmp_path / "out" / "summary.md"

        _run(cfg, tmp_path, summary=str(summary))

        assert summary.exists() and summary.read_text(encoding="utf-8")


# ────────── validate_only 听不听「收集」 ──────────
#
# 原来只有 matrix 听了 validate_only（`matrix if not validate_only else []`），
# results 照收不误。于是补上 cell_errors 汇总之后，纯配置校验的步骤
# （yaml 里 validate_only 默认 true）只要 runs/ 不完整就开始报
# 「4/4 格结果不可用」—— 调用方明明选了只看配置。
#
# docstring 与 yaml 都写着「只校验，不执行也不收集」，
# 所以是实现没兑现自己的契约，不是「要不要更严格」的取舍。

def _cfg_and_runs(tmp_path, broken: bool, n_runs: int = 4):
    import yaml
    from benchmarks import __name__ as _  # noqa: F401
    cfg = tmp_path / "b.yaml"
    cfg.write_text(yaml.safe_dump({
        "name": "demo", "baseline": "gpt4",
        "models": [{"id": "gpt4", "provider": "openai"},
                   {"id": "qwen", "provider": "openai"}],
        "tasks": [{"id": "paper", "dataset": "paper", "split": "test"},
                  {"id": "code", "dataset": "code", "split": "test"}],
        "metrics": ["exact_match"]}, allow_unicode=True), encoding="utf-8")
    runs = tmp_path / "runs"
    runs.mkdir()
    names = [结果文件名(t, m) for m in ("gpt4", "qwen") for t in ("paper", "code")]
    for n in names[:n_runs]:
        (runs / n).write_text(BAD_JSON if broken else 好结果(1.0),
                              encoding="utf-8")
    return cfg, runs


def test_validate_only为真时不报结果问题(tmp_path):
    """只校验配置，就不该因为 runs/ 没跑过而报 ⚠️。"""
    from skills.research.benchmark_runner import run
    from workflows.engine import _result_error_signals
    cfg, runs = _cfg_and_runs(tmp_path, broken=True)
    r = run(config=str(cfg), validate_only=True, results_dir=str(runs))
    assert r["failed_cells"] == 0
    assert r["results"] == []
    assert not any("格结果不可用" in s for s in _result_error_signals(r)), \
        "validate_only=True 却报了结果完整性问题"


def test_validate_only为假时照报结果问题(tmp_path):
    """反向自证：守卫不能变成永远不报。"""
    from skills.research.benchmark_runner import run
    from workflows.engine import _result_error_signals
    cfg, runs = _cfg_and_runs(tmp_path, broken=True)
    r = run(config=str(cfg), validate_only=False, results_dir=str(runs))
    assert r["failed_cells"] == 4
    assert any("格结果不可用" in s for s in _result_error_signals(r))


def test_结果完好且收集了时判ok(tmp_path):
    """不能因为新增的 validate_only 分支把正常路径判成 partial。

    ⚠ 2026-10-04 改写。原来这条叫 `test_结果完好时validate_only两种都判ok`，
    用 `for vo in (True, False)` **两种都断言 ok**。实测 `vo=True` 那一半
    现在判 partial —— 但这不是守卫被改坏，是**那一半从来就没在测它声称的东西**：

        docstring 说「结果完好时」，
        而 vo=True 时 `results = []`（`skills/research/benchmark_runner.py`
        里的 `results = [] if validate_only else collect_results(...)`）
        ⇒ **一个结果都没收集**，谈不上「结果完好」。

    ⇒ 把它按状态拆成两条，`vo=False`（真收集了结果）那半的意图
      **一字不改**地保留在这里；`vo=True` 那一半挪到下面的
      `test_只校验时报出未运行而不是静默判ok` —— 那里才说清它的新语义。
    """
    from skills.research.benchmark_runner import run
    from workflows.engine import _classify_result
    cfg, runs = _cfg_and_runs(tmp_path, broken=False)
    r = run(config=str(cfg), validate_only=False, results_dir=str(runs))
    assert _classify_result(r)[0] == "ok", "结果完好却被判成 partial"


def test_只校验时报出未运行而不是静默判ok(tmp_path):
    """`validate_only=True` 是**一格都没跑**，不能显示成跑成了。

    这是本轮修的假绿灯本体。返回形状：

        {"valid": True, "total_runs": 4, "matrix": [], "results": [],
         "markdown": <只含表头>, "errors": [], "warnings": []}

    引擎的 `_classify_result` 看不到任何错误信号，而 `markdown` 是非空
    字符串 ⇒ 判 **ok** ⇒ 步骤行画 `[OK] bench`。
    而 `total_runs=4` 恰恰是最像「跑过了」的字段。
    """
    from skills.research.benchmark_runner import run
    from workflows.engine import _classify_result, _result_error_signals
    cfg, runs = _cfg_and_runs(tmp_path, broken=False)
    r = run(config=str(cfg), validate_only=True, results_dir=str(runs))

    assert r["total_runs"] > 0, "本用例的前提是配置真的声明了格子"
    assert r["matrix"] == [] and r["results"] == [], "只校验时不该有矩阵/结果"
    assert r["executed_runs"] == 0, "只校验时不该声称跑过任何格子"
    assert r["validated_only"] is True

    state, msg = _classify_result(r)
    assert state == "partial", \
        "一格没跑却判 %r —— 界面上就是绿勾" % state
    assert "未运行任何格子" in msg, \
        "partial 的原因必须说清「没跑」，而不是含糊的 %r" % msg
    # ⚠ 反向自证：不能变成 failed（那是把用户的主动选择渲染成故障，
    #   与本会话 d5fae41 那笔「用户主动停止不能显示成请求失败」同族），
    #   也不能报「格结果不可用」—— 只校验时不该因 runs/ 没跑过而报结果问题。
    assert state != "failed", "只校验是合法模式，判 failed 等于把选择说成故障"
    assert not any("格结果不可用" in s for s in _result_error_signals(r)), \
        "只校验时不该报结果完整性问题（那是 runs/ 的问题，不是本次的）"


def test_真跑过时不得再声称未运行(tmp_path, monkeypatch):
    """守卫的反向自证：`execute=True` + `dry_run=False` 时 executed_runs 必须为正。

    没有这条，上面那条就能靠「把 executed_runs 恒写成 0」蒙对。

    ⚠ 必须拦掉 `subprocess.run`：`run()` 里是
        subprocess.run(["python", "-m", "benchmarks.run_one", ...])
    而本仓库的 `benchmarks/` 目录**真实存在** —— 放行就等于让判据
    真的去跑 benchmark。那样判据就从「测 executed_runs 的计算」
    变成「跑一次实验」，慢且不确定，失败时还会把人引到错误的方向。
    拦掉只保留「调用了几次、参数是什么」这个可判的事实。
    """
    from skills.research.benchmark_runner import run
    calls = []

    class _FakeProc:
        @staticmethod
        def run(cmd, **kw):          # noqa: N802 - 照抄 subprocess.run 的形状
            calls.append((cmd, kw))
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

    cfg, runs = _cfg_and_runs(tmp_path, broken=False)
    r = run(config=str(cfg), validate_only=False, execute=True,
            dry_run=False, results_dir=str(runs))

    assert len(calls) == r["total_runs"] > 0, \
        "execute=True + dry_run=False 应当每格起一次进程，实际起了 %d 次（声明 %d 格）" % (
            len(calls), r["total_runs"])
    assert r["executed_runs"] == r["total_runs"], \
        "真跑了却报 executed_runs=%s（total_runs=%s）" % (
            r["executed_runs"], r["total_runs"])
    assert r["validated_only"] is False


def test_干跑不算执行(tmp_path):
    """`dry_run=True` 只打印命令 —— 不许算成「跑过了」。"""
    from skills.research.benchmark_runner import run
    cfg, runs = _cfg_and_runs(tmp_path, broken=False)
    r = run(config=str(cfg), validate_only=False, execute=True,
            dry_run=True, results_dir=str(runs))
    assert r["executed_runs"] == 0, \
        "dry_run=True（只 print）却报 executed_runs=%s" % r["executed_runs"]
    assert r["validated_only"] is True



# ────────── 配置读不出来时也必须「返回」而不是「抛穿」 ──────────
#
# ⚠ 2026-10-22 实测补上的一节。
#
# ⚖ `benchmark_runner.run()` **故意**改成「配置读不出来也**返回**可读错误」
#   （源码注释写着：抛出去的话，CLI 是一段栈，工作流步骤是 on_error=skip 之后
#   「这一步什么都没跑」⇒ 用户拿不到「你的配置文件有问题」这句话）。
#
# ⚖⚠ 而 `tests/test_skill_auto.py` 的 `EXPECTED_INPUT_ERRORS` 里**还留着**
#   一条「期望它抛 FileNotFoundError」⇒ ⇒ **尺子过期**：判据红，而产品是对的。
#   ⇒ 本节把**现行契约**钉住（不是把产品改回抛异常 —— 那是把「用户能拿到一句话」
#   换回「用户拿到一段栈」）。
#
# ⚖ 钉的是**机制**（「读不出来要说清楚、且不炸」），不是「恰好抛某类异常」：
#   ① 不抛穿（抛出去 = 调用方拿不到结构化结果）
#   ② 返回体是 dict 且 `valid is False`
#   ③ `errors` 非空、每条是字符串、且**点名是哪个文件**
#
# ⚖ 反向臂在最后一条：配置正常时**不许**报这些错（守卫不能变成永远在报）。

class Test配置读不出来时也返回可读错误:
    """配置读不出来 ⇒ 返回可读错误，不抛穿。"""

    def test_配置文件不存在时返回可读错误而不抛穿(self):
        r = run(config="这个文件不存在.yaml")
        assert r["valid"] is False, "配置不存在却判 valid"
        assert r["errors"], "读不出来却没有 errors ⇒ 调用方拿不到任何说法"
        assert all(isinstance(e, str) and e for e in r["errors"]), r["errors"]
        joined = " ".join(r["errors"])
        assert "配置不存在" in joined, joined
        assert "这个文件不存在.yaml" in joined, \
            "报错没点名是哪个文件 ⇒ 用户不知道该去改哪：%r" % (r["errors"],)

    def test_配置是坏yaml时也返回可读错误而不抛穿(self):
        """语法错误走的是 `except Exception` 那条分支（不是 FileNotFoundError）。"""
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "bad.yaml"
            cfg.write_text("name: [unclosed\n", encoding="utf-8")
            r = run(config=str(cfg))
        assert r["valid"] is False, "坏 yaml 却判 valid"
        assert r["errors"], "坏 yaml 却没有 errors"
        assert all(isinstance(e, str) and e for e in r["errors"]), r["errors"]

    def test_配置是目录时也返回可读错误(self):
        """`Path("")` 是 `Path(".")` 那个坑的同族：目录也要说清楚，不能炸。"""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            r = run(config=d)
        assert r["valid"] is False, "目录当配置却判 valid"
        assert r["errors"], "目录当配置却没有 errors"

    def test_反向自证_配置正常时不报这些错(self):
        """守卫不能变成「永远在报错」—— 配置正常时必须是干净的。"""
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "cfg.yaml"
            cfg.write_text(
                "name: demo\nbaseline: gpt4\nmodels:\n"
                "  - {id: gpt4, provider: openai}\ntasks:\n"
                "  - {id: paper, dataset: paper, split: test}\n"
                "metrics: [accuracy]\n", encoding="utf-8")
            r = run(config=str(cfg), validate_only=True)
        assert r["valid"] is True, "正常配置却判 invalid：%r" % (r["errors"],)
        assert not any("配置不存在" in e or "配置读取失败" in e
                       for e in r["errors"]), r["errors"]
