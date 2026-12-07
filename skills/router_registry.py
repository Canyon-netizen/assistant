"""Skill Router Registry — 统一注册中心，启动时扫描并注册所有 skills。

功能：
- 启动时扫描 skills/*.py，调用每个模块的 register(router) 函数
- 持久化到 skills/registry.json（避免每次都扫描）
- 优雅降级（skill 不存在/抛异常时返回 error dict）
- Skill 调用监控（可选集成）

Usage:
    from skills.router_registry import SkillRouterRegistry

    registry = SkillRouterRegistry()
    registry.scan()  # 扫描所有 skills
    registry.save()  # 持久化到 JSON

    result = registry.dispatch("arxiv_search", {"query": "transformer"})
    skills = registry.list_skills()
"""
from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)

# 分类映射
CATEGORY_MAP: Dict[str, str] = {
    # office
    "calendar_event": "office", "calendar_parse": "office", "email_draft": "office",
    "email_template": "office", "todoist_api": "office", "things_import": "office",
    # data
    "sqlite_query": "data", "sqlite_schema": "data", "duckdb_query": "data",
    "duckdb_export": "data", "mysql_query": "data", "mysql_schema": "data",
    "postgres_query": "data", "postgres_inspect": "data", "parquet_ops": "data",
    "parquet_meta": "data", "json_format": "data", "yaml_format": "data",
    "toml_format": "data",
    # code
    "python_sandbox": "code", "code_metrics": "code", "regex_test": "code",
    "git_diff": "code", "git_log": "code", "test_runner": "code",
    "diff_apply": "code",
    # network
    "web_search": "network", "web_scrape": "network", "rss_monitor": "network",
    "twitter_monitor": "network", "reddit_monitor": "network", "hn_monitor": "network",
    # media
    "audio_extract": "media", "audio_transcribe": "media", "video_metadata": "media",
    "video_thumbnail": "media", "pdf_to_image": "media", "pdf_metadata": "media",
    "image_watermark": "media", "polish": "media", "tone_adjust": "media",
    "translate": "media", "translation_glossary": "media",
    # math
    "matrix_calc": "math", "numeric_integrate": "math", "ode_solve": "math",
    "numpy_advanced": "math", "probability_calc": "math", "scipy_optimize": "math",
    "sympy_calculus": "math", "sympy_solve": "math", "unit_convert": "math",
    # finance
    "stock_quote": "finance", "crypto_quote": "finance", "portfolio": "finance",
    "risk_var": "finance", "budget": "finance", "loan": "finance",
    "compound_interest": "finance", "tax_cn": "finance", "ledger": "finance",
    "financial_report": "finance",
    # research
    "arxiv_search": "research", "pdf_parser": "research", "semantic_scholar": "research",
    "paper_summarizer": "research", "citation_check": "research", "hf_hub_search": "research",
    "bibtex_manager": "research", "experiment_compare": "research", "experiment_viz": "research",
    "benchmark_runner": "research", "hf_dataset_loader": "research", "paper_review": "research",
    "latex_compile": "research", "latex_templates": "research", "arxiv_daily": "research",
    "github_search": "research", "code_reproduce": "research", "report_generator": "research",
    "citation_network": "research",
    "metric_freeze": "research", "human_eval_kit": "research",
    "scoop_audit": "research", "workspace_handoff": "research",
}

# 默认分类
DEFAULT_CATEGORY = "research"

# 规范领域子包（与 CATEGORY_MAP 对齐）
SKILL_DOMAINS: Tuple[str, ...] = (
    "code",
    "data",
    "finance",
    "math",
    "media",
    "network",
    "office",
    "research",
)


class SkillRouterRegistry:
    """统一路由注册中心。"""

    def __init__(self, skills_dir: Optional[str] = None):
        self.skills_dir = Path(skills_dir) if skills_dir else Path(__file__).parent
        self._skills: Dict[str, Callable] = {}  # name -> run_fn
        self._metadata: Dict[str, Dict[str, Any]] = {}  # name -> metadata

    # ────────── 注册 ──────────

    def register(self, name: str, run_fn: Callable, metadata: Optional[Dict[str, Any]] = None) -> None:
        """注册一个 skill。

        Args:
            name: skill 名称
            run_fn: 可调用的函数
            metadata: 元数据 dict（可选）
        """
        meta = dict(metadata or {})
        # 必填参数以**运行时签名**为准，不信 yaml。
        # 实测有 7 个 skill 的 yaml 没写必填（html_to_markdown / pdf_metadata /
        # image_resize / markdown_render / video_metadata …），另有 3 个多写了
        # （hn_monitor / reddit_monitor / twitter_monitor）。前端技能面板要按这个
        # 显示"需要哪些参数"，所以这里统一成唯一权威来源。
        req = self._required_params(run_fn)
        if req:
            meta["required_params"] = req
        self._skills[name] = run_fn
        self._metadata[name] = meta

    @staticmethod
    def _required_params(run_fn: Callable) -> List[str]:
        """从可调用的真实签名里取必填参数名。"""
        try:
            params = inspect.signature(run_fn).parameters
        except (TypeError, ValueError):
            return []
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return []
        return sorted(
            k for k, p in params.items()
            if p.default is inspect.Parameter.empty
            and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                           inspect.Parameter.KEYWORD_ONLY)
        )

    # ────────── 单参适配器修复 ──────────

    @staticmethod
    def _resolve_ann(ann: Any, fn: Callable) -> Any:
        """把注解解析成真实类型对象。

        项目里大量模块带 ``from __future__ import annotations``，注解是字符串，
        必须回模块的命名空间里取。（``inspect.signature(eval_str=True)`` 要
        Python 3.10+，这里手写一份以兼容 3.9。）
        """
        if isinstance(ann, str):
            mod = sys.modules.get(getattr(fn, "__module__", "") or "")
            return getattr(mod, ann.strip("'\""), None)
        return ann

    def _dataclass_adapter(self, run_fn: Callable, mod: Any) -> Optional[Callable]:
        """把 ``lambda inp: run(inp)`` 换成能吃 kwargs 的版本。

        背景（2026-09-30 实测）：有 25 个 skill 的 ``run()`` 吃的是 dataclass
        实例（``def run(input_data: WebSearchInput)``），而 ``register()`` 里
        包装成 ``lambda inp: to_dict(run(inp))``。但 dispatch 一律用
        ``fn(**payload)`` 调用 —— 关键字进不去单个位置参数，于是这 25 个
        **注册成功却永远调不动**（``web_search`` 正在其中，斜杠命令和
        ``/api/skills/run/{name}`` 两条路都是死的）。

        那个 dataclass 就写在 ``run`` 第一个参数的注解上，从注解取，
        比让 25 个文件各手写一遍靠谱，也不会漏改。

        顺带把适配器的 ``__signature__`` 设成 dataclass 字段的签名，
        这样 :meth:`_fit_input` 仍能剔掉多余 key、点名报出缺的必填参数。

        Returns:
            新适配器；条件不满足时返回 None（调用方按原样注册）
        """
        try:
            sig = inspect.signature(run_fn)
        except (TypeError, ValueError):
            return None
        ps = list(sig.parameters.values())
        if len(ps) != 1 or ps[0].kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD:
            return None
        if ps[0].default is not inspect.Parameter.empty:
            return None

        base = getattr(mod, "run", None)
        if not callable(base):
            return None
        try:
            bparams = list(inspect.signature(base).parameters.values())
        except (TypeError, ValueError):
            return None
        if not bparams or bparams[0].annotation is inspect.Parameter.empty:
            return None

        import dataclasses
        cls = self._resolve_ann(bparams[0].annotation, base)
        if not (isinstance(cls, type) and dataclasses.is_dataclass(cls)):
            return None

        names = {f.name for f in dataclasses.fields(cls)}

        def _adapter(**kw: Any) -> Any:
            # 多余 key 直接丢：dataclass 构造器不吃它们
            return run_fn(cls(**{k: v for k, v in kw.items() if k in names}))

        # 让 _fit_input 能看出真实的必填参数
        _adapter.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
            [inspect.Parameter(f.name, inspect.Parameter.KEYWORD_ONLY,
                               default=(inspect.Parameter.empty
                                        if f.default is dataclasses.MISSING
                                        else f.default))
             for f in dataclasses.fields(cls)]
        )
        _adapter.__name__ = f"{getattr(base, '__name__', 'run')}_adapter"
        return _adapter

    def unregister(self, name: str) -> bool:
        """注销一个 skill。"""
        if name in self._skills:
            del self._skills[name]
            del self._metadata[name]
            return True
        return False

    # ────────── 调度 ──────────

    def dispatch(self, name: str, input_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """调用对应 skill。

        优雅降级：skill 不存在或抛异常时返回 error dict。

        Args:
            name: skill 名称
            input_data: 输入参数

        Returns:
            {"result": ...} 或 {"error": "..."}
        """
        if name not in self._skills:
            return {
                "error": f"Skill '{name}' not found",
                "available_skills": self.list_skills(),
            }

        # 尝试导入并使用监控模块（可选依赖，失败则降级）
        monitor = None
        try:
            from telemetry.skill_monitor import get_skill_monitor
            monitor = get_skill_monitor()
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)

        start_time = time.time()
        error_msg = None

        run_fn = self._skills[name]
        try:
            payload, unknown, missing = self._fit_input(run_fn, input_data)
        except Exception as e:
            return {"error": f"Skill '{name}' 入参校验失败: {type(e).__name__}: {e}"}

        if missing:
            return {
                "error": f"Skill '{name}' 缺少必填参数: {', '.join(missing)}",
                "missing_params": missing,
            }

        try:
            # 截断敏感输入（不记录实际内容）
            safe_input = {k: str(v)[:100] for k, v in payload.items()}

            result = run_fn(**payload)
            latency_ms = (time.time() - start_time) * 1000

            # 记录成功调用
            if monitor:
                monitor.record(name, latency_ms, True)

            out: Dict[str, Any] = {"result": result}
            # 多余的 key 静默丢掉会让人以为参数生效了，回传出来便于排查
            if unknown:
                out["ignored_params"] = unknown
            return out
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000
            error_msg = f"{type(e).__name__}: {e}"

            # 记录失败调用
            if monitor:
                monitor.record(name, latency_ms, False, error_msg)

            return {"error": error_msg}

    @staticmethod
    def _fit_input(run_fn: Callable, input_data: Optional[Dict[str, Any]],
                   ) -> Tuple[Dict[str, Any], List[str], List[str]]:
        """按 `run_fn` 的真实签名裁剪入参。

        为什么需要：斜杠命令的入参是用户/模型给的 key，不保证和函数签名对齐。
        之前多一个 key 就直接 TypeError，现在多余的丢掉、缺的点名报出来。

        第二个返回值是必填且缺失的参数名。
        """
        data = dict(input_data or {})
        try:
            params = inspect.signature(run_fn).parameters
        except (TypeError, ValueError):
            # C 函数 / 拿不到签名 → 原样传，行为与以前一致
            return data, [], []

        kw_kinds = (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY)
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            # 收 **kwargs 的函数原样传，不做过滤
            return data, [], []

        accepted = {k for k, p in params.items() if p.kind in kw_kinds}
        required = {k for k, p in params.items()
                    if p.kind in kw_kinds and p.default is inspect.Parameter.empty}

        unknown = [k for k in data if k not in accepted]
        payload = {k: v for k, v in data.items() if k in accepted}
        missing = sorted(k for k in required if k not in payload)
        return payload, unknown, missing

    # ────────── 查询 ──────────

    def list_skills(self) -> List[str]:
        """列出所有已注册 skill 名称。"""
        return list(self._skills.keys())

    def get_skill(self, name: str) -> Optional[Callable]:
        """获取 skill 的可调用函数。"""
        return self._skills.get(name)

    # ────────── core.contracts.RegistryLike 对接 ──────────
    #
    # 为什么需要这三个：core/contracts.py 定义的 RegistryLike 协议要求
    # get / list / call 三个方法，而本类原本只有 get_skill / list_skills。
    # 于是 workflows/engine.py 里 `registry.call(name, **kwargs)` 拿不到
    # 可用实现 —— 内置模板的第一个 skill 步骤直接
    # RuntimeError: skill 步骤需要 registry（HTTP 层压根没传 registry，
    # 这里再补上也接不上，所以两边都得修）。
    # 别名而不是改名：get_skill / list_skills 已被多处调用，改名会牵连一片。

    def call(self, name: str, **kwargs: Any) -> Any:
        """调用 skill 的 run 函数（契约要求的方法名）。

        Raises:
            KeyError: skill 不存在。调用方（工作流引擎）会把它算成步骤失败，
                不静默返回 None —— 返回 None 会被上层误判成"跑通了但没结果"。
        """
        fn = self._skills.get(name)
        if fn is None:
            raise KeyError(f"skill '{name}' 未注册")
        return fn(**kwargs)

    def get(self, name: str) -> Optional[Callable]:
        """RegistryLike 协议的别名，等价 get_skill。"""
        return self.get_skill(name)

    def list(self) -> List[str]:
        """RegistryLike 协议的别名，等价 list_skills。"""
        return self.list_skills()

    def category_for(self, name: str) -> str:
        """获取 skill 的分类。

        Returns:
            category: office/data/code/network/media/math/finance/research
        """
        return CATEGORY_MAP.get(name, DEFAULT_CATEGORY)

    def get_metadata(self, name: str) -> Dict[str, Any]:
        """获取 skill 的输入输出 schema。

        Returns:
            {"inputs": {...}, "outputs": {...}, "category": "...", ...}
        """
        if name not in self._metadata:
            return {"error": f"Skill '{name}' not found"}

        meta = dict(self._metadata[name])
        meta["category"] = self.category_for(name)
        return meta

    def list_by_category(self, category: str) -> List[str]:
        """列出指定分类的所有 skills。"""
        return [name for name in self._skills.keys() if self.category_for(name) == category]

    # ────────── 扫描 ──────────

    # 不是 skill 的框架/基础设施模块
    _SKIP_MODULES = frozenset({
        "router", "registry", "router_registry", "router_extensions",
        "c4_phase", "executor", "cli",
    })

    def _yaml_metadata(self, module_name: str, domain: Optional[str] = None) -> Dict[str, Any]:
        """读同目录（或领域子包）的 `<module>.yaml`，取 name / description / input_schema 等。

        之前每个 skill 的 metadata 都是各写各的、还常常是空的，前端斜杠命令
        面板只能硬编码 8 张卡。这里统一兜底：注册表里就有描述和入参 schema。

        读不到就返回空 dict —— 纯可选增强，缺 PyYAML 也不该让整个扫描失败。
        """
        candidates = []
        if domain:
            candidates.append(self.skills_dir / domain / f"{module_name}.yaml")
        candidates.append(self.skills_dir / f"{module_name}.yaml")
        if not domain:
            candidates.extend(self.skills_dir / d / f"{module_name}.yaml" for d in SKILL_DOMAINS)
        path = next((p for p in candidates if p.is_file()), candidates[0])
        try:
            import yaml
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _register_module(self, module_name: str, mod: Any, domain: Optional[str] = None) -> List[str]:
        """注册一个模块，按三种约定依次尝试。

        1. ``register(router)`` —— 正统约定，可注册 0..N 个（如 loan.annuity）
        2. ``register() -> descriptor`` —— 零参描述符风格（git_log / sqlite_query 等 20 个）。
           之前 ``scan()`` 无脑按约定 1 调用，抛
           ``TypeError: register() takes 0 positional arguments but 1 was given``，
           整个模块静默不注册。
        3. 模块级 ``run()`` —— 压根没有 register（experiment_compare / latex_compile
           等 23 个做实验链的核心 skill 全是这一类）。

        Returns:
            实际注册进去的 skill 名列表
        """
        before = set(self._skills)
        yaml_meta = self._yaml_metadata(module_name, domain=domain)

        def _commit(skill_name: str, run_fn: Callable,
                    extra: Optional[Dict[str, Any]] = None) -> None:
            self.register(skill_name, run_fn,
                          self._merge_yaml_meta(yaml_meta, extra))

        # 约定 1 / 2：看 register 的真实签名，别用 try/except TypeError 猜
        fn = getattr(mod, "register", None)
        if callable(fn):
            try:
                required_pos = sum(
                    1 for p in inspect.signature(fn).parameters.values()
                    if p.default is inspect.Parameter.empty
                    and p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                   inspect.Parameter.POSITIONAL_OR_KEYWORD)
                )
            except (TypeError, ValueError):
                required_pos = 1

            if required_pos >= 1:
                registry = self

                class _TempRouter:
                    def __init__(self, reg: "SkillRouterRegistry"):
                        self.reg = reg

                    def register(self, name: str, run_fn: Callable,
                                metadata: Optional[Dict[str, Any]] = None):
                        adapted = registry._dataclass_adapter(run_fn, mod)
                        # 约定 1 的模块大多自己不带 metadata（那 25 个单参适配器
                        # 全部只传两个参数），于是 yaml 里的中文 description /
                        # input_schema 一直没人读。这里兜底合并。
                        merged = registry._merge_yaml_meta(yaml_meta, metadata)
                        self.reg.register(name, adapted or run_fn, merged)

                fn(_TempRouter(self))
                if set(self._skills) != before:
                    names = sorted(set(self._skills) - before)
                    self._fill_required(names, yaml_meta)
                    self._fill_descriptions(names)
                    return names
            else:
                desc = fn() or {}
                if isinstance(desc, dict) and callable(desc.get("run")):
                    name = str(desc.get("name") or module_name)
                    _commit(name, desc["run"], {"version": desc.get("version")})
                    self._fill_required([name], yaml_meta)
                    self._fill_descriptions([name])
                    return [name]

        # 约定 3：模块级 run()
        run_fn = getattr(mod, "run", None)
        if callable(run_fn):
            _commit(module_name, run_fn)
            self._fill_required([module_name], yaml_meta)
            self._fill_descriptions([module_name])
            return [module_name]

        return []

    @staticmethod
    def _merge_yaml_meta(yaml_meta: Dict[str, Any],
                         provided: Optional[Dict[str, Any]] = None,
                         ) -> Dict[str, Any]:
        """把 yaml 的字段摊平成注册表 metadata，模块自带的字段优先。

        ``input_schema`` / ``output_schema`` 换名成 ``inputs`` / ``outputs``，
        与 :meth:`get_metadata` 既有返回契约一致。
        """
        meta = {k: v for k, v in yaml_meta.items()
                if k not in ("name", "input_schema", "output_schema")}
        if yaml_meta.get("input_schema"):
            meta["inputs"] = yaml_meta["input_schema"]
        if yaml_meta.get("output_schema"):
            meta["outputs"] = yaml_meta["output_schema"]
        if provided:
            meta.update({k: v for k, v in provided.items() if v is not None})
        return meta

    def _fill_required(self, names: List[str], yaml_meta: Dict[str, Any]) -> None:
        """签名推不出必填时，退回 yaml 的 required，并标注来源。

        为什么要兜底：`arxiv_search` 这类 skill 走的是 `**kwargs` 适配器，
        签名里看不到必填项，硬报 `[]` 会被前端当成"无需参数"。此时用 yaml 的
        声明顶上，但明确标成 `yaml` 来源，不能和 `signature` 混淆。
        """
        yreq = sorted((yaml_meta.get("input_schema") or {}).get("required") or [])
        for name in names:
            meta = self._metadata.get(name)
            if meta is None:
                continue
            if meta.get("required_params"):
                meta["required_params_source"] = "signature"
            elif yreq:
                meta["required_params"] = list(yreq)
                meta["required_params_source"] = "yaml"
            else:
                meta["required_params_source"] = "none"

    def _fill_descriptions(self, names: List[str]) -> None:
        """yaml 没写 description 时，用 run() 的 docstring 首行兜底。

        实测 115 个 skill 里只有 52 个在 yaml 里写了 description，其余 63 个
        前端面板会渲染成空白卡片。其中 31 个的 docstring 首行就是一句能用的
        中文说明（比如 ``def run(...)`` 上方"按 resolve_order 的次序依次试搜索源…"）。
        """
        for name in names:
            meta = self._metadata.get(name)
            if meta is None or meta.get("description"):
                continue
            fn = self._skills.get(name)
            if fn is None:
                continue
            doc = (inspect.getdoc(fn) or "").strip()
            if not doc:
                continue
            first = " ".join(doc.splitlines()[0].split())
            # 跳过 "run(x) -> Y" 这种没有信息量的签名行
            if first.startswith(("run(", "Returns", "Args:", "执行 ")) and len(first) < 24:
                continue
            meta["description"] = first
            meta["description_source"] = "docstring"

    def scan(self) -> int:
        """扫描 skills_dir 下所有 skill 模块并注册。

        Returns:
            成功注册（至少 1 个 skill）的模块数
        """
        count = 0
        skills_path = self.skills_dir

        is_default_dir = skills_path.resolve() == Path(__file__).resolve().parent

        for py_file in sorted(skills_path.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            if py_file.stem in self._SKIP_MODULES:
                continue

            module_name = py_file.stem
            try:
                if is_default_dir:
                    mod = importlib.import_module(f"skills.{module_name}")
                else:
                    spec = importlib.util.spec_from_file_location(
                        f"_skills_custom_{module_name}", py_file
                    )
                    if spec is None or spec.loader is None:
                        raise ImportError(f"Cannot load spec for {py_file}")
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                names = self._register_module(module_name, mod)
            except Exception as e:
                print(f"[router_registry] Failed to load {module_name}: "
                      f"{type(e).__name__}: {e}", file=sys.stderr)
                continue

            if names:
                count += 1
                print(f"[router_registry] Registered: {module_name} "
                      f"→ {', '.join(names)}")
            else:
                print(f"[router_registry] No runnable entry: {module_name}",
                      file=sys.stderr)

        for domain in SKILL_DOMAINS:
            dom_dir = skills_path / domain
            if not dom_dir.is_dir():
                continue
            for py_file in sorted(dom_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                module_name = py_file.stem
                try:
                    mod = importlib.import_module(f"skills.{domain}.{module_name}")
                    names = self._register_module(module_name, mod, domain=domain)
                except Exception as e:
                    print(f"[router_registry] Failed to load {domain}.{module_name}: "
                          f"{type(e).__name__}: {e}", file=sys.stderr)
                    continue

                if names:
                    count += 1
                    print(f"[router_registry] Registered: {domain}.{module_name} "
                          f"→ {', '.join(names)}")
                else:
                    print(f"[router_registry] No runnable entry: {domain}.{module_name}",
                          file=sys.stderr)

        if skills_path.resolve() == Path(__file__).resolve().parent:
            # 研究示例的界面说明与运行函数使用同一份定义。
            from core.assets.clawsgo_local import register_workflows

            if register_workflows(self):
                count += 1
        return count

    # ────────── 持久化 ──────────

    def _cache_paths(self, *, writing=False):
        from core.paths import data_root, is_frozen
        user = str(data_root() / "skills_registry.json")
        bundled = str(self.skills_dir / "registry.json")
        # 已签名bundle即使当前可写，也不得成为默认缓存写入点。
        if is_frozen():
            return [user] if writing else [user, bundled]
        return [bundled, user]

    def save(self, path: Optional[str] = None) -> None:
        """默认frozen缓存只写用户数据；显式导出路径及开发态行为保持。"""
        data = {"skills": list(self._skills.keys()), "metadata": self._metadata}
        candidates = [path] if path else self._cache_paths(writing=True)
        last_err = None
        for candidate in candidates:
            try:
                if not path:
                    Path(candidate).parent.mkdir(parents=True, exist_ok=True)
                with open(candidate, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                return
            except OSError as exc:
                last_err = exc
        raise last_err if last_err else OSError("no writable path for registry cache")

    def load(self, path: Optional[str] = None) -> bool:
        """从 JSON 文件加载。

        优先显式路径；打包态先用户缓存再只读旧包缓存，开发态顺序保持。

        Returns:
            是否成功加载
        """
        candidates = [path] if path else self._cache_paths()

        for candidate in candidates:
            try:
                with open(candidate, encoding="utf-8") as f:
                    data = json.load(f)
                # 注意：这里只加载元数据，不加载实际函数
                # 函数需要在运行时通过 scan() 或手动注册获得
                self._metadata = data.get("metadata", {})
                return True
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError) as e:
                print(f"[router_registry] Failed to load {candidate}: {e}", file=sys.stderr)
                continue
        return False


# ────────── 全局单例 ─────────-

_global_registry: Optional[SkillRouterRegistry] = None


def get_router_registry() -> SkillRouterRegistry:
    """获取全局单例。"""
    global _global_registry
    if _global_registry is None:
        _global_registry = SkillRouterRegistry()
    return _global_registry


def init_router_registry(force: bool = False) -> SkillRouterRegistry:
    """初始化全局注册中心。

    Args:
        force: 是否强制重新扫描

    Returns:
        SkillRouterRegistry
    """
    global _global_registry
    reg = get_router_registry()

    # 尝试从 JSON 加载
    if not force and not reg.list_skills():
        if reg.load():
            print("[router_registry] Loaded from registry.json")

    # 如果没有 skills，扫描
    if not reg.list_skills():
        reg.scan()
        try:
            reg.save()
        except (OSError, TypeError, ValueError) as exc:
            print(f"[router_registry] 缓存未保存（{type(exc).__name__}），使用本次扫描结果", file=sys.stderr)

    return reg


__all__ = ["SkillRouterRegistry", "get_router_registry", "init_router_registry"]
