"""工作流参数绑定。

支持变量替换和参数绑定。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional


class ParamBinder:
    """参数绑定器 - 支持变量替换。"""

    # 变量模式：${variable} 或 {{variable}}
    VARIABLE_PATTERN = re.compile(r'\$\{([^}]+)\}|\{\{([^}]+)\}\}')

    def __init__(self):
        self._variables: Dict[str, Any] = {}

    def set_variable(self, name: str, value: Any) -> None:
        """设置变量。"""
        self._variables[name] = value

    def set_variables(self, variables: Dict[str, Any]) -> None:
        """批量设置变量。"""
        self._variables.update(variables)

    def get_variable(self, name: str, default: Any = None) -> Any:
        """获取变量。"""
        return self._variables.get(name, default)

    def clear_variables(self) -> None:
        """清除所有变量。"""
        self._variables.clear()

    def bind(self, value: Any, context: Optional[Dict[str, Any]] = None) -> Any:
        """绑定参数，支持变量替换。"""
        context = context or {}

        if isinstance(value, str):
            return self._replace_variables(value, context)
        elif isinstance(value, dict):
            return {k: self.bind(v, context) for k, v in value.items()}
        elif isinstance(value, list):
            return [self.bind(item, context) for item in value]
        else:
            return value

    def _replace_variables(self, text: str, context: Dict[str, Any]) -> Any:
        """替换字符串中的变量。"""
        # 查找所有变量
        matches = list(self.VARIABLE_PATTERN.finditer(text))
        if not matches:
            return text

        # 收集替换信息
        replacements = []
        for match in matches:
            var_name = match.group(1) or match.group(2)
            value = context.get(var_name, self._variables.get(var_name))
            if value is not None:
                replacements.append((match.start(), match.end(), value, type(value)))

        if not replacements:
            return text

        # 执行替换（转为字符串）
        result = text
        for start, end, value, value_type in replacements:
            result = result[:start] + str(value) + result[end:]

        # 如果只有一个替换且类型非字符串，尝试保持原类型
        if len(replacements) == 1:
            _, _, value, value_type = replacements[0]
            if value_type != str:
                try:
                    # 尝试转换回原始类型
                    if value_type == int:
                        return int(result)
                    elif value_type == float:
                        return float(result)
                    elif value_type == bool:
                        return result.lower() == "true"
                except (ValueError, TypeError):
                    pass

        return result

    def extract_variables(self, text: str) -> List[str]:
        """提取文本中的变量名列表。"""
        matches = self.VARIABLE_PATTERN.findall(text)
        return [m[0] or m[1] for m in matches if m[0] or m[1]]

    def validate_variables(self, text: str) -> List[str]:
        """验证变量是否都已定义，返回未定义的变量列表。"""
        extracted = self.extract_variables(text)
        undefined = []
        for var in extracted:
            if var not in self._variables:
                undefined.append(var)
        return undefined


class ParamBindingResolver:
    """参数绑定解析器。"""

    def __init__(self):
        self.binder = ParamBinder()

    def resolve_node_params(self, node_params: Dict[str, Any],
                          execution_context: Dict[str, Any]) -> Dict[str, Any]:
        """解析节点参数。"""
        resolved = {}
        for key, value in node_params.items():
            resolved[key] = self.binder.bind(value, execution_context)
        return resolved

    def resolve_workflow_params(self, workflow_params: Dict[str, Any],
                               input_params: Dict[str, Any]) -> Dict[str, Any]:
        """解析工作流参数。"""
        # 合并输入参数和默认值
        merged = {}
        for key, spec in workflow_params.items():
            default = spec.get("default") if isinstance(spec, dict) else None
            merged[key] = input_params.get(key, default)
        return self.binder.bind(merged)


class ExpressionEvaluator:
    """表达式求值器。"""

    def __init__(self):
        self._functions: Dict[str, Callable] = {}

    def register_function(self, name: str, func: Callable) -> None:
        """注册自定义函数。"""
        self._functions[name] = func

    def evaluate(self, expr: str, context: Dict[str, Any]) -> Any:
        """求值表达式。"""
        # 安全解析：只支持基本操作和已注册的函数
        # 这是一个简化实现，生产环境应使用安全的表达式解析器
        try:
            # 替换变量
            for key, value in context.items():
                expr = expr.replace(f"${{{key}}}", repr(value))
                expr = expr.replace(f"{{{{{key}}}}}", repr(value))

            # 限制 eval 的作用域
            safe_globals = {
                "__builtins__": {
                    "len": len,
                    "str": str,
                    "int": int,
                    "float": float,
                    "bool": bool,
                    "list": list,
                    "dict": dict,
                    "range": range,
                    "enumerate": enumerate,
                    "zip": zip,
                    "map": map,
                    "filter": filter,
                    "sum": sum,
                    "min": min,
                    "max": max,
                    "abs": abs,
                    "round": round,
                    "any": any,
                    "all": all,
                    "sorted": sorted,
                    "reversed": reversed,
                },
                **self._functions,
            }
            return eval(expr, safe_globals, context)
        except Exception as e:
            raise ValueError(f"表达式求值失败: {expr}, 错误: {e}")


# 全局实例
param_binder = ParamBinder()
expression_evaluator = ExpressionEvaluator()
