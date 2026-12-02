"""离线 QR Code Model 2 编码与飞书官方设备授权会话。"""
from __future__ import annotations

import base64
import math
import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from itertools import groupby
from urllib.parse import unquote, urlsplit

import httpx


# ISO/IEC 18004 Level M：每个版本的数据码字总数、块数、每块纠错码字数。
_QR_BLOCKS = (
    (16, 1, 10), (28, 1, 16), (44, 1, 26), (64, 2, 18), (86, 2, 24),
    (108, 4, 16), (124, 4, 18), (154, 4, 22), (182, 5, 22), (216, 5, 26),
)
_ALIGNMENT_CENTERS = (
    (), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34),
    (6, 22, 38), (6, 24, 42), (6, 26, 46), (6, 28, 50),
)
_MASKS = (
    lambda row, col: (row + col) % 2 == 0,
    lambda row, col: row % 2 == 0,
    lambda row, col: col % 3 == 0,
    lambda row, col: (row + col) % 3 == 0,
    lambda row, col: (row // 2 + col // 3) % 2 == 0,
    lambda row, col: row * col % 2 + row * col % 3 == 0,
    lambda row, col: (row * col % 2 + row * col % 3) % 2 == 0,
    lambda row, col: ((row + col) % 2 + row * col % 3) % 2 == 0,
)


def _bits(value, width):
    return [(value >> bit) & 1 for bit in range(width - 1, -1, -1)]


def _gf_multiply(left, right):
    result = 0
    while right:
        if right & 1:
            result ^= left
        right >>= 1
        left <<= 1
        if left & 0x100:
            left ^= 0x11D
    return result


def _rs_generator(degree):
    coefficients = [1]
    root = 1
    for _ in range(degree):
        coefficients.append(0)
        for index in range(len(coefficients) - 1, 0, -1):
            coefficients[index] ^= _gf_multiply(coefficients[index - 1], root)
        root = _gf_multiply(root, 2)
    return coefficients


def _qr_data_bits(payload, count_width, data_size, block_count, ecc_size):
    capacity = data_size * 8
    bits = _bits(0b0100, 4) + _bits(len(payload), count_width)
    for byte in payload:
        bits.extend(_bits(byte, 8))
    bits.extend([0] * min(4, capacity - len(bits)))
    bits.extend([0] * (-len(bits) % 8))
    data = [sum(bit << (7 - shift) for shift, bit in enumerate(bits[offset:offset + 8]))
            for offset in range(0, len(bits), 8)]
    data.extend(0xEC if index % 2 == 0 else 0x11 for index in range(data_size - len(data)))

    short_size, long_count = divmod(data_size, block_count)
    generator = _rs_generator(ecc_size)
    data_blocks, ecc_blocks = [], []
    offset = 0
    for block_index in range(block_count):
        length = short_size + (block_index >= block_count - long_count)
        block = data[offset:offset + length]
        offset += length
        data_blocks.append(block)
        remainder = block + [0] * ecc_size
        for index in range(length):
            factor = remainder[index]
            for degree, coefficient in enumerate(generator):
                remainder[index + degree] ^= _gf_multiply(coefficient, factor)
        ecc_blocks.append(remainder[length:])

    bits = []
    for blocks in (data_blocks, ecc_blocks):
        for index in range(max(map(len, blocks))):
            for block in blocks:
                if index < len(block):
                    bits.extend(_bits(block[index], 8))
    return bits


def _bch(value, generator, degree):
    shifted = value << degree
    remainder = shifted
    while remainder.bit_length() > degree:
        remainder ^= generator << (remainder.bit_length() - degree - 1)
    return shifted | remainder


def _format_modules(size):
    # 两份 Format Info 均从最低有效位开始排列，不含固定深色模块。
    first = ([(row, 8) for row in range(6)] + [(7, 8), (8, 8), (8, 7)]
             + [(8, col) for col in range(5, -1, -1)])
    second = ([(8, col) for col in range(size - 1, size - 9, -1)]
              + [(row, 8) for row in range(size - 7, size)])
    return first + second


def _qr_template(version):
    size = 4 * version + 17
    matrix = [[None] * size for _ in range(size)]
    for index in range(size):
        matrix[6][index] = matrix[index][6] = index % 2 == 0

    finders = ((3, 3), (3, size - 4), (size - 4, 3))
    for row, col in finders:
        for y in range(max(row - 4, 0), min(row + 5, size)):
            for x in range(max(col - 4, 0), min(col + 5, size)):
                matrix[y][x] = max(abs(row - y), abs(col - x)) not in (2, 4)

    centers = _ALIGNMENT_CENTERS[version - 1]
    finder_corners = {(6, 6), (6, size - 7), (size - 7, 6)}
    for row in centers:
        for col in centers:
            if (row, col) not in finder_corners:
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        matrix[row + dy][col + dx] = max(abs(dy), abs(dx)) != 1

    for row, col in _format_modules(size):
        matrix[row][col] = False
    matrix[size - 8][8] = True

    if version >= 7:
        version_bits = _bch(version, 0x1F25, 12)
        for index in range(18):
            y, x = divmod(index, 3)
            x += size - 11
            matrix[y][x] = matrix[x][y] = bool(version_bits & (1 << index))
    return matrix


def _qr_penalty(matrix):
    size = len(matrix)
    penalty = 0
    for line in (*matrix, *zip(*matrix)):
        runs = [(color, sum(1 for _ in group)) for color, group in groupby(line)]
        # N1：连续五个同色模块扣 3 分，此后每多一个再扣 1 分。
        penalty += sum(length - 2 for _, length in runs if length >= 5)
        # N3：检查 1:1:3:1:1 的定位图形比例，符号边界外视作浅色。
        if runs[0][0]:
            runs.insert(0, (False, 0))
        if runs[-1][0]:
            runs.append((False, 0))
        lengths = [length for _, length in runs]
        lengths[0] += size
        lengths[-1] += size
        for index in range(1, len(lengths) - 5, 2):
            unit = lengths[index]
            if lengths[index + 1:index + 5] == [unit, unit * 3, unit, unit]:
                before, after = lengths[index - 1], lengths[index + 5]
                penalty += 40 * (int(before >= unit * 4 and after >= unit)
                                 + int(after >= unit * 4 and before >= unit))

    # N2：每个同色 2×2 方块扣 3 分。N4：深色比例每偏离 50% 一档扣 10 分。
    penalty += 3 * sum(matrix[y][x] == matrix[y + 1][x] == matrix[y][x + 1] == matrix[y + 1][x + 1]
                       for y in range(size - 1) for x in range(size - 1))
    total = size * size
    dark = sum(map(sum, matrix))
    penalty += 10 * ((abs(dark * 20 - total * 10) + total - 1) // total - 1)
    return penalty


def encode_qr_matrix(text: str) -> list[list[bool]]:
    """以 UTF-8 Byte Mode 和 Level M 编码，返回不含静区的最小版本矩阵。"""
    payload = text.encode("utf-8")
    for version, (data_size, block_count, ecc_size) in enumerate(_QR_BLOCKS, start=1):
        count_width = 8 if version <= 9 else 16
        if 4 + count_width + len(payload) * 8 <= data_size * 8:
            break
    else:
        raise ValueError("内容超过 QR Code Version 10-M 的容量")

    data_bits = iter(_qr_data_bits(payload, count_width, data_size, block_count, ecc_size))
    template = _qr_template(version)
    size = len(template)
    coordinates = []
    right = size - 1
    going_up = True
    while right >= 1:
        if right == 6:
            right -= 1
        rows = range(size - 1, -1, -1) if going_up else range(size)
        for y in rows:
            for x in (right, right - 1):
                if template[y][x] is None:
                    coordinates.append((y, x, bool(next(data_bits, 0))))
        right -= 2
        going_up = not going_up

    format_positions = _format_modules(size)
    best_matrix, best_penalty = [], math.inf
    for mask_id, mask in enumerate(_MASKS):
        matrix = [row.copy() for row in template]
        for y, x, dark in coordinates:
            matrix[y][x] = dark ^ mask(y, x)
        # Level M 的格式位是 00，掩码编号占低 3 位。
        format_bits = _bch(mask_id, 0x537, 10) ^ 0x5412
        for index, (y, x) in enumerate(format_positions):
            matrix[y][x] = bool(format_bits & (1 << (index % 15)))
        score = _qr_penalty(matrix)
        if score < best_penalty:
            best_matrix, best_penalty = matrix, score
    return best_matrix


def qr_svg_data_uri(text: str) -> str:
    """生成带 4 模块白色静区的 SVG data URI。"""
    matrix = encode_qr_matrix(text)
    size = len(matrix) + 8
    paths = []
    for y, row in enumerate(matrix, start=4):
        x = 4
        for dark, group in groupby(row):
            length = sum(1 for _ in group)
            if dark:
                paths.append(f"M{x} {y}h{length}v1h-{length}z")
            x += length
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
           f'shape-rendering="crispEdges"><rect width="{size}" height="{size}" fill="#ffffff"/>'
           f'<path fill="#111111" d="{"".join(paths)}"/></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii")


_REGISTRATION_URLS = {
    "feishu": "https://accounts.feishu.cn/oauth/v1/app/registration",
    "lark": "https://accounts.larksuite.com/oauth/v1/app/registration",
}
_VERIFICATION_DOMAINS = ("feishu.cn", "larksuite.com", "larkoffice.com")
_DNS_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")
_SCAN_MESSAGE = "请使用手机「飞书 App → 扫一扫」扫描二维码并在手机端确认"
_WAIT_MESSAGE = "等待手机飞书扫码并确认创建机器人…"
_APPLY_MESSAGE = "正在保存飞书机器人配置…"
_MISSING_MESSAGE = "扫码会话不存在或已过期，请重新生成二维码"
_EXPIRED_MESSAGE = "二维码已过期，请重新发起扫码配置"
_CREATED_MESSAGE = "飞书机器人已在手机端确认创建"
_CONNECTOR_SUMMARY_FIELDS = {
    "state", "mode", "active", "connecting", "stopping", "started_at", "last_poll_at",
    "messages_handled", "last_error",
}


class FeishuQRStartError(Exception):
    """仅包含可直接返回给用户的错误文案。"""


class FeishuQRBusyError(FeishuQRStartError):
    """同时进行的扫码配置已达上限。"""


def _registration_http(url, *, data, timeout):
    # transport 直接发请求，不处理重定向，也不记录表单和响应内容。
    request = httpx.Request("POST", url, data=data,
                            extensions={"timeout": httpx.Timeout(timeout).as_dict()})
    with httpx.HTTPTransport(trust_env=False) as transport:
        response = transport.handle_request(request)
        try:
            if response.is_redirect:
                return response.status_code, {}
            response.read()
            return response.status_code, response.json()
        finally:
            response.close()


def _verification_url(value):
    if not isinstance(value, str) or any(not char.isprintable() or char.isspace() or char == "\\"
                                        for char in value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        valid_port = parts.port != 0
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.username is None and parts.password is None
            and valid_port and bool(_DNS_NAME.fullmatch(host))
            and any(host == domain or host.endswith("." + domain) for domain in _VERIFICATION_DOMAINS))


def _credential(value):
    if isinstance(value, str) and value and value == value.strip() and value.isprintable():
        return value
    return ""


@dataclass(repr=False)
class _QRSession:
    brand: str
    auto_start: bool
    device_code: str
    expires_at: float
    interval: int
    next_poll_at: float
    polling: bool = False
    applying: bool = False


class FeishuQROnboardingManager:
    """同步、线程安全的设备授权管理器，供本机路由在线程池中调用。

    http_fn 接收 URL、data、timeout，返回 (HTTP 状态码, JSON 对象)。
    """

    def __init__(self, http_fn=None, *, clock=None):
        self._http_fn = _registration_http if http_fn is None else http_fn
        self._clock = time.monotonic if clock is None else clock
        self._lock = threading.Lock()
        self._starting = 0
        self._sessions: dict[str, _QRSession] = {}
        self._terminal: OrderedDict[str, dict] = OrderedDict()

    def _request(self, brand, **data):
        try:
            status, body = self._http_fn(_REGISTRATION_URLS[brand], data=data, timeout=12)
            if type(status) is int and isinstance(body, dict):
                return status, body
        except Exception:
            # 请求、解析异常可能携带设备码或上游签发的密钥。
            pass
        return 0, {}

    def start(self, brand="feishu", auto_start=True):
        if brand not in ("feishu", "lark"):
            raise FeishuQRStartError("请选择有效的飞书品牌")
        with self._lock:
            now = self._clock()
            for session_id, session in list(self._sessions.items()):
                if not session.applying and now >= session.expires_at:
                    self._finish(session_id, "expired", _EXPIRED_MESSAGE)
            if len(self._sessions) + self._starting >= 8:
                raise FeishuQRBusyError("正在进行的扫码配置过多，请取消一个会话或稍后重试")
            self._starting += 1
        session = None
        try:
            response, session = self._start(brand, auto_start)
            return response
        finally:
            with self._lock:
                if session is not None:
                    self._sessions[response["session_id"]] = session
                self._starting -= 1

    def _start(self, brand, auto_start):
        status, init = self._request(brand, action="init")
        if status != 200:
            raise FeishuQRStartError("无法连接飞书扫码注册服务，请稍后重试")
        methods = init.get("supported_auth_methods")
        if not isinstance(methods, list) or "client_secret" not in methods:
            raise FeishuQRStartError("飞书扫码注册服务暂不支持应用密钥授权")

        status, data = self._request(brand, action="begin", archetype="PersonalAgent",
                                     auth_method="client_secret", request_user_info="open_id")
        now = self._clock()
        if status != 200:
            raise FeishuQRStartError("飞书暂时无法创建扫码会话，请稍后重试")
        device_code = _credential(data.get("device_code"))
        user_code = _credential(data.get("user_code"))
        verification_uri = data.get("verification_uri")
        verification_uri_complete = data.get("verification_uri_complete")
        expires_in, interval = data.get("expires_in"), data.get("interval")
        if (not device_code or not user_code or not _verification_url(verification_uri)
                or not _verification_url(verification_uri_complete)
                or any(device_code in unquote(value) for value in (user_code, verification_uri, verification_uri_complete))
                or type(expires_in) is not int or not 0 < expires_in <= (1 << 53) - 1
                or type(interval) is not int or not 0 < interval <= expires_in):
            raise FeishuQRStartError("飞书扫码注册服务返回了无效的会话信息")
        try:
            svg = qr_svg_data_uri(verification_uri_complete)
        except ValueError:
            raise FeishuQRStartError("飞书返回的扫码地址无法生成二维码") from None

        session = _QRSession(brand, auto_start, device_code, now + expires_in, interval, now)
        response = {"status": "pending", "session_id": secrets.token_urlsafe(18), "brand": brand,
                    "user_code": user_code, "verification_uri": verification_uri,
                    "verification_uri_complete": verification_uri_complete, "qr_svg_data_uri": svg,
                    "interval": interval, "expires_in": expires_in, "message": _SCAN_MESSAGE}
        return response, session

    @staticmethod
    def _pending(session_id, interval, message=_WAIT_MESSAGE):
        return {"status": "pending", "session_id": session_id, "interval": interval, "message": message}

    def _missing_or_terminal(self, session_id):
        result = self._terminal.get(session_id)
        if result is None:
            return {"status": "not_found", "session_id": session_id, "message": _MISSING_MESSAGE}
        # 摘要内的连接器状态也需要独立拷贝，避免后续查询被调用者改写。
        return self._copy_summary(result)

    @staticmethod
    def _copy_summary(result):
        summary = dict(result)
        if "connector" in summary:
            summary["connector"] = dict(summary["connector"])
        return summary

    def _finish(self, session_id, status, message, **summary):
        session = self._sessions.pop(session_id)
        session.device_code = ""
        result = {"status": status, "session_id": session_id, "message": message, **summary}
        self._terminal[session_id] = result
        if len(self._terminal) > 32:
            self._terminal.popitem(last=False)
        return self._copy_summary(result)

    def poll(self, session_id, *, on_complete=None):
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return self._missing_or_terminal(session_id)
            if session.applying:
                return self._pending(session_id, 1, _APPLY_MESSAGE)
            now = self._clock()
            if now >= session.expires_at:
                return self._finish(session_id, "expired", _EXPIRED_MESSAGE)
            wait = math.ceil(session.next_poll_at - now)
            if session.polling or wait > 0:
                return self._pending(session_id, max(1, wait))
            session.polling = True
            session.next_poll_at = now + session.interval
            device_code = session.device_code

        status, data = self._request(session.brand, action="poll", device_code=device_code)
        with self._lock:
            if session_id not in self._sessions:
                return self._missing_or_terminal(session_id)
            session.polling = False
            now = self._clock()
            if now >= session.expires_at:
                return self._finish(session_id, "expired", _EXPIRED_MESSAGE)
            error = data.get("error")
            if status == 200 or 400 <= status < 500:
                if error == "access_denied":
                    return self._finish(session_id, "denied", "您已在飞书端取消或拒绝授权")
                if error == "expired_token":
                    return self._finish(session_id, "expired", _EXPIRED_MESSAGE)
                if error == "slow_down":
                    session.interval = min(session.interval + 5, 30)
                    session.next_poll_at = now + session.interval
                    return self._pending(session_id, session.interval)
                if error == "authorization_pending" or data.get("code") == 20094:
                    return self._pending(session_id, session.interval)

            app_id = _credential(data.get("client_id"))
            app_secret = _credential(data.get("client_secret"))
            if status != 200 or error or not app_id or not app_secret or app_secret == "***":
                return self._pending(session_id, session.interval, "暂时无法查询飞书授权状态，将稍后重试")

            user_info = data.get("user_info")
            open_id = _credential(user_info.get("open_id")) if isinstance(user_info, dict) else ""
            open_id = open_id or _credential(data.get("open_id"))
            if device_code in app_id or app_secret in app_id:
                return self._finish(session_id, "error", "飞书返回了无效的机器人凭证，请重新扫码配置")
            if device_code in open_id or app_secret in open_id:
                open_id = ""
            brand = data.get("tenant_brand")
            if brand not in ("feishu", "lark"):
                brand = session.brand
            session.device_code = ""
            session.applying = True

        # 先认领本次完成，再释放会话锁执行磁盘和连接器操作。
        try:
            result = (on_complete(app_id=app_id, app_secret=app_secret, open_id=open_id, brand=brand,
                                  auto_start=session.auto_start) if on_complete else {}) or {}
            message = result.get("message")
            if not isinstance(message, str) or any(secret in message for secret in (device_code, app_secret)):
                message = _CREATED_MESSAGE
            connector = {}
            for key, value in result.get("connector", {}).items():
                if key not in _CONNECTOR_SUMMARY_FIELDS:
                    continue
                if value is None or type(value) in (int, float, bool):
                    connector[key] = value
                elif isinstance(value, str) and device_code not in value and app_secret not in value:
                    connector[key] = value
            whitelist_added = result.get("whitelist_added") is True
        except Exception:
            with self._lock:
                return self._finish(session_id, "error", "飞书机器人已创建，但保存本机配置失败，请重新扫码配置")

        with self._lock:
            return self._finish(session_id, "completed", message, app_id=app_id, open_id=open_id,
                                whitelist_added=whitelist_added, connector=connector)

    def cancel(self, session_id):
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return self._missing_or_terminal(session_id)
            if session.applying:
                return self._pending(session_id, 1, _APPLY_MESSAGE)
            return self._finish(session_id, "cancelled", "已取消飞书扫码配置")
