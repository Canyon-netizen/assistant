# 反馈与支持

本文档说明如何反馈问题、提交建议和获取支持。

---

## 反馈渠道

### GitHub Issues

推荐通过 GitHub Issues 反馈问题：

1. 访问 https://github.com/assistant-labs/assistant/issues
2. 搜索是否已有类似问题
3. 创建新 Issue，填写以下信息：
   - 问题描述
   - 复现步骤
   - 环境信息
   - 日志（如适用）

### 提交信息

为了让问题更快解决，请提供：

#### 必要信息

- **应用版本**：`assistant --version`
- **操作系统**：如 macOS 14.0、Windows 11、Ubuntu 22.04
- **复现步骤**：如何一步步复现问题

#### 推荐信息

- **诊断输出**：`assistant doctor`
- **日志包**：`assistant log export`
- **截图**：如有 UI 相关问题

#### 注意

> 请勿在 Issue 中粘贴：
> - API Key
> - 完整的对话内容
> - 敏感的企业数据

---

## 反馈模板

### Bug 报告模板

```markdown
## 问题描述
简要描述遇到的问题

## 环境
- 版本：
- 操作系统：
- 模型：

## 复现步骤
1. 第一步
2. 第二步
3. 第三步

## 预期行为
描述你期望发生什么

## 实际行为
描述实际发生了什么

## 日志
（如有 relevant 日志）
```

### 功能请求模板

```markdown
## 建议功能
描述你想要的功能

## 使用场景
这个功能会在什么场景下使用

## 替代方案
是否有其他方式满足需求

## 其他
其他相关说明
```

---

## 社区支持

### 讨论群

- Discord：https://discord.gg/assistant
- QQ 群：123456789（备注入群）

### 常见问题

在提交 Issue 前，请先查阅：

- [常见问题](./faq.md)
- [故障排除](./troubleshooting.md)
- [术语表](./glossary.md)

---

## 诊断命令

### 基础诊断

```bash
# 版本信息
assistant --version

# 环境自检
assistant doctor

# 导出日志
assistant log export
```

### 网络诊断

```bash
# 网络检查
assistant doctor --network

# 测试 API 连接
curl -s https://api.anthropic.com/v1/models \
  -H "x-api-key: $ANTHROPIC_API_KEY"
```

### 性能诊断

```bash
# 性能检查
assistant doctor --perf

# 数据库状态
assistant db stats
```

---

## 企业支持

### 商业支持

如需企业级支持，请联系：

- 邮箱：enterprise@assistant.dev
- 商务洽谈：https://assistant.dev/enterprise

### 支持内容

- 优先响应
- 定制开发
- 部署咨询
- 培训服务

---

## 贡献代码

### 贡献方式

1. Fork 项目
2. 创建功能分支
3. 提交 Pull Request
4. 等待代码审查

### 开发环境

```bash
# 克隆项目
git clone https://github.com/assistant-labs/assistant.git
cd assistant

# 安装依赖
pip install -e .

# 运行测试
python -m pytest tests/ -v
```

### 代码规范

- 使用中文注释
- 遵循 PEP 8
- 提交前运行测试

---

## 下一步

- [快速开始](./quickstart.md)
- [安装指南](./installation.md)
- [故障排除](./troubleshooting.md)
