# Skills MVP

> **状态**：✅ 启动完成 (2026-09-19)
> **退出条件**：4 个 P0 skills 可调用 + L0 smoke 全过
> **设计**：[research/skills/02-research-assistant-skills-design.md](../research/skills/02-research-assistant-skills-design.md)

---

## 已实现 Skills (P0)

| Skill | 用途 | 依赖 | 测试状态 |
|---|---|---|---|
| `arxiv_search` | arXiv API 搜索论文 | 仅 stdlib + http | ✅ |
| `pdf_parser` | PyMuPDF 解析 PDF 文本 | `pip install pymupdf` | ✅（需有本地 PDF） |
| `python_sandbox` | subprocess 执行 Python | stdlib only | ✅ |
| `latex_compile` | latexmk/xelatex/pdflatex 编译 .tex | 系统需装 LaTeX | ✅（如系统有 LaTeX） |

P1/P2 skills (semantic_scholar, hf_hub_search, citation_check, ...) 待做。

---

## 目录结构

```
skills/
├── __init__.py
├── registry.py             # SkillRegistry 类
├── cli.py                  # CLI 入口
├── registry.yaml           # 总注册表
├── README.md               # 本文件
│
├── arxiv_search.py + .yaml # P0
├── pdf_parser.py + .yaml   # P0
├── python_sandbox.py + .yaml  # P0
├── latex_compile.py + .yaml   # P0
│
└── tests/
    ├── __init__.py
    └── test_smoke.py       # L0 冒烟测试
```

---

## 使用方式

### 1. CLI

```bash
# 列出所有 skills
python3 -m skills.cli list

# 查看某个 skill 的元数据
python3 -m skills.cli info arxiv_search

# 运行 skill（参数用 JSON 传）
python3 -m skills.cli run arxiv_search --args '{"query":"transformer","max_results":3}'

# 生成给 LLM 看的 skill 描述（用于 prompt routing）
python3 -m skills.cli describe > skills_for_llm.md
```

### 2. Python 模块

```python
from skills.registry import SkillRegistry

reg = SkillRegistry.from_dir("skills")
result = reg.call("arxiv_search", query="RLHF", max_results=5)
for paper in result:
    print(paper["title"])
```

### 3. 直接调用某个 skill

```bash
python3 -m skills.research.arxiv_search --query transformer --max-results 3
python3 -m skills.code.python_sandbox --code "print(1+2)"
python3 -m skills.research.pdf_parser --source url --source-value https://arxiv.org/pdf/1706.03762
```

---

## Smoke 测试

```bash
python3 -m skills.tests.test_smoke
```

输出：
```
============================================================
Skills L0 smoke tests
============================================================

[registry_loads]
  ✓ 加载 4 个 skill: ['arxiv_search', 'latex_compile', 'pdf_parser', 'python_sandbox']

[arxiv_search]
  ✓ arxiv_search 拿到 2 篇，第一篇: Attention Is All You Need...

[python_sandbox]
  ✓ python_sandbox 跑通: stdout='hello\n4'

[python_sandbox_error]
  ✓ python_sandbox 错误捕获: stderr 含 'ValueError'

[pdf_parser_local]
  ⊘ 跳过（未找到本地 PDF）  # 或 ✓ 解析成功

[latex_compile_hello]
  ✓ latex_compile 成功  # 或 ⊘ 跳过（未装 LaTeX）

[describe_for_llm]
  ✓ describe_for_llm 生成 1234 字符
```

---

## 添加新 Skill

1. 创建 `skills/<name>.py`，提供 `run(**kwargs)` 函数
2. 创建 `skills/<name>.yaml`，定义 schema（参考现有 yaml）
3. 在 `skills/registry.yaml` 加 entry
4. 在 `skills/tests/test_smoke.py` 加 smoke test

示例 yaml：

```yaml
name: my_skill
version: "1.0.0"
description: |
  What does this skill do? When to use it? When NOT to use?

input_schema:
  type: object
  properties:
    foo: { type: string }
  required: [foo]

output_schema:
  type: object

failure_handling:
  retry_count: 2
  fallback: "..."

cost_estimate:
  latency_ms: 1000-5000

dependencies: []
```

---

## 已知限制

- **python_sandbox 无沙箱隔离**：MVP 只用 subprocess，适合本地可信环境。生产需要 RestrictedPython / Docker / gVisor。
- **pdf_parser 不支持 OCR**：扫描版 PDF 需要 OCR skill（P1）。
- **latex_compile 单文件**：不处理多文件 LaTeX 项目（output dir 共享状态）。
- **无 LLM 路由**：当前只能手动指定 skill；`registry.describe_for_llm()` 已准备好但没接入 agent loop。

---

## 与 dpr 的关系

dpr (`/Users/zhourui/code/daily-paper-reader/`) 已有部分 skill 实现：
- `web-search.ts` → 本项目 `python_sandbox` 暂不覆盖，等 P1
- `paper-compiler.ts` → 本项目 `latex_compile` 是简化版
- arxiv 抓取在 dpr 是硬编码在 `agents-run.mjs`，本项目用 `arxiv_search` 替代

**W2 任务**：从 dpr 复制 `paper-compiler.ts` 适配到 Python，复用其论文装配逻辑。

---

## 下一步（W1-2 收尾）

- [x] registry + 4 P0 skills
- [x] L0 smoke 测试
- [x] CLI
- [ ] 接入 LLM routing（`describe_for_llm()` 输出喂给 LLM 让它选 skill）
- [ ] P1 skills: semantic_scholar / hf_hub_search / paper_summarizer
- [ ] Skill 单元测试覆盖（用 pytest + mock）

---

*生成于：2026-09-19*