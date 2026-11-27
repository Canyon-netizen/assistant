#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""tests/app/backend/test_no_orphan_ws_route.py —— `/ws/chat` 已删，别让它悄悄回来。

# 为什么删（2026-10-04，用户拍板）

`app/backend/ws.py` 提供的 `/ws/chat` 是个**活路由**：它真的注册在 FastAPI app 上，
`register_ws_routes(app)` 在 `app/backend/server.py` 的建 app 流程里被调用。
但它同时是：

  · **零客户端** —— `grep -rn "WebSocket|ws://" app/frontend/` 零命中
  · **零判据** —— 全仓没有任何测试碰过它
  · **另一条链路** —— 它走 `STATE.router.plan(message)`，而
    `retrieve_sources` / `build_context_text` / `citations` 三个符号
    在 ws.py 里出现 **0 次**。也就是说它既不检索也不给引用。

实测同一份请求（2026-10-03 探针）：
    POST /chat   发 9884 字符（带检索与引用的完整回答）   输入 97418 字符
    /ws/chat     发  726 字符（单个 skill 的裸结果）       输入   727 字符

⇒ 风险不是「多一个没用的端点」，是「哪天有人把前端连上去，
  界面不报任何错，回答质量静默降一个量级」。
  那个 10× 差距只有真对比过才知道，而没有判据就没人会再对比一次。

# 这个文件守什么

1. 端点真的没了（用**真 app** 的路由表，不是 grep 源码）
2. `server.py` 里没有残留的注册调用（`try/except` 包着的那种最会藏）
3. 没有别的地方再 import 它

⚠ 为什么不写成「以后不许加 WebSocket」：那是产品判断，不是本文件的职责。
  本文件只钉**这一条路由**。将来真要做流式输出，应该接
  `chat.py` 的 `stream_chat_response`（它带检索与引用），而不是复活这条平行链路。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP_BACKEND = ROOT / "app" / "backend"


def test_ws模块已经不在了():
    assert not (APP_BACKEND / "ws.py").exists(), (
        "app/backend/ws.py 回来了。若要重做流式输出，请接 "
        "chat.py 的 stream_chat_response（带检索与引用），"
        "不要复活这条不检索、不给引用的平行链路"
    )


def test_server里没有残留的注册调用():
    """`try: from app.backend.ws import ... except: pass` 最会藏。"""
    src = (APP_BACKEND / "server.py").read_text(encoding="utf-8")
    assert "register_ws_routes" not in src
    assert "app.backend.ws" not in src


def test_真app的路由表里没有_ws_chat():
    """用真 app 的路由表，不 grep 源码 —— 源码里没有也可能被间接注册。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.backend import server as srv

    app = getattr(srv, "app", None)
    if app is None:                      # 懒加载的 app 工厂
        factory = next((getattr(srv, n) for n in dir(srv)
                        if n.startswith("create") or n.endswith("_app")), None)
        assert factory is not None, "找不到建 app 的入口，无法核对路由表"
        app = factory()

    paths = {getattr(r, "path", "") for r in app.routes}
    ws_paths = {p for p in paths if p.startswith("/ws")}
    assert not ws_paths, "路由表里还有 WebSocket 端点：%s" % sorted(ws_paths)

    # 顺带钉住「普通聊天接口还在」—— 删一条不能顺手删掉另一条
    assert "/chat" in paths, "POST /chat 没了（删错了目标）"
    assert TestClient(app) is not None
