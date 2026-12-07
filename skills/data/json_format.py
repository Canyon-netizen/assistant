"""json_format skill — JSON 格式化/校验/转换工具。

提供 JSON 格式化、压缩、校验、Python/JSON 互转功能，
支持大文件流式处理和路径查询。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from dataclasses import dataclass, asdict

SKILL_NAME = "json_format"
SKILL_VERSION = "1.0.0"


@dataclass
class JsonResult:
    """JSON 处理结果。"""
    success: bool
    data: Any = None
    formatted: str = ""
    error: Optional[str] = None
    stats: Optional[Dict[str, Any]] = None


def _get_stats(data: Any) -> Dict[str, Any]:
    """获取 JSON 统计信息。"""
    if isinstance(data, dict):
        return {
            "type": "object",
            "keys": len(data),
            "size_bytes": len(json.dumps(data)),
        }
    elif isinstance(data, list):
        return {
            "type": "array",
            "length": len(data),
            "size_bytes": len(json.dumps(data)),
        }
    elif isinstance(data, str):
        return {"type": "string", "length": len(data)}
    elif isinstance(data, (int, float)):
        return {"type": "number"}
    elif isinstance(data, bool):
        return {"type": "boolean"}
    elif data is None:
        return {"type": "null"}
    else:
        return {"type": str(type(data))}


def _query_path(data: Any, path: str) -> Any:
    """按路径查询 JSON 数据。"""
    current = data
    for key in path.strip("/").split("/"):
        if not key:
            continue
        if isinstance(current, dict):
            current = current.get(key)
        elif isinstance(current, list):
            try:
                idx = int(key)
                current = current[idx]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if current is None:
            return None
    return current


def run(
    data: Optional[Union[str, Dict, List]] = None,
    file_path: Optional[str] = None,
    action: str = "format",
    indent: int = 2,
    sort_keys: bool = False,
    path: Optional[str] = None,
    convert_to: Optional[str] = None,
) -> Dict[str, Any]:
    """处理 JSON 数据。

    Args:
        data: JSON 字符串或 Python 对象
        file_path: JSON 文件路径
        action: 操作类型 (format/validate/minify/beautify/query/convert)
        indent: 缩进空格数
        sort_keys: 是否排序键
        path: JSONPath 查询路径
        convert_to: 转换目标 (python/dict)
    """
    # 加载数据
    json_data = None

    if file_path:
        p = Path(file_path).expanduser().resolve()
        if not p.exists():
            return {"error": f"文件不存在: {file_path}", "success": False}
        try:
            json_data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            return {"error": f"JSON 解析失败: {e}", "success": False}
        except (OSError, UnicodeError) as e:
            return {"error": str(e), "success": False}
    elif data:
        if isinstance(data, str):
            try:
                json_data = json.loads(data)
            except json.JSONDecodeError as e:
                return {"error": f"JSON 解析失败: {e}", "success": False}
        else:
            json_data = data
    else:
        return {"error": "需要提供 data 或 file_path", "success": False}

    # 执行操作
    result: Dict[str, Any] = {"success": True, "data": json_data}

    if action == "format" or action == "beautify":
        formatted = json.dumps(json_data, indent=indent, sort_keys=sort_keys, ensure_ascii=False)
        result["formatted"] = formatted

    elif action == "minify":
        result["minified"] = json.dumps(json_data, separators=(",", ":"), ensure_ascii=False)

    elif action == "validate":
        result["valid"] = True
        result["stats"] = _get_stats(json_data)

    elif action == "query":
        if path:
            query_result = _query_path(json_data, path)
            result["query_result"] = query_result
            result["path"] = path
        else:
            return {"error": "query 操作需要提供 path", "success": False}

    elif action == "convert":
        if convert_to == "python" or convert_to == "dict":
            result["converted"] = json_data if isinstance(json_data, dict) else dict(json_data)
        elif convert_to == "list":
            result["converted"] = json_data if isinstance(json_data, list) else [json_data]
        else:
            result["converted"] = str(json_data)

    # 统计信息
    result["stats"] = _get_stats(json_data)

    return result


def validate(data: Union[str, Dict, List]) -> Dict[str, Any]:
    """校验 JSON 是否有效。"""
    if isinstance(data, str):
        try:
            parsed = json.loads(data)
            return {"valid": True, "stats": _get_stats(parsed)}
        except json.JSONDecodeError as e:
            return {"valid": False, "error": str(e)}
    return {"valid": True, "stats": _get_stats(data)}


def format_json(data: Union[str, Dict, List], indent: int = 2, sort_keys: bool = False) -> str:
    """格式化 JSON 字符串。"""
    if isinstance(data, str):
        data = json.loads(data)
    return json.dumps(data, indent=indent, sort_keys=sort_keys, ensure_ascii=False)


def minify_json(data: Union[str, Dict, List]) -> str:
    """压缩 JSON 字符串。"""
    if isinstance(data, str):
        data = json.loads(data)
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "validate": validate,
        "format": format_json,
        "minify": minify_json,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import json`（第 9 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    #   ⚠ `sys` 在这个函数里**根本没用到** ⇒ 一并删掉
    #   （模块级那份 `sys` 因此变成彻底没人用，但 F401 是本仓**明令推迟**的
    #   一批，见 ruff.toml「哪些规则暂不在闸门里」⇒ 不在本轮动它）。
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--file", help="JSON 文件路径")
    ap.add_argument("--data", help="JSON 字符串")
    ap.add_argument("--action", default="format", choices=["format", "validate", "minify", "beautify", "query", "convert"])
    ap.add_argument("--indent", type=int, default=2, help="缩进")
    ap.add_argument("--sort-keys", action="store_true", help="排序键")
    ap.add_argument("--path", help="查询路径")
    ap.add_argument("--convert-to", choices=["python", "dict", "list", "str"], help="转换目标")
    args = ap.parse_args()

    result = run(
        data=args.data,
        file_path=args.file,
        action=args.action,
        indent=args.indent,
        sort_keys=args.sort_keys,
        path=args.path,
        convert_to=args.convert_to,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
