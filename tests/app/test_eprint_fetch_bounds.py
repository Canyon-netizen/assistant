#!/usr/bin/env python3
"""`fetch_eprint` 的**总时限**真的会触发吗（2026-10-06 新增）。

## 这条判据守的是哪个失败

实测现象：`--timeout 25` 跑跨库抽样，**第一篇挂了 90 秒还没返回**。
`urlopen(timeout=)` 只约束**单次 socket 操作**；`r.read()` 在慢滴流量下
一直有数据到达，于是**永不超时**。后果不是「慢」，是**无界** ——
全库 834 篇串行跑，会被任意一篇拖死，且日志上什么都不打印
（外层 `for` 只在拿到 blob 之后才打一行）。

⇒ 加了 `total_budget` 之后，必须证明它**真的会响**。
「我加了闸门」和「闸门会拦」是两件事。

## 为什么用本地慢滴服务器，而不是拿真 arXiv 试

真网络复现不了「稳定的慢滴流」：快就是快、断就是断。
⇒ 本地 `http.server` 按固定间隔吐字节，是**确定性的**对手。

## 装置自证（见 `test_装置自证_同一台服务器不滴时能拿到全文`）

同一个服务器、同一段字节，只把滴速调快，判据就应当**放行**。
没有这一条，「超时了」既可能是总时限在拦，也可能是任何原因在拦 ——
而这两种错误对全库跑的含义相反（一个是我修对了，一个是判据在乱抓）。
"""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers.extract_latex_source import fetch_eprint  # noqa: E402

# 一个不至于让正文超过 socket 缓冲的体积
PAYLOAD = b"x" * (400 * 1024)


class _SlowHandler(BaseHTTPRequestHandler):
    """按 `server.chunk_delay` 间隔吐块。`delay=0` 就是全速。"""

    def do_GET(self):                                    # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        delay = self.server.chunk_delay
        if delay <= 0:
            self.wfile.write(PAYLOAD)
            return
        # ⚠ 每次只吐 8KB 且每次都 flush ⇒ 对端 `read()` 永远「有数据」，
        #   每次单次 socket 操作都远小于任何合理 timeout ⇒ 只有**总时限**能拦。
        for off in range(0, len(PAYLOAD), 8192):
            self.wfile.write(PAYLOAD[off:off + 8192])
            self.wfile.flush()
            time.sleep(delay)

    def log_message(self, *a):                            # 静音
        pass


def _serve(delay: float):
    srv = HTTPServer(("127.0.0.1", 0), _SlowHandler)
    srv.chunk_delay = delay
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, srv.server_address[1]


def _fetch_local(port: int, timeout: int, total_budget: float):
    """把 `fetch_eprint` 的请求指到本地服务器（只换 URL，不换逻辑）。"""
    import scripts.papers.extract_latex_source as mod
    orig = mod.urllib.request.urlopen
    real = orig

    def _patched(req, timeout=None, **kw):
        req.full_url = "http://127.0.0.1:%d/e-print/x" % port
        req.host = "127.0.0.1:%d" % port
        return real(req, timeout=timeout, **kw)

    mod.urllib.request.urlopen = _patched
    try:
        t0 = time.monotonic()
        blob, why = mod.fetch_eprint("LOCAL", timeout=timeout,
                                     total_budget=total_budget)
        return blob, why, time.monotonic() - t0
    finally:
        mod.urllib.request.urlopen = orig


# ---------------------------------------------------------------- 判据


# 滴流参数：每 0.5s 到 8KB。65536 字节的块 = 8 块 = 4.0s 才有数据可返回。
_DRIP = 0.5
_BUDGET = 1.0


def test_慢滴流量下总时限会触发且有界():
    """核心：慢滴流必须在**总时限附近**被拦下。

    ## 阈值为什么是 2.5s 而不是「budget + socket timeout」

    第一版阈值写的是 `dt < 1.0 + 5.0 = 6.0s`（budget + 单次 socket timeout），
    变异台当场报「没咬住」—— 把 `read1()` 换回 `read()` 之后，判据照样绿。

    原因：`read(65536)` 在滴流下要等 4.0s 才返回，这**仍然小于 6.0s**。
    ⇒ 那个阈值声称「验证了有界」，实际连 `read1` / `read` 都分不开 ——
    **声称强于它能测的东西**。

    收窄到「budget + 一个滴流间隔」才能真正区分：

        `read1()`  ⇒ 每 0.5s 就有机会检查 ⇒ dt ≈ 1.5s
        `read(64K)` ⇒ 每 4.0s 才有机会检查 ⇒ dt ≈ 4.0s

    阈值 2.5s 落在两者之间，两侧都留了 ≥1.0s 余量。
    """
    srv, port = _serve(delay=_DRIP)
    try:
        blob, why, dt = _fetch_local(port, timeout=5, total_budget=_BUDGET)
    finally:
        srv.shutdown()
    assert blob is None, "慢滴流量下应当被总时限拦下，却拿到了全文（装置有问题？）"
    assert "超时" in why, "失败原因必须说清是超时，实际是：%r" % (why,)
    assert dt < _BUDGET + 2 * _DRIP, (
        "耗时 %.1fs，超过「总时限 + 两个滴流间隔」= %.1fs ⇒ 期限检查的粒度太粗"
        % (dt, _BUDGET + 2 * _DRIP))


def test_同样的服务器不滴时能拿到全文():
    """装置自证：不滴流时**必须**放行。

    没有这一条，上一条的「拦下了」可能来自任何原因（含装置自己坏了），
    而「超时机制生效」这个结论就不成立。
    """
    srv, port = _serve(delay=0.0)
    try:
        blob, why, dt = _fetch_local(port, timeout=5, total_budget=30.0)
    finally:
        srv.shutdown()
    assert blob == PAYLOAD, (
        "同一台服务器不滴流时应当完整拿到 %d 字节，实际 %s（原因 %r）"
        % (len(PAYLOAD), len(blob) if blob else None, why))


def test_单次socket超时单独存在时不能替代总时限():
    """把总时限给得**比单次 socket timeout 还大**，慢滴流仍应放行。

    这是「两种时限是不同的东西」的判据：单次 socket timeout 管的是
    「一次操作卡死」，总时限管的是「整体太慢」。若这一条红了，
    说明两者被混成了一条。
    """
    srv, port = _serve(delay=0.05)          # 50 块 × 0.05s ≈ 2.5s
    try:
        blob, why, dt = _fetch_local(port, timeout=5, total_budget=60.0)
    finally:
        srv.shutdown()
    assert blob == PAYLOAD, (
        "总时限放宽到 60s 时应当放行（单次 5s 远大于每块 0.05s），"
        "实际 %s（原因 %r）" % (len(blob) if blob else None, why))


def test_体积上限会拦下超大包():
    """超过 `_MAX_BYTES` 的包必须被拦，且原因要说清是超限。"""
    import scripts.papers.extract_latex_source as mod
    old_max = mod._MAX_BYTES
    mod._MAX_BYTES = 4096                  # 远小于 PAYLOAD
    srv, port = _serve(delay=0.0)
    try:
        blob, why, _dt = _fetch_local(port, timeout=5, total_budget=60.0)
    finally:
        srv.shutdown()
        mod._MAX_BYTES = old_max
    assert blob is None, "超限的包不该被接受"
    assert "上限" in why, "原因必须指出超限，实际：%r" % (why,)


def test_总时限默认值有界且能量出全库上界():
    """全库 834 篇跑的是**默认值**，不是测试里显式传的值。

    变异台实测：把默认改成 3600s 时，上面 5 条**一条都没红** ——
    因为它们全都显式传 `total_budget`。
    ⇒ 这条专门钉住默认值，并给出「全库最坏要多久」这个可决策的数字。
    """
    from scripts.papers.extract_latex_source import build_parser
    a = build_parser().parse_args([])
    assert 0 < a.total_budget <= 120.0, (
        "默认总时限 %.0fs 过宽：全库 834 篇串行跑的最坏情况是 %.1f 小时"
        % (a.total_budget, a.total_budget * 834 / 3600.0))


def test_总时限默认值大于单次socket超时是有意的():
    """两个时限量纲不同，配错序就说明有人把它们当成同一个东西。

    `timeout` 管「一次操作卡死」，`total_budget` 管「整体太慢」。
    若 `total_budget <= timeout`，那么一次卡死的 socket 操作就能吃掉
    整篇的总预算 ⇒ 后者等于没生效。
    """
    from scripts.papers.extract_latex_source import build_parser
    a = build_parser().parse_args([])
    assert a.total_budget > a.timeout, (
        "总时限 %.0fs 不大于单次 socket 超时 %.0fs ⇒ 后者形同虚设"
        % (a.total_budget, a.timeout))


def test_404被单独归类为arXiv无源():
    """「这篇没有 LaTeX 源」是数据事实，「网络断了」是另一回事。

    全库命中率估算完全依赖这个区分：前者计入 1−p，后者让这一轮结论作废。
    """
    srv, port = _serve(delay=0.0)

    class _Handler404(_SlowHandler):
        def do_GET(self):                                # noqa: N802
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv.RequestHandlerClass = _Handler404
    try:
        blob, why, _dt = _fetch_local(port, timeout=5, total_budget=10.0)
    finally:
        srv.shutdown()
    assert blob is None
    assert "404" in why and "无此" in why, "404 必须被单独归类，实际：%r" % (why,)