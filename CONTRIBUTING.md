# 贡献指南

感谢参与！欢迎为本项目提交代码、文档和 Skill。

## 快速开始

```bash
# 1. 克隆项目
git clone https://github.com/assistant-labs/assistant.git
cd assistant

# 2. 创建开发环境
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 3. 运行测试
pytest -q
```

## 如何贡献

### 1. 提 Issue

- 报告 Bug：请描述复现步骤、环境信息
- 功能请求：请说明使用场景和预期行为
- 标签：`bug`, `feature`, `enhancement`, `good first issue`

### 2. 提交 PR

1. 从 `main` 切出分支：`feat/xxx`、`fix/xxx`、`docs/xxx`
2. 遵循 [Conventional Commits](https://www.conventionalcommits.org/)：
   ```
   feat(skills): 支持 skill 依赖声明
   fix(memory): 修复会话状态丢失
   docs(readme): 更新快速开始指南
   ```
3. 本地测试通过后提交 PR
4. 描述内容：做什么、为什么、怎么验证、风险

### 3. 代码风格

- 遵循 [docs/dev/code-style.md](docs/dev/code-style.md)
- 使用 pre-commit 钩子：`pre-commit install`
- 提交前运行：`pre-commit run --all-files && pytest -q`

### 4. 测试要求

- 新功能必须包含测试
- 修复 Bug 应添加回归测试
- 运行全量测试：`pytest tests/ skills/tests/ memory/tests/ agents/tests/ -q`

## 贡献 Skill

Skill 可以提到 `examples/skills/`，也可以独立发布到市场：

```bash
assistant skill new my-skill
# ... 实现与测试 ...
assistant skill lint . && assistant skill test .
```

要求：manifest 完整、权限最小化、有 README 与测试、无遥测。

## 行为准则

请保持专业与善意，就事论事。参与本项目即表示同意 [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md)。

## 许可证

提交代码即表示同意以 MIT 许可发布（见 [LICENSE](./LICENSE)）。

## 更多信息

- [详细贡献指南](./docs/dev/contributing.md)
- [Skill 开发规范](./docs/dev/skill-dev-guide.md)
- [Agent 开发规范](./docs/dev/agent-dev-guide.md)
- [项目路线图](./ROADMAP.md)

---

*最后更新：2026-09-26*
