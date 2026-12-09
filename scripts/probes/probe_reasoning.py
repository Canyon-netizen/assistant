#!/usr/bin/env python3
"""探测 MiniMax 推理档位的真实行为。

要回答三个问题，不能靠文档也不能靠猜：
  1. reasoning_effort 的 6 档（default/low/medium/high/xhigh/max）在哪些端点真被采纳？
  2. 哪些模型支持？（M3 vs M3.1-Flash-Preview）
  3. 被采纳时思考长度是否真的随档位变化？

用法：python3 scripts/probes/probe_reasoning.py
从真实 app 配置读 key，不打印 key。
"""
import json
import os
import pathlib
import statistics
import sys
import time
import urllib.error
import urllib.request

CFG = pathlib.Path(os.environ.get("ASSISTANT_DATA_DIR",
                                   pathlib.Path.home() / "Library/Application Support/ResearchAssistant")) / "config.json"

PROMPT = ("一个半径 3 的球被从 45m 高处自由下落，忽略空气阻力和弹性。"
          "请仔细推算：落地速度、落地动能，以及若要恰好停在离地 1m 处需要多大的向上初速度。"
          "请给出完整推导过程。")


def _load():
    try:
        d = json.loads(CFG.read_text())["llm"]
        return d["llm_api_key"], d.get("llm_base_url", "")
    except Exception as e:
        print(f"读配置失败: {e}")
        sys.exit(1)


KEY, BASE = _load()
ROOT = BASE.split("/anthropic")[0].split("/v1")[0].rstrip("/")


def call(endpoint, model, payload, timeout=180):
    url = f"{ROOT}{endpoint}"
    h = {"content-type": "application/json"}
    if endpoint.startswith("/anthropic"):
        h |= {"x-api-key": KEY, "anthropic-version": "2023-06-01"}
    else:
        h |= {"authorization": f"Bearer {KEY}"}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode())
        return body, time.time() - t0, None
    except urllib.error.HTTPError as e:
        return None, time.time() - t0, f"HTTP {e.code}: {e.read()[:160].decode('utf-8','replace')}"
    except Exception as e:
        return None, time.time() - t0, f"{type(e).__name__}: {e}"


def measure(label, endpoint, model, extra, max_tokens=3000):
    """跑一次，返回 (思考字数, 正文字数, stop_reason, 耗时, 错误)"""
    if endpoint.startswith("/anthropic"):
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": PROMPT}]}
    else:
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": PROMPT}]}
    payload.update(extra)
    body, dt, err = call(endpoint, model, payload)
    if err:
        return (label, 0, 0, "-", dt, err)
    if endpoint.startswith("/anthropic"):
        think = "".join(c.get("thinking", "") for c in body.get("content", [])
                        if c.get("type") == "thinking")
        text = "".join(c.get("text", "") for c in body.get("content", [])
                       if c.get("type") == "text")
        stop = body.get("stop_reason", "")
    else:
        msg = (body.get("choices") or [{}])[0].get("message") or {}
        think = msg.get("reasoning_content") or ""
        text = msg.get("content") or ""
        # 没开 reasoning_split 时思考会内联在正文里
        if "<think>" in text:
            head, _, rest = text.partition("</think>")
            think = think or head.replace("<think>", "")
            text = rest
        stop = (body.get("choices") or [{}])[0].get("finish_reason", "")
    return (label, len(think.strip()), len(text.strip()), stop, dt, None)


def main():
    models = ["MiniMax-M3.1-Flash-Preview", "MiniMax-M3"]
    rows = []

    for model in models:
        # A. /anthropic + reasoning_effort 六档
        for eff in [None, "low", "medium", "high", "xhigh", "max"]:
            extra = {} if eff is None else {"reasoning_effort": eff}
            rows.append(measure(f"/anthropic effort={eff or 'default'}", "/anthropic/v1/messages", model, extra))
        # B. /anthropic + thinking adaptive（当前实现用的路线）
        rows.append(measure("/anthropic thinking=adaptive", "/anthropic/v1/messages", model,
                            {"thinking": {"type": "adaptive"}}))
        # C. /v1 + reasoning_effort 六档
        for eff in [None, "low", "high", "max"]:
            extra = {} if eff is None else {"reasoning_effort": eff}
            rows.append(measure(f"/v1 effort={eff or 'default'}", "/v1/chat/completions", model, extra))
        # D. /v1 + thinking adaptive
        rows.append(measure("/v1 thinking=adaptive", "/v1/chat/completions", model,
                            {"thinking": {"type": "adaptive"}}))
        print(f"  … {model} 跑完", flush=True)

    print("\n" + "=" * 104)
    print(f"{'探测':<36}{'思考字':>7}{'正文字':>8}{'stop':>16}{'秒':>7}  错误")
    print("-" * 104)
    for label, th, tx, stop, dt, err in rows:
        if err:
            print(f"{label:<36}{'-':>7}{'-':>8}{'-':>16}{dt:>7.1f}  {err[:70]}")
        else:
            print(f"{label:<36}{th:>7}{tx:>8}{stop:>16}{dt:>7.1f}  ")
    print("=" * 104)
    print("\n判读：思考字为 0 = 服务端没给思考；同模型同端点下思考字随档位单调变化 = 档位真被采纳")


if __name__ == "__main__":
    main()
