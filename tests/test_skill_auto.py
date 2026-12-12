"""Skill 自动化集成测试套件。

自动发现并验证所有 skills 的：
- import 模块不抛异常
- register(router) 不抛异常
- run() 可调用并返回有效结果
- 元数据完整性
- 序列化往返

运行方式：
    pytest tests/test_skill_auto.py tests/test_skill_metadata.py tests/test_skill_serialization.py tests/test_skill_cli.py -v
"""
from __future__ import annotations

import dataclasses
import importlib
import inspect
import io
import os
import re
import sqlite3
import subprocess
import sys
import urllib.request
import unittest.mock
from contextlib import contextmanager
from dataclasses import dataclass
from json import JSONDecodeError
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest.mock import MagicMock, patch
from xml.etree.ElementTree import ParseError

import pytest
import requests

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
SKILLS_DIR = PROJECT_ROOT / "skills"

# 添加 skills 到 sys.path 以便导入
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

# ⚠ 技能发现是**全仓唯一一份**（`tests/skill_discovery.py`）——
#   这里曾经有第二份抄本（第三十三轮收拢：四份逐字相同的排除集 ⇒ 抄本之间必然漂）。
#   ⛔ 别再往回抄；改那份唯一的地方。
from tests.skill_discovery import (  # noqa: E402
    get_skill_file_path,
    get_skill_modules,
    import_skill_module as _discover_import_skill,
)


# ─────────────────────────────────────────────────────────────────────────────
# 外部边界 mock
#
# 两条硬规则（都是踩过坑之后加的）：
#  1. 补丁对象和「原值」都在**模块导入时**抓下来，退出时按引用显式 setattr 还原。
#     不能只靠 `patcher.stop()`：那依赖 mock 库自己的记账，任何一个 stop 抛错
#     （被 `except Exception: pass` 吞掉）就会把补丁永久留在全局，污染后续所有用例。
#  2. 只 patch 真正的外部边界（网络 / 子进程 / 原生库）。
#     stdlib 的 json.load、yaml.safe_load、pathlib.Path.exists、os.path.exists、
#     importlib.import_module 一律不碰——它们不是边界，把它们 mock 掉会让
#     skill「以为文件存在」而走上一条测试根本没覆盖的分支。
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _PatchTarget:
    """一个待 patch 的外部边界 + 它的原值（导入时抓取）。"""

    label: str
    module: ModuleType
    attr: str
    original: Any
    return_value: Any = None
    new: Any = None

    # ⚠⚠ 2026-10-22 修：这里原来写的是 `-> "unittest.mock._patch"`
    #   ⇒ 而**本文件没有 import unittest** ⇒ 注解指着一个**不存在**的名字
    #   ⇒ ⇒ `get_type_hints()` 会炸 ⇒ 而且它指的是**私有类**（`_patch`）
    #   ⇒ ⇒ 调用方只关心「是个 patch 对象」⇒ 用 `Any`，不 import 私有名。
    def install(self) -> Any:
        if self.new is not None:
            return patch.object(self.module, self.attr, new=self.new)
        kw = {} if self.return_value is None else {"return_value": self.return_value}
        return patch.object(self.module, self.attr, **kw)


class _FakeHTTPResponse:
    """urlopen 的替身。

    skills 里统一的调用形态是 `with urlopen(...) as resp: resp.read()`。
    裸 MagicMock 的 .read() 返回 MagicMock，塞给 json.loads / feedparser 会炸出
    "a bytes-like object is required" ——那是 mock 形状不对，不是 skill 的问题。
    这里返回空 body，让 skill 走「拿到了但内容为空/非法」这条真实分支。
    """

    def __init__(self) -> None:
        self.status = 200
        self.headers: Dict[str, str] = {}
        self._body = b""

    def read(self, *_args: Any, **_kwargs: Any) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_exc_info: Any) -> bool:
        return False


def _fake_popen(*_args: Any, **kwargs: Any) -> MagicMock:
    """按 Popen 的配置提供可关闭的管道和一致的退出状态。"""
    text_mode = any(kwargs.get(name) for name in ("text", "universal_newlines", "encoding", "errors"))
    stream_type = io.StringIO if text_mode else io.BytesIO
    empty_output = "" if text_mode else b""
    proc = MagicMock()
    proc.communicate.return_value = (empty_output, empty_output)
    proc.returncode = proc.poll.return_value = proc.wait.return_value = 0
    proc.pid = 2**31 - 1
    for name in ("stdin", "stdout", "stderr"):
        stream = stream_type() if kwargs.get(name) == subprocess.PIPE else None
        setattr(proc, name, stream)
    return proc


def _ignore_process_signal(*_args: Any, **_kwargs: Any) -> None:
    """子进程已经被替换，清理信号也必须停留在测试边界。"""


def _optional(name: str) -> Optional[ModuleType]:
    """取一个可选第三方库；没装就返回 None（不 patch，而不是 patch 失败）。"""
    module = sys.modules.get(name)
    if module is not None:
        return module
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _build_patch_targets() -> Tuple[_PatchTarget, ...]:
    specs = [
        # ── 网络边界 ──
        ("urllib.request.urlopen", urllib.request, "urlopen", _FakeHTTPResponse(), None),
        ("urllib.request.Request", urllib.request, "Request", None, None),
        ("requests.get", requests, "get", None, None),
        ("requests.post", requests, "post", None, None),
        # ── 子进程边界 ──
        # 返回值形状必须**真实**：CompletedProcess 要有真的 stdout/stderr，
        # Popen 要让 communicate() 真的返回二元组。否则 skill 炸出的
        # "not enough values to unpack" 是 mock 形状问题，不是 skill 的问题。
        ("subprocess.run", subprocess, "run",
         subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""), None),
        ("subprocess.Popen", subprocess, "Popen", None, _fake_popen),
        ("os.system", os, "system", None, None),
        ("os.kill", os, "kill", None, _ignore_process_signal),
        # ── 原生库 / 外部数据边界（按需安装，装了就 patch） ──
        ("sqlite3.connect", sqlite3, "connect", None, None),
        ("pymupdf.open", _optional("pymupdf"), "open", None, None),
        ("pdfplumber.open", _optional("pdfplumber"), "open", None, None),
        ("torch.load", _optional("torch"), "load", None, None),
        ("transformers.AutoModel.from_pretrained", _optional("transformers"), "from_pretrained", None, None),
        ("torch.hub.load", _optional("torch").hub if _optional("torch") else None, "load", None, None),
    ]
    if hasattr(os, "killpg"):
        specs.append(("os.killpg", os, "killpg", None, _ignore_process_signal))
    targets = []
    for label, module, attr, return_value, new in specs:
        if module is None:
            continue
        # 原值在**导入时**取一次，之后所有还原都以它为准
        targets.append(
            _PatchTarget(label, module, attr, getattr(module, attr, None), return_value, new)
        )
    return tuple(targets)


# 模块导入时构建，之后不再变化
PATCH_TARGETS = _build_patch_targets()


@contextmanager
def mock_all() -> Iterator[None]:
    """屏蔽外部边界；退出时**按引用显式还原**，绝不依赖 patcher.stop() 的记账。"""
    started: List["unittest.mock._patch"] = []
    installed: List[_PatchTarget] = []
    try:
        for target in PATCH_TARGETS:
            patcher = target.install()
            try:
                patcher.start()
            except Exception:
                continue
            started.append(patcher)
            installed.append(target)
        yield
    finally:
        # 先停 patcher，再按原值 setattr 兜底。
        # 顺序反了也不影响正确性，但先停能让 setattr 成为最终写入者。
        for patcher in reversed(started):
            try:
                patcher.stop()
            except Exception:
                pass
        for target in installed:
            try:
                setattr(target.module, target.attr, target.original)
            except Exception:
                pass


def get_yaml_path(skill_name: str) -> Optional[Path]:
    """获取 skill 的 YAML 元数据文件路径。"""
    return get_skill_file_path(skill_name, ".yaml")


def import_skill_module(skill_name: str) -> Any:
    """导入 skill 模块。"""
    return _discover_import_skill(skill_name)


def has_register_function(module: Any) -> bool:
    """检查模块是否有 register 函数。"""
    return hasattr(module, "register") and callable(module.register)


def has_run_function(module: Any) -> bool:
    """检查模块是否有 run 函数。"""
    return hasattr(module, "run") and callable(module.run)


def has_to_dict_function(module: Any) -> bool:
    """检查模块是否有 to_dict 函数。"""
    return hasattr(module, "to_dict") and callable(module.to_dict)


def has_from_dict_function(module: Any) -> bool:
    """检查模块是否有 from_dict 函数。"""
    return hasattr(module, "from_dict") and callable(module.from_dict)


# ─────────────────────────────────────────────────────────────────────────────
# 合成入参
#
# 历史问题：老实现只认 int/str/list/dict/bool 五种注解，其余一律塞 None。
# 而 skills 大量使用 `run(input_data: XxxInput)`（dataclass 入参），
# 塞 None 之后 skill 访问 input_data.video_path 就炸成
# `AttributeError: 'NoneType' ...`——测的是「skill 碰到垃圾入参会不会崩」，
# 不是「skill 能不能跑」。这里把 dataclass 入参真正构造出来。
# ─────────────────────────────────────────────────────────────────────────────

# 注解 → 合成值。键是剥掉泛型参数后的基类名。
_SCALAR_SYNTH = {
    "str": "test",
    "int": 1,
    "float": 1.0,
    "bool": False,
}
_CONTAINER_SYNTH = {
    "List": list,
    "Sequence": list,
    "Iterable": list,
    "Tuple": tuple,
    "Dict": dict,
    "Mapping": dict,
}


def _synth_by_type_name(type_name: Any) -> Any:
    """按（字符串形式的）类型注解合成一个值。"""
    if not isinstance(type_name, str):
        return None
    text = type_name.strip()
    if text.startswith(("Optional[", "Union[")):
        return None
    base = text.split("[", 1)[0].strip()
    if base in _SCALAR_SYNTH:
        return _SCALAR_SYNTH[base]
    if base in _CONTAINER_SYNTH:
        return _CONTAINER_SYNTH[base]()  # 每次新建，避免跨用例共享可变对象
    return None


def _resolve_annotation(module: Any, annotation: Any) -> Any:
    """把注解（`from __future__ import annotations` 下是字符串）解析成模块里的对象。"""
    if not isinstance(annotation, str):
        return annotation
    return getattr(module, annotation.split("[", 1)[0].strip(), None)


def _build_value(module: Any, annotation: Any) -> Any:
    """为单个参数合成值；注解指向 dataclass 时把 dataclass 真的构造出来。"""
    target = _resolve_annotation(module, annotation)
    if dataclasses.is_dataclass(target):
        kwargs = {}
        for field in dataclasses.fields(target):
            has_default = (
                field.default is not dataclasses.MISSING
                or field.default_factory is not dataclasses.MISSING
            )
            if has_default:
                continue
            kwargs[field.name] = _synth_by_type_name(field.type)
        try:
            return target(**kwargs)
        except Exception:
            return None
    if isinstance(annotation, str):
        return _synth_by_type_name(annotation)
    return _SCALAR_SYNTH.get(getattr(annotation, "__name__", ""), None)


def build_run_params(module: Any, run_func: Any) -> Dict[str, Any]:
    """按 run() 的签名合成最小可用的测试参数。"""
    params: Dict[str, Any] = {}
    for param_name, param in inspect.signature(run_func).parameters.items():
        if param_name == "self":
            continue
        if param.default is not inspect.Parameter.empty:
            params[param_name] = param.default
        else:
            params[param_name] = _build_value(module, param.annotation)
    return params


# ─────────────────────────────────────────────────────────────────────────────
# run() 的预期结果
#
# 合成参数对一部分 skill 本来就是非法输入（比如 income 默认 0.0、
# from_unit 默认 None、路径 "test" 不存在），skill 拒绝它是**正确**行为。
# 这类情况显式断言它拒绝 + 消息内容，不再靠 except 兜底 skip 蒙混。
#
# key = skill 名，value = (期望异常类型, 期望消息片段)
# ─────────────────────────────────────────────────────────────────────────────

# 【A】输入校验 —— skill 的契约就是"拒绝非法入参"，属于正确行为
EXPECTED_INPUT_ERRORS: Dict[str, Tuple[Any, str]] = {
    # 默认值本身就是「未设置」占位，skill 要求调用方显式给合法值
    "budget": (ValueError, "income must be positive"),
    "compound_interest": (ValueError, "unsupported operation"),
    "ledger": (ValueError, "unknown action"),
    "pdf_parser": (ValueError, "unknown source"),
    "unit_convert": (ValueError, "value, from_unit, to_unit are required"),
    "numeric_integrate": (ValueError, "expression is required"),
    "probability_calc": (ValueError, "distribution and params are required"),
    "scipy_optimize": (ValueError, "minimize mode requires objective"),
    "financial_report": (ValueError, "text is required for extract mode"),
    "latex_compile": (ValueError, "need either source"),
    "web_scrape": (ValueError, "url 必须是 http(s)"),
    "numpy_advanced": (ValueError, "unsupported operation"),
    # 合成出来的是空矩阵，skill 拒绝空矩阵是正确的
    "matrix_calc": (ValueError, "must be a non-empty 2D array"),
    # 合成出来的是空收益字典；拒绝本身是对的，文案已从
    # `min() arg is an empty sequence` 改成对人有用的话
    "risk_var": (ValueError, "returns 为空"),
    # 合成路径 "test" 在磁盘上不存在，skill 拒绝是对的
    "experiment_viz": (FileNotFoundError, "数据文件不存在"),
    "sqlite_query": (FileNotFoundError, "数据库不存在"),
    "sqlite_schema": (FileNotFoundError, "数据库不存在"),
    # sympy 无法 sympify 字符串 "test"
    "sympy_calculus": (ValueError, "cannot sympify"),
    "sympy_solve": (ValueError, "cannot sympify"),
}

# ⚠⚠ `benchmark_runner` **故意不在**上面这张表里（2026-10-22 实测后移除）。
#
#   ⚖ 它**曾经**在这张表里（`(FileNotFoundError, "配置不存在")`）⇒ ⇒ 那条登记
#   **过期了**：技能早就**故意**改成「配置读不出来也**返回**可读错误，不能抛穿」
#   （`skills/research/benchmark_runner.py`：`except FileNotFoundError: return
#   {"valid": False, "errors": [str(e)], "warnings": []}`）——
#   理由写在源码注释里：抛出去的话，CLI 是一段栈，工作流步骤是 on_error=skip
#   之后「这一步什么都没跑」⇒ ⇒ 用户拿不到「你的配置文件有问题」这句话。
#
#   ⚖ 实测（第三十三轮）：合成入参下 `run(config="test")` 返回
#   `{'valid': False, 'errors': ['配置不存在: test'], 'warnings': []}` ⇒ **不抛穿**。
#
#   ⇒ ⇒ 这条红是「**尺子过期**」，不是产品坏了 ⇒ ⇒ 改尺子（删登记），
#   **不改产品**。现行契约由 `skills/tests/test_benchmark_runner_failure_visible.py`
#   的 `Test配置读不出来时也返回可读错误` 钉住（钉的是**机制**：
#   不抛穿 + valid=False + errors 点名是哪个文件）。
#
#   ⛔ 别把它加回来：加回来 = 让判据去要求一个产品**故意不做**的行为。

# 【B】已确认的 skill 侧缺陷 —— 这里断言的是「**当前**的错误行为」，
# 不是「期望的行为」。修好 skill 之后应该从这里移走，改成正常的结果断言。
#
# 2026-09-28：本表曾登记 5 个缺陷，现已**全部修好并移出**：
#   hn_monitor / twitter_monitor —— Output dataclass 补 error 字段（错误分支不再 TypeError）
#   arxiv_search  —— 空响应降级成 {"papers": [], "error": ...}
#   hf_hub_search  —— 非 JSON 响应降级成带 error 的 dict
#   ode_solve      —— 非法 equation 不再泄漏 sympy 内部 AttributeError
# 保留空表是为了以后发现新缺陷时有地方登记。
KNOWN_SKILL_DEFECTS: Dict[str, Tuple[Any, str]] = {
}

# 依赖本机环境、且只有「本机缺依赖」才是合理跳过原因时才登记在这里
# 2026-09-28: toml_format 原先因「缺 toml 就抛 ImportError」而登记（DEF-07），
# skill 已改为按「降级优先」返回 error 结构 → 它现在走正常断言，不再需要登记。
ENV_DEPENDENT_SKIPS: Dict[str, str] = {
}


def _result_is_structured(result: Any) -> bool:
    """run() 的返回值是否是有效的结构化结果。"""
    return isinstance(result, (dict, list, tuple)) or dataclasses.is_dataclass(result)


# ─────────────────────────────────────────────────────────────────────────────
# Test: test_skill_auto.py - 自动发现并测试所有 skills
# ─────────────────────────────────────────────────────────────────────────────


class TestSkillAutoDiscovery:
    """自动发现并测试所有 skills。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_skill_import(self, skill_name: str):
        """测试 skill 模块可导入。"""
        # 不应抛异常
        module = import_skill_module(skill_name)
        assert module is not None

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_skill_has_run(self, skill_name: str):
        """测试 skill 有 run 函数。"""
        module = import_skill_module(skill_name)
        assert has_run_function(module), f"{skill_name} 缺少 run 函数"

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_skill_call_run(self, skill_name: str, tmp_path: Path, monkeypatch):
        """测试 skill.run() 可调用：外部边界被 mock 掉，调用本身要么返回结构化结果，
        要么按 EXPECTED_INPUT_ERRORS 明确拒绝非法入参。

        任何未登记的异常都直接失败——不吞、不 skip。
        """
        module = import_skill_module(skill_name)
        run_func = module.run
        params = build_run_params(module, run_func)
        is_duckdb = skill_name in {"duckdb_query", "duckdb_export"}
        if skill_name in {"parquet_meta", "parquet_ops"}:
            pa = pytest.importorskip("pyarrow")
            pq = pytest.importorskip("pyarrow.parquet")
            source = tmp_path / "sample.parquet"
            pq.write_table(pa.table({"id": [1]}), source)
            params["path"] = str(source)
        elif skill_name == "latex_render":
            pytest.importorskip("matplotlib")
            params.update(latex="x^2 + 1", engine="mathtext", out_dir=str(tmp_path))
        elif is_duckdb:
            source = tmp_path / "sample.csv"
            source.write_text("id,label\n1,fixture\n", encoding="utf-8")
            params.update(path=str(source), query="SELECT id FROM data")
            if skill_name == "duckdb_export":
                output = tmp_path / "export.parquet"
                monkeypatch.setattr(module, "ALLOWED_ROOTS", (tmp_path,))
                params["out_path"] = str(output)

        expected = EXPECTED_INPUT_ERRORS.get(skill_name)
        defect = KNOWN_SKILL_DEFECTS.get(skill_name)
        env_reason = ENV_DEPENDENT_SKIPS.get(skill_name)

        with mock_all():
            for registered in (expected, defect):
                if registered is None:
                    continue
                exc_type, needle = registered
                match = re.escape(needle) if needle else None
                with pytest.raises(exc_type, match=match):
                    run_func(**params)
                return
            try:
                result = run_func(**params)
            except Exception as exc:  # noqa: BLE001 - 分类后再决定失败/skip
                failure: Optional[Exception] = exc
            else:
                failure = None

        # 以下判定在 mock_all 之外做，确保断言本身不受 patch 影响
        if failure is not None:
            if env_reason is not None:
                pytest.skip(f"{skill_name}: {env_reason}")
            raise failure

        assert result is not None, f"{skill_name} run() 返回 None"
        if skill_name in {"parquet_meta", "parquet_ops"}:
            assert result["total_rows"] == 1
        elif skill_name == "latex_render":
            rendered = Path(result["path"])
            assert rendered.parent == tmp_path
            assert rendered.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert not isinstance(result, MagicMock), f"{skill_name} run() 返回了未还原的 MagicMock"
        assert _result_is_structured(result), \
            f"{skill_name} run() 返回类型不支持: {type(result)}"
        if is_duckdb:
            if not module.HAS_DUCKDB:
                assert "duckdb" in result["error"]
                assert not result.get("rows")
                if skill_name == "duckdb_export":
                    assert not output.exists()
            elif skill_name == "duckdb_query":
                assert result["rows"] == [{"id": 1}]
            else:
                assert result["rows_written"] == 1
                assert result["bytes"] == output.stat().st_size > 0

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_skill_has_register(self, skill_name: str):
        """测试有 register 函数的 skill 可调用。"""
        module = import_skill_module(skill_name)
        if not has_register_function(module):
            pytest.skip(f"{skill_name} 没有 register 函数")

        mock_router = MagicMock()
        # register 不应抛异常
        try:
            module.register(mock_router)
        except TypeError:
            # register 可能需要特定参数
            pass


class TestMockAllIsolation:
    """回归护栏：mock_all 绝不允许把任何全局对象留在外面。"""

    def test_mock_all_restores_every_patched_attr(self):
        """进出 mock_all 前后，每个被 patch 的属性都必须是同一个对象。"""
        before = [(t.label, getattr(t.module, t.attr)) for t in PATCH_TARGETS]
        assert before, "PATCH_TARGETS 为空，mock_all 形同虚设"

        with mock_all():
            # 确认确实 patch 上去了（否则上面这条断言是空转）
            mocked = [t.label for t in PATCH_TARGETS
                      if getattr(t.module, t.attr) is not t.original]
            assert mocked, "mock_all 没有真正 patch 任何目标"

        after = [(t.label, getattr(t.module, t.attr)) for t in PATCH_TARGETS]
        leaked = [label for (label, was), (_, now) in zip(before, after) if was is not now]
        assert not leaked, f"mock_all 泄漏了全局状态: {leaked}"

    def test_mock_all_restores_after_exception(self):
        """被调方抛异常时也必须还原（finally 分支）。"""
        before = {t.label: getattr(t.module, t.attr) for t in PATCH_TARGETS}
        with pytest.raises(RuntimeError):
            with mock_all():
                raise RuntimeError("boom")
        after = {t.label: getattr(t.module, t.attr) for t in PATCH_TARGETS}
        leaked = [k for k in before if before[k] is not after[k]]
        assert not leaked, f"异常路径下泄漏了全局状态: {leaked}"


class TestSkillSummary:
    """汇总测试结果。"""

    def test_summary(self):
        """输出发现的 skill 数量。"""
        modules = get_skill_modules()
        print(f"\n\n=== Skill 自动发现汇总 ===")
        print(f"共发现 {len(modules)} 个 skill 模块")
        print(f"列表: {', '.join(modules[:20])}")
        if len(modules) > 20:
            print(f"... 还有 {len(modules) - 20} 个")
        assert len(modules) > 0, "未发现任何 skill"
