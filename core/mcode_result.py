"""mcode 输出解析、凭证脱敏与守护/夜间入库共用原子文件/只读库原语。

独立放置在 ``core`` 下，确保 PyInstaller 打包态（不打包 ``scripts/``）中
``core.paper_scoring`` 与 ``core.nightly_paper_ingest`` 无跨包依赖。
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import errno
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

DB_TIMEOUT = 15.0

FAILURE_PATTERNS = {
    "quota_exhausted": r"\b402\b|insufficient_quota|quota_exceeded|credit_exhausted|usage_limit|limit_reached"
                       r"|balance[^\n]{0,100}?insufficient|out of credits|quota[^\n]{0,120}?reset"
                       r"|\b5[- ]hour\b|\(2056\)|token\s*plan[^\n]{0,30}上限|用量上限|购买积分"
                       r"|额度不足|配额|余额不足|用量已达上限|次数已用完|上限已达",
    "rate_limited": r"\b(?:429|529)\b|rate_limit|too many requests|requests per|concurrency|限流|请求过于频繁",
    "transient_lock": r"database is locked|sqlite_busy|retry after the connection recovers",
    "timeout": r"\b(?:timeout|timed[ -]out|time limit exceeded)\b|超时",
}
FAILURE_PATTERNS = {kind: re.compile(pattern, re.I) for kind, pattern in FAILURE_PATTERNS.items()}
CANCELLED_STATUSES = ("cancelled", "canceled", "aborted")
TRANSIENT_ERROR = re.compile(r"\b(?:50[0234]|connection reset|temporarily unavailable|network error)\b", re.I)
SECRET_FIELD = re.compile(
    r"""(?ix)
    (\b(?:[\w-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret)
        |authorization|proxy-authorization|cookie|set-cookie|token|password|secret)\b["']?\s*[:=]\s*)
    (?:["'][^"'\n]*["']|(?:bearer|basic)\s+[^\s,;}]+|[^\s,;}&]+)
    """
)
SECRET_TOKEN = re.compile(
    r"(?i)\b(?:bearer\s+[\w./+=-]+|(?:sk|pk)-[\w-]{8,}|gh[pousr]_[\w]{8,}|github_pat_[\w_]+"
    r"|eyJ[\w-]+\.[\w-]+\.[\w-]+)\b"
)

RESET_TIMESTAMP = re.compile(
    r"(?i)\b(?:quota\s+)?reset(?:s|ted|_?at)?(?:\s+(?:at|time))?[\s:=\"']+"
    r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?"
    r"|\d{13}\b|\d{10}\b|\d\d?:\d\d(?::\d\d)?)"
)
RESET_DURATION = re.compile(
    r"(?i)\b(?:try again|retry|resets?)\s+(?:in|after)\s+"
    r"((?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?=\d|\b)[ ,]*){1,3})"
)


def redact(text: str) -> str:
    for name, value in os.environ.items():
        if len(value) >= 6 and re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", name, re.I):
            text = text.replace(value, "[REDACTED]")
    text = SECRET_FIELD.sub(r"\1[REDACTED]", text)
    return SECRET_TOKEN.sub("[REDACTED]", text)


def classify_mcode_failure(rc: int, status: str, stdout: str, stderr: str) -> str:
    if status.strip().lower() in CANCELLED_STATUSES:
        return "cancelled"
    diagnostic = f"{status}\n{stderr}\n{stdout}"
    if rc == 402 or FAILURE_PATTERNS["quota_exhausted"].search(diagnostic):
        return "quota_exhausted"
    if rc in (429, 529):
        return "rate_limited"
    for kind in ("transient_lock", "rate_limited", "timeout"):
        if FAILURE_PATTERNS[kind].search(diagnostic):
            return kind
    return "timeout" if rc == 124 else "error"


def failure_evidence(kind: str, diagnostic: str, rc: int) -> str:
    # 只保留上游诊断中命中的固定短语。任意原始载荷可能夹带未标注的凭证。
    pattern = FAILURE_PATTERNS.get(kind)
    matches = []
    if pattern is not None:
        for match in pattern.finditer(redact(diagnostic)):
            phrase = match[0]
            if phrase.lower().startswith("balance"):
                phrase = "balance … insufficient"
            elif phrase.lower().startswith("quota") and phrase.lower().endswith("reset"):
                phrase = "quota … reset"
            if phrase not in matches:
                matches.append(phrase)
    return f"rc={rc} | {', '.join(matches) or kind}"[:400]


def iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat()


def parse_timestamp(value) -> float | None:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            ts = float(value)
        elif isinstance(value, str):
            ts = datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        else:
            return None
        datetime.fromtimestamp(ts)
        return ts
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def parse_reset_estimate(text: str, now: float) -> float | None:
    if match := RESET_TIMESTAMP.search(text):
        value = match[1]
        if value.isdecimal():
            value = int(value) / (1000 if len(value) == 13 else 1)
        elif re.fullmatch(r"\d\d?:\d\d(?::\d\d)?", value):
            try:
                parts = [int(part) for part in value.split(":")]
                local = datetime.fromtimestamp(now).replace(
                    hour=parts[0], minute=parts[1], second=parts[2] if len(parts) == 3 else 0, microsecond=0,
                )
                if local.timestamp() <= now:
                    local += timedelta(days=1)
                return local.timestamp()
            except ValueError:
                return None
        ts = parse_timestamp(value)
        return ts if ts is not None and ts > now else None
    if match := RESET_DURATION.search(text):
        parts = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", match[1], re.I)
        seconds = sum(float(value) * {"h": 3600, "m": 60, "s": 1}[unit.lower()] for value, unit in parts)
        if seconds > 0:
            return parse_timestamp(now + seconds)
    return None


def count(value) -> int:
    return value if type(value) is int and value >= 0 else 0


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    total_tokens: int = 0
    thinking_tokens: int = 0
    exact: bool = False

    @classmethod
    def from_cli(cls, usage):
        if not isinstance(usage, dict):
            return cls()
        input_tokens = count(usage.get("inputTokens"))
        output_tokens = count(usage.get("outputTokens"))
        cache = count(usage.get("cacheReadTokens", usage.get("cachedReadTokens")))
        thinking = count(usage.get("thoughtTokens"))
        total = usage.get("totalTokens")
        return cls(
            input_tokens, output_tokens, cache,
            total if type(total) is int and total >= 0 else input_tokens + output_tokens + cache + thinking,
            thinking, all(type(usage.get(key)) is int and usage[key] >= 0
                          for key in ("inputTokens", "outputTokens")),
        )


@dataclass
class CallResult:
    kind: str
    output: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    duration_ms: float = 0
    evidence: str = ""
    reset_at: float | None = None
    retryable: bool = False
    attempted: bool = True
    session_id: str = ""

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


def parse_mcode_result(rc: int, stdout: str, stderr: str, elapsed_ms: float) -> CallResult:
    try:
        receipt = json.loads(stdout)
    except (ValueError, RecursionError):
        # 有的 CLI 版本会在 JSON 回执前写一行诊断。
        receipt = {}
        for line in reversed(stdout.splitlines()):
            if not line.lstrip().startswith("{"):
                continue
            try:
                candidate = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(candidate, dict) and {"output", "error", "result", "usage"} & candidate.keys():
                receipt = candidate
                break
    if not isinstance(receipt, dict):
        receipt = {}
    nested = receipt.get("result")
    if isinstance(nested, dict):
        receipt = {**receipt, **nested}
    usage = TokenUsage.from_cli(receipt.get("usage"))
    session_id = str(receipt.get("sessionId") or receipt.get("session_id") or "").strip()
    duration = receipt.get("durationMs")
    duration = duration if type(duration) in (int, float) and 0 <= duration < math.inf else elapsed_ms
    status = str(receipt.get("status") or "")
    output = receipt.get("output")
    error = receipt.get("error") or receipt.get("isError")
    status_failed = status.strip().lower() in ("error", "failed", "failure", *CANCELLED_STATUSES)
    status_failed |= any(pattern.search(status) for pattern in FAILURE_PATTERNS.values())
    if rc == 0 and isinstance(output, str) and output.strip() and not (status_failed or error):
        return CallResult("ok", output.strip(), usage, duration, session_id=session_id)
    diagnostic = f"{status}\n{stderr}\n{stdout}"
    kind = classify_mcode_failure(rc, status, stdout, stderr)
    return CallResult(
        kind, usage=usage, duration_ms=duration, evidence=failure_evidence(kind, diagnostic, rc),
        reset_at=parse_reset_estimate(diagnostic, time.time()),
        retryable=kind == "timeout" or (kind != "cancelled" and bool(TRANSIENT_ERROR.search(diagnostic))),
        session_id=session_id,
    )


def sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(fd)


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 同目录内替换，避免进程崩溃留下半个文件。
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temp, path)
            sync_directory(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def atomic_json(path: Path, value: dict) -> None:
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


@contextmanager
def readonly_db(path: Path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=DB_TIMEOUT)) as conn:
        conn.row_factory = sqlite3.Row
        yield conn


@contextmanager
def daemon_lock(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "DAEMON.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("该输出目录已有一个运行中的守护进程") from exc
        yield


def markdown_text(value) -> str:
    text = " ".join(redact(str(value)).split())
    return re.sub(r"([\\`*{}_\[\]<>|])", r"\\\1", text)


def nonnegative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("须为非负整数")
    return number
