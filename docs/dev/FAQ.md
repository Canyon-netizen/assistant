# 开发者 FAQ

## 常见问题

### 如何运行测试？

```bash
# 运行所有测试
pytest -q

# 运行特定模块测试
pytest tests/test_agents.py -v

# 跳过慢速测试
pytest -m "not slow"
```

### 如何添加新的 Skill？

1. 在 `skills/` 目录下创建新目录
2. 添加 `manifest.json` 和实现文件
3. 参考 [Skill 开发指南](../skill-dev/index.md)

### 如何调试模型调用？

设置日志级别：
```bash
export LOG_LEVEL=DEBUG
python -m app.backend.server
```

### 如何贡献代码？

1. Fork 仓库
2. 创建特性分支
3. 编写测试
4. 提交 PR

详见 [贡献指南](./contributing.md)

### 如何运行 lint 检查？

```bash
# 安装 pre-commit
pre-commit install

# 手动运行
pre-commit run --all-files
```

### 如何添加新依赖？

1. 在 `pyproject.toml` 中添加
2. 运行 `pip-compile` 生成锁文件
3. 更新 requirements.txt

### 如何处理版本冲突？

使用 `pip-compile` 确保依赖版本一致：
```bash
pip-compile pyproject.toml --output-file requirements.txt
```

### 如何生成文档？

```bash
# 生成 API 文档
python scripts/export_openapi.py

# 生成架构图
bash scripts/render_diagrams.sh
```

### 如何本地部署？

```bash
# 源码工作台，先完成安装指南中的依赖构建
bash scripts/dev/start_nexus.sh

# 仅启动科研 API
python -m app.app --backend-only
```

### 如何报告问题？

请使用 GitHub Issues，并包含：
- 版本号：`assistant --version`
- 复现步骤
- 错误日志
