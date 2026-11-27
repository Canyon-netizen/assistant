# 故障排除

本文档帮助用户按症状排查和解决问题。

## 0. 先做这三件事

```bash
assistant --version            # 版本
assistant doctor               # 环境自检（失败项会给出修复命令）
assistant log export           # 生成脱敏日志包，反馈问题时附上
```

如果 `assistant` 命令本身不可用，用完整路径，例如 macOS：
`/Applications/Assistant.app/Contents/MacOS/Assistant doctor`。

---

## 1. 应用打不开 / 闪退

### 症状

双击图标无反应；或启动后窗口一闪即消失。

### 诊断

| 平台 | 命令 | 关注点 |
|------|------|--------|
| macOS | `log show --predicate 'process == "Assistant"' --last 5m` | `Killed: 9`、签名/公证错误 |
| macOS | `spctl --assess -vv /Applications/Assistant.app` | `source=no usable signature` |
| Windows | `eventvwr` → Windows 日志 → 应用程序 | `.NET`/`VCRUNTIME` 缺失 |
| Linux | `assistant` 在终端里直接运行 | 具体的 `ImportError`/`.so` 缺失 |

### 修复

- macOS 提示"已损坏"：重新下载（旧版本可能未公证），或
  `xattr -dr com.apple.quarantine /Applications/Assistant.app`
- Linux 报 `libtk8.6.so: cannot open shared object file`：
  `sudo apt install python3-tk`（Fedora: `python3-tkinter`）
- Windows 缺少 VC 运行库：安装
  [Microsoft Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe)
- 全部无效：`ASSISTANT_SAFE_MODE=1 assistant` 以安全模式启动（禁用所有 Skill）

---

## 2. 无法连接模型 / 401 / 429

### 诊断

```bash
assistant doctor --network
curl -s -o /dev/null -w "%{http_code}\n" https://api.anthropic.com/v1/models \
  -H "x-api-key: $ANTHROPIC_API_KEY"
```

### 常见错误对照

| 状态码 | 含义 | 修复 |
|--------|------|------|
| 401 | Key 无效 | 重新复制 Key，确认无空格/换行 |
| 403 | 权限或区域限制 | 检查账号权限与区域；企业代理是否拦截 |
| 404 | Base URL 或模型名错误 | 核对 `model` 名称与 Base URL 路径 |
| 429 | 触发速率/额度限制 | 降低并发，或稍后重试；检查账户余额 |
| 5xx | 服务端问题 | 稍后重试；查看状态页 |
| 超时 | 网络/代理 | 设置 `HTTPS_PROXY`，或在设置里配置代理 |

### 企业内网自签证书

```bash
export REQUESTS_CA_BUNDLE=/etc/ssl/certs/company-ca.pem
export SSL_CERT_FILE=/etc/ssl/certs/company-ca.pem
```

---

## 3. 界面卡顿 / 内存飙升

```bash
assistant doctor --perf            # 打印进程内存、线程数、数据库大小
assistant db compact               # 压缩历史数据库
```

- 历史会话超过 5000 条时建议开启自动归档（设置 → 数据管理）
- 关闭设置 → 性能 → 并行 Worker（默认 4）中的多余并发
- 本地模型场景：模型加载本身占用 5GB+，属预期行为

---

## 4. 中文输入 / 显示问题

| 现象 | 修复 |
|------|------|
| 中文字体显示为方块 | Linux: `sudo apt install fonts-noto-cjk` |
| 输入法候选框不跟随光标 | 使用 X11 而非 Wayland，或在 fcitx5 设置中开启 "GTK IM Module" |
| 复制粘贴乱码 | 设置 `LANG=zh_CN.UTF-8`（`localectl set-locale`） |

---

## 5. 安装包相关问题

| 现象 | 修复 |
|------|------|
| DMG 提示"无法验证开发者" | 确认系统时间正确；重新下载；检查是否被企业代理换包 |
| MSI 被组策略拦截 | 联系 IT 将签名者加入允许列表 |
| AppImage 报 FUSE 错误 | `sudo apt install libfuse2` 或用 `--appimage-extract-and-run` |
| apt 报 NO_PUBKEY | 重新导入仓库公钥 |

---

## 6. 数据相关

```bash
assistant backup create            # 备份
assistant backup list
assistant data doctor              # SQLite 完整性检查 + 孤立文件扫描
assistant data reset --confirm     # ⚠️ 清空数据（会先自动备份）
```

数据库损坏时的恢复：

```bash
sqlite3 ~/.local/share/assistant/conversations.db "PRAGMA integrity_check;"
# 损坏时从最近备份恢复
assistant backup restore <archive>
```

---

## 7. 还是解决不了

收集以下信息后提交 issue：

1. `assistant --version`
2. `assistant doctor --json`
3. `assistant log export` 生成的日志包
4. 复现步骤（尽量最小化）
5. 系统信息（`winver` / `sw_vers` / `cat /etc/os-release`）

> 请勿在 issue 中直接粘贴 API Key 或完整对话内容。
