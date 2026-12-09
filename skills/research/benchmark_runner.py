r"""benchmark_runner skill — benchmark 配置解析 / 校验 / 矩阵展开 / 结果收集。

依赖 pyyaml（pip install pyyaml）。

定义并解析 benchmark 配置 YAML（模型 × 任务 × 指标），
在跑分前完成结构化校验，并展开成待执行的 model×task 矩阵。
支持从结果目录收集运行结果并与 baseline 对比。

v1.1.0: 添加结果收集与 baseline 对比功能。
"""
from __future__ import annotations

import json as _json
from pathlib import Path
from typing import Any, Dict, List

import yaml

SKILL_NAME = "benchmark_runner"
SKILL_VERSION = "1.1.0"

VALID_PROVIDERS = {"openai", "anthropic", "local", "hf"}
VALID_METRICS = {"accuracy", "f1", "exact_match", "rouge_l", "latency_ms", "cost_usd"}

#: 检索条件 —— `benchmarks.baselines.runner --mode` 的 choices。
#: ⚠⚠ 这是**自变量**（裸模型 / 带检索 / 带工具），与 `tasks`（评测集，
#:   如 questions.jsonl 的 type: paper/code/math）是**两个不同的轴**。
#:
#: ⚠ 2026-10-07 我第一版把 `task` 直接当 `--mode` 传过去，
#:   **那是把两个不同的东西接在了一起**：
#:   既有的 `tasks: [gsm8k, mmlu]` 会被自己的校验层拒掉，
#:   而且「换个基准跑一遍」与「换个检索条件跑一遍」根本不是一回事。
#:   ⇒ 现在 task 走 `--task`，mode 走 `--mode`，各归各位。
VALID_MODES = {"bare", "rag", "tools"}
DEFAULT_MODE = "bare"

# 字符串里表示「假」的那些写法。⚠ 见 `_as_bool` 的注释：这不只是洁癖，
# 界面上每一个参数输入框交出来的都是**字符串**。
_FALSEY = {"", "0", "false", "no", "off", "none", "null"}


def _as_bool(value: Any) -> bool:
    """把「界面/参数里过来的字符串」正确解析成布尔。

    为什么必须做：Python 里 `bool("false") is True` ——
    **非空字符串都是真**。而这三个开关的默认来源是
    `repro_bench.yaml` 的模板参数，用户在界面上把它们改成 `false`，
    引擎的 `_resolve` 整串分支**保留原类型**，
    于是 `run(validate_only="false")` 里的 `not validate_only` 是 `False`
    ⇒ 与 `validate_only=True` 行为**完全相同**。

    实测（`.cache/probe/mvs_probe_bench_nothing.py` 四形态对照）：
    `"true"` 与 `"false"` 两串的 matrix/results/total_runs **逐项相同**。
    而模板参数描述写着「要真跑矩阵必须显式改成 false」——
    那是一句**兑现不了的承诺**。

    已经在项目里踩过一次的同族：`dry_run` 那条链上，
    参数描述写「false 就真跑」，实测改成字符串 "false" 行为不变。
    守卫是 skill 侧**接受任何来源**（HTTP API / 界面 / CLI / 工作流），
    不能指望每个调用方都记得先 `bool()` 一次。
    """
    if isinstance(value, str):
        return value.strip().lower() not in _FALSEY
    return bool(value)


def load_config(path: str) -> Dict[str, Any]:
    """读 YAML 配置；语法错误直接抛 yaml.YAMLError（含行号）。"""
    # ⚠ 2026-10-03 实测（repro_bench 真跑）：`Path("")` 是 `Path(".")`，
    #   而 `.exists()` 对当前目录为真 ⇒ 原来那句 `if not p.exists()`
    #   **直接被绕过**，于是去 read_text 一个目录，报
    #   `IsADirectoryError: [Errno 21] Is a directory: '.'`。
    #   用户看到的是一句完全无从判断的错（是我没填？还是程序坏了？）。
    # 而 `repro_bench.yaml` 的 bench_config **默认就是空字符串**，
    # 模板注释写着「为空则跳过 benchmark 步」—— 承诺了跳过，给的是费解的错。
    #
    # 「没传」和「传了但文件不存在」是两种用户动作（去填参数 / 去查文件），
    # 所以文案必须能分开，不能共用一句。
    if not str(path).strip():
        raise ValueError("未提供配置路径：config 为空。配置留空时应跳过该步")
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"配置不存在: {p}")
    if p.is_dir():
        raise ValueError(f"配置路径是目录不是文件: {p}")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("配置顶层必须是 mapping（name/models/tasks/metrics）")
    return cfg


def validate_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """返回 {valid, errors, warnings}；errors 非空时禁止启动跑分。"""
    errors: List[str] = []
    warnings: List[str] = []

    models = cfg.get("models") or []
    tasks = cfg.get("tasks") or []
    metrics = cfg.get("metrics") or []

    # 检查必填字段
    for key, value in [("models", models), ("tasks", tasks), ("metrics", metrics)]:
        if not value:
            errors.append(f"缺少 {key}")
        elif not isinstance(value, list):
            # 2026-10-01 实测 `models: 123` 会让下面的 for 循环抛
            # 'int' object is not iterable。校验器在校验形状，
            # 却因为形状不对而崩 —— 自相矛盾。
            errors.append(f"{key} 必须是列表，当前是 {type(value).__name__}: {value!r}")

    # 检查 metrics 的**形状**。
    #
    # 2026-10-01 实测：metrics 写成 [{name: bleu, higher_is_better: true}]
    # 这种带参数的常见写法时，上面那行 `m not in VALID_METRICS` 会抛
    # `TypeError: unhashable type: 'dict'` —— 校验器自己崩在待校验对象上。
    # validator 的职责就是对坏输入**返回**错误，抛异常等于它自己坏了，
    # 调用方（run / CLI / 工作流步骤）拿不到那条本该给出的可读报错。
    bad_shaped = [m for m in metrics if not isinstance(m, str)]
    if bad_shaped:
        errors.append(
            "metrics 必须是字符串列表，可选 %s；"
            "带 higher_is_better 等参数的写法暂不支持，"
            "当前收到 %r" % (sorted(VALID_METRICS), bad_shaped[0]))
        metrics_ok = [m for m in metrics if isinstance(m, str)]
    else:
        metrics_ok = list(metrics)

    unknown_metrics = [m for m in metrics_ok if m not in VALID_METRICS]
    if unknown_metrics:
        errors.append(f"未知 metrics {unknown_metrics}，可选 {sorted(VALID_METRICS)}")

    # ⚠ 2026-10-07：校验 `modes`（检索条件）的取值。
    #   不给就默认 ["bare"]，与 runner 的 `--mode` 必填对应。
    modes = cfg.get("modes") or [DEFAULT_MODE]
    if not isinstance(modes, list):
        errors.append("modes 必须是列表，当前是 %s" % type(modes).__name__)
        modes = [DEFAULT_MODE]
    bad_modes = [x for x in modes if x not in VALID_MODES]
    if bad_modes:
        errors.append(
            "modes 只能是 %s（**检索条件**：裸模型 / 带检索 / 带工具，"
            "也就是 runner 的 --mode）；收到 %r" % (sorted(VALID_MODES), bad_modes))

    # 检查 models 结构
    seen_ids: set[str] = set()
    for m in models:
        if not isinstance(m, dict) or not m.get("id"):
            errors.append(f"model 缺 id 字段: {m!r}")
            continue
        m_id = m["id"]
        if m_id in seen_ids:
            errors.append(f"model id 重复: {m_id}")
        seen_ids.add(m_id)
        if m.get("provider") not in VALID_PROVIDERS:
            errors.append(f"{m_id}: provider 必须是 {sorted(VALID_PROVIDERS)}")

    # 检查 tasks 结构
    for i, t in enumerate(tasks):
        if not isinstance(t, dict) or not t.get("id"):
            errors.append(f"tasks[{i}] 缺 id 字段")

    # 检查 baseline
    baseline = cfg.get("baseline")
    if baseline and baseline not in seen_ids:
        errors.append(f"baseline={baseline!r} 不在 models 列表中")

    if baseline and not any(t.get("split") for t in tasks if isinstance(t, dict)):
        warnings.append("没有任何 task 指定 split，默认按 test 处理")

    return {"valid": not errors, "errors": errors, "warnings": warnings}


def expand_matrix(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """展开 model × task 笛卡尔积，每格带上 metrics 列表。"""
    metrics = list(cfg.get("metrics") or [])
    matrix: List[Dict[str, Any]] = []

    for m in cfg.get("models") or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        for t in cfg.get("tasks") or []:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            for mode in (cfg.get("modes") or [DEFAULT_MODE]):
                matrix.append({
                    "model": m["id"],
                    "task": t["id"],
                    "mode": mode,
                    "metrics": metrics,
                    "params": m.get("params", {}),
                    "dataset": t.get("dataset"),
                    "split": t.get("split", "test"),
                })

    return matrix


# ── 结果收集与 baseline 对比 ─────────────────────────────────────────────────


def _fmt(value: Any) -> str:
    """格式化单个指标值用于 markdown 表格。"""
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _fmt_delta(cur: Any, ref: Any) -> str:
    """相对 baseline 的差值；缺值时输出 '-'。"""
    if not isinstance(cur, (int, float)) or not isinstance(ref, (int, float)):
        return "-"
    diff = cur - ref
    if diff == 0:
        return "0"
    return f"{diff:+.4g} {'+' if diff > 0 else '-'}"


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """读 runner 写的逐题结果（每行一条 JSON）。

    ⚠ 契约变更（2026-10-07）：结果文件从
    **`{model}__{task}.json`（一个含 metrics 字典的对象）**
    变成 **`{task}__{model}.jsonl`（逐题一行）**，
    因为真正在跑的那个 runner 写的就是后者。
    ⚠ 改之前两边**完全不相交** —— 旧格式永远读不到新产物，
      新格式也永远不被旧读取器认。
    """
    rows: List[Dict[str, Any]] = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(_json.loads(line))
        except _json.JSONDecodeError as e:
            raise ValueError("第 %d 行不是 JSON：%s" % (i, e)) from e
    return rows


def _aggregate(rows: List[Dict[str, Any]], wanted: List[str]) -> Dict[str, Any]:
    """逐题结果 → 配置里要的那几个指标。

    ⚠⚠ **没测到的指标一律 `None`，绝不填 0**（渲染成 `-`）。
    这是本仓反复付过学费的一条：`RunResult.score` 的注释写着
    「未评测的题必须是 None，**不能是 0.0**」，
    而 2026-10-01 实测 50 题 RAG 基线里 20 道 paper 题 judge 全挂、
    全部以 score=0.0 落盘，头条报「平均分 83.3%」。
    ⇒ 所以这里额外给出 `evaluated_n` / `unevaluated_n` 两列：
      「平均分 0.83」旁边必须能看见「20 题没判上分」。
    """
    out: Dict[str, Any] = {}
    scores = [r.get("score") for r in rows if r.get("score") is not None]
    lats = [r.get("latency_ms") for r in rows
            if isinstance(r.get("latency_ms"), (int, float))]
    for m in wanted:
        if m == "accuracy":
            out[m] = (sum(scores) / len(scores)) if scores else None
        elif m == "latency_ms":
            out[m] = (sum(lats) / len(lats)) if lats else None
        else:
            # ⚠ f1 / exact_match / rouge_l / cost_usd 这个 runner **不产出**。
            #   给 0 等于宣称「测过、结果是 0」—— 那正是本条要治的谎。
            out[m] = None
    out["evaluated_n"] = len(scores)
    out["unevaluated_n"] = len(rows) - len(scores)
    return out


def collect_results(results_dir: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按矩阵扫结果目录；文件缺失记 missing，解析失败记 error。

    结果文件约定（2026-10-07 起）：**`{task}__{model}__{mode}.jsonl`**，逐题一行。

    ⚠⚠ 三段而不是两段。`mode` 那一段不是冗余：同一模型、同一评测集
      在 `bare`/`rag` 下是**两个不同的格**，而「带检索比裸模型好多少」
      正是本项目唯一要证明的东西。少一段 ⇒ 两次跑写进同一文件 ⇒
      后一次覆盖前一次 ⇒ 表上「带检索」那列显示的是裸模型的成绩。
    """
    out: List[Dict[str, Any]] = []
    root = Path(results_dir).expanduser()
    matrix = expand_matrix(cfg)

    wanted = [m for m in (cfg.get("metrics") or []) if isinstance(m, str)]

    for cell in matrix:
        f = root / ("%s__%s__%s.jsonl"
                     % (cell["task"], cell["model"],
                        cell.get("mode", DEFAULT_MODE)))
        if not f.exists():
            out.append({**cell, "metrics": {}, "status": "missing"})
            continue
        try:
            rows = _read_jsonl(f)
        except (OSError, ValueError) as e:
            out.append({**cell, "metrics": {}, "status": "error", "error": str(e)})
            continue
        out.append({**cell, "rows": len(rows),
                    "metrics": _aggregate(rows, wanted), "status": "ok"})

    return out


def _fmt_cell_failures(results: List[Dict[str, Any]]) -> List[str]:
    """把 results 里 status != "ok" 的格子汇总成一句能排查的话。

    必须同时说清三件事：坏了多少格（几分之几）、**哪几格**（model/task）、
    **真实原因**（JSON 坏了就把 json 的原话带出来：
    "Expecting property name enclosed in double quotes"；
    文件不存在要说清是 missing 而不是笼统一句"结果不全"）。
    """
    by_status: Dict[str, List[str]] = {}
    reasons: Dict[str, str] = {}      # status -> 该类第一格的原始原因
    for r in results:
        status = str(r.get("status") or "unknown")
        if status == "ok":
            continue
        by_status.setdefault(status, []).append(
            "%s/%s" % (r.get("model"), r.get("task")))
        reason = str(r.get("error") or "").strip()
        if reason and status not in reasons:
            reasons[status] = reason
    total = sum(len(cells) for cells in by_status.values())
    if not total:
        return []
    parts = []
    for status, cells in by_status.items():
        shown = "、".join(cells[:3])
        if len(cells) > 3:
            shown += "、…（另 %d 格）" % (len(cells) - 3)
        seg = "%d 格 %s（%s）" % (len(cells), status, shown)
        if reasons.get(status):
            seg += "：" + reasons[status]
        parts.append(seg)
    return ["%d/%d 格结果不可用：%s" % (total, len(results), "；".join(parts))]


def to_markdown(results: List[Dict[str, Any]], baseline: str | None = None) -> str:
    """把收集结果渲染成 markdown 表；有 baseline 时追加 delta 列。"""
    if not results:
        return "| model | task |\n|---|---|\n"

    # 收集所有指标
    metrics: set[str] = set()
    for r in results:
        if r.get("metrics"):
            metrics.update(r["metrics"].keys())
    metrics = sorted(metrics)

    header = ["model", "task", *metrics]
    if baseline:
        header += [f"delta_{m}" for m in metrics]

    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join(["---"] * len(header)) + "|",
    ]

    # baseline 基准值（按 task 分组）
    baseline_values: Dict[tuple[str, str], Dict[str, Any]] = {}
    if baseline:
        for r in results:
            if r["model"] == baseline:
                baseline_values[(r["task"], baseline)] = r.get("metrics", {})

    # 按 task + model 排序
    for r in sorted(results, key=lambda x: (x["task"], x["model"])):
        row = [r["model"], r["task"]]
        row += [_fmt(r.get("metrics", {}).get(m)) for m in metrics]

        if baseline:
            base = baseline_values.get((r["task"], baseline), {})
            for m in metrics:
                cur = r.get("metrics", {}).get(m)
                ref = base.get(m)
                row.append(_fmt_delta(cur, ref))

        lines.append("| " + " | ".join(row) + " |")

    return "\n".join(lines) + "\n"


def run(
    config: str,
    validate_only: bool = True,
    execute: bool = False,
    dry_run: bool = True,
    results_dir: str = "runs",
    summary: str | None = None,
    timeout_s: int = 600,
) -> Dict[str, Any]:
    """Benchmark 配置解析、校验、执行、收集与汇总。

    Args:
        config: benchmark 配置 YAML 路径
        validate_only: True 时只校验，不执行也不收集。**字符串也认**
            （界面上填的 "false" 必须当成假，见 `_as_bool`）
        execute: True 时才真正执行（默认 False）。字符串也认
        dry_run: execute=True 时只打印命令不落盘。字符串也认
        results_dir: 结果目录，约定 `{task}__{model}__{mode}.jsonl`（逐题一行）
        summary: 把 markdown 汇总表写到该路径
        timeout_s: 单格执行秒数上限

    Returns:
        配置有效时：{valid, config_path, name, baseline, errors, warnings,
        failed_cells, matrix, total_runs, results, markdown}。
        errors 汇总两类来源：validate_config 的校验错误（此时 valid=False，
        直接返回）**和**结果收集里 status != "ok" 的格子（failed_cells > 0）。
        后者不置 valid=False：部分格子成了就是 partial，整表仍可用。
    """
    # 三个开关先归一化再往下走 —— 界面上每一个参数都是**字符串**，
    # 而 `bool("false") is True`（见 `_as_bool`）。放在函数体第一行，
    # 后面的每一处判断都不用再各自记得判一次。
    validate_only = _as_bool(validate_only)
    execute = _as_bool(execute)
    dry_run = _as_bool(dry_run)

    # 用户给的配置：读不出来也要**返回**可读错误，不能抛穿。
    # 抛出去的话，CLI 是一段栈，工作流步骤是 on_error=skip 之后
    # 「这一步什么都没跑」—— 用户拿不到「你的配置文件有问题」这句话。
    try:
        cfg = load_config(config)
    except FileNotFoundError as e:
        return {"valid": False, "errors": [str(e)], "warnings": []}
    except Exception as e:
        return {"valid": False,
                "errors": [f"配置读取失败：{type(e).__name__}: {e}"],
                "warnings": []}

    # validate_config 也不该在坏输入上崩。它是校验器，
    # 对任何输入都该给出一条「哪里不对」而不是自己挂掉。
    try:
        validation = validate_config(cfg)
    except Exception as e:
        return {"valid": False,
                "errors": [f"配置校验器内部出错（配置结构可能异常）："
                           f"{type(e).__name__}: {e}"],
                "warnings": []}
    if not validation["valid"]:
        return {
            "valid": False,
            "errors": validation["errors"],
            "warnings": validation["warnings"],
        }

    matrix = expand_matrix(cfg)
    baseline = cfg.get("baseline")

    # ⚠⚠⚠ 2026-10-07 修一个「绿着跑完了、实际一格都没跑成」的缺陷。
    #
    # 原来这里是：
    #
    #     cmd = ["python", "-m", "benchmarks.run_one", ...]
    #     subprocess.run(cmd, timeout=timeout_s, check=False,
    #                    capture_output=True)
    #
    # 三条叠在一起，每条都单独致命：
    #
    # ① `"python"` 是**裸名**。本机 PATH 里没有 `python`（只有 `python3`
    #    与 `.venv/bin/python`）⇒ `Popen` 直接抛 `FileNotFoundError`，
    #    **异常逃出 `run()`**。
    # ② `benchmarks.run_one` **这个模块不存在** ——
    #    `benchmarks/` 顶层只有 `__init__.py` 与 `gate.py`（实测）。
    # ③ `check=False` + `capture_output=True` ⇒ 失败既不抛、输出也丢掉。
    #
    # ⇒ 于是有两种**都是静默**的失败，而且**哪一种取决于机器**：
    #
    #   有 `python` 的机器  → ②③ 生效 ⇒ 完全吞掉 ⇒ 返回 errors=[] ⇒ 引擎判 **ok**
    #   没有 `python` 的机器 → ① 生效 ⇒ 抛异常 ⇒ 工作流 `on_error: skip`
    #                         ⇒ 步骤被**静默跳过**
    #
    # ⚠ 这与 2026-10-04 修的「`validate_only=True` 一格没跑却判 ok」是**同族
    #   但不同形态**：那条守卫管的是 validate 形状，**`execute=True` 这条
    #   路一直没有守卫**。
    #
    # ⇒ 三处都修：解释器用 `sys.executable`；失败**记进 errors**
    #   （`errors` 落在引擎的 `_ERROR_KEYS` 里 ⇒ 步骤判 partial/失败）；
    #   起进程阶段的异常也捕获，不让它逃出去。
    #
    # ⚠⚠ **还要说清一件更根本的事**：`benchmarks/run_one.py` **至今不存在**，
    #   所以「执行矩阵」这条能力**本身还没接上**。修好上面三条只能让它
    #   **诚实地报「模块不存在」**，不能让它跑起来 ——
    #   真能跑真模型的入口是 `benchmarks.baselines.runner`（实测：
    #   `harness/runner.py` 硬编码 `localhost:11434` + `qwen3:8b`，
    #   本机无 ollama，那条走不通）。
    #   ⇒ 接线是另一笔；这里只保证**不再假装跑了**。
    #
    # ⚠⚠⚠ 2026-10-07 补一个**我自己上一笔引入**的缺陷：这一行原来缺。
    #
    # `n_failed` 原先只在上面那个 `if execute:` 块**末尾**赋值，
    # 而它在 `if n_failed and ...` / `if n_failed:` 两处被**无条件**引用。
    # ⇒ `execute=False` 时就是一个**没绑定的局部变量** ⇒ `UnboundLocalError`。
    #
    # ⚠ 而 `execute=False` 正是 `workflows/templates/repro_bench.yaml` 里
    #   `bench_execute` 的**默认值** ⇒ 模板跑默认配置就会炸，
    #   炸出去又被 `on_error: skip` 接住 ⇒ 步骤被**静默跳过**。
    #
    # ⚠⚠ **为什么我上一笔的 6 条判据没抓到**：那 6 条**全部**打在
    #   `execute=True` 那一支上 —— 也就是我**改过**的那一半。
    #   改的那半被守住，没改的那半（新引入的悬空变量）没人跑。
    #   ⇒ 这正是「判据的作用域选错」：**守卫只覆盖被修改的行，
    #   不覆盖修改的副作用**。副作用落在没改的代码路径上。
    #   ⇒ 已补判据：默认参数、`validate_only=False`、`execute=False`
    #   三种组合都必须**正常返回**，不许抛。
    n_failed = 0
    exec_errors: List[str] = []
    if execute:
        import subprocess
        import sys as _sys
        from pathlib import Path as _Path
        out_dir = _Path(results_dir).expanduser()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:                  # noqa: BLE001
            exec_errors.append("结果目录建不出来：%s: %s" % (type(e).__name__, e))
        for cell in matrix:
            out_path = out_dir / ("%s__%s__%s.jsonl"
                                  % (cell["task"], cell["model"],
                                     cell.get("mode", DEFAULT_MODE)))
            cmd = [
                _sys.executable, "-m", "benchmarks.baselines.runner",
                # ⚠ `--model` 现在**只改模型名、不改连接**：
                #   runner 那边 `_make_llm` 原来写成
                #   `if args.base_url or args.model:` ⇒ 只给 --model 也会
                #   掉进写死的 localhost:11434（2026-10-07 已修）。
                "--model", cell["model"],
                "--task", cell["task"],
                "--mode", cell.get("mode", DEFAULT_MODE),
                "--out", str(out_path),
            ]
            # ⚠⚠⚠ **绝对不要传 `--model`**（2026-10-07 实测）。
            #
            # `benchmarks/baselines/runner.py::_make_llm` 的分流是：
            #     if args.base_url or args.model:  →  LLMClient(
            #             base_url=args.base_url or "http://localhost:11434/v1",
            #             api_key=args.api_key or "ollama", ...)
            #     else:                            →  build_llm_client()（读 app 真实配置）
            #
            # ⇒ 只要**给了 --model**，哪怕一个都没给 base_url，
            #   也会掉进第一个分支，打到写死的 localhost:11434 + api_key="ollama"。
            #   本机实测 11434 是 connection refused ⇒ 每一格都会失败。
            #   而真正能跑的 MiniMax-M3 在远端 —— 那正是**不给** `--model`
            #   才会用上的那条路（`build_llm_client()`）。
            #
            # ⇒ 模型名只用来**命名结果文件**（`{task}__{model}.jsonl`），
            #   让表格按 model 分列；它不参与连接参数。
            #
            #   这与那个 runner 自己的 docstring 一致：
            #   「不给就用 app 的真实配置（推荐，评测和线上才可比）」。
            if dry_run:
                print("DRY-RUN:", " ".join(cmd))
                continue
            tag = "%s×%s" % (cell["model"], cell["task"])
            try:
                proc = subprocess.run(cmd, timeout=timeout_s, check=False,
                                      capture_output=True, text=True)
            except Exception as e:                    # noqa: BLE001
                # 起不了进程（解释器不存在/超时/权限）—— 也必须说出来，
                # 不能让它逃出去再被 `on_error: skip` 静默吃掉。
                exec_errors.append("%s 起不了进程：%s: %s"
                                   % (tag, type(e).__name__, e))
                continue
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip().splitlines()
                exec_errors.append(
                    "%s 退出码 %d：%s"
                    % (tag, proc.returncode, tail[-1][:200] if tail else "无输出"))
        # ⚠ 汇总行**不要**塞进 `exec_errors` ——
        #   那个列表会被 `len(exec_errors)` 当成「失败格数」用来算
        #   really_executed，混进一条汇总会让 4 - 5 = -1（实测踩过）。
        #   汇总在返回时拼，列表里只放**一格一条**。
        n_failed = len(exec_errors)

    # 收集结果也听 validate_only。
    #
    # 原来只有 matrix 听了（`matrix if not validate_only else []`），
    # results 照收不误，于是 2026-10-01 补上 cell_errors 汇总之后，
    # **纯配置校验**的步骤（yaml 里 validate_only 默认 true）只要
    # runs/ 不完整就开始报「4/4 格结果不可用」。
    #
    # 为什么不反过来做成「无条件报告」：docstring 与 yaml 都写着
    # 「只校验，不执行也不收集」，调用方是明确选了不看结果的；
    # 把它没要的东西报成 ⚠️ 不是更诚实，是没读懂调用方的意图。
    # 想看结果完整性就把 validate_only 设成 false。
    results = [] if validate_only else collect_results(results_dir, cfg)
    markdown = to_markdown(results, baseline)

    if summary:
        Path(summary).expanduser().parent.mkdir(parents=True, exist_ok=True)
        Path(summary).expanduser().write_text(markdown, encoding="utf-8")

    # 失败汇总要抬到**顶层**，否则引擎看不见。
    #
    # workflows/engine.py 的 _ERROR_KEYS 只看返回值顶层的
    # error / errors / write_error / warning / warnings，
    # 嵌在 results[i]["error"] 里的失败一律看不见；而 _has_substantive_output
    # 却看得见 results 里的非空 dict 和 markdown 字符串 → 判 ok。
    # 实测 2026-10-01：4 个结果文件全是坏 JSON，run() 返回
    # valid=true / errors=[] / total_runs=4，markdown 照常渲染成一张
    # 数值全是 "-" 的表 —— 看着最像"跑完了"。而"结果目录里一个文件都没有"
    # （status=missing）返回的顶层结构跟它一模一样，errors 也是 []，
    # 两种完全不同的失败在引擎眼里毫无区别。
    #
    # 这里只往 errors 放不放 error：error 语义是"这次没干成"，
    # 部分格子成了就不该用它（跟 skills/research/citation_network.py 的
    # failed_count/errors 汇总同一个模式）。errors 落在 _ERROR_KEYS 里 →
    # 步骤判 partial（前端 ⚠️），markdown 仍可给下游看。
    # 收集结果也听 validate_only。
    #
    # 原来只有 matrix 听了（`matrix if not validate_only else []`），
    # results 照收不误，于是 2026-10-01 补上 cell_errors 汇总之后，
    # **纯配置校验**的步骤（yaml 里 validate_only 默认 true）只要
    # runs/ 不完整就开始报「4/4 格结果不可用」。
    #
    # 为什么不反过来做成「无条件报告」：docstring 与 yaml 都写着
    # 「只校验，不执行也不收集」，调用方是明确选了不看结果的；
    # 把它没要的东西报成 ⚠️ 不是更诚实，是没读懂调用方的意图。
    # 想看结果完整性就把 validate_only 设成 false。
    cell_errors = _fmt_cell_failures(results)

    # ── 「一格没跑」必须自己说出来（2026-10-04 实测修）─────────────
    #
    # `validate_only=True` 的返回形状是本项目治过好几次的那一族
    # ——**状态是绿的、结果像跑过的、实际一格都没碰**：
    #
    #     {"valid": True, "total_runs": 2, "matrix": [], "results": [],
    #      "markdown": "| model | task |…|\n|---|---|…|\n", "errors": []}
    #
    # 引擎的 `_classify_result` 无错误信号（errors/warnings 都空）
    # 而 `markdown` 是非空字符串 ⇒ 判 **ok** ⇒ 步骤行画 `[OK] bench`。
    # 而 `total_runs=2` 恰恰是最像「跑过了」的字段。
    #
    # 实测（`.cache/probe/mvs_probe_bench_nothing.py`，四形态对照）：
    #     validate_only=True  → ok       matrix=0 results=0 total_runs=2  ← 假绿灯
    #     validate_only=False → partial  matrix=2 results=2（这条本来就对）
    #
    # ⚠ 触发条件是「**返回的 matrix 为空**」，不是「validate_only 为真」。
    #   局部 `matrix` 是完整矩阵（`expand_matrix(cfg)`），
    #   `validate_only` 只在**返回时**把它换成 `[]` ——
    #   所以这里必须按「返回形状」判，否则条件恒假、这条等于没写。
    #   而「返回 matrix 为空」这个判据天然把 `vo=False 且结果完好`
    #   那条正常路径排除在外（它至少收集了真实结果文件），
    #   `test_结果完好时validate_only两种都判ok` 的 vo=False 那半因此不动。
    #
    # ⚠ 措辞是**陈述事实**不是报错 —— 「仅校验」是调用方明确选的合法模式。
    #   放 `warnings` 是因为它落在引擎的 `_ERROR_KEYS` 里 ⇒ 判 **partial**
    #   （产出还在，markdown 仍给下游看）⇒ 前端画 ⚠️ 而不是 ✅，
    #   run 由统一的 had_partial 落到 partial。
    #   判 **failed** 才是错的：那会把用户的主动选择渲染成故障。
    # ⚠ 刻意**不含**「格结果不可用」六个字 —— `validate_only=True` 时
    #   不该因为 runs/ 没跑过而报结果完整性问题，那条由
    #   `test_validate_only为真时不报结果问题` 单独守着，不许被这条顶掉。
    warnings = list(validation["warnings"])
    if validate_only:
        warnings.append(
            "本次仅校验配置，未运行任何格子（配置声明了 %d 格要跑，实际执行 0 格）"
            % len(matrix)
        )

    # 「真跑过几个格子」单独给一个字段，别让调用方去猜：
    # `execute=True` 且 `dry_run=False` 才真的起进程，只 print 干跑不算。
    #
    # ⚠⚠ 2026-10-07 修：原来这一行是
    #     really_executed = len(matrix) if (execute and not dry_run) else 0
    # 一个**叫「真的执行了」的字段，却完全不看有没有成功** ——
    # 只要两个开关是开的，就直接填矩阵长度。
    # ⇒ 于是在「每一格子进程都失败」的情况下，它仍然报「跑满了 N 格」。
    # 实测（`sys.executable` 修好、`benchmarks.run_one` 不存在时）：
    # 4 格全部退出码非零，而 really_executed 报 4。
    # ⇒ 现在数**真的成功**的格数：起进程失败或退出码非零都不算。
    #   失败明细在 `exec_errors` 里，那些会进 `errors` ⇒ 引擎判 partial。
    if execute and not dry_run:
        really_executed = len(matrix) - n_failed
    else:
        really_executed = 0
    if n_failed and really_executed < len(matrix):
        warnings.append(
            "声称要跑 %d 格，实际成功 %d 格（失败明细见 errors）"
            % (len(matrix), really_executed)
        )

    # 汇总在返回时拼（⚠ 不在 exec_errors 里，见上面那条注释）
    exec_report: List[str] = []
    if n_failed:
        exec_report.append(
            "执行矩阵 %d/%d 格失败（⚠ benchmarks/run_one.py 目前不存在，"
            "能跑真模型的入口是 benchmarks.baselines.runner）："
            % (n_failed, len(matrix)))
        exec_report.extend(exec_errors)

    return {
        "valid": True,
        "config_path": str(Path(config).expanduser().resolve()),
        "name": cfg.get("name", "unnamed"),
        "baseline": baseline,
        "errors": list(validation["errors"]) + cell_errors + exec_report,
        "warnings": warnings,
        "failed_cells": len(results) - sum(1 for r in results if r.get("status") == "ok"),
        "matrix": matrix if not validate_only else [],
        "total_runs": len(matrix),
        # ⚠ 这两个是新加的：让「什么都没跑」在返回值里**不可忽略**，
        #   界面、判据、下游 prompt 都能各自取到，不用去推断。
        #   `validated_only=True` 就是「本次一格都没执行」的那条路径。
        "validated_only": really_executed == 0,
        "executed_runs": really_executed,
        "results": results,
        "markdown": markdown,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--config", required=True, help="benchmark 配置 YAML 路径")
    ap.add_argument("--validate-only", dest="validate_only", action="store_true", default=True,
                    help="只校验不执行（默认）")
    ap.add_argument("--expand", action="store_true", help="返回矩阵展开结果")
    args = ap.parse_args()

    try:
        result = run(config=args.config, validate_only=(not args.expand))
        if args.expand:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if result["valid"]:
                print(f"✅ 配置有效：{result['total_runs']} 个运行")
            else:
                print(f"❌ 配置无效：")
                for e in result["errors"]:
                    print(f"  - {e}")
    except Exception as e:
        print(f"错误: {e}")


if __name__ == "__main__":
    main()
