"""A-039-3：安全失败记录和绑定原问题的新一轮重试。"""
import re
import urllib.error

FAILED_TEXT = "本次未生成回答。问题和检索资料已保存，请检查当前模型后手动重试。"
INCOMPLETE = {"failed", "interrupted", "stopped", "truncated"}
TRUNCATED_NOTICE = "\n\n---\n\n⚠️ **回答因输出长度上限被截断**，以上内容未完成；请检查输出上限或调整问题后手动重试。"


def failure_state(error, has_partial=False):
    """输出上限与连接中断分开；只保存已归一化的安全诊断。"""
    if public_failure(error).summary["code"] == "output_limit":
        return "truncated"
    return "interrupted" if has_partial else "failed"


class GenerationError(str):
    """兼容既有 error 字符串，同时携带可持久化的安全诊断。"""
    def __new__(cls, message, code="generation_failed", http_status=None):
        value = super().__new__(cls, message)
        value.summary = {"code": code, "http_status": http_status, "message": message}
        return value


class StreamUnavailable(RuntimeError):
    """未调用模型前发现没有流式能力，可回落非流式。"""


class ModelGenerationFailed(RuntimeError):
    """抛出已归一化失败；字符串对象仍用于现有返回协议。"""
    def __init__(self, failure):
        super().__init__(str(failure))
        self.failure = failure


def _classify_failure_detail(error) -> GenerationError:
    status, current, seen = None, error, set()
    for _ in range(4):
        if not isinstance(current, BaseException) or id(current) in seen:
            break
        seen.add(id(current))
        if isinstance(current, urllib.error.HTTPError):
            status = current.code
            break
        current = current.__cause__
    detail = str(error or "")
    if status is None:
        match = re.match(r"HTTP ([0-9]{3}) @ ", detail)
        if match:
            status = int(match[1])
    if status == 429:
        return GenerationError("服务限流或额度不足（429），请稍后手动重试或检查服务商额度。", "rate_limited", status)
    if status in {401, 403} or (status is None and re.search(r"\b401\b|Unauthorized", detail)):
        return GenerationError(f"API Key 或访问权限被拒绝（{status or 401}），请在设置中检查当前服务凭证。", "auth_failed", status or 401)
    if status == 404 or (status is None and re.search(r"\b404\b|Not Found", detail)):
        return GenerationError("端点或模型不存在（404），请检查 Base URL 的 /v1 层级及模型名。", "not_found", status or 404)
    if status is not None:
        return GenerationError(f"模型服务返回 HTTP {status}，本轮已停止；请检查服务状态后手动重试。", "provider_error", status)
    lowered = detail.lower()
    if any(marker in lowered for marker in (
        "quota_exhausted", "quota_exceeded", "insufficient_quota", "usage_limit", "用量上限", "(2056)", "配额已达上限",
    )):
        return GenerationError("模型服务额度已用尽（配额上限），请等待重置或切换模型后手动重试。", "quota_exhausted")
    if any(marker in lowered for marker in ("rate_limited", "too many requests", "触发限流")):
        return GenerationError("服务限流或请求过于频繁，请稍后手动重试。", "rate_limited")
    if any(marker in lowered for marker in ("invalid_model", "unknown model", "未提供请求的模型配置", "模型名无效")):
        return GenerationError("当前配置的模型名不被该服务识别，请在设置中重新选择可用模型。", "not_found")
    if any(marker in lowered for marker in ("sqlite_busy", "database is locked", "本地会话库繁忙")):
        return GenerationError("本地 CLI 会话库正忙（并发锁冲突），请稍后手动重试。", "busy")
    if "timed out" in lowered or "timeout" in lowered:
        return GenerationError("生成超时，内容未完成；请检查输出上限或服务状态后手动重试。", "timeout")
    if "Connection refused" in detail or "urlopen error" in detail:
        return GenerationError("连不上模型服务，请检查地址、端口或服务是否启动。", "connection_failed")
    if detail == "output_limit":
        return GenerationError("回答达到输出上限，内容未完成；请检查输出上限或调整问题后手动重试。", "output_limit")
    if detail == "empty_reply":
        return GenerationError("模型未返回有效正文，请检查模型后手动重试。", "empty_reply")
    return GenerationError("本轮生成失败，未取得完整回答；请检查当前模型后手动重试。")


def public_exception_failure(error: BaseException) -> GenerationError:
    """专用于异常对象的脱敏分类，不回传原始异常文本。"""
    if isinstance(error, ModelGenerationFailed):
        return error.failure
    return _classify_failure_detail(error)


def public_failure(error):
    if isinstance(error, ModelGenerationFailed):
        return error.failure
    if isinstance(error, GenerationError):
        return error
    return _classify_failure_detail(error)


def prompt_messages(messages):
    """未完成助手内容可查看，但不能作为下一轮已成立的回答。"""
    return [m for m in (messages or []) if not (m.get("role") == "assistant"
            and m.get("generation_status") in INCOMPLETE)]


def resolve_retry(session, binding):
    from app.backend.session import message_snapshot, message_fingerprint
    if not isinstance(binding, dict) or type(binding.get("index")) is not int:
        raise ValueError("缺少有效重试定位")
    messages = (session or {}).get("messages") or []
    index = binding["index"]
    if index < 1 or index != len(messages) - 1:
        raise LookupError("会话已继续或回复已删除，请重新打开会话")
    failed, user = messages[index], messages[index - 1]
    request = failed.get("generation_request")
    if (failed.get("role") != "assistant" or failed.get("generation_status") not in {"failed", "interrupted", "truncated"}
            or binding.get("expected") != message_snapshot(failed)
            or not isinstance(request, dict) or request != binding.get("expected_request")):
        raise LookupError("失败回复或重试范围已改变，请重新打开会话")
    if (user.get("role") != "user" or request.get("user_fingerprint") != message_fingerprint(user)
            or request.get("message") != user.get("content")):
        raise LookupError("原问题已改变，请重新打开会话")
    if 'research_project_id' in request:
        scope = session.get('research_project')
        current_project = scope.get('id', '') if isinstance(scope, dict) else ''
        if request['research_project_id'] != current_project:
            raise LookupError('课题会话的绑定已改变，本次没有重试')
    return {k: request.get(k) for k in ("message", "temperature", "web_search", "thinking", "paper_id", "section", "ccf_only")}
