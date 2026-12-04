## 改动摘要
<!-- 简述本 PR 解决的问题、改动动机与核心方案 -->

## 关联 Issue
<!-- 如 Closes #123 -->

## 改动范围
- [ ] 后端 / Core (`app/backend/`, `core/`)
- [ ] 前端 (`app/frontend/`)
- [ ] IM Bot / 定时任务
- [ ] CI / 构建 / 文档 (`.github/`, `packaging/`, `docs/`)

## 合并前自检
- [ ] `ruff check .` 已通过
- [ ] 相关后端单测与前端 `make test-frontend` 已通过
- [ ] 若新增/删除测试目录或 `tests/test_*.py`，已运行 `python -m scripts.gen_test_dirs` 更新 `tests/TEST_DIRS.txt`
- [ ] 未提交任何本地密钥、Token、配置文件或隐私数据
