# 用户案例

本文档展示用户在实际场景中使用 Assistant 的案例，涵盖论文阅读、代码复现、写作等典型用途。

---

## 案例一：科研论文阅读

> **一句话总结**：博士生用 arxiv-search + paper-summary 工作流，每周文献调研时间从 3 小时缩短到 20 分钟。

### 背景

某高校计算机系博士生，每周需要阅读 30-40 篇最新 arXiv 论文，筛选与研究方向相关的文献。传统方式是手动搜索、逐篇阅读摘要，耗时巨大。

### 方案

使用 Assistant 的以下能力：

1. 安装 `arxiv-search` Skill
2. 安装 `paper-summary` Skill
3. 创建 Workflow：自动搜索 → 摘要 → 相关性评分

```yaml
# paper-triage workflow
name: paper-triage
params: [topic]
steps:
  - skill: arxiv-search
    args: {query: "${topic}", max_results: 40}
  - skill: paper-summary
    args: {max_papers: 10}
  - skill: relevance-score
    args: {criteria: "与主题相关性、方法新颖性"}
  - action: report
    template: "daily-digest.md"
```

### 效果对比

| 指标 | 之前 | 之后 | 变化 |
|------|------|------|------|
| 每周耗时 | 3 小时 | 20 分钟 | -89% |
| 覆盖论文数 | 15 篇 | 40 篇 | +167% |
| 遗漏重要论文 | 偶有发生 | 基本消除 | - |

### 用户原话

> "以前周五下午全用来筛论文，现在点一下就有一份带评分的清单，我只要读 top 5 就行。" —— 某高校博士生

### 复现步骤

1. 安装 `arxiv-search` 与 `relevance-score` 两个 Skill
2. 在设置 → Workflows 导入上面的 `paper-triage`
3. 配置每天 9:00 定时执行
4. 在设置 → 通知中开启结果推送

---

## 案例二：代码复现

> **一句话总结**：研究生用 code-reproduce 工作流，将论文代码复现时间从 2 天缩短到 2 小时。

### 背景

研究新论文时，需要根据描述复现代码。传统方式是逐行理解论文、搜索 GitHub、尝试运行，经常卡在依赖安装和环境配置上。

### 方案

使用 Assistant 的以下能力：

1. 安装 `github-search` Skill
2. 安装 `python-sandbox` Skill
3. 创建 Workflow：搜索开源实现 → 环境检测 → 自动安装依赖 → 运行验证

```yaml
# code-reproduce workflow
name: code-reproduce
params: [paper_title]
steps:
  - skill: github-search
    args: {query: "${paper_title} implementation", sort: stars}
  - skill: python-sandbox
    args: |
      import subprocess
      result = subprocess.run(
          ["bash", "-c", "pip install -r requirements.txt && python test.py"],
          capture_output=True, text=True, timeout=300
      )
      print(result.stdout + result.stderr)
```

### 效果对比

| 指标 | 之前 | 之后 | 变化 |
|------|------|------|------|
| 复现时间 | 2 天 | 2 小时 | -92% |
| 成功率 | 60% | 85% | +25% |
| 依赖问题 | 频繁 | 自动解决 | - |

### 用户原话

> "直接帮我找到了 GitHub 上最火的实现，还自动装好了依赖，省了很多查文档的时间。" —— 某研究团队

### 复现步骤

1. 安装 `github-search` 与 `python-sandbox` Skill
2. 导入代码复现 Workflow
3. 输入论文标题，自动完成搜索和复现

---

## 案例三：技术写作

> **一句话总结**：技术作家用 report-generator 工作流，将文档撰写效率提升 3 倍。

### 背景

技术写作者需要根据调研结果撰写产品文档、API 文档等。传统方式是手动整理资料、逐段撰写，效率较低。

### 方案

使用 Assistant 的以下能力：

1. 安装 `report-generator` Skill
2. 安装 `markdown-formatter` Skill
3. 创建 Workflow：整理资料 → 生成大纲 → 自动撰写 → 格式优化

```yaml
# tech-doc workflow
name: tech-doc
params: [topic, audience]
steps:
  - skill: web-search
    args: {query: "${topic}", max_results: 10}
  - skill: report-generator
    args: {topic: "${topic}", audience: "${audience}", format: markdown}
  - skill: markdown-formatter
    args: {style: technical}
```

### 效果对比

| 指标 | 之前 | 之后 | 变化 |
|------|------|------|------|
| 撰写时间 | 4 小时/篇 | 1.3 小时/篇 | -67% |
| 格式一致性 | 手动维护 | 自动统一 | - |
| 初稿完成度 | 50% | 80% | +30% |

### 用户原话

> "帮我快速搭好了文档框架，我只需要补充细节就行，效率高多了。" —— 某科技公司技术写作者

### 复现步骤

1. 安装 `report-generator` Skill
2. 导入技术写作 Workflow
3. 输入主题和受众，自动生成文档

---

## 提交案例

有想分享的使用场景？按模板填写后提交 PR，我们会在获得授权后发布（可选择匿名或使用化名）。

---

## 说明

- 案例中的时间与效果数据均来自用户自述或内部实测，非实验室环境
- 涉及真实用户时均已获得公开发布授权
- 案例会随版本更新而修订，页面底部标注"最后验证于 v1.0.0"
