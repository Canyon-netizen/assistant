# API 参考

本地服务默认监听 `http://127.0.0.1:8765`，规范文件见
[openapi.json](./openapi.json)（OpenAPI 3.1）。

## 交互式文档

```bash
# 启动本地服务
assistant --serve

# 打开内置交互文档
open http://127.0.0.1:8765/docs        # Swagger UI
open http://127.0.0.1:8765/redoc       # ReDoc
```

## 快速示例

### Python

```python
import httpx

resp = httpx.post("http://127.0.0.1:8765/v1/chat", json={
    "message": "用一句话解释知识蒸馏",
    "stream": False,
}, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=120)
data = resp.json()
print(data["content"])
print(f"cost: ${data['usage']['estimated_cost_usd']:.4f}")
```

### 流式（SSE）

```bash
curl -N http://127.0.0.1:8765/v1/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"写一首关于编译器的诗","stream":true}'
# data: {"delta":"编译器像"}
# data: {"delta":"一位翻译官"}
# data: [DONE]
```

### 列出已安装 Skill

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8765/v1/skills | jq '.[] | {name, version, enabled}'
```

## 错误处理

| 状态码 | 含义 | 客户端建议 |
|--------|------|------------|
| 400 | 参数非法 | 检查 request body 与 schema |
| 401 | 未授权 | 补 `Authorization` 头 |
| 404 | 会话/资源不存在 | 先调用列表接口确认 ID |
| 409 | 并发冲突 | 同一会话串行发送消息 |
| 429 | 限流 | 指数退避重试（初始 1s，最多 5 次） |
| 503 | 模型未配置 | 引导用户完成模型配置 |

## 版本与兼容性

- 路径带前缀 `/v1`，不兼容变更走 `/v2`
- 新增可选字段视为兼容变更
- 删除字段、修改类型、增删响应码视为破坏性变更，会触发快照测试失败
