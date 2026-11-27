"""显式启用的本机节点值预览；有界、凭证字段打码，不参与执行。"""
from __future__ import annotations

import json
import math
import re
from itertools import islice

MAX_VALUE_BYTES = 32 * 1024
MAX_RUN_VALUE_BYTES = 512 * 1024
MAX_TEXT_CHARS = 4000
MAX_DEPTH = 8
MAX_ITEMS = 100
REDACTED = "[已打码]"


def _secret_key(key):
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return normalized in {"authorization", "cookie", "setcookie", "privatekey", "credentials"} or normalized.endswith(
        ("apikey", "password", "passwd", "secret", "accesstoken", "refreshtoken", "authtoken", "clienttoken", "sessiontoken")) or normalized == "token"


class ValueRecorder:
    """JSON 预览保存副本；受限/打码须显式标记，不能用于自动回放。"""
    def __init__(self, params=None, spec=None):
        self.remaining = MAX_RUN_VALUE_BYTES
        self.secrets = set()
        self._learn(params)
        self._learn(spec)

    def _learn(self, value):
        seen = set()
        remaining = [2000]

        def visit(v, depth=0):
            if depth > MAX_DEPTH or remaining[0] <= 0 or id(v) in seen:
                return
            remaining[0] -= 1
            if isinstance(v, (dict, list)):
                seen.add(id(v))
            if isinstance(v, dict):
                for key, child in islice(v.items(), MAX_ITEMS):
                    if isinstance(key, str) and _secret_key(key) and isinstance(child, str) and child:
                        if len(self.secrets) < 256:
                            self.secrets.add(child)
                    else:
                        visit(child, depth + 1)
            elif isinstance(v, list):
                for child in v[:MAX_ITEMS]:
                    visit(child, depth + 1)

        visit(value)

    def scrub(self, text):
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        text = re.sub(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@", r"\1" + REDACTED + "@", text)
        text = re.sub(r"(?i)(\b(?:api[_-]?key|access[_-]?token|password|secret|authorization)\s*[:=]\s*)(?:Bearer\s+)?[^\s&\"'<>{},;]+", r"\1" + REDACTED, text)
        return text

    def snapshot(self, value):
        if self.remaining < 512:
            return {"state": "unavailable", "reason": "本次节点值记录容量已用完"}
        try:
            self._learn(value)
        except Exception:
            return {"state": "unavailable", "reason": "节点值预览无法记录"}
        limit = min(MAX_VALUE_BYTES, self.remaining) - 512
        budget = [limit]
        nodes = [1000]
        reasons = set()
        redacted = [False]
        seen = set()

        def omit(reason):
            reasons.add(reason)
            return "[省略：" + reason + "]"

        def walk(v, depth=0):
            nodes[0] -= 1
            if depth > MAX_DEPTH:
                return omit("嵌套过深")
            if budget[0] < 64 or nodes[0] < 0:
                return omit("容量限制")
            budget[0] -= 32
            if v is None or isinstance(v, bool):
                return v
            if isinstance(v, int):
                if abs(v) > 2**53 - 1:
                    reasons.add("大整数以文本保留精度")
                    return {"$integer": str(v)}
                return v
            if isinstance(v, float):
                return v if math.isfinite(v) else omit("非有限数值")
            if isinstance(v, str):
                text = self.scrub(v)
                redacted[0] |= text != v
                if len(text) > MAX_TEXT_CHARS:
                    text = text[:MAX_TEXT_CHARS]
                    reasons.add("长文本截断")
                def cost(candidate):
                    return len(json.dumps(candidate, ensure_ascii=False).encode("utf-8", errors="replace"))
                if cost(text) > budget[0]:
                    lo, hi = 0, len(text)
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if cost(text[:mid]) <= budget[0]: lo = mid
                        else: hi = mid - 1
                    text = text[:lo]
                    reasons.add("容量限制")
                budget[0] -= cost(text)
                return text
            if isinstance(v, (dict, list)):
                if id(v) in seen:
                    return omit("循环引用")
                seen.add(id(v))
                if len(v) > MAX_ITEMS:
                    reasons.add("集合条目截断")
                if isinstance(v, list):
                    result = []
                    for child in v[:MAX_ITEMS]:
                        if budget[0] < 64:
                            reasons.add("容量限制"); break
                        result.append(walk(child, depth + 1))
                else:
                    result = {}
                    for key, child in islice(v.items(), MAX_ITEMS):
                        if not isinstance(key, str):
                            reasons.add("非文本键"); continue
                        if budget[0] < 64:
                            reasons.add("容量限制"); break
                        safe_key = walk(key, depth + 1)
                        if _secret_key(key):
                            result[safe_key] = REDACTED
                            redacted[0] = True
                        else:
                            result[safe_key] = walk(child, depth + 1)
                seen.remove(id(v))
                return result
            return omit("非 JSON 对象")

        try:
            preview = walk(value)
            report = {"state": "partial" if reasons or redacted[0] else "recorded",
                      "value": preview, "redacted": redacted[0], "reasons": sorted(reasons)}
            encoded = json.dumps(report, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(encoded) > min(MAX_VALUE_BYTES, self.remaining):
                report = {"state": "unavailable", "reason": "序列化后的节点值超过容量限制"}
                encoded = json.dumps(report, ensure_ascii=False).encode("utf-8")
            self.remaining -= len(encoded)
            return report
        except Exception:
            # 不调用任意对象的 repr；预览失败不能中断真实科研执行。
            return {"state": "unavailable", "reason": "节点值预览无法记录"}
