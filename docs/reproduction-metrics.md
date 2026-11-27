# 复现结果的指标核对

在「论文复现 + 数字核对」流程里，可以核对本次实验实际输出与论文参照的数值差异。核对由代码完成，不依赖模型；流程结束后，在 `metrics_check` 步骤中预览或下载 Markdown 表。

## 准备论文参照

把参照保存为 JSON 文件，填入流程参数 `reference_metrics` 的绝对路径。下面仅为格式示例，数值与出处都是演示数据：

```json
{
  "schema_version": 1,
  "conditions": {
    "dataset": "demo-classification-v1",
    "split": "test",
    "seed": 42,
    "model": "demo-baseline"
  },
  "metrics": [
    {
      "name": "accuracy",
      "unit": "fraction",
      "value": 0.9,
      "atol": 0.01,
      "rtol": 0,
      "source": "演示参照，非真实论文；实际使用时填写论文、表号、行列及版本"
    }
  ]
}
```

`atol` 是绝对容差，`rtol` 是相对容差，必须由你明确指定。允许绝对差为 `atol + rtol × abs(参照值)`，边界值包含在内。不设默认容差，不把 90% 自动转为 0.9。名称和单位按原文精确匹配。

## 让实验命令输出本次测量

在实验命令结束前，将实际算出的指标输出为 stdout 中唯一的一行：

```python
import json

# accuracy 应由本次评测实际计算得到，不要填论文参照或旧日志中的数值。
payload = {
    "schema_version": 1,
    "conditions": {
        "dataset": "demo-classification-v1", "split": "test",
        "seed": 42, "model": "demo-baseline",
    },
    "metrics": [{"name": "accuracy", "unit": "fraction", "value": accuracy}],
}
print("RESEARCH_METRICS: " + json.dumps(payload, ensure_ascii=False, allow_nan=False))
```

测量与参照的完整 `conditions` 必须相同，包括字段和类型。请填入对比较有影响的数据版本、划分、模型、预处理、种子等条件。不同条件会显示「未核对」，不能用删去条件的方式掩盖差异。

先用默认 `dry_run=true` 查看命令与目标环境，日志仍会保存。确认后设为 `false` 执行。依赖未识别时仍可运行你明确给出的命令，但会提示环境一致性未验证。

## 选择运行环境

`repro_venv` 默认 `true`，在克隆目录的 `.venv` 建立 Python 环境。后续依赖安装和裸 `python`、`python3`、`pip` 命令使用其 PATH/VIRTUAL_ENV；环境不存在或创建失败就停止，不回退到全局 Python。目录带空格或使用相对路径也可运行。

`repro_python` 选择创建环境的外部 Python 可执行文件，例如所需 Python 版本的绝对路径。源码运行默认当前解释器；桌面包默认 PATH 中的外部 `python3`。不自动安装缺失的 Python，找不到时明确报错。虚拟环境使用自带 pip，不自动联网升级；需要升级时可在你明确的安装或实验命令中完成。

已有可用环境时可设 `repro_venv=false`，并在命令中明确使用其解释器或 `conda run`。conda 声明与 Python venv 不能混用，需先准备目标 conda 环境再关闭此开关；关闭后 `repro_python` 不使用。依赖安装可能写入当前选择的环境。

环境报告的 `configured` 只表示命令上下文已配置。软件保留你明确给出的 shell 命令，不改写绝对解释器、显式 pip 配置、`conda run` 或命令内环境覆盖，因此不能仅凭此状态证明每个子进程实际使用了目标解释器或实验环境符合论文要求。

## 绑定仓库与版本

原流程在准备后绑定用户指定的仓库来源、完整 commit 和请求版本。已有目录仅在它本身为 Git 仓库、origin 对上来源、HEAD 对上请求版本且已跟踪文件无改动时复用。不会自动覆盖、清空、切换或更新已有目录；不一致时请保留原目录并选择新的 `workdir`。

`ref` 可填分支、标签或完整 commit SHA。新克隆会准备该版本，SHA 不存在或无法取回时明确失败，不改用默认分支。原流程要求有效准备绑定，每条命令启动前重新核对；来源、HEAD 或已跟踪文件变化就停止后续执行。已跟踪文件被依赖安装修改时，也不会继续运行实验。干跑仍会准备仓库，只是不创建 Python 环境或执行安装、实验。

核对表附来源与完整 commit；URL 用户信息、查询和片段不进入仓库展示和流程产物参数头，执行参数保持原值。它不是 shell 命令和脚本输出的通用脱敏器。

校验是本地 Git 状态，不证明仓库官方身份或远端最新版本；未跟踪文件、外部代码及运行中的自修改未验证。启用 assume-unchanged/skip-worktree 的工作树需换用完整克隆。直接调用 `code_reproduce` 在本地目录运行仍可使用，但没有提供来源绑定时报告 `repository.state=unverified`。

## 结果如何解释

| 结果 | 含义 |
|---|---|
| verified | 参照里声明的指标均取得测量，单位一致且差值在显式容差内 |
| deviation | 至少一项可比较指标超出容差 |
| partial | 部分指标可核对，其余缺测量或单位不一致 |
| unverified | 干跑、执行失败、缺指标或参照、条件不同，或全部指标不可比较 |
| invalid | 参照或测量结构无效，或缺少本次成功实验步骤来源 |

只采集本次成功用户实验命令的 stdout；安装命令、stderr、旧文件与旧日志均不能替代测量。多个指标标记会被拒绝。一个文档最多 64 KiB、100 个不同名称的指标和 32 个平铺条件；数字须有限，不能用字符串或布尔值，JSON 不得重复字段。

核对表记录差值、允许绝对差、参照出处与文件 SHA-256。参照由你提供，软件尚未自动验证论文出处。参照之外的测量会列为「未核对」。命令自身是否读取了旧缓存、实验协议是否正确、环境是否等价、结果是否有统计显著性，也不由这一张表证明。单次指标符合只表示声明范围内的数值一致性。
