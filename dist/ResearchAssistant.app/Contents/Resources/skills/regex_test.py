"""regex_test skill — 正则表达式测试工具。

提供正则表达式测试、匹配、替换功能，支持多种语言风格，
显示捕获组、命名组、匹配位置等信息。
"""
from __future__ import annotations

import re
import sys
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, asdict, field
from datetime import datetime

SKILL_NAME = "regex_test"
SKILL_VERSION = "1.0.0"


@dataclass
class Match:
    """单次匹配结果。"""
    full_match: str
    start: int
    end: int
    groups: List[Optional[str]] = field(default_factory=list)
    group_dict: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "full_match": self.full_match,
            "start": self.start,
            "end": self.end,
            "groups": self.groups,
            "group_dict": self.group_dict,
        }


@dataclass
class RegexResult:
    """正则测试结果。"""
    valid: bool
    pattern: str
    test_string: str
    matches: List[Dict[str, Any]] = field(default_factory=list)
    match_count: int = 0
    error: Optional[str] = None
    replaced: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _test_regex(pattern: str, test_string: str, flags: int = 0) -> RegexResult:
    """测试正则表达式。"""
    result = RegexResult(valid=False, pattern=pattern, test_string=test_string)

    try:
        regex = re.compile(pattern, flags)
        matches = []

        for match in regex.finditer(test_string):
            m = Match(
                full_match=match.group(0),
                start=match.start(),
                end=match.end(),
                groups=list(match.groups()),
                group_dict=match.groupdict() if hasattr(match, 'groupdict') else {},
            )
            matches.append(m.to_dict())

        result.valid = True
        result.matches = matches
        result.match_count = len(matches)

    except re.error as e:
        result.error = f"正则表达式错误: {str(e)}"
    except Exception as e:
        result.error = f"错误: {str(e)}"

    return result


def run(
    pattern: str,
    test_string: str,
    flags: Optional[str] = None,
    replace: Optional[str] = None,
    split: bool = False,
) -> Dict[str, Any]:
    """测试正则表达式。

    Args:
        pattern: 正则表达式
        test_string: 测试文本
        flags: 标志 (ignorecase/multiline/dotall/verbose)
        replace: 替换字符串（可选）
        split: 是否分割文本
    """
    if not pattern:
        return {"error": "pattern 不能为空", "valid": False}

    # 解析 flags
    flag_value = 0
    if flags:
        flag_map = {
            "ignorecase": re.IGNORECASE,
            "multiline": re.MULTILINE,
            "dotall": re.DOTALL,
            "verbose": re.VERBOSE,
        }
        for f in flags.split(","):
            f = f.strip().lower()
            if f in flag_map:
                flag_value |= flag_map[f]

    result = _test_regex(pattern, test_string, flag_value)

    # 如果提供了替换字符串
    if replace is not None and result.valid:
        try:
            regex = re.compile(pattern, flag_value)
            result.replaced = regex.sub(replace, test_string)
        except Exception as e:
            result.replaced = None

    # 如果需要分割
    if split and result.valid:
        try:
            regex = re.compile(pattern, flag_value)
            result.splitted = regex.split(test_string)
        except Exception:
            result.splitted = []

    # Convert to dict and add splitted if present
    d = result.to_dict()
    if hasattr(result, 'splitted'):
        d['splitted'] = result.splitted
    return d


def validate(pattern: str) -> Dict[str, Any]:
    """验证正则表达式是否有效。"""
    try:
        re.compile(pattern)
        return {"valid": True, "pattern": pattern}
    except re.error as e:
        return {"valid": False, "pattern": pattern, "error": str(e)}


def find_all(pattern: str, text: str, flags: Optional[str] = None) -> List[str]:
    """查找所有匹配项。"""
    result = run(pattern, text, flags)
    return [m["full_match"] for m in result.get("matches", [])]


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "validate": validate,
        "find_all": find_all,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--pattern", required=True, help="正则表达式")
    ap.add_argument("--text", required=True, help="测试文本")
    ap.add_argument("--flags", help="标志 (ignorecase,multiline,dotall,verbose)")
    ap.add_argument("--replace", help="替换字符串")
    ap.add_argument("--split", action="store_true", help="分割文本")
    args = ap.parse_args()

    result = run(
        pattern=args.pattern,
        test_string=args.text,
        flags=args.flags,
        replace=args.replace,
        split=args.split,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
