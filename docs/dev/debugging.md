# 调试指南

## 本地调试

### 启动开发服务器

```bash
# 后端服务
python -m app.backend.server

# Nexus 浏览器工作台，先完成安装指南中的依赖构建
bash scripts/dev/start_nexus.sh
```

### 日志级别

```bash
# 设置日志级别
export LOG_LEVEL=DEBUG
python -m app.backend.server
```

### 常见问题

#### 服务无法启动

1. 检查端口是否被占用：`lsof -i :3080 -i :7860`
2. 检查配置文件：`python -m app.config.check`
3. 查看错误日志：`tail -f ~/.local/state/assistant/logs/*.log`

#### 模型调用失败

1. 确认 ollama 已启动：`ollama list`
2. 检查 API Key 配置：`assistant settings show`
3. 查看详细日志：`LOG_LEVEL=DEBUG assistant`

## 日志分析

### 日志位置

- Linux: `~/.local/state/assistant/logs/`
- macOS: `~/Library/Logs/Assistant/`
- Windows: `%LOCALAPPDATA%\Assistant\Logs\`

### 日志级别

| 级别 | 含义 |
|------|------|
| DEBUG | 详细调试信息 |
| INFO | 关键状态变化 |
| WARNING | 可恢复异常 |
| ERROR | 需要人工介入 |

### 分析命令

```bash
# 查看最近错误
tail -100 error.log | grep ERROR

# 搜索特定模块
grep "skill" app.log

# 实时监控
tail -f app.log
```

## 断点调试

### VS Code

```json
{
    "configurations": [
        {
            "name": "Python: Backend",
            "type": "python",
            "module": "app.backend.server",
            "cwd": "${workspaceFolder}"
        }
    ]
}
```

### PyCharm

1. Run > Edit Configurations
2. 添加 Python 配置
3. 设置 module 为 `app.backend.server`

## 性能分析

### CPU  profiling

```python
import cProfile
import pstats

profiler = cProfile.Profile()
profiler.enable()
# ... 运行代码 ...
profiler.disable()

stats = pstats.Stats(profiler)
stats.sort_stats('cumulative').print(20)
```

### 内存分析

```python
import tracemalloc
tracemalloc.start()
# ... 运行代码 ...
snapshot = tracemalloc.take_snapshot()
top_stats = snapshot.statistics('lineno')
for stat in top_stats[:10]:
    print(stat)
```
