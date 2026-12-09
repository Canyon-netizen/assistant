"""三档（标准 / 思考 / Ultra）端到端实测：真调 MiniMax-M3 /anthropic 端点。

跑法：ASSISTANT_DATA_DIR=.runtime/ultra python3 scripts/probes/probe_modes.py <port>
"""
import json
import sys
import urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "7984"
URL = f"http://127.0.0.1:{PORT}/chat"

Q = (
    "请详细设计一个用于科研的多智能体实验系统：给出完整架构、五个核心模块的职责、"
    "数据流、评估指标、以及三个最可能踩坑的地方。每部分都要展开讲透。"
)

print("题目：科研多智能体实验系统设计（长任务，容易撞输出上限）\n")
for mode in ("off", "think", "ultra"):
    body = json.dumps({"message": Q, "thinking": mode}).encode()
    req = urllib.request.Request(
        URL, data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=280) as r:
            d = json.loads(r.read().decode())
    except Exception as e:  # noqa: BLE001
        print("  档位 %-6s 请求失败: %s" % (mode, e))
        continue

    reply = d.get("reply") or ""
    truncated = "被截断" in reply
    thinking = d.get("thinking") or ""
    print("  档位 %-6s | 正文 %5d 字 | 思考 %5d 字 | 截断提示 %s | error %s"
          % (mode, len(reply), len(thinking),
             "有" if truncated else "无", d.get("error")))
    if truncated:
        tail = reply[reply.index("---"):][:90].replace("\n", " ")
        print("           ↳ %s" % tail)
