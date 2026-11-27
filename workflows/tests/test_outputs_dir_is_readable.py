"""产出的位置必须让「界面上查看产出」那条路**真的读得到**。

## 缺陷（2026-10-03 真机验收时发现）

`_resolve_outputs_dir` 原本是「显式指定 > 模板 workdir > 数据根默认」，
而界面那个「查看产出」端点（`GET /api/workflows/output`，
`workflows_api.py`）只允许读 `data_root()/workflow_runs`。
两者**对不上**，实测 4 个形态里 3 个不可读：

| 模板 | 产出目录（原实现） | 端点能读？ |
|---|---|---|
| `repro_bench`（`workdir='./repro'`） | `repro/<run>` | ✗ |
| `literature_map`（`workdir='workspace/papers'`） | `workspace/papers/<run>` | ✗ |
| 无 `workdir` 的 5 个模板 | `<data>/workflow_runs/<run>` | ✓ |
| `workdir` 给绝对路径（在 data_root 内） | `<data>/papers/<run>` | ✗ |

⇒ **做实验（`repro_bench`）和文献综述（`literature_map`）两条主线跑完，
报告在界面上 100% 打不开。** 而 `report`/`outline` 都是 prompt 步、
一定落盘，界面显示「✅ 这一步跑完了」，点「查看产出」报「越界拒绝」。

还多一层：默认 workdir 是**相对**路径 ⇒ 产出位置取决于**启动后端时的 cwd**。
同一台机器换个方式启动，报告就落到别的地方。

## 判据为什么不复刻实现

不变量只有一条：**产出的绝对路径必须落在端点允许的根目录里**。
判据**实调端点的 root 计算**（`data_root()/workflow_runs`），
而不是把常量抄一遍 —— 抄一遍的话，改了 root 那边判据不会红。

⚠ 端点的越界检查本身也有个 `is_absolute()` 死代码
（`resolve()` 之后必为真），所以本文件不依赖那道守卫：
它断的是「路径**在不在**根目录内」，用 `is_relative_to` 自己判。

## 为什么不给 literature_map 保留 workdir

它原来的 docstring 写着「刻意优先用模板 workdir，让综述骨架跟中间产物
待在一起」。那个意图没错，但产出**位置**是引擎的职责：
用户要在界面上找到它、端点要能读它。中间产物是模板自己的事。
耦合两件事的代价是「引擎写了但用户读不到」——
界面全绿而交付物拿不到，比「文件不在同一目录」严重得多。

## 负控

最后两条不许把好路径也拒了：没有 workdir 的模板（占 5/7）
必须仍然落在同一个根目录下；同一个 run 名重跑不许互相覆盖。
"""
import os
from pathlib import Path

import pytest


@pytest.fixture()
def out_root(tmp_path, monkeypatch):
    """把 `core.paths` 的数据根指到 tmp_path，返回端点允许的根目录。

    刻意走**端点用的同一个** `data_root()`，而不是自己拼一个常量 ——
    端点改了基准，本判据会跟着变红，而不是继续验旧地方。
    """
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    from core.paths import data_root
    return (Path(data_root()) / "workflow_runs").resolve()


def _inside(p: Path, root: Path) -> bool:
    try:
        return p.resolve().is_relative_to(root)
    except (AttributeError, OSError, RuntimeError):
        return str(p.resolve()).startswith(str(root) + os.sep)


class Test产出必须落在端点允许的根目录里:
    """每一条都是一个**真实模板**的参数形态，不是编出来的。"""

    @pytest.mark.parametrize("params,label", [
        ({"workdir": "./repro"}, "repro_bench 默认"),
        ({"workdir": "workspace/papers"}, "literature_map 默认"),
        ({}, "paper_deep_read 等（无 workdir）"),
        ({"workdir": "deep/nested/dir"}, "多级相对 workdir"),
    ])
    def test_形态落在根目录内(self, out_root, params, label):
        from workflows.engine import _resolve_outputs_dir
        out = _resolve_outputs_dir("demo", params)
        assert out.is_absolute(), \
            "%s ⇒ 产出是相对路径，位置取决于启动 cwd：%s" % (label, out)
        assert _inside(out, out_root), \
            "%s ⇒ 端点会判越界拒绝，界面打不开：%s 不在 %s 内" % (
                label, out, out_root)

    def test_绝对workdir也在根目录内(self, out_root, tmp_path):
        """⚠ 最狠的一种：用户**显式**给了绝对路径且在数据根内，仍被拒过。

        这种情况最容易被当成「用户配错了」而甩回去 ——
        实际上是他照着「产出目录」参数填的，模板没告诉他那个参数
        会决定产出位置。
        """
        from workflows.engine import _resolve_outputs_dir
        out = _resolve_outputs_dir(
            "demo", {"workdir": str(out_root.parent / "papers")})
        assert _inside(out, out_root), out

    def test_override只能在根目录内指定(self, out_root):
        """`override` 原本接受任意路径 —— 那是**任意写路径的口子**。"""
        from workflows.engine import _resolve_outputs_dir
        ok = _resolve_outputs_dir("demo", {}, "sub/dir")
        assert _inside(ok, out_root), ok
        evil = _resolve_outputs_dir("demo", {}, "/tmp/anywhere-else")
        assert _inside(evil, out_root), \
            "override 越界写到了 %s（任意写路径的口子）" % evil

    def test_不同模板落在同一根目录下(self, out_root):
        """7 个模板共用一条规则 —— 界面不需要按模板分别找地方。"""
        from workflows.engine import _resolve_outputs_dir
        for name, params in [
            ("repro_bench", {"workdir": "./repro"}),
            ("literature_map", {"workdir": "workspace/papers"}),
            ("paper_deep_read", {}),
        ]:
            out = _resolve_outputs_dir(name, params)
            assert _inside(out, out_root), "%s ⇒ %s" % (name, out)


class Test负控_不许把好路径也拒了:
    def test_子目录名带模板名和时间戳(self, out_root):
        from workflows.engine import _resolve_outputs_dir
        out = _resolve_outputs_dir("repro_bench", {})
        assert out.name.startswith("repro_bench-"), out
        assert out.parent == out_root, \
            "父目录必须就是 workflow_runs：%s" % out.parent

    # ⚠ 这里**曾经**还有一条「同名重跑不互相覆盖」，写完就判红了：
    #   时间戳精确到**秒**（`%Y%m%d-%H%M%S`），同一秒内两次调用撞同一目录。
    #   ⇒ 那是**既有行为**、不是本轮改动引入的，而且它测的是「时间戳粒度」
    #     这另一件事（与「产出位置是否可读」无关）。
    #   按范围纪律不顺手扩大改动面，移到 CLAUDE.md 待办；
    #   真要修的话是毫秒/微秒粒度或加序号，注意有测试断目录名前缀。


class Test同名重跑不许互相覆盖:
    """⚠ 2026-10-03 补：这条**本文件第一版曾经写过，被我移出去了**。

    当时判红的原因是时间戳精确到**秒** —— 同一秒内两次调用撞同一目录。
    我按范围纪律把它当「与本轮改动无关的既有缺陷」移出并记进待办；
    现在正式修，补判据。

    ## 活证据（修前，同一秒跑两次同名模板）

        run A output_path = …/workflow_runs/dup-20261003-122618/draft.md
        run B output_path = …/workflow_runs/dup-20261003-122618/draft.md
        两个 run 指向同一个文件 = True
        磁盘上现在存的是：'第二次跑出来的正文'
        第一次的产出还在吗 = False

    而界面上两条 run 记录**都显示「✅ 完成」**、都点「查看产出」，
    用户点第一条看到的是**第二次**的内容 ——
    产物丢了，而且**记录与产物对不上**。

    触发条件不是假想：面板上连点两次「运行」就是。

    ## 修后实测

        run A -> dup-20261003-122644          内容='第一次跑出来的正文'
        run B -> dup-20261003-122644-2       内容='第二次跑出来的正文'
        run C -> dup-20261003-122644-3       内容='第三次跑出来的正文'
    """

    def test_目录已存在时必须让开(self, out_root):
        from workflows.engine import _resolve_outputs_dir
        a = _resolve_outputs_dir("dup", {})
        a.mkdir(parents=True)          # 模拟第一次 run 已经落了盘
        b = _resolve_outputs_dir("dup", {})
        assert b != a, "目录已存在却还返回同一个路径：%s" % b
        assert b.parent == a.parent, "让开后不该换上层目录：%s / %s" % (a, b)

    def test_连续多次互不相同(self, out_root):
        from workflows.engine import _resolve_outputs_dir
        seen = set()
        for i in range(5):
            d = _resolve_outputs_dir("dup", {})
            assert d not in seen, "第 %d 次撞上了前面的目录：%s" % (i, d)
            seen.add(d)
            d.mkdir(parents=True)      # 每次都真的占住

    def test_让开时仍在前缀内(self, out_root):
        """让开只能加序号，不许跑出基准目录。"""
        from workflows.engine import _resolve_outputs_dir
        _resolve_outputs_dir("dup", {}).mkdir(parents=True)
        b = _resolve_outputs_dir("dup", {})
        assert b.resolve().is_relative_to(out_root.resolve()), b
        assert b.name.startswith("dup-"), b

    def test_端到端两次跑的内容都在(self, tmp_path, out_root):
        """不只看路径不同 —— 要看**磁盘上两份内容都还在**。

        只断「路径不同」的话，一个「第二次把第一次删了再写自己」的
        实现也能通过；而那正是用户真正受害的地方。
        """
        from workflows.engine import run_workflow

        class _LLM:
            def __init__(self, t):
                self.t = t

            def chat(self, *a, **k):
                return self.t

        tpl = tmp_path / "dup.yaml"
        tpl.write_text("name: dup\nsteps:\n  - id: draft\n"
                       "    prompt: 'x'\n", encoding="utf-8")
        a = run_workflow(str(tpl), llm=_LLM("第一次跑出来的正文"))
        b = run_workflow(str(tpl), llm=_LLM("第二次跑出来的正文"))
        pa, pb = a.steps[0].output_path, b.steps[0].output_path
        assert pa != pb, "两个 run 指向同一个文件：%s" % pa
        assert "第一次" in open(pa, encoding="utf-8").read(), \
            "第一次的产出被覆盖了 —— 用户看到的『✅ 完成』是假的"
        assert "第二次" in open(pb, encoding="utf-8").read()
