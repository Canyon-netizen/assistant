# 代码规范

## 1. 格式化与风格

- 由 `ruff format` 决定，不手工调整空格与换行；行长上限 100
- import 顺序由 ruff 自动整理（标准库 / 第三方 / 本项目）
- 提交前 `pre-commit` 自动修复，CI 用 `--check` 校验

## 2. 命名

| 对象 | 约定 | 示例 |
|------|------|------|
| 模块/包 | 小写下划线 | `skill_registry.py` |
| 类 | PascalCase | `SkillRegistry` |
| 函数/变量 | 小写下划线 | `load_config()` |
| 常量 | 全大写 | `MAX_RETRY` |
| 私有 | 前缀下划线 | `_sha256` |
| 布尔 | `is_/has_/should_` | `is_frozen` |

命名要表达意图：`data`、`tmp`、`handle` 这类名字评审会被打回。

## 3. 类型注解

- 新模块的公开函数必须有完整注解（mypy 强制）
- 用 `from __future__ import annotations` 兼容 3.10
- 容器类型写具体参数：`list[str]` 而不是 `list`
- 可选值显式写 `| None`，不要靠默认值暗示

## 4. 异常处理

```python
# 正确：具体异常 + 上下文 + 保留原因链
try:
    cfg = json.loads(path.read_text(encoding="utf-8"))
except json.JSONDecodeError as exc:
    raise ConfigError(f"配置文件不是合法 JSON: {path}") from exc

# 错误：裸 except 与静默吞掉
try:
    do_something()
except Exception:
    pass
```

- 不要用异常做正常控制流
- 捕获后必须处理、记录或重新抛出，不得静默忽略
- 面向用户的错误信息要包含"下一步该怎么办"

## 5. 日志

```python
log.info("skill executed", extra={"skill": name, "duration_ms": ms})
```

- 用参数化（`log.info("x=%s", value)`），不要 f-string 拼接
- 级别约定：DEBUG 开发细节 / INFO 关键状态变化 / WARNING 可恢复异常 /
  ERROR 需要人工介入
- **禁止**把 API Key、token、完整对话内容写进日志
- 日志只写英文，面向用户的文案才做本地化

## 6. 并发

- 一律用 `asyncio` 或线程池显式传参，不使用全局可变状态
- 阻塞调用（`requests`、`time`、SQLite 同步 API）不得放在主线程/事件循环里
- 共享可变结构必须加锁，并在注释中说明保护范围

## 7. 测试

- 新功能必须带测试，覆盖率不低于 80%
- 测试命名：`test_<行为>_<预期>`，如 `test_expired_token_returns_401`
- 用 `pytest.mark.requires_api` 标记需要真实网络的用例
- 不写"断言 TRUTHY"的弱测试，要断言具体值

## 8. 提交信息

见 [Git 工作流](./git-workflow.md)，格式为
`<type>(<scope>): <描述>`，正文说明"为什么"。

## 9. 依赖管理

- 新增依赖需在 PR 中说明理由与替代方案
- 优先标准库；纯 python 优于带 C 扩展
- 依赖必须锁版本（`requirements*.txt` 生成自 `pip-compile`）

## 10. 安全检查

- 禁止硬编码密钥（pre-commit 的 `detect-private-key` 会拦截）
- 新增网络请求、文件写入、子进程执行必须在 PR 中声明用途
- 处理外部输入时：校验类型、限制长度、拒绝路径穿越
