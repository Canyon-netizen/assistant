"""toml_format skill — TOML 格式化/校验工具。

提供 TOML 格式化、校验、JSON 互转功能。
"""
from __future__ import annotations

try:
    import toml
except ImportError:
    toml = None
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from dataclasses import dataclass

SKILL_NAME = "toml_format"
SKILL_VERSION = "1.0.0"

# toml 是可选依赖。按 CLAUDE.md「降级优先」，缺失时返回带原因的错误信息，
# 而不是抛 ImportError 让调用方去猜（DEF-07）。
_TOML_MISSING_ERROR = (
    "缺少可选依赖 toml，无法处理 TOML。请安装："
    "pip install toml（或 python3 -m pip install toml）；"
    "仅需读取的话，Python 3.11+ 可改用内置的 tomllib"
)


def _toml_available() -> bool:
    """toml 是否可用（导入失败时模块级 toml 为 None）。"""
    return toml is not None


@dataclass
class TomlResult:
    """TOML 处理结果。"""
    success: bool
    data: Any = None
    formatted: str = ""
    error: Optional[str] = None
    stats: Optional[Dict[str, Any]] = None


def _get_stats(data: Any) -> Dict[str, Any]:
    """获取 TOML 统计信息。"""
    if isinstance(data, dict):
        return {
            "type": "table",
            "keys": len(data),
            "size_bytes": len(toml.dumps(data)),
        }
    elif isinstance(data, list):
        return {
            "type": "array",
            "length": len(data),
            "size_bytes": len(toml.dumps({"_": data})),
        }
    else:
        return {"type": str(type(data))}


def run(
    data: Optional[Union[str, Dict, List]] = None,
    file_path: Optional[str] = None,
    action: str = "format",
    indent: int = 2,
    convert_to: Optional[str] = None,
) -> Dict[str, Any]:
    """处理 TOML 数据。

    Args:
        data: TOML 字符串或 Python 对象
        file_path: TOML 文件路径
        action: 操作类型 (format/validate/json/convert)
        indent: 缩进空格数（仅用于 JSON 输出）
        convert_to: 转换目标 (json/python/dict)
    """
    if not _toml_available():
        return {"success": False, "error": _TOML_MISSING_ERROR}

    # 加载数据
    toml_data = None

    if file_path:
        p = Path(file_path).expanduser().resolve()
        if not p.exists():
            return {"error": f"文件不存在: {file_path}", "success": False}
        try:
            toml_data = toml.load(p)
        except toml.TomlDecodeError as e:
            return {"error": f"TOML 解析失败: {e}", "success": False}
        except (OSError, UnicodeError) as e:
            return {"error": str(e), "success": False}
    elif data:
        if isinstance(data, str):
            try:
                toml_data = toml.loads(data)
            except toml.TomlDecodeError as e:
                return {"error": f"TOML 解析失败: {e}", "success": False}
        else:
            toml_data = data
    else:
        return {"error": "需要提供 data 或 file_path", "success": False}

    result: Dict[str, Any] = {"success": True, "data": toml_data}

    if action == "format" or action == "validate":
        formatted = toml.dumps(toml_data)
        result["formatted"] = formatted

    elif action == "json":
        result["json"] = json.dumps(toml_data, indent=indent, ensure_ascii=False)

    elif action == "convert":
        if convert_to == "python" or convert_to == "dict":
            result["converted"] = toml_data if isinstance(toml_data, dict) else dict(toml_data) if toml_data else {}
        elif convert_to == "json":
            result["converted"] = json.dumps(toml_data, ensure_ascii=False)
        else:
            result["converted"] = str(toml_data)

    # 统计信息
    result["stats"] = _get_stats(toml_data)

    return result


def validate(data: Union[str, Dict, List]) -> Dict[str, Any]:
    """校验 TOML 是否有效。"""
    if not _toml_available():
        return {"valid": False, "error": _TOML_MISSING_ERROR}
    if isinstance(data, str):
        try:
            parsed = toml.loads(data)
            return {"valid": True, "stats": _get_stats(parsed)}
        except toml.TomlDecodeError as e:
            return {"valid": False, "error": str(e)}
    return {"valid": True, "stats": _get_stats(data)}


def format_toml(data: Union[str, Dict, List]) -> Optional[str]:
    """格式化 TOML 字符串。缺少 toml 依赖时返回 None（原因见 run()/validate() 的 error）。"""
    if not _toml_available():
        return None
    if isinstance(data, str):
        data = toml.loads(data)
    return toml.dumps(data)


def toml_to_json(data: Union[str, Dict, List]) -> Optional[str]:
    """TOML 转 JSON。缺少 toml 依赖时返回 None（原因见 run()/validate() 的 error）。"""
    if not _toml_available():
        return None
    if isinstance(data, str):
        data = toml.loads(data)
    return json.dumps(data, indent=2, ensure_ascii=False)


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "validate": validate,
        "format": format_toml,
        "to_json": toml_to_json,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--file", help="TOML 文件路径")
    ap.add_argument("--data", help="TOML 字符串")
    ap.add_argument("--action", default="format", choices=["format", "validate", "json", "convert"])
    ap.add_argument("--indent", type=int, default=2, help="缩进")
    ap.add_argument("--convert-to", choices=["python", "dict", "json"], help="转换目标")
    args = ap.parse_args()

    result = run(
        data=args.data,
        file_path=args.file,
        action=args.action,
        indent=args.indent,
        convert_to=args.convert_to,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
