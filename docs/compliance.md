# 合规设计（论文获取边界）

> 对应 commit：G-015-1 · 实现位置：代码约束 + 本文档 + DISCLAIMER.md

## 论文获取的三种合法来源

1. **开放获取（OA）**：arXiv / PMC / DOAJ / OpenReview → 工具内可直接下载
2. **用户已有权限**：校园网 / 机构订阅 / 已购 → 用户手动放入 `workspace/papers/`，工具只做本地索引
3. **作者个人主页**：用户自行判断

## 工具边界（永不逾越）

- ❌ 不内置任何付费出版商（Elsevier / IEEE / Springer / ACM）内容的下载
- ❌ 不绕过任何付费墙 / DRM / 技术保护措施
- ❌ 不提供"批量镜像获取"的任何代码 / 链接 / 指引
- ✅ 只做两件事：「你已有 PDF 的本地索引」与「开放获取来源的下载」

## 代码约束（实现位置）

| 约束 | 位置 | 行为 |
|------|------|------|
| 下载域名白名单 | `skills/arxiv_search/` 等下载类 skill | 非白名单域名抛 `PermissionError` |
| 索引路径边界 | `indexer/pipeline.py` | 只扫描 `workspace/papers` 下的文件 |
| 无付费库下载代码 | 全仓库 | 无代码 = 无功能（设计原则） |

白名单（`ALLOWED_DOWNLOAD_DOMAINS`）：
```
arxiv.org, export.arxiv.org, ncbi.nlm.nih.gov, doaj.org, openreview.net
```

## 用户责任

工具是中立的本地索引器。用户应确保自己索引的 PDF 的获取方式合法；
AI 生成内容不构成学术结论，引用前需核对原文（见 DISCLAIMER.md）。

## 免责声明的出现位置

- [x] `DISCLAIMER.md`（仓库根）
- [ ] README.md（发布时补）
- [ ] 首次启动页面（G-016 首次价值流程中已规划）
