# 贡献指南

感谢参与！本文档说明如何提交代码、文档与 Skill。

## 目录

- [第一次贡献](#第一次贡献)
- [开发环境](#开发环境)
- [分支与提交](#分支与提交)
- [Pull Request](#pull-request)
- [评审标准](#评审标准)
- [贡献 Skill](#贡献-skill)
- [行为准则](#行为准则)

## 第一次贡献

不确定从哪里开始？看标签为
[`good first issue`](https://github.com/assistant-labs/assistant/labels/good%20first%20issue)
的任务。开始前请在 issue 下留言，避免多人重复劳动。

## 开发环境

```bash
git clone https://github.com/assistant-labs/assistant.git
cd assistant
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pre-commit install                                # 提交前自动跑格式与检查
cp .env.example .env                              # 填入你自己的 API Key（勿提交）
pytest -q                                         # 应全部通过
python main.py                                    # 启动应用
```

如果本地没有 API Key，可跑 `pytest -m "not requires_api"` 跳过需要网络的用例。

## 分支与提交

- 从 `main` 切出分支：`feat/xxx`、`fix/xxx`、`docs/xxx`、`refactor/xxx`
- 提交信息遵循 [Conventional Commits](https://www.conventionalcommits.org/)：
  `feat(skills): 支持 skill 依赖声明`
- 一个 PR 只做一件事；重构与功能改动分开提
- 所有提交必须签名（DCO）：`git commit -s`

## Pull Request

1. 推送分支前本地跑 `pre-commit run --all-files && pytest -q`
2. 按模板填写 PR 描述：
   - **做了什么**：一句话
   - **为什么**：关联 issue（`Closes #123`）
   - **怎么验证**：可复现的步骤或命令
   - **风险**：兼容性/迁移影响
3. CI 必须全绿（lint、类型、单测、集成、文档链接）
4. 至少一位维护者 approve 后合并（默认 squash merge）

## 评审标准

评审者会关注：

| 维度 | 要求 |
|------|------|
| 正确性 | 有测试覆盖边界与错误路径 |
| 可读性 | 命名清晰，复杂逻辑有注释说明"为什么" |
| 影响面 | 是否改动公共接口；是否有迁移说明 |
| 安全 | 无硬编码密钥；新增网络/文件访问需声明并说明用途 |
| 性能 | 无明显的 O(n²) 或阻塞主线程的操作 |
| 文档 | 用户可见行为变化必须同步文档 |

## 贡献 Skill

Skill 可以提到本仓库的 `examples/skills/`，也可以独立发布到市场：

```bash
assistant skill new my-skill
# ... 实现与测试 ...
assistant skill lint . && assistant skill test .
```

要求：manifest 完整、权限最小化、有 README 与测试、无遥测。

## 行为准则

⚠ 参与本项目即表示同意行为准则。请保持专业与善意，就事论事。

⚠⚠ **本仓尚未写过 `CODE_OF_CONDUCT.md`** —— 这一段原先指向
`./CODE_OF_CONDUCT.md`，**那个文件不存在**（断链）。
⚠ 要真正落地行为准则，得**先把它写出来**，
⛔ 那是内容决策，未擅自代写。

## 许可证

提交代码即表示同意以 **MIT** 许可发布（见 [LICENSE](../../LICENSE)）。

⚠⚠ **这里原先写的是 `Apache-2.0`，是错的**（2026-10-15 更正）：
仓库根的 `LICENSE` 首行是 `MIT License`，且
`plans/commits/G-基础补强/G7-合规/G-014-1-license-decision.md:88`
记着「**决策: 代码采用 MIT 许可证**」。
⚗ 同一件事在 `CONTRIBUTING.md:70` 写的是 MIT（对的），
⚗ 两份贡献指南互相矛盾会让人误判项目的授权条款。
⚠ 链接也一并修了：`./LICENSE` → `../../LICENSE`（相对路径漏了一层）。
