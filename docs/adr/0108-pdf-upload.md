# ADR-0108：单篇/多文件 PDF 上传与撞库提示

- 状态：已采纳（2026-10-18）
- 相关：ADR-0107（研究思路）· 论文库导入（onboarding 文件夹索引）· G-016 首次价值闭环
- 代码：`app/backend/paper_import.py` · `app/frontend/js/papers.js`

## 背景

审计（`.runtime/audit-collection.md`，2026-10-17）实测：

- 全仓**没有任何上传端点**（无 `UploadFile`、无 `/api/upload`）；
- 聊天附件只记文件名；
- 用户导入单篇/少量 PDF 的唯一入口是「填一个放着 PDF 的文件夹**绝对路径**」，
  对「从浏览器/邮件里刚下载一篇论文」的场景完全不成立。

## 决策

新增 `POST /api/papers/import`：以 **PDF 原始字节**为 body 上传，逐文件真实入库。

### 1. 为什么不用 multipart

本项目虚拟环境没有 `python-multipart`，而 FastAPI 的 `UploadFile` 依赖它。
为了一个上传端点引入新运行时依赖（并被 PyInstaller 打包）不划算。
协议选为：

    POST /api/papers/import?filename=paper.pdf&force=0&embed=1
    Content-Type: application/pdf
    body: <PDF bytes>

前端 `fetch(url, {method:'POST', body: File})` 直接发 File，浏览器自动带类型。

### 2. 输入校验

- 只接受 `.pdf` 扩展名 + 文件头 `%PDF-`；文件名只取 basename、去控制字符、限长；
- 流式累计，**超过 50MB 返回 413 且不写任何内容**；
- 解析失败（加密/损坏）显式报错；**扫描件（无文本层）也显式失败**，
  不写台账、不谎报成功（`indexer.pipeline.NoTextLayerError`）。

### 3. 撞库（两层，force=0 时拦截）

1. **同文件**：内容 `sha256` 台账（`data_root/paper_imports.db`）。
   同一文件重复上传不产生第二行；
2. **同题**：归一化标题索引（压空白 + 小写 + 前 60 字符，与
   `scripts/import_zotero_pdfs.norm_title` 同口径），抓「同一篇换文件名/来源」。

响应：

    {"status":"duplicate","duplicate":{"kind":"same_file"|"same_title", ...}}
    {"status":"ok","paper_id":...,"title":...,"chunks":N,"embedded":M,...}

`force=1` 是用户明确确认后的继续。前端用 `window.confirm` 展示撞库信息，
取消则计入「跳过」。

### 4. 入库

- 保存到 `data_root()/imports/<sha前12位>-<安全文件名>.pdf`；
- 走 `indexer.pipeline.index_pdf(conn, path, embed=embed)`（与文件夹索引用同一条
  生产链路，`source='manual'`），不做第二套解析/切块；
- embedding 不可用时由 `index_pdf` 自身降级为纯 FTS；接口如实返回
  `embedded=0 / embedding_state="none"`，不假装语义检索可用；
- 进程内 `threading.Lock` 串行化上传，避免同一文件并发写台账/索引。

### 5. 路由顺序

必须注册在 `library.register_library_routes` **之前**：后者含贪婪
`/api/papers/{paper_id:path}`，晚注册的上传/错误响应会被吞成 paper_id
（与 digest/synthesis 同一纪律）。

### 6. 界面

- 导入面板新增文件选择（`multiple`，accept pdf）+「上传选中 PDF」；
- 支持把文件拖到导入面板（壳重建后重新接线一次，避免拖拽静默失效）；
- 逐文件报告：成功（标题/块数/是否生成向量）、跳过（撞库取消）、失败（原因）；
- 客户端也守 50MB；整批结束刷新统计与列表。

## 不做什么

- 不做 OCR（扫描件显式失败，提示先 OCR）；
- 不自动删除撞库的已有论文，也不自动合并；
- 不把 `force=1` 说成「去重已解决」——它只表示用户确认继续；
- 台账只覆盖本端点上传过的文件；其它来源的历史论文靠标题层兜底。

## 验证

- `tests/app/backend/test_paper_import_api.py`（8 条）：成功入库与台账、
  同文件撞库、同题撞库与 force、非法扩展名/魔数、超限 413、扫描件显式失败、
  文件名去路径、embed=0 报告、路由顺序。
- `app/frontend/tests/paper_upload_ui.test.mjs`（7 条）：入口、点击接线、
  原始字节 POST、撞库确认与 force、逐文件报告、本地 50MB、拖拽重新接线。

## 已知限制

- 大文件（接近 50MB）会在内存中累积一份再写入磁盘；单用户本机场景可接受，
  若未来批量上传需改成边读边写；
- 标题匹配只看前 60 字符，极少数同前缀不同论文可能误报（force 可继续）；
- 扫描件不做 OCR，导入失败后需要外部 OCR 再重试；
- 台账不可用时仍会导入并返回 warning，此时只有标题层兜底。
