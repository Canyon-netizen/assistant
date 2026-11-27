# 问题报告：`/health` 端点 `modules` 列表包含重复项

## 测试概要

| 项目 | 内容 |
| --- | --- |
| 测试时间 | 2026-09-22 09:59 |
| 测试端点 | `http://localhost:7861/health` |
| 测试方式 | Safari 浏览器 + curl |
| 服务状态 | `status: ok`，uptime 289s，version 1.0.0 |
| HTTP 响应 | 200，合法 JSON |

## 问题描述

`/health` 端点返回的 `modules` 列表里 **`health` 字符串出现了 3 次**，而不是 1 次。

### 实测响应（curl 抓取）

```json
{
  "status": "ok",
  "uptime_s": 289,
  "version": "1.0.0",
  "modules": [
    "config", "profile", "llm", "logging", "update",
    "session", "chat", "export", "favorite", "feedback",
    "installer", "monitor", "onboarding",
    "health", "health", "health"
  ]
}
```

- 唯一模块数：13
- `modules` 数组长度：16
- 重复项：`health × 3`

### 计数验证（Python）

```text
status: ok
version: 1.0.0
uptime_s: 307
modules count: 16
module duplicates: {'health': 3}
```

## 根因定位

文件：`app/backend/server.py`，函数 `_register_module_routes`（约 88–172 行）。

**问题代码：**

```python
@app.get("/setup/full-check")
async def setup_full_check():
    """完整环境检查（A-012 welcome 页用）。"""
    results = {}
    for item in checker.run_all_sync():
        key = {...}.get(item["name"], item["name"])
        results[key] = {...}
    registered.append("health")   # ← Bug 167 行：错误地放在了路由函数体内部
    return results

registered.append("health")       # ← 170 行：模块加载时正确执行一次
```

- 第 170 行 `registered.append("health")` 在模块加载时执行一次。
- 第 167 行 `registered.append("health")` 位于 `/setup/full-check` 路由函数体内部 —— **每次该路由被调用都会再追加一次 "health"**。

### 重复计数对得上

- 模块加载追加 1 次（170 行）→ 数组里已有 1 个 "health"。
- 当前 uptime ≈ 5 分钟，`/setup/full-check` 在启动流程中被调用了 2 次（splash 阶段 + welcome 阶段），→ 又追加 2 次。
- 最终数组里 `health` 数量 = 1 + 2 = 3。✅ 与实测完全一致。

## 影响

| 影响范围 | 说明 |
| --- | --- |
| 服务可用性 | 端点本身 200 + 合法 JSON，**没有 500**，业务功能未受影响 |
| 数据正确性 | `modules` 字段语义被破坏 —— 前端 splash 轮询可能据此误判模块注册数量；任何依赖 `len(modules)` 或 `set(modules)` 的逻辑都会出现偏差（`set` 会把异常遮盖，`Counter`会冒出来）|
| 监控/告警 | 若有外部探针按 `modules` 数量判定"全部模块就绪"，会被误报通过/失败 |

## 修复方案

**最小修改（1 行）：** 删除 `/setup/full-check` 函数体内部的 `registered.append("health")`（第 167 行）。

```diff
     @app.get("/setup/full-check"):
         async def setup_full_check():
             """完整环境检查（A-012 welcome 页用）。"""
             results = {}
             for item in checker.run_all_sync():
                 key = {...}.get(item["name"], item["name"])
                 results[key] = {...}
-            registered.append("health")
             return results

         registered.append("health")
```

修复后预期响应：

```json
{"status":"ok","uptime_s":...,"version":"1.0.0","modules":["config","profile","llm","logging","update","session","chat","export","favorite","feedback","installer","monitor","onboarding","health"]}
```

—— 长度 14，唯一模块 14，匹配 `_register_module_routes` 实际注册的模块数量。

## 验证步骤

1. 应用补丁后重启服务。
2. 启动后首次 `curl http://localhost:7861/health`，确认 `health` 仅出现 1 次。
3. 触发 `/setup/full-check`（打开 welcome 页或重启时自动触发）若干次。
4. 再次 `curl /health`，确认 `health` 仍只有 1 次（不再随 `/setup/full-check` 调用次数增长）。

## 建议的额外加固（可选）

- 在 `_register_module_routes` 末尾用 `dict.fromkeys(...)` 或 `OrderedDict` 去重，避免再有人犯同样的错：
  ```python
  return list(dict.fromkeys(registered))
  ```
- 给 `tests/test_server.py::test_health` 增加断言：
  ```python
  assert len(body["modules"]) == len(set(body["modules"])), "modules 列表不应有重复"
  ```
  以防回归。

## 相关代码索引

- `app/backend/server.py:88` — `_register_module_routes` 函数
- `app/backend/server.py:151-170` — `/setup/full-check` 路由 + 重复 `append`
- `app/backend/server.py:245-253` — `/health` 路由返回 `modules` 字段
- `tests/test_server.py:164-...` — `test_health` 用例（暂无去重断言）