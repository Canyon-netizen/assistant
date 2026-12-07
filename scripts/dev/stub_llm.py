#!/usr/bin/env python3
"""记录型 stub LLM：把每次收到的请求体原样落盘，用来证明
「浏览器档位点击 → 后端 resolve → 发给 LLM 的请求体」这条链路真的通了。

不是生产代码，只用于本地验收。
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8901
LOG = sys.argv[2] if len(sys.argv) > 2 else ".runtime/stub_llm/requests.jsonl"

_lock = threading.Lock()
_n = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音默认 stderr 日志
        pass

    def do_POST(self):
        global _n
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            body = json.loads(raw)
        except Exception:
            body = {"__unparsed__": raw[:2000].decode("utf-8", "replace")}

        # 只留跟推理档位有关的字段，避免把 API key / 全文写进日志
        rec = {
            "seq": _n,
            "path": self.path,
            "model": body.get("model"),
            "max_tokens": body.get("max_tokens"),
            "thinking": body.get("thinking"),
            "service_tier": body.get("service_tier"),
            "reasoning_effort": body.get("reasoning_effort"),
            "user_turn": next(
                (c.get("content") for c in reversed(body.get("messages") or [])
                 if c.get("role") == "user"), None),
        }
        with _lock:
            _n += 1
            os.makedirs(os.path.dirname(LOG) or ".", exist_ok=True)
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        # 探针关键词 TRUNCATE → 模拟服务端按 max_tokens 截断，用来验截断提示。
        # 必须扫**整个 body**：联网搜索会把用户原话换成 arXiv 摘要块，
        # 只看最后一条 user 消息会漏掉标记。
        blob = json.dumps(body, ensure_ascii=False)
        truncating = "TRUNCATE" in blob
        stop = "max_tokens" if truncating else "end_turn"
        out_tokens = (body.get("max_tokens") or 1) if truncating else 1

        # 路由判断：系统提示词里带"工作流路由器"时，回一个合法决策 JSON。
        # 这样才能在本地验自动路由的**通**路径，而不用烧真 LLM 配额。
        is_router = "工作流路由器" in blob
        if is_router:
            want = os.environ.get("STUB_ROUTE_NAME", "daily_paper_digest")
            conf = float(os.environ.get("STUB_ROUTE_CONF", "0.9"))
            use = os.environ.get("STUB_ROUTE_USE", "1") == "1"
            decision = {
                "use_workflow": use,
                "name": want if use else None,
                "params": {"topic": "diffusion", "max_results": 2},
                "confidence": conf,
                "reason": "消息明确要求检索并总结论文（stub 预设决策）",
            }
            text = json.dumps(decision, ensure_ascii=False)
        else:
            text = ("STUB 已收到 max_tokens=" + str(body.get("max_tokens"))
                    if not truncating else "短正文（模拟被截断）")

        if "/messages" in self.path:
            out = {
                "id": "msg_stub", "type": "message", "role": "assistant",
                "model": body.get("model") or "stub",
                "content": [{"type": "text", "text": text}],
                "stop_reason": stop,
                "usage": {"input_tokens": 1, "output_tokens": out_tokens},
            }
        else:
            out = {
                "id": "chatcmpl-stub", "object": "chat.completion",
                "model": body.get("model") or "stub",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "STUB ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print(f"stub LLM on :{PORT} -> {LOG}", flush=True)
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
