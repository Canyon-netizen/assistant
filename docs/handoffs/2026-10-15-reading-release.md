# 论文阅读交付说明（同事版）

日期：2026-10-15。对应规格：G-006-80。

## 交付范围

本轮将主线已有论文阅读修复落实到可测试的 macOS 应用包，并修复打包和缓存写入问题。原有阅读功能与验收步骤见[论文阅读功能交接](2026-10-15-paper-reading-handoff.md)，第12—16节说明近期的追问选段、引用组和限定待核修复。

阅读时，当前问题决定证据选段，普通追问允许重新查看原文；句后与相邻数字引用组统一绑定。模型给出支持建议而原文限定仍需确认时，界面保留建议，同时将句级状态标为待核。旧报告不会自动回算，需主动重新核查。

这些能力用于辅助原文核对，完整论文理解的原19项验收仍未全部满足。此前未达到采用条件的多调用核查实验没有接入默认流程。

## 本轮修改

| 位置 | 修改及作用 |
| --- | --- |
| `app/app.py`、`app/bundle_verify.py` | 新增 `--verify-reading-bundle`，在常规GUI、单实例和后端启动之前进入离线检查；使用临时数据目录并在结束后清理。 |
| `packaging/macos/build_app.sh` | 先写资源指纹，再签名和严格验证；运行包内真实可执行文件后再次验签。签名失败、报告缺失或无效均中断构建，旧报告提前移除。 |
| `packaging/macos/pyinstaller.spec` | 显式收集提示注册表代码；排除机器生成的 `skills/registry.json` 缓存。原有提示YAML数据收集继续保留。 |
| `skills/router_registry.py` | 打包态默认缓存只写用户数据目录，即使应用包当前可写也不写入；加载优先用户缓存。缓存保存失败时保留本次已扫描的功能并记录降级。 |
| `tests/e1/`、`skills/tests/` | 覆盖真实源码入口、失败构建、报告新鲜度、缓存落点和数据排除；产物测试支持指定隔离构建目录，指定路径不存在时失败。 |

离线入口实际调用提示渲染、引用组、句后分句、阅读路由注册、末尾请求、否定提供梯度的限定待核，以及包内缓存写入；核对模块来自应用包，并核对提示与前端资源字节。网络与子进程接口的尝试会被阻止并计数，尝试不为零时检查失败。这是特定检查路径的验证，不是通用安全沙箱。

## 构建与复查

在 macOS 上使用已准备的项目环境，运行：

```bash
ASSISTANT_BUILD_PYTHON="$PWD/.venv/bin/python" \
ASSISTANT_BUILD_WORK_DIR="$PWD/.runtime/reading-release/build" \
ASSISTANT_BUILD_DIST_DIR="$PWD/.runtime/reading-release/dist" \
bash packaging/macos/build_app.sh
```

隔离输出不支持 `--clean`；需要全新构建时换一个输出目录。脚本不安装依赖或启动模型。产物位于 `.runtime/reading-release/dist/ResearchAssistant.app`，报告位于 `.runtime/reading-release/build/reading-verification.json`。

可再次运行包内检查，报告必须写在应用包外：

```bash
.runtime/reading-release/dist/ResearchAssistant.app/Contents/MacOS/ResearchAssistant \
  --verify-reading-bundle --report "$PWD/.runtime/reading-release/verify-again.json"
codesign --verify --deep --strict .runtime/reading-release/dist/ResearchAssistant.app
ASSISTANT_RELEASE_APP_PATH="$PWD/.runtime/reading-release/dist/ResearchAssistant.app" \
  .venv/bin/python -m pytest tests/e1 -q
```

源码调试可加 `--allow-source`，但这种报告的 `bundle_verified` 始终为 false，不能替代包内验证。源码指纹用于发现忘记重建，不是编译代码的密码学证明。

## 本轮验证结果

真实 arm64 应用包的11项离线检查全部通过：`mode=frozen`、`bundle_verified=true`，受控接口的网络/子进程尝试均为0；检查前后严格验签通过。没有用源码运行的通过替代实际包内执行。

技能目录1955项通过、46跳过；新增入口及构建失败检查9项通过；完整应用目录3108项通过、3项失败、1跳过。失败测试与前次主线记录相同，断言错误逐项一致：

- `tests/app/backend/test_tag_papers.py::test_steering_covers_generic_verb_usage`
- `tests/app/test_score_scale_truth.py::test_real_library_distribution_is_what_the_comments_claim`
- `tests/app/test_zh_bridge_traceable.py::test_端到端_面板响应真的带桥接说明`

提示注册表15项、仓库规范202项通过，64个测试目录登记一致。指定新产物的完整E1目录为580通过、22失败、1跳过，打包及新鲜度相关检查无失败。22项失败集中在论文库画像、检索与作用域等断言；使用同一份测试数据，在修改前主线 `c25aba65` 导出目录回跑涉及的六个文件，同样22失败、173通过，失败用例及仅去除对象内存地址后的断言错误一致。没有修改断言或数据库来消除红灯。

云端提交 `91f75aad` 的CI与Coverage均失败，代表任务步骤列表为空，两份日志请求均返回404/BlobNotFound，原因未知。合并提交前的最终检查状态见[PR #93](https://github.com/Canyon-netizen/assistant/pull/93)验证记录。本地通过不能替代云端通过，当前不能称全仓绿灯。前端源码未改，本轮未重跑完整前端。

本地ZIP实际解压后再次运行11项包内检查并验签通过；完整GUI、安装升级与科学验收仍未验证。

第一批 `565a7aba` 为实现与测试；第二批为本说明、功能交接第17节、ADR0099及数据契约；第三批补齐E1主线对照和云端失败记录。按授权分批推送并走普通合并，不关闭检查或绕过分支保护。

## 使用边界与接手工作

本轮产物是开发测试包，采用 ad-hoc 签名，没有 Apple 公证。没有验证完整GUI交互、安装升级或新的真实论文生成结果，也没有覆盖正在运行的旧实例。应用包和ZIP保留在本机构建目录，不提交进Git或发布为GitHub Release。

核查与生成使用当前配置的模型端点。实际论文测试仍使用服务器单卡；本轮离线检查不调用模型、不上传论文，不在本地启动模型服务。

同事接手后，应先在隔离数据下验证GUI阅读、引用回看、核查、草稿和历史导出，再用原科学验收问题核对内容。软件契约通过与模型理解达标须分别记录。
