# 部署 SOP（E-059）

## 部署架构

```
GitHub Release (tag v1.x.x)
       ↓
   GitHub Actions (CI/CD)
       ↓
   PyPI (包)
       ↓
   用户机器 (curl install.sh | bash)
       ↓
   本地应用 (systemd / launchd)
```

## 阶段 1：本地开发

```bash
# 拉代码
git clone <repo>
cd assistant
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 跑测试
pytest -q

# 启动 dev server
python -m app.backend.server
```

## 阶段 2：内部测试

1. 开发者 push 到 `main`
2. CI 自动跑全量测试 + coverage
3. 维护者拉取 build artifact 人工测试
4. 通过后创建 release tag

## 阶段 3：Beta 发布

1. 创建 `v1.x.0-beta.1` tag
2. CI 发布到 TestPyPI
3. 用户通过 `pip install -i https://test.pypi.org/simple/ research-assistant` 安装
4. 收集反馈 1 周

## 阶段 4：正式发布

1. 合并 beta 反馈 → main
2. 创建 `v1.x.0` tag
3. CI 发布到 PyPI + GitHub Release
4. 更新官网 + 通知订阅用户

## 阶段 5：灰度（可选）

针对大版本：

```
10% 用户 → 30% → 60% → 100%
     ↑ 每个阶段 1 周
```

使用 `scripts/gray_release.py` 管理：

```bash
scripts/gray_release.py --version v2.0.0    # 开始灰度
scripts/gray_release.py --advance             # 推进到 30%
scripts/gray_release.py --rollback            # 回滚
scripts/gray_release.py --status              # 当前状态
```

## 阶段 6：监控

- Prometheus 抓取 `/metrics`
- Grafana 看 dashboard
- 告警通过 AlertManager

## 回滚

发现严重问题：

```bash
# 1. 标记当前版本为 bad
scripts/gray_release.py --rollback

# 2. 代码层面回滚
scripts/rollback.py --to v1.x.y

# 3. 数据库迁移回滚（如果有）
python -m db.migrate --down
```

## 应急响应

P0 故障（应用不可用）：

1. 5 分钟内确认影响范围
2. 决定回滚还是修补
4. 通过 release 渠道发紧急公告
5. 修复后双倍监控 24 小时

## 联系人

| 角色 | 联系方式 |
|------|---------|
| 维护者 | maintainers@research-assistant.app |
| 安全 | security@research-assistant.app |
| 客服 | support@research-assistant.app |