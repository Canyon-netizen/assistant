# 发布 SOP

发布负责人（Release Manager）每版本轮换。全程约 3 小时，其中人工确认约
30 分钟。

## 0. 发布前一周

- [ ] 冻结范围：确认 milestone 内 issue 全部关闭或延期
- [ ] 检查证书有效期：`security find-identity -p codesigning -v`（Mac）、
      `certutil -store My`（Win，需 > 30 天）
- [ ] 检查公证凭据：`xcrun notarytool history --keychain-profile AC_PASSWORD`
- [ ] 检查 Sparkle/Squirrel 的 Ed25519 私钥可读取
- [ ] 升级依赖并跑全量回归：`pytest -q && bash scripts/e2e.sh`
- [ ] 确认最低系统要求未被意外抬高（macOS 15.0+ / Win10 1809+ / glibc 2.31+）

## 1. 版本推进（发布当天 T-60min）

```bash
git checkout main && git pull --ff-only
bash scripts/release.sh bump minor          # 0.9.0 -> 1.0.0
```

脚本会：

1. 校验工作区干净、`main` 与远端一致
2. 更新 `app/__init__.py:__version__`、`pyproject.toml`、`package.json`（前端）
3. 用 git-cliff 生成 CHANGELOG 段落并插入
4. 输出 diff 供人工检查

人工检查清单：

- [ ] 版本号三处一致（`assistant --version` 能读到同一个值）
- [ ] CHANGELOG 无遗漏、无内部提交泄漏（如 `chore:` 不应出现）
- [ ] 破坏性变更已在"升级注意"章节说明

```bash
git commit -s -am "chore(release): v1.0.0"
git tag -a v1.0.0 -m "1.0.0"
git push origin main v1.0.0
```

推送 tag 触发 `release.yml`。

## 2. 流水线执行（T-30min，自动）

```
release.yml
 ├── validate      版本一致性、CHANGELOG 存在、tag 匹配
 ├── macos         PyInstaller -> dmg -> codesign -> notarize -> staple
 ├── windows       PyInstaller -> NSIS/MSI -> signtool -> Squirrel nupkg
 ├── linux         AppImage / deb / rpm / Flatpak -> 签名
 ├── verify        安装产物在干净容器/VM 中冒烟测试
 └── publish       上传更新源（appcast / RELEASES / apt+yum repo）
```

流水线失败的标准处置：

| 失败点 | 常见原因 | 处置 |
|--------|----------|------|
| validate | 版本号不一致 | 本地修好重打 tag（删除远端 tag） |
| macos notarize | 凭据过期/权限 | 见 runbooks/rollback.md 附录，修复后 `--resume` |
| windows signtool | 时间戳服务超时 | 重试；连续失败换 `timestamp.digicert.com` |
| linux verify | glibc 版本不符 | 检查构建镜像，勿在开发机降级 |
| publish | 更新源写入非原子 | 中断发布，见回滚手册 |

## 3. 产物校验（T-10min，人工）

```bash
bash scripts/verify_release.sh v1.0.0
```

脚本逐项检查：

- SHA256SUMS 覆盖全部产物且校验通过
- dmg：`codesign -dv --verbose=4` 签名主体正确；`spctl -a -t open --context context:primary-signature` 返回 accepted
- dmg：`xcrun stapler validate` 通过（公证票据已订）
- exe/msi：`signtool verify /pa /v` 通过，证书主体为 "Assistant Labs, Inc."
- deb/rpm：`dpkg-sig --verify` / `rpm -K` 通过
- 清单一致性：更新源的 `appcast.xml` / `RELEASES` 指向的版本与 tag 一致

三平台人工冒烟（每项 5 分钟）：

1. 全新机器（或干净 VM）运行安装包，完成一次"提问 → 得到回答 → 改配置"闭环
2. 检查旧版本升级路径：装上一个正式版，再触发更新，确认配置与历史保留
3. 卸载后确认用户数据保留（除 `--purge`）

## 4. 发布（T+0）

```bash
# 更新源切换（原子操作：先上传新目录，再切软链接）
bash servers/apt/publish.sh 1.0.0
bash servers/yum/publish.sh 1.0.0
bash servers/sparkle/publish.sh 1.0.0      # 重新生成并签名 appcast.xml
bash servers/squirrel/publish.sh 1.0.0     # 重新生成 RELEASES
```

- [ ] 灰度：先只对 5% 用户下发更新（appcast 分渠道 `beta` -> `stable`）
- [ ] 观察 24h 崩溃率与更新失败率，正常后放开 100%
- [ ] GitHub Release 从 draft 转为 published，附 SHA256SUMS 与发行说明

## 5. 公告

- [ ] 官网下载页与文档更新到新版本号
- [ ] 在社区发布 changelog 摘要（链接完整文档）
- [ ] 若有破坏性变更，提前 2 周已在应用内提示过的记录附上

## 6. 回滚（出现 P0/P1 问题时）

详见 [runbooks/rollback.md](./runbooks/rollback.md)。速查：

```bash
# 1. 立即止血：把更新源指回上一个版本（更新源软链接）
bash servers/apt/publish.sh 0.9.9 --force
bash servers/sparkle/publish.sh 0.9.9 --force

# 2. 应用内提示：已升级用户收到"建议回退"通知
assistant admin notify --channel in-app --version broken=1.0.0 --message "..."

# 3. 修复后发补丁版 v1.0.1，重新走本 SOP（走 hotfix 分支）
```

回滚决策标准：影响 ≥ 5% 用户且无临时绕过方案，或存在数据损坏风险时立即
回滚。

## 7. 事后复盘（T+72h）

- [ ] 记录本次发布耗时、失败点、人工干预次数
- [ ] 任何一步"靠记忆完成"的操作补进本 SOP
- [ ] P0/P1 事故 48h 内出复盘文档，含时间线与改进项（附 owner 与日期）
