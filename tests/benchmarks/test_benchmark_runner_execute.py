#!/usr/bin/env python3
"""tests/benchmarks/test_benchmark_runner_execute.py

守卫：`benchmark_runner` 的 execute 分支必须**真的能跑出结果**，
且跑出来的文件**收集器读得到**。

## 缺陷（2026-10-07 实测）

`skills/research/benchmark_runner.py` 的 execute 分支是：

    cmd = [python, "-m", "benchmarks.run_one",
           "--model", ..., "--task", ..., "--metrics", ...]

⚠⚠⚠ **`benchmarks.run_one` 这个模块从来不存在**
（`benchmarks/` 顶层只有 `__init__.py` 与 `gate.py`）。
而 `subprocess.run(..., check=False)` + `on_error: skip`
⇒ 一格都没跑成、也不报错，步骤照样判「完成」。

## 而真能跑的那个 runner，契约**完全不相交**

`benchmarks/baselines/runner.py`（`benchmarks/results/` 下那些
`bare-MiniMax-M3.jsonl` 就是它跑的）：

    python -m benchmarks.baselines.runner --mode {bare,rag,tools}
                                         [--out PATH] [--dry-run]

· 模块路径不同、CLI 不同（它按**检索条件**跑全部题目，不按 task×metrics 跑格）
· 产物是**逐题一行 JSONL**，而旧收集器找的是 `{model}__{task}.json` 且要一个
  `metrics` 字典 ⇒ **两边永远对不上**。

## ⚠⚠ 最隐蔽的一处：`--model` 绝不能改连接参数

`benchmarks/baselines/runner.py::_make_llm` **原来是**：

    if args.base_url or args.model:  → LLMClient(
            base_url=args.base_url or "http://localhost:11434/v1",
            api_key=args.api_key or "ollama", …)
    else:                            → build_llm_client()（读 app 真实配置）

⇒ 只要**给了 `--model`**，哪怕没给 base_url，也会掉进第一个分支，
  打到写死的 localhost:11434。本机实测该端口 connection refused，
  而真正在用的 MiniMax-M3 在远端 —— 那正是**不给** `--model` 的那条路。

⇒ 2026-10-07 修法：`if args.base_url or args.api_key:`（把 `args.model`
  从分流条件里拿掉）。实测（`.cache/probe/probe_model_no_hijack.py`）：
  只给 `--model` 时 `base_url='https://api.minimax.cn/v1'`，
  与什么都不给**完全相同** ⇒ `--model` 只改模型名。

⚠ **但这里有一处我自己走过的弯路，值得记下来**：修好 runner 之前，
本文件里有一条判据说「命令里绝不该出现 `--model`」。那条判据**当时是对的**
（它钉的正是那个真缺陷），但它同时**逼出了一个错误结论** ——
「模型名不能参与命令，只能拿来做文件名后缀」。

⇒ 于是我顺手把 `task` 硬塞去当 `--mode`（把「评测集」和「检索条件」两个
  不同的东西接在一起），既有 `tasks: [gsm8k, mmlu]` 全被自己的校验层拒掉。
⇒ **根因是那条判据只给了「不许传」这个禁令，没给「为什么」**，
  它活下来之后又反过来把我引到了另一条歧路上。
⇒ 现在改成守**正确的不变量**：`--model` 可以传，但不许改连接。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import benchmark_runner as br  # noqa: E402

CONFIG = """\
name: t
models:
  - id: m1
    provider: openai
tasks:
  - id: bare
metrics:
  - accuracy
  - latency_ms
  - f1
"""


@pytest.fixture
def cfg_path(tmp_path):
    p = tmp_path / "b.yaml"
    p.write_text(CONFIG, encoding="utf-8")
    return str(p)


# ── ① 指向的模块必须真存在 ────────────────────────────────────────

def test_execute指向的模块真能import():
    """⚠⚠ 本组存在的理由：原来指向的 `benchmarks.run_one` **根本不存在**。

    `check=False` + `on_error: skip` 让它一格都没跑成也不报错。
    """
    assert importlib.util.find_spec("benchmarks.baselines.runner") is not None, \
        "benchmarks.baselines.runner 不存在 —— 接线指回了那个不存在的模块"
    assert importlib.util.find_spec("benchmarks.run_one") is None, \
        "benchmarks.run_one 竟然存在了 ⇒ 本文件的判据该重新核对了"


def test_每个格拼出的命令都带对的mode(tmp_path, capsys):
    br.run(str(_写(tmp_path, "bare")), validate_only=False, execute=True,
           dry_run=True, results_dir=str(tmp_path / "out"))
    印 = capsys.readouterr().out
    断言 = [l for l in 印.splitlines() if l.startswith("DRY-RUN:")]
    assert 断言, "dry_run 没有把命令印出来：%r" % 印
    assert "--mode bare" in 断言[0], 断言[0]
    assert "-m benchmarks.baselines.runner" in 断言[0], 断言[0]


def _写(tmp_path, task="bare"):
    p = tmp_path / "b.yaml"
    p.write_text(CONFIG.replace("- id: bare", "- id: %s" % task), encoding="utf-8")
    return p


def test_传了model也不许改连接(tmp_path, capsys, monkeypatch):
    """⚠⚠⚠ 防的是「跑起来了，但每一格都打到写死的 11434 上」。

    见文件头：`_make_llm` 原来把 `args.model` 写进分流条件，
    于是「换模型名」被翻译成「换协议 + 换地址 + 换 key」。

    ⚠⚠ 2026-10-07 **改写了这条判据的方向**。原文是
    「命令里绝不该出现 `--model`」—— 那在 runner 还没修时是对的，
    但它只给了禁令、没给理由，害我把 `task` 硬塞去当 `--mode`
    （把「评测集」和「检索条件」接在一起，既有配置全被拒）。
    ⇒ 现在守正确的不变量：**`--model` 可以传，但不许改连接**。

    这里验的是 skill 侧的命令形状；真正验「不改连接」的是下面那条
    `test_runner侧_只给model不劫持连接`（直接调 `_make_llm`）。
    """
    br.run(str(_写(tmp_path)), validate_only=False, execute=True,
           dry_run=True, results_dir=str(tmp_path / "out"))
    行 = [l for l in capsys.readouterr().out.splitlines() if l.startswith("DRY-RUN:")]
    assert 行, "没有印出命令"
    assert "--model m1" in 行[0], \
        "模型名必须进命令（它是矩阵的一轴）：" + 行[0]
    # ⚠ 另一条腿：连接参数一个字都不许由 skill 塞进去。
    #   塞了就等于「换模型名顺带换了地址」。
    assert "--base-url" not in 行[0], \
        "skill 不该自己指定 base_url —— 连接一律来自 app 真实配置：" + 行[0]
    assert "--api-key" not in 行[0], \
        "skill 不该自己指定 api_key —— 连接一律来自 app 真实配置：" + 行[0]


def test_runner侧_只给model不劫持连接(monkeypatch):
    """⚠⚠ 本文件**最要紧**的一条判据：直接打 `_make_llm`，用假配置。

    为什么必须真调而不只匹配源码：那个缺陷是**静默**的 ——
    命令照跑、退出码 0，只是每格都连到一个 refused 的端口。
    读源码能看出 `args.model` 在不在分流条件里，
    但只有真调一次才能证明「给了 model 之后 base_url 没变」。

    ⚠ 负控要选**系统真的能处于的状态**：
    只给 `--api-key`（不给 base_url）时 runner 会落到
    `base_url or "http://localhost:11434/v1"` ⇒ 那才是真劫持。
    把它一起钉住，否则将来有人把 `api_key` 从分流条件里拿掉、
    改成「base_url 和 api_key 必须同时给」，本文件会全绿而行为已变。
    """
    import argparse
    from benchmarks.baselines import runner

    记下的 = []
    假客户端 = type("假客户端", (), {"base_url": "https://example.invalid/v1",
                                     "model": "原模型", "api_key": "x"})()

    def 假_build():
        记下的.append("app 真实配置")
        return 假客户端, ""

    monkeypatch.setattr("app.backend.chat.build_llm_client", 假_build,
                        raising=False)

    def mk(**kw):
        a = argparse.Namespace(model=kw.get("model"),
                               base_url=kw.get("base_url"),
                               api_key=kw.get("api_key"))
        return runner._make_llm(a)

    # ① 只给 --model：走 app 真实配置，模型名被换掉
    c, reason = mk(model="MiniMax-M3")
    assert c is not None, "只给 --model 竟然造不出客户端：" + reason
    assert c is 假客户端, "只给 --model 却没走 app 真实配置（被劫持了）"
    assert c.model == "MiniMax-M3", \
        "--model 必须真的换掉模型名，否则结果表里的模型名是假的：" + repr(c.model)
    assert "11434" not in str(c.base_url), \
        "只给 --model 却把 base_url 指到了 11434：" + str(c.base_url)

    # ② 什么都不给：也走 app 真实配置 ⇒ 与 ① 行为一致
    c2, _ = mk()
    assert c2 is 假客户端, "什么都不给时也没走 app 真实配置"

    # ③ 负控：只给 --api-key ⇒ 落进硬编码分支 ⇒ 11434。
    #    这不是「期望的行为」，而是**必须被认出来**的劫持形态。
    c3, _ = mk(model="m", api_key="sk-x")
    assert c3 is not 假客户端, \
        "给了 --api-key 却没走自定义连接分支 ⇒ 负控失效，分流条件变了"
    assert "11434" in str(c3.base_url), \
        "负控变了：只给 --api-key 时 base_url=%r" % (c3.base_url,)


# ── ② 写出的路径 == 读取时找的路径（最要紧的一条）────────────────

def test_跑出来的文件收集器读得到(tmp_path, monkeypatch):
    """⚠⚠⚠ **本文件最要紧的一条**。

    旧契约是「写 `{model}__{task}.json`、读同名文件」，
    而真 runner 写的是 `{mode}-{model}.jsonl`
    ⇒ 两边永远对不上，**跑完了也读不到**，
    `collect_results` 会把每一格报成 `missing`。

    这里用假 runner **真的按 `--out` 写一个文件**，
    再断言 `collect_results` 找得到它
    —— 验的是「两个函数用同一个约定」，不是各自看起来对。
    """
    写了: list[str] = []

    def 假_run(cmd, **kw):
        写了.append(list(cmd))
        # 照 runner 的契约：把结果写到 --out 指的路径
        out = Path(cmd[cmd.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(json.dumps(r) for r in [
            {"qid": "a", "score": 1.0, "latency_ms": 100},
            {"qid": "b", "score": 0.0, "latency_ms": 300},
        ]), encoding="utf-8")

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()

    monkeypatch.setattr("subprocess.run", 假_run)
    目录 = tmp_path / "out"
    r = br.run(str(_写(tmp_path)), validate_only=False, execute=True,
               dry_run=False, results_dir=str(目录), timeout_s=60)

    assert 写了, "execute 一个进程都没起"
    # ⚠ 返回字典里的键是 `executed_runs` / `failed_cells`
    #   （内部变量叫 really_executed / n_failed，返回时换了名）。
    assert r.get("executed_runs") == 1, r.get("executed_runs")
    assert r.get("failed_cells") == 0, r.get("failed_cells")
    结果 = r.get("results") or []
    assert len(结果) == 1 and 结果[0]["status"] == "ok", \
        f"跑完了却读不到：{[x.get('status') for x in 结果]}"
    assert 结果[0]["metrics"]["accuracy"] == 0.5, 结果[0]["metrics"]


# ── ③ 没测到的指标不许填 0 ────────────────────────────────────────

def test_没判上分的题不许算成0分(tmp_path):
    """⚠⚠ 本仓反复付过学费的一条：`RunResult.score` 的注释写着
    「未评测的题必须是 None，**不能是 0.0**」，
    而 2026-10-01 实测 50 题 RAG 基线里 20 道 paper 题 judge 全挂、
    全部以 score=0.0 落盘，头条报「平均分 83.3%」。
    """
    rows = [{"score": 1.0, "latency_ms": 10},
            {"score": 0.0, "latency_ms": 20},
            {"score": None, "latency_ms": 30, "error": "judge_unavailable"}]
    m = br._aggregate(rows, ["accuracy", "latency_ms", "f1"])
    assert m["accuracy"] == 0.5, m
    assert m["f1"] is None, "runner 不产出的指标必须给 None（渲染成 `-`），不能给 0"
    assert m["evaluated_n"] == 2 and m["unevaluated_n"] == 1, \
        "「平均分」旁边必须能看见有几题根本没判上分：" + str(m)


def test_全部未评测时accuracy给None而不是0(tmp_path):
    """负控：50 题全挂 ⇒ accuracy=None（表格显示 `-`），
    绝不能是 0.0 —— 那会被读成「测过了，模型一分没得」。"""
    rows = [{"score": None, "error": "judge_unavailable"} for _ in range(50)]
    m = br._aggregate(rows, ["accuracy"])
    assert m["accuracy"] is None, m
    assert m["evaluated_n"] == 0 and m["unevaluated_n"] == 50, m


def test_表格里未测指标显示为横线():
    """`_fmt(None)` 必须给 `-`；给 `0` 就会被读成「测了，是 0」。"""
    assert br._fmt(None) == "-", br._fmt(None)


# ── ④ `modes`（检索条件）必须在校验层就被拒 ──────────────────────
#
# ⚠⚠ 2026-10-07 **这一节整个换过对象**。原来守的是 `tasks[].id`
#   只能取 bare/rag/tools —— 因为我第一版把 `task` 当 `--mode` 传。
#   那是**把两个不同的东西接在一起**：
#     · task = 评测集（questions.jsonl 的 type: paper/code/math）
#     · mode = 检索条件（裸模型 / 带检索 / 带工具）
#   「换个基准跑一遍」与「换个检索条件跑一遍」根本不是一回事。
# ⇒ 现在 `modes` 才是那个有 choices 约束的轴，判据跟着搬过来。
#   `tasks[].id` 回到「缺 id 才报错」—— 它的取值合法性由
#   runner 的 `--task` 负责（筛不中会**报错**而不是静默跑全部，
#   见 `test_筛不中task要报错而不是静默跑全部`）。

def test_非法mode在校验层就被拒掉():
    """⚠ mode 会直接当 `--mode` 传过去 ⇒ runner 只会甩一句
    `invalid choice`，用户看不出是自己的 mode 写错了。"""
    r = br.validate_config({"models": [{"id": "m", "provider": "openai"}],
                            "tasks": [{"id": "paper"}],
                            "metrics": ["accuracy"],
                            "modes": ["retrieval"]})
    assert not r["valid"], r
    assert any("modes" in e for e in r["errors"]), r["errors"]


@pytest.mark.parametrize("mode", ["bare", "rag", "tools"])
def test_三种检索条件都认(mode):
    r = br.validate_config({"models": [{"id": "m", "provider": "openai"}],
                            "tasks": [{"id": "paper"}],
                            "metrics": ["accuracy"],
                            "modes": [mode]})
    assert r["valid"], r


def test_不给modes时默认bare():
    """不给就该走 `bare`（裸模型）—— 不给等于「要裸的」，
    而不是「什么模式都不是」。"""
    cfg = {"models": [{"id": "m", "provider": "openai"}],
           "tasks": [{"id": "paper"}], "metrics": ["accuracy"]}
    assert br.validate_config(cfg)["valid"], br.validate_config(cfg)
    格 = br.expand_matrix(cfg)
    assert len(格) == 1 and 格[0]["mode"] == "bare", 格


def test_每格的三个轴都在(tmp_path, capsys):
    """⚠ 模型 × 评测集 × 检索条件是**三条独立的轴**。
    只按「模型 × 任务」两轴展开 ⇒ 「带检索 vs 不带检索」这项对照
    根本跑不出来，而那恰恰是本项目要测的东西。"""
    p = tmp_path / "b.yaml"
    p.write_text("""\
name: t
models:
  - id: m1
    provider: openai
tasks:
  - id: paper
  - id: code
metrics:
  - accuracy
modes:
  - bare
  - rag
""", encoding="utf-8")
    br.run(str(p), validate_only=False, execute=True,
           dry_run=True, results_dir=str(tmp_path / "out"))
    行 = [l for l in capsys.readouterr().out.splitlines()
          if l.startswith("DRY-RUN:")]
    assert len(行) == 4, "1 模型 × 2 评测集 × 2 检索条件 = 4 格，实得 %d" % len(行)
    格 = br.expand_matrix({"models": [{"id": "m1", "provider": "openai"}],
                          "tasks": [{"id": "paper"}, {"id": "code"}],
                          "metrics": ["accuracy"],
                          "modes": ["bare", "rag"]})
    组合 = {(c["model"], c["task"], c["mode"]) for c in 格}
    assert len(组合) == 4, 组合


# ── ⑤ runner 侧：--task 筛不中必须报错 ──────────────────────────

def test_筛不中task要报错而不是静默跑全部():
    """⚠⚠ 静默跑全部是最坏的一种错：用户以为「我只跑了 paper」，
    结果表上跑的是 50 题混着 paper/code/math ——
    **这种不一致在结果表上看不出来**，只有知道内情的人才发现得了。"""
    from benchmarks.baselines import runner
    题 = [{"qid": "a", "type": "paper"}, {"qid": "b", "type": "math"}]
    assert len(runner._筛题(题, "")) == 2, "不给 task 应跑全部"
    assert [q["qid"] for q in runner._筛题(题, "paper")] == ["a"]
    with pytest.raises(SystemExit) as ei:
        runner._筛题(题, "gsm8k")
    assert "paper" in str(ei.value), \
        "报错要说清有哪些可选 type：" + str(ei.value)


# ── ⑥ 负控：读不到不许渲染成 0 ────────────────────────────────────

def test_结果文件缺失记missing而不是0(tmp_path):
    r = br.collect_results(str(tmp_path), {
        "models": [{"id": "m1", "provider": "openai"}],
        "tasks": [{"id": "paper"}], "metrics": ["accuracy"]})
    assert len(r) == 1 and r[0]["status"] == "missing", r
    assert not r[0]["metrics"], \
        "文件缺失却给出了指标值 —— 那会被表格当成「测过，结果是 0」"


def test_坏JSONL记error并带行号(tmp_path):
    """⚠ 文件名必须带**三段**（task__model__mode）。

    约定是 `{task}__{model}__{mode}.jsonl` —— 少一段就找不到文件，
    而「找不到」会被记成 `missing`：**一个坏文件被说成「压根没跑」**。
    """
    目录 = tmp_path
    (目录 / "paper__m1__bare.jsonl").write_text(
        '{"score": 1.0}\n这不是 JSON\n', encoding="utf-8")
    r = br.collect_results(str(目录), {
        "models": [{"id": "m1", "provider": "openai"}],
        "tasks": [{"id": "paper"}], "metrics": ["accuracy"]})
    assert r[0]["status"] == "error", r
    assert "第 2 行" in str(r[0].get("error")), r


def test_同名不同mode的两格不许互相顶掉(tmp_path):
    """⚠ 同一模型同一评测集在 `bare`/`rag` 下是两个**不同的格**。

    命名少一段 mode ⇒ 两次跑写进同一个文件 ⇒ 后一次覆盖前一次 ⇒
    表格上「带检索」那一列显示的是裸模型的成绩，
    **而这正是本项目唯一要证明的东西**。
    """
    目录 = tmp_path
    cfg = {"models": [{"id": "m1", "provider": "openai"}],
           "tasks": [{"id": "paper"}], "metrics": ["accuracy"],
           "modes": ["bare", "rag"]}
    (目录 / "paper__m1__bare.jsonl").write_text(
        '{"score": 1.0}\n{"score": 1.0}\n', encoding="utf-8")
    (目录 / "paper__m1__rag.jsonl").write_text(
        '{"score": 0.0}\n{"score": 0.0}\n', encoding="utf-8")
    r = br.collect_results(str(目录), cfg)
    assert len(r) == 2, r
    分 = {x["mode"]: x["metrics"]["accuracy"] for x in r}
    assert 分 == {"bare": 1.0, "rag": 0.0}, 分


def test_execute真落盘的路径就是收集器stat的路径(tmp_path, monkeypatch):
    """⚠⚠⚠ 与 `test_跑出来的文件收集器读得到` 配套，但**只看路径**。

    为什么要分两条：那条走完整 `run()`，验的是「跑完了读得到」。
    这一条把「写」与「读」各自的**路径字符串**抓出来比 ——
    若将来有人给 `run()` 的落盘多套一层目录（`results_dir/子目录/`）
    而 `collect_results` 仍按 `results_dir` 找，
    前一条会因为 `results` 为空而红，方向是对的；
    但若两边**同时**改成同一个新约定，判据又得重写一遍。
    ⇒ 这一条钉的是「同一个目录 + 同一个三段命名」这个不变量本身。
    """
    落盘: list[str] = []

    def 假_run(cmd, **kw):
        落盘.append(cmd[cmd.index("--out") + 1])
        out = Path(落盘[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text('{"score": 1.0}\n', encoding="utf-8")

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()

    monkeypatch.setattr("subprocess.run", 假_run)
    目录 = tmp_path / "out"
    br.run(str(_写(tmp_path, "paper")), validate_only=False, execute=True,
           dry_run=False, results_dir=str(目录), timeout_s=60)
    assert 落盘, "没落盘"
    assert Path(落盘[0]).parent == 目录, \
        "落盘目录不是 results_dir 本身：%s" % 落盘[0]
    assert Path(落盘[0]).name == "paper__m1__bare.jsonl", 落盘[0]
    r = br.collect_results(str(目录), {
        "models": [{"id": "m1", "provider": "openai"}],
        "tasks": [{"id": "paper"}], "metrics": ["accuracy"]})
    assert r[0]["status"] == "ok", \
        "落盘 %s 但收集器没读到 ⇒ 写与读用了不同路径" % 落盘[0]
