"""yaml_format skill — YAML 格式化/校验工具。

提供 YAML 格式化、校验、JSON 互转功能，
支持流式处理大文件和路径查询。
"""
from __future__ import annotations

import yaml
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from dataclasses import dataclass

SKILL_NAME = "yaml_format"
SKILL_VERSION = "1.0.0"

# 使用安全的加载器
try:
    from yaml import CSafeLoader as SafeLoader
    from yaml import CSafeDumper as SafeDumper
except ImportError:
    from yaml import SafeLoader, SafeDumper


@dataclass
class YamlResult:
    """YAML 处理结果。"""
    success: bool
    data: Any = None
    formatted: str = ""
    error: Optional[str] = None
    stats: Optional[Dict[str, Any]] = None


def _get_stats(data: Any) -> Dict[str, Any]:
    """获取 YAML 统计信息。"""
    if isinstance(data, dict):
        return {
            "type": "mapping",
            "keys": len(data),
            "size_bytes": len(yaml.dump(data)),
        }
    elif isinstance(data, list):
        return {
            "type": "sequence",
            "length": len(data),
            "size_bytes": len(yaml.dump(data)),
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
    """按路径查询 YAML 数据。"""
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
    """处理 YAML 数据。

    Args:
        data: YAML 字符串或 Python 对象
        file_path: YAML 文件路径
        action: 操作类型 (format/validate/json/convert)
        indent: 缩进空格数
        sort_keys: 是否排序键
        path: YAMLPath 查询路径
        convert_to: 转换目标 (json/python/dict)
    """
    # 加载数据
    yaml_data = None

    if file_path:
        p = Path(file_path).expanduser().resolve()
        if not p.exists():
            return {"error": f"文件不存在: {file_path}", "success": False}
        try:
            yaml_data = yaml.load(p.read_text(encoding="utf-8"), Loader=SafeLoader)
        except yaml.YAMLError as e:
            return {"error": f"YAML 解析失败: {e}", "success": False}
        except (OSError, UnicodeError) as e:
            return {"error": str(e), "success": False}
    elif data:
        if isinstance(data, str):
            try:
                yaml_data = yaml.load(data, Loader=SafeLoader)
            except yaml.YAMLError as e:
                return {"error": f"YAML 解析失败: {e}", "success": False}
        else:
            yaml_data = data
    else:
        return {"error": "需要提供 data 或 file_path", "success": False}

    result: Dict[str, Any] = {"success": True, "data": yaml_data}

    if action == "format" or action == "validate":
        formatted = yaml.dump(yaml_data, indent=indent, sort_keys=sort_keys, allow_unicode=True, Dumper=SafeDumper)
        result["formatted"] = formatted

    elif action == "json":
        result["json"] = json.dumps(yaml_data, indent=2, ensure_ascii=False)

    elif action == "query":
        if path:
            query_result = _query_path(yaml_data, path)
            result["query_result"] = query_result
            result["path"] = path
        else:
            return {"error": "query 操作需要提供 path", "success": False}

    elif action == "convert":
        if convert_to == "python" or convert_to == "dict":
            result["converted"] = yaml_data if isinstance(yaml_data, dict) else dict(yaml_data) if yaml_data else {}
        elif convert_to == "json":
            result["converted"] = json.dumps(yaml_data, ensure_ascii=False)
        else:
            result["converted"] = str(yaml_data)

    # 统计信息
    result["stats"] = _get_stats(yaml_data)

    return result


def validate(data: Union[str, Dict, List]) -> Dict[str, Any]:
    """校验 YAML 是否有效。"""
    if isinstance(data, str):
        try:
            parsed = yaml.load(data, Loader=SafeLoader)
            return {"valid": True, "stats": _get_stats(parsed)}
        except yaml.YAMLError as e:
            return {"valid": False, "error": str(e)}
    return {"valid": True, "stats": _get_stats(data)}


def format_yaml(data: Union[str, Dict, List], indent: int = 2, sort_keys: bool = False) -> str:
    """格式化 YAML 字符串。"""
    if isinstance(data, str):
        data = yaml.load(data, Loader=SafeLoader)
    return yaml.dump(data, indent=indent, sort_keys=sort_keys, allow_unicode=True, Dumper=SafeDumper)


def yaml_to_json(data: Union[str, Dict, List]) -> str:
    """YAML 转 JSON。"""
    if isinstance(data, str):
        data = yaml.load(data, Loader=SafeLoader)
    return json.dumps(data, indent=2, ensure_ascii=False)


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "validate": validate,
        "format": format_yaml,
        "to_json": yaml_to_json,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--file", help="YAML 文件路径")
    ap.add_argument("--data", help="YAML 字符串")
    ap.add_argument("--action", default="format", choices=["format", "validate", "json", "query", "convert"])
    ap.add_argument("--indent", type=int, default=2, help="缩进")
    ap.add_argument("--sort-keys", action="store_true", help="排序键")
    ap.add_argument("--path", help="查询路径")
    ap.add_argument("--convert-to", choices=["python", "dict", "json"], help="转换目标")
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
