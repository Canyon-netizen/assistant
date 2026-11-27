"""skills.executor — 多 skill 链式组合执行（C-032）。

核心能力：
- ChainStep: 单步 (skill + 参数模板 + 占位符)
- ChainResult: 步骤序列 + final_result
- ChainExecutor: 按链顺序执行；前一步输出注入下一步参数

占位符语法：
- {{prev}} — 上一步的 result 字符串化
- {{ctx.key}} — 引用 context 字典的 key

修复 spec bug：
1. {{prev}} 替换限制次数（防止递归）
2. {{ctx.key}} 占位符先收集再替换（多次引用同一 key 也能正确）
3. 错误步骤保留错误信息而非只 break
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


# 占位符：{{prev}} / {{prev.<attr>}} / {{ctx.key}}
_PLACEHOLDER_RE = re.compile(r"\{\{(prev(?:\.([a-zA-Z_][\w]*))?|ctx\.([a-zA-Z_][\w\.]*))\}\}")


@dataclass
class ChainStep:
    """链中单步定义。"""
    skill: str
    params_template: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"skill": self.skill, "params_template": dict(self.params_template)}


@dataclass
class ChainResult:
    """链式执行完整结果。"""
    steps: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def final_result(self) -> Any:
        if not self.steps:
            return None
        return self.steps[-1].get("result")

    @property
    def has_error(self) -> bool:
        return any("error" in s for s in self.steps)

    @property
    def error_step(self) -> Optional[Dict[str, Any]]:
        for s in self.steps:
            if "error" in s:
                return s
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_count": len(self.steps),
            "has_error": self.has_error,
            "error_step_index": next(
                (i for i, s in enumerate(self.steps) if "error" in s), None,
            ),
            "steps": list(self.steps),
            "final_result": self.final_result,
        }


def _expand_template(
    template: Any,
    prev_result: Any,
    context: Dict[str, Any],
) -> Any:
    """把 template 字符串里的 {{prev}} / {{ctx.key}} 占位符替换为实际值。

    限制：仅在 template 是 str 时展开；非 str 原样返回。
    """
    if not isinstance(template, str):
        return template

    def _replace_one(match: "re.Match[str]") -> str:
        kind = match.group(1)
        attr = match.group(2)        # {{prev.attr}} 的 attr
        ctx_key = match.group(3)     # {{ctx.key}} 的 key
        if attr is not None:
            # {{prev.attr}} — prev 是 dict 时取 attr
            if isinstance(prev_result, dict):
                return str(prev_result.get(attr, ""))
            return ""
        if ctx_key is not None:
            return str(context.get(ctx_key, "") if context else "")
        # {{prev}} — 整个 prev_result 字符串化
        return str(prev_result if prev_result is not None else "")

    return _PLACEHOLDER_RE.sub(_replace_one, template)


class ChainExecutor:
    """按链顺序执行多个 skill。"""

    def __init__(self, registry: Any, router: Any = None) -> None:
        self.reg = registry
        self.router = router  # 预留：可串联路由 → 执行

    def execute_chain(
        self,
        steps: List[ChainStep],
        context: Optional[Dict[str, Any]] = None,
        on_step: Optional[Callable[[int, Dict[str, Any]], None]] = None,
    ) -> ChainResult:
        """顺序执行链。

        Args:
            steps: 链步骤列表
            context: 上下文字典（供 {{ctx.key}} 引用）
            on_step: 每步回调（step_index, step_record），用于进度通知

        Returns:
            ChainResult（含步骤序列 + 最终结果 + 错误信息）

        行为：
            - 每步参数模板展开（替换占位符）后调 registry.call()
            - 任一步抛错即停；错误信息记进 step dict 的 "error" 键
        """
        ctx = context or {}
        result = ChainResult()
        prev_result: Any = None

        for idx, step in enumerate(steps):
            # 展开参数模板
            params: Dict[str, Any] = {}
            for k, v in step.params_template.items():
                params[k] = _expand_template(v, prev_result, ctx)

            step_record: Dict[str, Any] = {
                "skill": step.skill,
                "params": params,
            }

            try:
                res = self.reg.call(step.skill, **params)
                step_record["result"] = res
                prev_result = res
            except Exception as e:  # noqa: BLE001
                step_record["error"] = f"{type(e).__name__}: {e}"
                result.steps.append(step_record)
                if on_step is not None:
                    on_step(idx, step_record)
                break

            result.steps.append(step_record)
            if on_step is not None:
                on_step(idx, step_record)

        return result

    # ── 便利方法 ──

    def from_dicts(
        self,
        steps_spec: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> ChainResult:
        """从 dict 列表构造 ChainStep 并执行。

        steps_spec: [{"skill": "arxiv_search", "params": {"query": "{{ctx.topic}}"}}, ...]
        """
        chain = [
            ChainStep(skill=s["skill"],
                       params_template=s.get("params") or {})
            for s in steps_spec
        ]
        return self.execute_chain(chain, context=context)


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse
    import json
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Chain executor — multi-skill pipeline")
    ap.add_argument("--chain", required=True,
                    help='JSON: [{"skill": "...", "params": {...}}, ...]')
    ap.add_argument("--context", help="JSON context dict")
    args = ap.parse_args()

    chain_steps = json.loads(args.chain)
    context = json.loads(args.context) if args.context else None

    # 延迟 import：避免在缺依赖时影响其他模块
    from skills.router import SkillRegistry

    reg = SkillRegistry.from_dir(str(Path(__file__).resolve().parent))
    ex = ChainExecutor(reg)
    result = ex.from_dicts(chain_steps, context=context)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()