"""画布转换沿用真实 YAML；未改变的片段保持原文，转换不执行。"""
from __future__ import annotations

import copy
import json
import re

import yaml

from workflows.definitions import validate_source


def canvas_definition(source, proposal=None):
    current = validate_source(source)
    def unsafe_integer(value):
        if isinstance(value, int) and not isinstance(value, bool):
            return abs(value) > 2**53 - 1
        if isinstance(value, dict):
            return any(unsafe_integer(v) for v in value.values())
        if isinstance(value, list):
            return any(unsafe_integer(v) for v in value)
        return False
    precision_error = unsafe_integer(current)
    if proposal is None:
        return {"yaml": source, "spec": current, "rewritten": False,
                "editable": not precision_error,
                "reason": "此定义含超出画布整数精度的字段，请使用 YAML 编辑" if precision_error else ""}
    if precision_error:
        raise ValueError("此定义含超出画布整数精度的字段，请使用 YAML 编辑，原文未修改")
    if not isinstance(proposal, dict):
        raise ValueError("画布定义须为对象")
    # alias 的位置指向 anchor 本身；局部替换会改变别处引用，必须拒绝。
    if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(source)):
        raise ValueError("此定义含 YAML 锚点引用，请在 YAML 中修改，画布未改写原文")
    candidate = copy.deepcopy(proposal)
    try:
        encoded = json.dumps(candidate, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("画布定义须为有限 JSON 值") from exc
    desired = validate_source(encoded)
    if unsafe_integer(desired):
        raise ValueError("画布输入超出整数精度，请使用 YAML 编辑，原文未修改")
    root = yaml.compose(source)
    original_keys = {key.value for key, _ in root.value}
    # 引擎将 nodes 规范化为 steps；旧源仅含 nodes 时继续沿用它的键。
    if "nodes" in original_keys and "steps" not in original_keys:
        desired["nodes"] = desired.pop("steps")
    elif "nodes" in desired:
        desired["nodes"] = desired["steps"]
    # 用原加载器解释标量，防止把 "false" 或前导零文本当成布尔/数字。
    original = yaml.safe_load(source)
    edits = []

    def patch(node, before, after):
        if json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True):
            return
        if isinstance(before, dict) and isinstance(after, dict) and before.keys() == after.keys():
            for key, value in node.value:
                patch(value, before[key.value], after[key.value])
        elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
            for child, old, new in zip(node.value, before, after):
                patch(child, old, new)
        else:
            start, end = node.start_mark.index, node.end_mark.index
            # 块节点的 end 可能在下一行缩进处；保留换行，避免下一键贴上来。
            suffix = re.search(r"\n[ \t]*$", source[start:end])
            value = json.dumps(after, ensure_ascii=False, allow_nan=False)
            edits.append((start, end, value + (suffix.group() if suffix else "")))

    if not original.keys() <= desired.keys():
        raise ValueError("画布不能移除顶层扩展字段，请在 YAML 中修改")
    added = {key: desired[key] for key in desired if key not in original}
    if root.flow_style and added:
        patch(root, original, desired)
    else:
        for key, value in root.value:
            patch(value, original[key.value], desired[key.value])
    rendered = source
    for start, end, value in sorted(edits, reverse=True):
        rendered = rendered[:start] + value + rendered[end:]
    if added and not root.flow_style:
        end = yaml.compose(rendered).end_mark.index
        rendered = rendered[:end] + "\n" + yaml.safe_dump(added, allow_unicode=True, sort_keys=False) + rendered[end:]
    result = validate_source(rendered)
    # 源片段拼接必须与目标语义完全相等；类型不能借 Python 的 False==0 混淆。
    expected = validate_source(json.dumps(proposal, ensure_ascii=False, allow_nan=False))
    if "nodes" in result or "nodes" in expected:
        result.pop("nodes", None); expected.pop("nodes", None)
    if json.dumps(result, sort_keys=True, ensure_ascii=False) != json.dumps(expected, sort_keys=True, ensure_ascii=False):
        raise ValueError("画布转换与目标定义不一致，原文未修改")
    return {"yaml": rendered, "spec": result, "rewritten": rendered != source}
