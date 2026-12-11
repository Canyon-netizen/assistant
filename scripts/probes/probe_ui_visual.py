#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**经典面板视觉探针** —— 真浏览器 · 真后端 · 真语料。

现行 Nexus 工作台使用 harness/apps/web/tests/nexus-paper-stats.e2e.ts
与 nexus-paper-search.e2e.ts 验证实际页面。

## 它回答什么

⚠⚠ 账本 §2.4 最后一行标着 ⛔「**浏览器级点击**这一层**至今没人验过**」，
D20 的处方③ 写着「视觉层（排版 / 错位 / 真浏览器里长什么样）**仍然验不到**」。

⚖ 本仓关于面板已经有**两层**证据：

| 层 | 在哪 | 验的是什么 | 验不到什么 |
|---|---|---|---|
| **数据层** | `app/frontend/tests/papers_panel_real_corpus.probe.mjs` | 真后端 + 真语料 ⇒ **逐字取载荷** | 界面上**长什么样** |
| **逻辑层** | 一堆 `app/frontend/tests/*.test.mjs`（jsdom 桩） | 渲染函数**吐什么** | **排版**（jsdom 没有布局 ⇒ `getBoundingClientRect()` 恒为 0） |

⇒ ⇒ 「**元素在 DOM 里**」与「**用户看得见**」在那一层**长得一模一样**
⇒ ⇒ 而「**藏起来但还在**」正是界面那一族最常见的病（`display:none` · 零尺寸 · 被裁掉）

⚖⇒⇒ **本探针补的就是这一层**：
**真浏览器**（Chromium + CDP，**零新依赖**）⇒ **真截屏** + **真量可见性**。

## 怎么跑

    # ① 先起一个后端（真库 ⇒ 真语料）
    APP_PORT=7860 .venv/bin/python -m app.backend.server &

    # ② 跑探针
    .venv/bin/python scripts/probes/probe_ui_visual.py \
        --base-url http://127.0.0.1:7860 \
        --out-dir .runtime/ui_visual \
        --json-out .runtime/ui_visual.json

    # ③ 只验最脆的那部分（**不需要浏览器** ⇒ CI 也能跑）
    .venv/bin/python scripts/probes/probe_ui_visual.py --self-check

⚖⚠ **口径写在脸上**：产物里带**用的是哪个库**（路径 + 篇数 + 块数）
⇒ ⇒ 「副本上的结论不能当真库结论引用」（账本 D19）。

## 三条纪律

⚖ ① **量不到 ≠ 验过了**：找不到浏览器 ⇒ **判红**（⛔ 不许悄悄退出 0 —— 照 D21）。
⚖ ② **「没跑浏览器」写在脸上**：`--self-check` 的输出里必须写明它**没碰浏览器**。
⚖ ③ **不许退化成数据层**：必须**真截屏** + **真量可见性**
   ⇒ ⇒ 判据 `tests/e1/test_ui_visual_channel.py::test_T5_不许退化成数据层` 盯着这件事。

## ⚠ 变异：`--mutate hide:#papers-debts`

⚖⚠ **「全绿」说明不了任何问题**，除非能证明它还会红。
⚖ 这一层的变异必须**是视觉的**：把某个元素 `display:none`
⇒ ⇒ **它在 DOM 里，但用户看不见** ⇒ ⇒ 探针必须报「不可见」
⇒ ⇒ 而这正是 jsdom 那一层**天然看不见**的东西。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.probes.browser_env import find_chromium, launch_flags  # noqa: E402

#: 界面四件事 ⇒ 各自在**渲染后**的 DOM 里住在哪
#:
#: ⚖⚠⚠ **「有字」不等于「有内容」** —— 这是本探针自己踩过的坑（2026-10-23 首跑实测）：
#:   ① 那一格在**统计还没加载完**时显示的是「库统计：读取中…」
#:   ⇒ ⇒ 第一版探针只判「有字」⇒ ⇒ **把加载占位符当成了真结果报绿**（假绿）
#:   ⇒ ⇒ 所以每一件事都要带**就绪判据**：
#:     · `ready` ⇒ 必须**出现**的字（真结果的特征）
#:     · `busy`  ⇒ **还在加载 / 读不到**的字（出现了就说明还没好）
#:   ⇒ ⇒ 读不到 ⇒ **判红**（⛔ 不许拿占位符充数）
THINGS: Tuple[Tuple[str, str, str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    ("① 库里有什么", "#papers-stats", "统计行（篇数 / 分档 / 缺向量）",
     ("篇",), ("读取中", "库统计：—")),
    ("② 搜到了什么", "#papers-hit-info", "命中判决（多少篇正文命中 · 为什么）",
     ("命中",), ()),
    ("③ 今天新来了什么", "#papers-pull-status", "拉取记录说的是不是当前这个库",
     (), ("读取中",)),
    ("④ 库里还有什么问题", "#papers-debts", "四笔欠账（引用 / 正文 / 向量 / 空间）",
     ("库里还有什么问题",), ("正在盘点", "算不出来")),
)

#: ⛔ **不许**出现在界面上的假话（④ 那一格）
_LIE_MARKERS = ("没有欠账", "一切正常", "无欠账")

_DEFAULT_QUERY = "reinforcement learning"


# ────────────────────────── 纯函数（自检单测的就是它们） ──────────────

def encode_frame(payload: bytes, opcode: int = 0x1, mask: bool = True) -> bytes:
    """WebSocket 帧（RFC 6455）—— **纯函数** ⇒ 自检能单测它。

    ⚖⚠ **帧头那 4 个 bit 写错一位 ⇒ 真浏览器那一步永远收不到回应**
    ⇒ ⇒ 而 CI 上没有浏览器 ⇒ ⇒ **没有自检就没人发现**
    ⇒ ⇒ 所以这一段刻意做成纯函数（不碰 socket）。
    """
    head = bytearray()
    head.append(0x80 | opcode)              # FIN=1
    length = len(payload)
    mask_bit = 0x80 if mask else 0x00
    if length < 126:
        head.append(mask_bit | length)
    elif length < 65536:
        head.append(mask_bit | 126)
        head += struct.pack("!H", length)
    else:
        head.append(mask_bit | 127)
        head += struct.pack("!Q", length)
    if not mask:
        return bytes(head) + payload
    key = os.urandom(4)
    masked = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(head) + key + masked


def decode_frames(buf: bytes) -> Tuple[List[Tuple[bool, int, bytes]], bytes]:
    """从缓冲区里解出**完整**的帧 ⇒ `(帧列表, 余下的字节)` —— **纯函数**。"""
    out: List[Tuple[bool, int, bytes]] = []
    i = 0
    while len(buf) - i >= 2:
        b0, b1 = buf[i], buf[i + 1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        j = i + 2
        if length == 126:
            if len(buf) - j < 2:
                break
            length = struct.unpack("!H", buf[j:j + 2])[0]
            j += 2
        elif length == 127:
            if len(buf) - j < 8:
                break
            length = struct.unpack("!Q", buf[j:j + 8])[0]
            j += 8
        key = b""
        if masked:
            if len(buf) - j < 4:
                break
            key = buf[j:j + 4]
            j += 4
        if len(buf) - j < length:
            break
        payload = buf[j:j + length]
        j += length
        if masked:
            payload = bytes(b ^ key[k % 4] for k, b in enumerate(payload))
        out.append((fin, opcode, payload))
        i = j
    return out, buf[i:]


def judge_visibility(m: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    """由**测量结果**判「用户看得见吗」—— **纯函数** ⇒ 自检能单测它。

    ⚖⚠ **这就是 jsdom 那一层做不到的那件事**：
    jsdom 没有布局 ⇒ `getBoundingClientRect()` 恒为 0 ⇒
    「在 DOM 里」与「看得见」**分不开** ⇒ ⇒ 这里靠**真浏览器算出来的**矩形判。
    """
    if not m:
        return False, "元素不存在（DOM 里就没有）"
    rect = m.get("rect") or {}
    w = float(rect.get("w") or 0)
    h = float(rect.get("h") or 0)
    if w <= 0 or h <= 0:
        return False, "尺寸为 0（w=%g h=%g）⇒ 它**占了零像素**" % (w, h)
    if m.get("display") == "none":
        return False, "display:none（元素还在，但用户看不见）"
    if m.get("visibility") == "hidden":
        return False, "visibility:hidden"
    return True, "可见（%gx%g px @ %g,%g）" % (
        w, h, float(rect.get("x") or 0), float(rect.get("y") or 0))


# ────────────────────────── WebSocket（CDP 的那一条线） ────────────────

class _WS:
    """**最小** WebSocket 客户端（只够跟 CDP 说话）—— **只用标准库**。"""

    def __init__(self, url: str, timeout: float = 30.0) -> None:
        rest = url[5:] if url.startswith("ws://") else url[6:]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            "GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key))
        self.sock.sendall(handshake.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手失败：连接被关")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError("WebSocket 握手失败：%r" % head[:120])
        self.buf = rest
        #: ⚠⚠ **已解出来但还没读的帧** —— 见 `recv_text` 那条注释（踩过的坑）
        self._frames: List[Tuple[bool, int, bytes]] = []
        self._id = 0

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(text.encode("utf-8")))

    def recv_text(self) -> str:
        """读一条**完整**的文本消息（CDP 的**事件**也算一条）。

        ⚠⚠⚠ **踩过的坑（2026-10-23 实测）**：第一版是「一次把缓冲区里所有帧
        都解出来 ⇒ 返回**第一帧** ⇒ 其余帧**被丢掉**」⇒ ⇒ 表现是
        **`Target.attachToTarget` 之后无限等待** ⇒ ⇒ 因为 CDP 会**先发一条
        `Target.attachedToTarget` 事件、再发回应** ⇒ ⇒ 回应被吞掉了。
        ⚖⇒⇒ 所以：**解出来的帧要排队**（`self._frames`）⇒ 一条一条取。
        """
        payload = b""
        while True:
            if not self._frames:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise RuntimeError("WebSocket 连接被关")
                frames, self.buf = decode_frames(self.buf + chunk)
                self._frames.extend(frames)
                continue
            fin, opcode, data = self._frames.pop(0)
            if opcode == 0x9:          # ping ⇒ 回 pong
                self.sock.sendall(encode_frame(data, opcode=0xA))
                continue
            if opcode == 0x8:          # close
                raise RuntimeError("WebSocket 被对端关闭")
            payload += data
            # 分片：接着收 continuation（opcode 0x0）
            while not fin:
                if not self._frames:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        raise RuntimeError("WebSocket 连接被关")
                    frames, self.buf = decode_frames(self.buf + chunk)
                    self._frames.extend(frames)
                    continue
                fin, opcode, data = self._frames.pop(0)
                payload += data
            return payload.decode("utf-8", "replace")

    def call(self, method: str, params: Optional[Dict[str, Any]] = None,
             session: Optional[str] = None, timeout: float = 60.0) -> Dict[str, Any]:
        """发一条 CDP 命令 ⇒ 等它的回应（**事件**顺带丢掉）。"""
        self._id += 1
        mid = self._id
        msg: Dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.send_text(json.dumps(msg))
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = json.loads(self.recv_text())
            if data.get("id") == mid:
                if "error" in data:
                    raise RuntimeError("CDP %s → %s" % (method, data["error"]))
                return data.get("result", {})
        raise TimeoutError("CDP %s 超时（%.0f s）" % (method, timeout))

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ────────────────────────── 浏览器进程 ─────────────────────────────────

class _Browser:
    """起一个 Chromium（**headless shell** 优先）⇒ 用 CDP 驱动它。"""

    def __init__(self, binary: Path, profile: Path) -> None:
        self.binary = binary
        self.profile = profile
        self.proc: Optional[subprocess.Popen] = None
        self.ws: Optional[_WS] = None
        self.session: Optional[str] = None
        self.version = ""

    def __enter__(self) -> "_Browser":
        self.profile.mkdir(parents=True, exist_ok=True)
        # ⚠⚠ `start_new_session=True` ⇒ ⇒ 浏览器**自成一个进程组**
        # ⇒ ⇒ 收尾时可以**整组**收（见 `__exit__`）
        # ⇒ ⇒ 不然它 fork 出来的子进程会留下来占着端口
        # （⚠ 实测 2026-10-23：不这么做 ⇒ 每次跑完都**漏一个 Chromium**）
        self.proc = subprocess.Popen(
            [str(self.binary)] + launch_flags(self.profile),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True)
        port_file = self.profile / "DevToolsActivePort"
        deadline = time.time() + 30
        while time.time() < deadline and not port_file.exists():
            if self.proc.poll() is not None:
                out = b""
                if self.proc.stdout:
                    out = self.proc.stdout.read() or b""
                raise RuntimeError("浏览器**自己退了**（退出码 %s）：\n%s"
                                   % (self.proc.returncode,
                                      out.decode("utf-8", "replace")[-1500:]))
            time.sleep(0.2)
        if not port_file.exists():
            raise RuntimeError("浏览器没在 30 s 内报出 DevTools 端口")
        port = int(port_file.read_text(encoding="utf-8").splitlines()[0])
        # ⚠⚠ **端口文件先落、HTTP 后起**（实测 2026-10-23：第一版直接读一次
        #   ⇒ `URLError: [Errno 61] Connection refused` ⇒ ⇒ 竞态）
        #   ⇒ ⇒ 所以这里**重试**到真能连上为止。
        info: Dict[str, Any] = {}
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % port,
                                            timeout=5) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        if not info:
            raise RuntimeError("浏览器起来了，但 20 s 内连不上它的 DevTools 端口 %d" % port)
        self.version = str(info.get("Browser") or "")
        self.ws = _WS(info["webSocketDebuggerUrl"])
        target = self.ws.call("Target.createTarget", {"url": "about:blank"})
        self.session = self.ws.call("Target.attachToTarget",
                                    {"targetId": target["targetId"], "flatten": True})["sessionId"]
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.ws:
            self.ws.close()
        if self.proc and self.proc.poll() is None:
            # ⚖⚠ **整组收**（浏览器会 fork 子进程 ⇒ 只杀父进程会漏）
            # ⇒ ⇒ 先 TERM，10 s 后 KILL
            # ⇒ ⇒ ⛔ 本机沙箱里 `kill` 是 EPERM ⇒ ⇒ 那时只能靠用户手动收
            #     （这一条限制本仓早就记着，见 CLAUDE.md「本会话环境的操作限制」）
            for sig, wait_s in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
                try:
                    os.killpg(os.getpgid(self.proc.pid), sig)
                except (OSError, ProcessLookupError):
                    try:
                        self.proc.terminate() if sig == signal.SIGTERM else self.proc.kill()
                    except OSError:
                        pass
                try:
                    self.proc.wait(timeout=wait_s)
                    break
                except Exception as _exc:  # noqa: BLE001
                    logger.debug("Skipped item after error in scripts/probes/probe_ui_visual.py:365: %s", _exc)
                    continue


# ────────────────────────── 页面动作 ─────────────────────────────────

def _eval(ws: _WS, session: str, expression: str, timeout: float = 60.0) -> Any:
    res = ws.call("Runtime.evaluate",
                  {"expression": expression, "returnByValue": True, "awaitPromise": True},
                  session=session, timeout=timeout)
    if res.get("exceptionDetails"):
        raise RuntimeError("页面上抛了：%s"
                           % json.dumps(res["exceptionDetails"], ensure_ascii=False)[:400])
    return res.get("result", {}).get("value")


def _wait_for(ws: _WS, session: str, expression: str, timeout: float,
              interval: float = 0.4) -> Tuple[bool, Any]:
    """轮询到表达式为真 ⇒ `(True, 值)`；超时 ⇒ `(False, 最后一次的值)`。"""
    deadline = time.time() + timeout
    last: Any = None
    while time.time() < deadline:
        last = _eval(ws, session, expression)
        if last:
            return True, last
        time.sleep(interval)
    return False, last


def _measure_js(selector: str) -> str:
    """量一个元素：**真排版**（矩形）+ 真样式 + 真文字。"""
    sel = json.dumps(selector)
    return (
        "(() => {"
        "  const el = document.querySelector(%s);"
        "  if (!el) return null;"
        "  const r = el.getBoundingClientRect();"
        "  const cs = getComputedStyle(el);"
        "  return {selector: %s,"
        "          text: (el.innerText || '').trim().slice(0, 4000),"
        "          rect: {x: r.x, y: r.y, w: r.width, h: r.height},"
        "          display: cs.display, visibility: cs.visibility, opacity: cs.opacity,"
        "          inViewport: r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth};"
        "})()" % (sel, sel))


def _ready_js(selector: str, ready_markers: Tuple[str, ...],
              busy_markers: Tuple[str, ...]) -> str:
    """「这一格**就绪**了吗」的判据（**在页面里算** ⇒ 免得来回搬文本）。

    ⚖⚠ **为什么要区分「就绪」与「有字」**（本探针自己踩过）：
    统计接口还没回来时，那一格渲染的是「库统计：读取中…」⇒ ⇒ **有字**
    ⇒ ⇒ 第一版探针把它当成真结果报了绿 ⇒ ⇒ **假绿**
    ⇒ ⇒ 所以：**真结果的特征字**（`ready`）必须出现，
    **占位符的字**（`busy`）必须不出现。
    """
    sel = json.dumps(selector)
    ready = json.dumps(list(ready_markers))
    busy = json.dumps(list(busy_markers))
    return (
        "(() => {"
        "  const el = document.querySelector(%s);"
        "  if (!el) return false;"
        "  const t = (el.innerText || '').trim();"
        "  if (!t) return false;"
        "  const ready = %s, busy = %s;"
        "  if (busy.some(w => t.includes(w))) return false;"
        "  if (!ready.length) return true;"
        "  return ready.every(w => t.includes(w));"
        "})()" % (sel, ready, busy))


# ────────────────────────── 主流程 ───────────────────────────────────

def probe(base_url: str, out_dir: Path, json_out: Path, query: str,
          wait_seconds: float, mutate: str, width: int, height: int,
          chromium_override: Optional[str]) -> Dict[str, Any]:
    """跑一遍视觉通道 ⇒ 返回**收据**（写进 `json_out`）。"""
    if chromium_override:
        candidate = Path(chromium_override).expanduser()
        if not (candidate.is_file() and os.access(str(candidate), os.X_OK)):
            print("找不到浏览器：%s（指定的那个不可执行）" % candidate)
            raise SystemExit(2)
        binary, source = candidate, "命令行指定"
    else:
        found = find_chromium()
        if not found:
            print("找不到浏览器（Chromium / Chrome）⇒ ⇒ 这次**什么都没验**")
            print("  ⇒ ⛔ 不许当成「界面验过了」")
            print("  ⇒ 装一个，或用 --chromium /path/to/chrome 指一个")
            raise SystemExit(2)
        binary, source = found

    request = urllib.request.Request(base_url.rstrip("/") + "/", headers={"Accept": "text/html"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.headers.get_content_type() == "application/json":
                entry = json.loads(response.read(65536))
                if isinstance(entry, dict) and entry.get("mode") == "api-only":
                    raise SystemExit(
                        "目标是 API-only 后端，经典文献库探针无法运行。"
                        "请使用 Nexus 工作台的浏览器测试 nexus-paper-stats.e2e.ts。"
                    )
    except (OSError, ValueError) as exc:
        raise SystemExit("无法读取视觉验收入口：%s" % exc) from None

    out_dir.mkdir(parents=True, exist_ok=True)
    # ⚖ **口径写在脸上**（照 `tests/app/test_papers_panel_real_corpus.py` 的先例）：
    #   副本上的结论**不能**当真库结论引用（账本 D19）⇒ ⇒ 所以收据里带着
    #   「这是真库还是副本」。
    corpus_kind = (os.environ.get("PANELS_CORPUS_KIND") or "").strip() or "（未标注）"
    receipt: Dict[str, Any] = {
        "tool": "scripts/probes/probe_ui_visual.py",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": base_url,
        "corpus_kind": corpus_kind,
        "browser": {"path": str(binary), "source": source},
        "viewport": {"width": width, "height": height},
        "query": query,
        "mutate": mutate or None,
        "things": {},
        "screenshots": [],
        "checks": [],
    }

    # ⚠⚠ **profile 目录不许用点开头的名字**（实测 2026-10-23）：本机沙箱
    #   **建不出** `.profile` ⇒ `PermissionError: [Errno 1] Operation not permitted`
    #   ⇒ ⇒ 同族限制还有「`/tmp` 不可写」「`kill` EPERM」那几条
    #   ⇒ ⇒ 所以这里用**普通名字**（`chromium-profile`）。
    with _Browser(binary, out_dir / "chromium-profile") as br:
        ws = br.ws
        session = br.session
        assert ws is not None and session is not None
        receipt["browser"]["version"] = br.version

        # 语料口径（**写在脸上** ⇒ 免得把副本结论当真库结论）
        try:
            with urllib.request.urlopen(base_url + "/api/papers/stats", timeout=60) as resp:
                stats = json.loads(resp.read().decode("utf-8"))
            receipt["corpus"] = {
                "db_path": stats.get("db_path"),
                "papers": stats.get("papers"),
                "chunks": stats.get("chunks"),
                "embedded": stats.get("embedded"),
            }
        except Exception as exc:  # noqa: BLE001
            receipt["corpus"] = {"error": str(exc)}

        ws.call("Page.enable", session=session)
        ws.call("Runtime.enable", session=session)
        ws.call("Emulation.setDeviceMetricsOverride",
                {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
                session=session)
        ws.call("Page.navigate", {"url": base_url + "/"}, session=session)

        ok_ready, _ = _wait_for(
            ws, session, "document.readyState === 'complete'", 30)
        receipt["checks"].append({
            "id": "V0", "name": "页面加载完成", "ok": bool(ok_ready),
            "detail": "readyState=complete" if ok_ready else "30 s 内没加载完"})

        ok_boot, _ = _wait_for(
            ws, session,
            "!!(window.Papers && window.Papers.openPanel) && !!document.getElementById('act-papers')",
            30)
        receipt["checks"].append({
            "id": "V1", "name": "应用起来了（ Papers.openPanel 在 · 文献库按钮在）",
            "ok": bool(ok_boot),
            "detail": "找到按钮" if ok_boot else "30 s 内没等到 window.Papers"})

        # ⛔ 真交互：**点那个按钮**（不是直接把 DOM 摆好）
        clicked = _eval(ws, session,
                        "(() => { const b = document.getElementById('act-papers');"
                        " if (!b) return false; b.click(); return true; })()")
        if not clicked:
            raise SystemExit(
                "目标页面没有经典文献库入口。请使用 Nexus 工作台的浏览器测试 nexus-paper-stats.e2e.ts。"
            )
        ok_panel, panel_m = _wait_for(
            ws, session,
            "(() => { const el = document.getElementById('papers-panel');"
            " if (!el) return false;"
            " const r = el.getBoundingClientRect();"
            " return !el.classList.contains('hidden') && r.width > 0 && r.height > 0; })()",
            30)
        receipt["checks"].append({
            "id": "V2", "name": "点了「文献库」之后面板真的显示出来",
            "ok": bool(clicked) and bool(ok_panel),
            "detail": "clicked=%s · 面板可见=%s" % (clicked, bool(ok_panel))})

        # ② 搜到了什么：**真打字**（走前端自己的防抖与请求）
        _eval(ws, session,
              "(() => { const el = document.getElementById('papers-search');"
              " if (!el) return false; el.value = %s;"
              " el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()"
              % json.dumps(query))

        # ③ 今天新来了什么：**点开拉取框**
        _eval(ws, session,
              "(() => { const b = document.getElementById('papers-pull-toggle');"
              " if (!b) return false; b.click(); return true; })()")

        # 变异：把某个元素**藏起来**（元素还在 DOM 里，但用户看不见）
        if mutate:
            kind, _, target = mutate.partition(":")
            if kind == "hide":
                _eval(ws, session,
                      "(() => { const s = document.createElement('style');"
                      " s.textContent = %s + '{display:none !important;}';"
                      " document.head.appendChild(s); return true; })()"
                      % json.dumps(target))
                receipt["checks"].append({
                    "id": "M0", "name": "已注入视觉变异（把 %s 藏起来）" % target,
                    "ok": True, "detail": mutate})

        # 四件事：逐个量
        # ⚖⚠ **先等「就绪」再量** —— 否则量到的是**加载占位符**（假绿那一族）
        for label, selector, what, ready_markers, busy_markers in THINGS:
            ok_ready, _last = _wait_for(
                ws, session, _ready_js(selector, ready_markers, busy_markers),
                wait_seconds)
            m = _eval(ws, session, _measure_js(selector))
            visible, why = judge_visibility(m)
            text = (m or {}).get("text") or ""
            receipt["things"][label] = {
                "selector": selector, "what": what, "visible": visible,
                "why": why, "text": text[:2000],
                "rect": (m or {}).get("rect"),
                "ready": bool(ok_ready),
            }
            if not ok_ready:
                why = ("**还没就绪**（%.0f s 内没等到真内容）· 现在渲染的是：%r"
                       % (wait_seconds, text[:60]))
            receipt["checks"].append({
                "id": "T%s" % label[0],
                "name": "%s（%s）" % (label, what),
                "ok": bool(ok_ready) and bool(visible) and bool(text.strip()),
                "detail": why + (" · 有字（%d 字）" % len(text) if text.strip() else " · 没有字")})

        # ④ 那一格：**不许**出现「没有欠账 / 一切正常」这类假话
        debts_text = receipt["things"].get("④ 库里还有什么问题", {}).get("text") or ""
        lies = [w for w in _LIE_MARKERS if w in debts_text]
        receipt["checks"].append({
            "id": "V5", "name": "④ 那一格不许说「没有欠账 / 一切正常」",
            "ok": not lies,
            "detail": "命中假话：%s" % lies if lies else "没命中"})

        # ⭐ **真截屏**（视觉层独有的那半边）
        shot = ws.call("Page.captureScreenshot", {"format": "png"}, session=session)
        data = base64.b64decode(shot["data"])
        shot_path = out_dir / "panel.png"
        shot_path.write_bytes(data)
        receipt["screenshots"].append({"path": str(shot_path), "bytes": len(data)})
        receipt["checks"].append({
            "id": "V6", "name": "截屏成功（留得下像素的证据）",
            "ok": len(data) > 1000,
            "detail": "%s · %d 字节" % (shot_path, len(data))})

    failed = [c for c in receipt["checks"] if not c["ok"]]
    receipt["verdict"] = "ok" if not failed else "fail"
    receipt["failed_checks"] = [c["id"] for c in failed]
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return receipt


def self_check() -> int:
    """**不需要浏览器**的自检：帧编解码 + 可见性判决。"""
    print("自检开始（⚠ **没跑浏览器** ⇒ 这次只验了最脆的那部分）")
    failures: List[str] = []

    for size in (0, 5, 200, 125, 126, 65535, 65536, 70000):
        payload = bytes((i * 7 + size) % 256 for i in range(size))
        for mask in (True, False):
            frame = encode_frame(payload, mask=mask)
            frames, rest = decode_frames(frame)
            if rest:
                failures.append("size=%d mask=%s ⇒ 解完还有余字节 %d" % (size, mask, len(rest)))
            if len(frames) != 1:
                failures.append("size=%d mask=%s ⇒ 解出 %d 帧" % (size, mask, len(frames)))
                continue
            fin, opcode, got = frames[0]
            if not fin or opcode != 0x1:
                failures.append("size=%d mask=%s ⇒ 帧头不对（fin=%s opcode=%s）"
                                % (size, mask, fin, opcode))
            if got != payload:
                failures.append("size=%d mask=%s ⇒ 内容对不上" % (size, mask))

    # 分片（continuation）也要能拼回来
    whole = b"hello-visual-channel"
    frames, _ = decode_frames(encode_frame(whole[:5]) + encode_frame(whole[5:], opcode=0x0))
    joined = b"".join(f[2] for f in frames)
    if joined != whole:
        failures.append("分片拼不回原样")

    # ⚠⚠⚠ **两帧一起到**（CDP 的 `Target.attachToTarget` 就是这样：
    #   **先**发一条 `Target.attachedToTarget` 事件、**再**发回应）
    #   ⇒ ⇒ 第一版「一次解出所有帧、只返回第一帧」⇒ ⇒ **回应被吞**
    #   ⇒ ⇒ 表现是「attachToTarget 之后无限等待」⇒ ⇒ 这一条专门盯它
    class _FakeSock:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def recv(self, _n: int) -> bytes:
            data, self.payload = self.payload, b""
            return data

        def sendall(self, _data: bytes) -> None:
            pass

    two = (encode_frame(b'{"method":"Target.attachedToTarget"}')
           + encode_frame(b'{"id":2,"result":{"sessionId":"X"}}'))
    ws = object.__new__(_WS)
    ws.sock = _FakeSock(two)          # type: ignore[assignment]
    ws.buf = b""
    ws._frames = []
    try:
        first = ws.recv_text()
        second = ws.recv_text()
    except Exception as exc:            # noqa: BLE001
        failures.append("两帧一起到时读不出来：%s" % exc)
    else:
        if "attachedToTarget" not in first:
            failures.append("第一帧不是那条事件：%r" % first[:80])
        if '"id":2' not in second:
            failures.append("两帧一起到时**第二帧被吞了** ⇒ ⇒ CDP 的回应会丢"
                            "⇒ ⇒ 表现是「attachToTarget 之后无限等待」")

    cases = [
        (None, False, "元素不存在"),
        ({"rect": {"w": 0, "h": 20}, "display": "block"}, False, "零宽"),
        ({"rect": {"w": 10, "h": 20}, "display": "none"}, False, "display:none"),
        ({"rect": {"w": 10, "h": 20}, "display": "block", "visibility": "hidden"}, False, "hidden"),
        ({"rect": {"w": 320, "h": 40}, "display": "block"}, True, "正常"),
    ]
    for measurement, want, label in cases:
        got, _why = judge_visibility(measurement)
        if got != want:
            failures.append("可见性判决错：%s ⇒ 应为 %s，实际 %s" % (label, want, got))

    if failures:
        print("自检**判红**：")
        for f in failures:
            print("  · " + f)
        return 1
    print("自检通过（帧编解码 ✓ · 可见性判决 ✓）")
    print("⚠ 提醒：自检**没跑浏览器** ⇒ 「界面在真浏览器里长什么样」这次**没验**")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="视觉层观察通道（真浏览器）")
    ap.add_argument("--base-url", default="http://127.0.0.1:7860")
    ap.add_argument("--out-dir", default=".runtime/ui_visual")
    ap.add_argument("--json-out", default="")
    ap.add_argument("--query", default=_DEFAULT_QUERY)
    ap.add_argument("--wait-seconds", type=float, default=60.0)
    ap.add_argument("--mutate", default="", help="视觉变异，如 hide:#papers-debts")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--chromium", default="", help="显式指定浏览器可执行文件")
    ap.add_argument("--self-check", action="store_true", help="只跑自检（不需要浏览器）")
    args = ap.parse_args(argv)

    if args.self_check:
        return self_check()

    out_dir = Path(args.out_dir)
    json_out = Path(args.json_out) if args.json_out else (out_dir / "ui_visual.json")
    receipt = probe(base_url=args.base_url, out_dir=out_dir, json_out=json_out,
                    query=args.query, wait_seconds=args.wait_seconds,
                    mutate=args.mutate, width=args.width, height=args.height,
                    chromium_override=args.chromium or None)

    corpus = receipt.get("corpus") or {}
    print("浏览器：%s（%s）" % (receipt["browser"].get("version"),
                             receipt["browser"].get("source")))
    print("语料：%s · %s 篇 / %s 块（%s）"
          % (corpus.get("db_path"), corpus.get("papers"), corpus.get("chunks"),
             receipt.get("corpus_kind")))
    for label, info in receipt["things"].items():
        print("  %s %s —— %s" % (label, "✔" if info["visible"] else "✘", info["why"]))
    for check in receipt["checks"]:
        print("  %s %s —— %s" % ("✔" if check["ok"] else "✘", check["name"], check["detail"]))
    print("收据：%s" % json_out)
    print("判决：%s" % ("全部通过" if receipt["verdict"] == "ok" else "判红 %s" % receipt["failed_checks"]))
    # ⚖ **真跑标记**（判据靠它区分「真跑过」与「跳过了」——照
    #   `tests/app/test_papers_panel_real_corpus.py` 的先例）：
    #   ⇒ ⚠ **skip 在报告里是绿的** ⇒ ⇒ 所以另留一句人话在这儿。
    print("视觉层真跑完成（真浏览器 · 真后端 · %s）" % receipt.get("corpus_kind"))
    return 0 if receipt["verdict"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
