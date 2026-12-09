"""工作流步骤的**自动验收**（`accept:`）。

## 为什么要有这个

本项目反复在治的一族病是「**跑完了**被当成**达标了**」。实测过的三例：

  ① 扫描版 PDF 索引报「✅ 索引完成」，而库里 0 块，检索永远搜不到
  ② 「＋ 新建」按钮写着「已就绪」，实际指向 26 个 `Auto-generated placeholder`
  ③ 模板每步 `on_error: skip` ⇒ 步骤失败被跳过，整条 run 仍报 `ok`

三者的共同点不是「有 bug」，是**没有任何一处把「达标」和「跑完」分开**。
这个文件就是那处分界线：模板作者声明「这一步凭什么算成功」，
引擎跑完自动核验，核验不过就不许整条 run 报 ok。

（设计借鉴 agency-orchestrator 的 auto-verified acceptance。）

## 三条最容易写错、所以最要守住的语义

1. **`not_declared` 不是 `passed`。** 模板没写验收 = 「没验过」，
   和「验过且通过」是两件事。混起来就等于把「沉默」当成「同意」。
2. **验收失败 ≠ 执行失败。** 执行失败是「没跑成」，验收不过是
   「跑成了但不达标」；混成一个状态会让排查方向整个反过来。
   ⇒ 本实现不新增 status 枚举值，走**已有的 `partial`**
   （「⚠️ 部分完成」，前端已有这个语义与样式）。
3. **条件名打错字必须报错，不能静默忽略。** 静默忽略会让那一步
   变成「没验收」，而界面上「没验收」和「验收通过」长得一样 ——
   引擎会亲手造出它自己正在治的假绿灯。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from workflows.engine import (ACCEPT_CONDITIONS, check_accept_spec,  # noqa: E402
                              evaluate_acceptance, load_workflow, run_workflow)
from workflows.parser import WorkflowParser                        # noqa: E402
from workflows.schema import NodeDefinition                        # noqa: E402


class FakeLLM:
    """所有 prompt 步骤都返回这一串。"""

    TEXT = "hello world 这是步骤的产出"

    def chat(self, system=None, user=None, **kw):
        return self.TEXT


def _wf(tmp_path: Path, body: str) -> Path:
    # 子目录可能不存在（几处用例用 tmp_path / name 分开放各自的模板）
    tmp_path.mkdir(parents=True, exist_ok=True)
    p = tmp_path / "wf.yaml"
    p.write_text("name: t\ndescription: d\nsteps:\n" + body, encoding="utf-8")
    return p


def _run(p: Path, tmp_path: Path):
    return run_workflow(str(p), llm=FakeLLM(), outputs_dir=str(tmp_path / "out"))


# ═════════════ ① 三态 ═════════════


def test_声明了且满足是passed(tmp_path):
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_min_chars: 5\n")
    assert _run(p, tmp_path).summary()["steps"][0]["accept"] == "passed"


def test_声明了但没满足是failed(tmp_path):
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_contains: '绝对不可能出现'\n")
    sr = _run(p, tmp_path).summary()["steps"][0]
    assert sr["accept"] == "failed"
    assert "绝对不可能出现" in sr["accept_detail"], \
        "失败必须说清是哪条条件、差什么，否则验收只是又一个「看起来对」"


def test_没声明是not_declared_绝不是passed(tmp_path):
    """**这一条是整个文件的核心。**

    「模板没写验收」= 没验过。写成 passed 就等于把沉默当成同意，
    而界面上这两者本来就应该看起来不一样。"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n")
    sr = _run(p, tmp_path).summary()["steps"][0]
    assert sr["accept"] == "not_declared"
    assert sr["accept"] != "passed"


def test_三态互不相同(tmp_path):
    verdicts = set()
    for body, name in [
        ("  - id: a\n    prompt: x\n    accept:\n      output_min_chars: 5\n", "p"),
        ("  - id: a\n    prompt: x\n"
         "    accept:\n      output_contains: '不存在的东西'\n", "f"),
        ("  - id: a\n    prompt: x\n", "n"),
    ]:
        verdicts.add(_run(_wf(tmp_path / name, body), tmp_path / name)
                     .summary()["steps"][0]["accept"])
    assert verdicts == {"passed", "failed", "not_declared"}


# ═════════════ ② 整条 run 的状态 ═════════════


def test_验收不过时整条run不许报ok(tmp_path):
    """**这是本功能存在的理由。**"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_contains: '不存在的东西'\n")
    run = _run(p, tmp_path)
    assert run.status != "ok", "验收没过却报 ok —— 这就是本功能要根治的假绿灯"
    assert run.status == "partial", "验收不过应走已有的 partial 语义"


def test_全部验收通过时run仍然是ok(tmp_path):
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_min_chars: 5\n"
                      "  - id: b\n    prompt: y\n"
                      "    accept:\n      output_matches: 'hello.*world'\n")
    assert _run(p, tmp_path).status == "ok"


def test_不新增status枚举值(tmp_path):
    """验收不许引入 `unverified` 这类新枚举。

    实测两端都会把未知值渲染成结论：
      · `workflows_api.py:380` 落进 `else "ok"` ⇒ 报成功
      · 前端 `workflow-client.js:340` 落进 `else "❌ 失败 · 0 步出错"`
    且 24 个测试文件断言 status 字符串。⇒ 复用 `partial`。"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_contains: '不存在的东西'\n")
    assert _run(p, tmp_path).status in ("ok", "partial", "failed", "pending",
                                        "running", "skipped")


def test_验收不过也要挂warning_让只看status的地方也能看见(tmp_path):
    """`ctx["steps"][id]`、`sr.status`、日志这些地方都不认识新字段。

    挂一条 warning ⇒ 只读旧字段的调用方（模型读运行记录等）也能看见。"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_contains: '不存在的东西'\n")
    sr = _run(p, tmp_path).summary()["steps"][0]
    assert "验收未通过" in (sr["warning"] or ""), sr


# ═════════════ ③ 加载期校验：拼错必须响 ═════════════


def test_未知条件名必须报错_不能静默忽略(tmp_path):
    """**静默忽略会造出引擎自己的假绿灯。**

    条件名打错字 → 那一步悄悄变成「没验收」→ 界面上和「验收通过」
    长得一样。必须像 `type` / `condition` 一样在加载期显式失败。"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      output_contians: 'typo'\n")
    with pytest.raises(ValueError) as e:
        load_workflow(str(p))
    assert "output_contians" in str(e.value)
    assert "output_contains" in str(e.value), "报错要说清有哪些合法条件名"


def test_未知条件名必须在run之前就炸(tmp_path):
    """加载期而不是执行期：跑到一半才失败意味着前面的步骤已经花了钱。"""
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      file_exist: 'x.txt'\n")
    with pytest.raises(ValueError):
        _run(p, tmp_path)


@pytest.mark.parametrize("spec,frag", [
    ({"output_min_chars": "5"}, "非负整数"),
    ({"output_min_chars": -1}, "非负整数"),
    ({"output_contains": ""}, "非空字符串"),
    ({"output_contains": 123}, "非空字符串"),
    ({"file_exists": "   "}, "非空字符串"),
    ({"output_matches": "([unclosed"}, "合法正则"),
    ({"file_min_bytes": 200}, "min_bytes"),
    ({"file_min_bytes": {"path": "a.txt"}}, "min_bytes"),
    ({"file_min_bytes": {"path": "", "min_bytes": 1}}, "path"),
    ({"file_min_bytes": {"min_bytes": 1}}, "path"),
    ({"file_contains": ["a", "b"]}, "file_contains"),
    ({"file_contains": {"path": "a.txt", "contains": []}}, "contains"),
    ({"file_contains": {"path": "a.txt", "contains": ["a"], "x": 1}}, "多余的键"),
])
def test_参数类型错必须报错(spec, frag):
    with pytest.raises(ValueError) as e:
        check_accept_spec({"id": "s", "accept": spec})
    assert frag in str(e.value), f"{spec} → {e.value}"


def test_accept不是mapping必须报错():
    with pytest.raises(ValueError) as e:
        check_accept_spec({"id": "s", "accept": ["output_min_chars", 5]})
    assert "mapping" in str(e.value)


# ═════════════ ③ ½ 路径里引用不存在的参数：加载期就拦 ═════════════
#
# 这是「加了一条让用户正常跑也会红的验收」的最可能来源：
# `_resolve` 展开失败返回 `«未解析:xxx»`，那个字符串当路径永远
# `is_file() == False` ⇒ 验收**永远 failed**，而用户只看到
# 「⚠️ 1 步未通过验收」，压根不知道是自己把参数名写错了。


def test_路径引用不存在的参数必须报错():
    with pytest.raises(ValueError) as e:
        check_accept_spec(
            {"id": "s", "accept": {"file_exists": "${bench_output}"}},
            {"paper_title"})                     # 模板只有这一个参数
    assert "bench_output" in str(e.value)
    assert "paper_title" in str(e.value), "报错要列出可用的参数名"


def test_引用存在的参数必须放行():
    check_accept_spec(
        {"id": "s", "accept": {"file_exists": "${bench_output}/x.png"}},
        {"bench_output"})


def test_引用步骤结果是合法的():
    """`${steps.viz.result}` 走的是 ctx 里的 steps，不是 params。"""
    check_accept_spec(
        {"id": "s", "accept": {"file_contains": {
            "path": "${steps.prepare.result}/log", "contains": ["x"]}}},
        {"paper_title"})


def test_嵌套引用只看顶层键():
    """`${a.b.c}` 只要求顶层 `a` 存在 —— 展开失败是**运行期**的事，
    那时有 unresolved warning 兜着，不该在加载期拦。"""
    check_accept_spec(
        {"id": "s", "accept": {"file_exists": "${a.b.c}"}}, {"a"})


@pytest.mark.parametrize("key,val", [
    ("file_exists", "${nope}/x"),
    ("file_min_bytes", {"path": "${nope}/x", "min_bytes": 1}),
    ("file_contains", {"path": "${nope}/x", "contains": ["a"]}),
])
def test_三条file条件都要查引用(key, val):
    with pytest.raises(ValueError) as e:
        check_accept_spec({"id": "s", "accept": {key: val}}, {"ok_param"})
    assert "nope" in str(e.value)


def test_模板没有参数时引用任何东西都要报错():
    with pytest.raises(ValueError) as e:
        check_accept_spec({"id": "s", "accept": {"file_exists": "${x}"}}, set())
    assert "没有任何参数" in str(e.value) or "没有这个参数" in str(e.value)


def test_output条件里的花括号不是引用不查():
    """`output_contains: "${x}"` 里的 `${x}` **不展开** ——
    它是拿去匹配步骤输出文本的字面量。查它会误伤。"""
    check_accept_spec(
        {"id": "s", "accept": {"output_contains": "${x}"}}, set())


def test_加载期拦得住_不是只有check_accept_spec拦(tmp_path):
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n"
                      "    accept:\n      file_exists: '${not_a_param}'\n")
    with pytest.raises(ValueError) as e:
        load_workflow(str(p))
    assert "not_a_param" in str(e.value)


def test_现有模板的验收引用都必须能展开():
    """**元判据**：内置模板里已声明的 `file_*` 路径，
    引用的参数必须真在 params 里 —— 否则那条验收一上线就永远红。"""
    for y in sorted(TPL_DIR.glob("*.yaml")):
        spec = load_workflow(str(y))     # 加载期就会拦
        names = set((spec.get("params") or {}).keys())
        for s in spec["steps"]:
            acc = s.get("accept") or {}
            for path in (acc.get("file_exists"),
                         (acc.get("file_min_bytes") or {}).get("path"),
                         (acc.get("file_contains") or {}).get("path")):
                if not isinstance(path, str):
                    continue
                for top in re.findall(r"\$\{\s*([^}]+?)\s*\}", path):
                    top = top.strip().split(".")[0]
                    assert top == "steps" or top in names, (
                        f"{y.name} 的 step {s['id']} 引用了不存在的参数 {top}；"
                        f"可用参数：{sorted(names)}")


def test_没有accept键是合法的():
    check_accept_spec({"id": "s"})          # 不抛
    check_accept_spec({"id": "s", "accept": None})


def test_已知条件名都有说明():
    """每个条件名都要有一句人能读懂的说明，否则模板作者只能猜。"""
    for k, v in ACCEPT_CONDITIONS.items():
        assert v.strip(), k


# ═════════════ ④ file_* 三条：治「产物是个占位符」═════


def test_file_min_bytes能识破占位符(tmp_path):
    """**直接对应项目里那 26 个 `Auto-generated placeholder`。**

    产物存在 ≠ 产物有内容。占位符文件存在、路径正确、大小几十字节，
    只看 `file_exists` 一律通过。

    ⚠ 「真产物」那份必须**真的超过阈值**（实测 200 字节）。第一版我只写了
    「复现结果：accuracy 87.3」—— 中文 UTF-8 下只有 28 字节，
    于是「真产物」自己也没过闸门，判据红的原因和我想测的完全无关。
    **判据造的数据必须和它守护的阈值同量级。**"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "stub.md").write_text("TBD", encoding="utf-8")
    (out / "real.md").write_text(
        "# 论文复现报告\n\n"
        "## 1. 仓库与环境\ncommit 3f9a1c2，依赖管理方式 pip。\n\n"
        "## 2. 复现执行\n共执行 7 步，失败 1 步（step 5 数据集路径不对），"
        "日志见 logs/run_2.log。\n\n"
        "## 3. 数字核对\naccuracy：论文 92.1，复现 87.3，差 4.8 个点，"
        "超出 ±0.5 容差。原因待查（随机种子 / 评测脚本版本）。\n",
        encoding="utf-8")
    assert (out / "real.md").stat().st_size >= 200, \
        "「真产物」本身就得超过 200 字节，否则这条判据测不到闸门"

    stub = evaluate_acceptance(
        {"file_min_bytes": {"path": "stub.md", "min_bytes": 200}},
        None, {}, out)
    real = evaluate_acceptance(
        {"file_min_bytes": {"path": "real.md", "min_bytes": 200}},
        None, {}, out)

    assert stub[0] == "failed", "3 字节的占位符被当成了合格产物"
    assert "3" in stub[1] and "200" in stub[1], stub[1]
    assert real[0] == "passed", real


def test_file_min_bytes阈值之上差一个字节也要红(tmp_path):
    """边界：正好等于阈值必须过，差 1 必须红。

    数据量要和所守的阈值同量级 —— 这里用 ±1 精确定位边界。"""
    out = tmp_path / "out"
    out.mkdir()
    (out / "exact.md").write_bytes(b"x" * 200)
    (out / "short.md").write_bytes(b"x" * 199)
    assert evaluate_acceptance(
        {"file_min_bytes": {"path": "exact.md", "min_bytes": 200}},
        None, {}, out)[0] == "passed"
    assert evaluate_acceptance(
        {"file_min_bytes": {"path": "short.md", "min_bytes": 200}},
        None, {}, out)[0] == "failed"


def test_file_exists(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.txt").write_text("x", encoding="utf-8")
    assert evaluate_acceptance({"file_exists": "a.txt"}, None, {}, out)[0] == "passed"
    v, d = evaluate_acceptance({"file_exists": "nope.txt"}, None, {}, out)
    assert v == "failed" and "nope.txt" in d


def test_file_contains要全部命中(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "r.json").write_text('{"accuracy": 87.3, "baseline": 92.1}',
                                encoding="utf-8")
    assert evaluate_acceptance(
        {"file_contains": {"path": "r.json",
                           "contains": ["accuracy", "baseline"]}},
        None, {}, out)[0] == "passed"
    v, d = evaluate_acceptance(
        {"file_contains": {"path": "r.json", "contains": ["accuracy", "f1"]}},
        None, {}, out)
    assert v == "failed" and "f1" in d, "只缺一条也要红，且说清缺哪条"


def test_output_matches(tmp_path):
    assert evaluate_acceptance({"output_matches": r"accuracy\s*\d"}, "accuracy 87.3")[0] \
        == "passed"
    assert evaluate_acceptance({"output_matches": r"accuracy\s*\d"}, "无数据")[0] \
        == "failed"


# ═════════════ ⑤ 验收器自己坏掉时也要返回 failed，不能抛 ═════════════


def test_产物不存在必须返回failed而不是抛异常(tmp_path):
    """抛出去会让整条 run 挂成 `failed`（执行失败），
    而「验收发现产物没了」和「这一步没跑成」是两回事，混起来会查错方向。"""
    v, d = evaluate_acceptance(
        {"file_min_bytes": {"path": "nope.txt", "min_bytes": 1}}, None, {}, tmp_path)
    assert v == "failed"
    assert "nope.txt" in d


def test_相对路径落在cwd时也必须验得到(tmp_path, monkeypatch):
    """**产物落盘有两个基准，二者都不该由验收单方面拍板。**

    skill 写文件用的是**相对当前工作目录**的路径，而 `base_dir` 是引擎的
    `workflow_runs/<run>/`。模板里写 `./repro/bench.png` 时文件落在 cwd 那个 ——
    验收若只看 base_dir，就会**永远判 failed，而且是假的**。
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bench.png").write_bytes(b"x" * 500)      # 落在 cwd
    out = tmp_path / "outputs"                            # base_dir 下**没有**它
    out.mkdir()
    v, d = evaluate_acceptance(
        {"file_min_bytes": {"path": "./bench.png", "min_bytes": 200}},
        None, {}, out)
    assert v == "passed", f"产物明明在 cwd 下，验收却判不过：{d}"


def test_两个基准都找不到时要说清试过哪些路径(tmp_path):
    """失败说明要能让人自己去核对，而不是只说「不存在」。"""
    out = tmp_path / "out"
    out.mkdir()
    v, d = evaluate_acceptance({"file_exists": "gone.png"}, None, {}, out)
    assert v == "failed"
    assert "gone.png" in d
    assert str(out) in d, f"没说清试了哪个绝对路径：{d}"


def test_base_dir下的产物同样能验过(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.md").write_text("accuracy 87.3", encoding="utf-8")
    v, d = evaluate_acceptance(
        {"file_exists": "a.md"}, None, {}, out)
    assert v == "passed", d


def test_绝对路径不受base_dir影响(tmp_path):
    p = tmp_path / "abs.md"
    p.write_text("x", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    assert evaluate_acceptance(
        {"file_exists": str(p)}, None, {}, other)[0] == "passed"


def test_路径是目录时也不能抛(tmp_path):
    assert evaluate_acceptance(
        {"file_exists": "sub"}, None, {}, tmp_path) [0] == "failed"


def test_nonestring结果也能匹配_不能静默变成空串(tmp_path):
    """dict 结果走 JSON 序列化。静默变空串的话
    `output_contains` 会永远「通过」—— 那比不验收更坏。"""
    v = evaluate_acceptance({"output_contains": "accuracy"},
                            {"accuracy": 87.3, "baseline": 92.1})[0]
    assert v == "passed", "dict 结果被吞成空串了"


def test_多个条件全过才算过(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.md").write_text("accuracy 87.3", encoding="utf-8")
    spec = {
        "file_exists": "a.md",
        "file_min_bytes": {"path": "a.md", "min_bytes": 5},
        "file_contains": {"path": "a.md", "contains": ["accuracy"]},
        "output_contains": "hello",
    }
    assert evaluate_acceptance(spec, FakeLLM.TEXT, {}, out)[0] == "passed"
    spec2 = dict(spec, file_exists="missing.md")
    assert evaluate_acceptance(spec2, FakeLLM.TEXT, {}, out)[0] == "failed"


def test_多条失败都要列出来不是只报第一条(tmp_path):
    v, d = evaluate_acceptance(
        {"output_contains": "AAA", "output_matches": "BBB"}, "hello", {}, tmp_path)
    assert v == "failed"
    assert "AAA" in d and "BBB" in d, d


def test_没有accept时返回not_declared():
    assert evaluate_acceptance(None, "anything") == ("not_declared", "")
    assert evaluate_acceptance({}, "anything") == ("not_declared", "")


# ═════════════ ⑥ 变量展开 ═════════════


def test_路径里的变量能展开(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "bench.png").write_bytes(b"x" * 50)
    spec = {"file_min_bytes": {"path": "${workdir}/bench.png", "min_bytes": 10}}
    assert evaluate_acceptance(spec, None, {"workdir": str(out)}, None)[0] == "passed"


# ═════════════ ⑦ 汇总字段恒在 ═════════════


def test_summary恒含acceptance键_哪怕没人声明过(tmp_path):
    p = _wf(tmp_path, "  - id: a\n    prompt: x\n")
    acc = _run(p, tmp_path).summary()["acceptance"]
    for k in ("declared", "passed", "failed", "not_declared",
              "by_delivery", "skipped_or_failed", "unverified_step_ids"):
        assert k in acc, f"缺 {k} —— 调用方要能只判键、不用遍历 steps"
    # ⚠ 2026-10-04：`by_delivery` 是新增键，本条当场判红。
    #   它后半段用的是**完整字典相等**（等于「不许加新键」），而加键是对的：
    #   bridge 步的验收是**投递本身**（`_classify_bridge_delivery` 按
    #   「每个平台都投成了」判），不给这个键，调用方只能把它和
    #   「没验过」（skipped_or_failed）混在一起 —— 而它其实是**验过了**。
    #
    #   ⇒ 本条**意图**是「哪怕一个都没声明，键集完整 + 零值正确」，不是
    #     「键集冻结」。所以只更新期望形状，意图一字不改。
    #   ⇒ 反向：真要把 by_delivery 拿掉，这条会红（值非零时），
    #     而 `test_summary载荷里有by_delivery` 守的是键本身。
    assert acc == {"declared": 0, "passed": 0, "failed": 0,
                   "not_declared": 1, "by_delivery": 0,
                   "skipped_or_failed": 0,
                   "unverified_step_ids": []}


def test_失败和跳过的步骤没有verdict(tmp_path):
    """跑挂的步骤**没有** verdict —— 它不是「验过」也不是「没声明」。

    写成 `not_declared` 会变成「声明了却没验」的误导说法。

    ⚠ 第一版我让 `a` 用一个正常返回的 FakeLLM，于是 `a` 成功、`b` 正常跑 ——
    前提根本不成立，「b 被跳过」无从谈起。造被跳过的场景必须先让上游**真的失败**。"""
    class BoomLLM:
        def chat(self, system=None, user=None, **kw):
            raise RuntimeError("LLM 挂了")

    p = _wf(tmp_path, "  - id: a\n    prompt: x\n    on_error: fail\n"
                      "  - id: b\n    prompt: y\n    depends_on: [a]\n"
                      "    accept:\n      output_min_chars: 5\n")
    run2 = run_workflow(str(p), llm=BoomLLM(), outputs_dir=str(tmp_path / "out"))
    steps = {s["id"]: s for s in run2.summary()["steps"]}
    assert steps["a"]["status"] == "failed", steps["a"]
    assert steps["a"]["accept"] is None, "跑挂的步骤不该有 verdict"
    assert steps["b"]["status"] == "skipped", steps["b"]
    assert steps["b"]["accept"] is None, "跳过的步骤不该有 verdict —— 它根本没跑"
    assert run2.status == "failed"


# ═════════════ ⑨ 能力不许退化成孤儿 ═════════════


TPL_DIR = _ROOT / "workflows" / "templates"


def test_至少一个内置模板真的用了验收():
    """**这条防的是本项目最常见的失效模式。**

    `agents/` 下有 17 个模块写完了、有测试、零生产调用方，约 4600 行。
    引擎级能力也会这样：判据全绿、文档写得漂亮，**没有一个模板用它**。

    ⇒ 「有 accept 支持」不等于「有人在用」。至少要有一个内置模板声明它。
    """
    declared = []
    for y in sorted(TPL_DIR.glob("*.yaml")):
        spec = load_workflow(str(y))          # 顺带过一遍加载期校验
        declared += [(y.stem, s["id"]) for s in spec["steps"] if s.get("accept")]
    assert declared, (
        "没有任何内置模板声明 accept —— 引擎支持了一个没人用的能力。"
        f"（{len(list(TPL_DIR.glob('*.yaml')))} 个模板全都没写）")


def test_模板里的验收必须真能被求值_不是摆设(tmp_path, monkeypatch):
    """**声明了但求值器根本走不到那一步，等于没声明。**

    把求值器换成记账替身，跑一条真工作流，证明它确实被调到了 ——
    而不是「YAML 里有个 accept 字段、代码里有个字段，谁也不连谁」。"""
    import workflows.engine as eng_mod

    # ⚠ 必须挑**prompt 步**。`viz` 是 skill 步，没有 registry 就跑不起来
    #   ⇒ `status` 不是 `ok` ⇒ 验收按设计**就不求值**（失败/跳过的步骤
    #   没有 verdict）。用 skill 步写这条判据，前提根本不成立。
    #   顺带确认了「验收只在 status == ok 时跑」这条语义是真的。
    y = TPL_DIR / "repro_bench.yaml"
    spec = load_workflow(str(y))
    acc_step = next(s for s in spec["steps"]
                    if s.get("accept") and "prompt" in s)

    real = eng_mod.evaluate_acceptance
    seen = []

    def spy(spec_, result, ctx=None, base_dir=None):
        seen.append(sorted((spec_ or {}).keys()))
        return real(spec_, result, ctx, base_dir)

    p = _wf(tmp_path, _one_step_yaml(acc_step))
    monkeypatch.setattr(eng_mod, "evaluate_acceptance", spy)
    try:
        run_workflow(str(p), llm=FakeLLM(), outputs_dir=str(tmp_path / "out"))
    finally:
        monkeypatch.setattr(eng_mod, "evaluate_acceptance", real)

    assert seen, "验收求值器一次都没被调用 —— 声明是摆设"
    assert set(seen[0]) == set(acc_step["accept"].keys()), seen[0]


def _one_step_yaml(step_spec: dict) -> str:
    """把一个 step spec 渲染成单步工作流 YAML 的 steps 片段。"""
    import yaml as _yaml
    d = {k: v for k, v in step_spec.items() if k != "depends_on"}
    d.pop("on_error", None)                 # 避免依赖上游产物
    return _yaml.safe_dump([d], allow_unicode=True, sort_keys=False)


def test_端到端_声明了验收的步骤确实会调用求值器(tmp_path, monkeypatch):
    """把求值器换成记账替身，跑一条真工作流，证明它被调到了。

    与上面那条的区别：那条钉的是**模板块**的 ⑧，这一条钉的是
    「从 YAML 文本一路走到求值器调用」这条**完整链路** ——
    YAML 解析 → load_workflow 校验 → 执行循环取 spec → 调用求值器。
    少一环，这条就红。"""
    import workflows.engine as eng_mod

    # ⚠ 必须挑**prompt 步**。`viz` 是 skill 步，没有 registry 就跑不起来
    #   ⇒ `status` 不是 `ok` ⇒ 验收按设计**就不求值**（失败/跳过的步骤
    #   没有 verdict）。用 skill 步写这条判据，前提根本不成立。
    #   顺带确认了「验收只在 status == ok 时跑」这条语义是真的。
    y = TPL_DIR / "repro_bench.yaml"
    spec = load_workflow(str(y))
    acc_step = next(s for s in spec["steps"]
                    if s.get("accept") and "prompt" in s)

    real = eng_mod.evaluate_acceptance
    seen = []

    def spy(spec_, result, ctx=None, base_dir=None):
        seen.append(sorted((spec_ or {}).keys()))
        return real(spec_, result, ctx, base_dir)

    p = _wf(tmp_path, _one_step_yaml(acc_step))
    monkeypatch.setattr(eng_mod, "evaluate_acceptance", spy)
    try:
        run_workflow(str(p), llm=FakeLLM(), outputs_dir=str(tmp_path / "out"))
    finally:
        monkeypatch.setattr(eng_mod, "evaluate_acceptance", real)

    assert seen, "验收求值器一次都没被调用 —— 声明是摆设"
    assert set(seen[0]) == set(acc_step["accept"].keys()), seen[0]


# ═════════════ ⑧ parser 往返：不许把 accept 吃掉 ═════════════


def test_parser不许把accept丢掉(tmp_path):
    """**最容易漏的一处。**

    `WorkflowParser` 读的是**固定键集**（id/type/name/skill/prompt/params/
    depends_on/on_error/condition），名单外的键**静默丢弃**。
    不补这一行，`accept` 在 parser 路径下会凭空消失 ——
    而「YAML 里写了验收、实际没验」正是本功能要根治的那族病。"""
    spec = WorkflowParser().parse_dict({
        "name": "t", "description": "d",
        "steps": [{"id": "a", "prompt": "x",
                   "accept": {"output_min_chars": 5}}],
    })
    node = spec.nodes[0]          # `WorkflowSpec` 的字段叫 nodes（不是 steps）
    assert isinstance(node, NodeDefinition)
    assert node.accept == {"output_min_chars": 5}, "accept 被 parser 吃掉了"


def test_to_dict必须写回accept():
    n = NodeDefinition(id="a", prompt="x", accept={"output_min_chars": 5})
    assert n.to_dict()["accept"] == {"output_min_chars": 5}


def test_没accept时to_dict不写这个键():
    """不写空键：不写 `accept: null` 让导出文件变脏。"""
    assert "accept" not in NodeDefinition(id="a", prompt="x").to_dict()


# ─────────────────── 模板守卫清单（2026-10-03）───────────────────
#
# 上面守的是**机制**。这一段守的是**具体模板到底声明了什么**，
# 以及 —— 更重要的 —— **那些刻意没写的守卫，为什么不用写**。
#
# 背景：给 6 个模板补 `accept:` 时，最初按「每个关键步骤都该有验收」
# 列了一张 13 条的表。真跑之后否掉了 4 条：
#   · citation_network 的 `"mermaid"`  ← ok_count==0 必带 error ⇒ 步骤 failed
#                                      ⇒ 引擎只在 status=="ok" 求值 ⇒ 死守卫
#   · citation_check 的 `"items_checked"` ← 空文本带 error（failed）、
#                                      有文本时该键必在（passed）⇒ 恒不触发
#   · paper_review 的 `"valid": true`  ← 降级返回的 valid/errors 都在
#                                      _META_KEYS 里 ⇒ _classify_result 判 failed
#   · paper_indexer 的 `"chunks"`      ← 全失败走 _failure()、部分失败走 partial，
#                                      能落进验收的只有全成功路径 ⇒ 恒绿
# 还有 1 条**会主动造假红**：citation_audit.report 的 `output_min_chars`
# —— 三路证据全缺时，正确的产出恰恰就是一句很短的「证据不足」。
# 给诚实答案判红，比不给验收更坏。
#
# ⚠ 2026-10-07 再加一条，是**我自己写的**守卫被判死：
#   `repro_bench.bench` 的 `output_contains: '"executed_runs"'`
#   （由 fb16017 引入，随后删掉；守卫清单里的 `_EXPECTED_ACCEPT`
#     因此回到 `{"find_repo", "viz", "report"}`）。
#   实测（.runtime/probe_bench_accept.py，走真 `_classify_result`）：
#     配置不存在          → failed   键不在返回值里
#     配置校验不过        → failed   同上
#     validate_only=True  → partial  「本次仅校验配置，未运行任何格子」
#     execute=False       → partial  「1/1 格结果不可用」
#   引擎只在 `status == "ok"` 时求值验收 ⇒ 上面四条**一条都到不了**它；
#   而唯一的 ok 分支是 `run()` 末尾那个 return，**无条件**带
#   `"executed_runs": really_executed` ⇒ 在它唯一会被求值的地方
#   这个键必然存在 ⇒ 永远 passed。
#
#   值得记下来的是**我当时为什么写它**：注释里已经承认
#   「真正可判的信号是 total_runs 与实际执行数的关系，而那是数字比较，
#   六条条件里没有这一类」，然后仍然选了一个已知恒真的条件写上去。
#   ⇒ 自相矛盾的注释本身就是信号：**当一条守卫的理由写着「挡不住任何东西」，
#   还把它写上去，那是在拿「已守卫」这个错觉换心理安心。**
#
#   ⚠「一格没跑」并没有因此失去拦截：`run()` 把它写进 `warnings`，
#     `_classify_result` 读到后判 **partial** ⇒ 前端画「⚠️ 部分完成」。
#     实测两条零执行路径都是 partial，不需要模板层再挡一道。
#
# ⇒ 「死守卫」这个理由本身必须可执行。否则 skill 哪天改了形状，
#   模板注释就成了过期文档，而下一个人会照着它加回一条永远不会触发的验收。

from workflows.engine import _classify_result              # noqa: E402

_TPL_DIR = _ROOT / "workflows" / "templates"

# 「有牙齿」的守卫清单。少一条 = 有人把守卫删了；多一条 = 有人硬凑。
_EXPECTED_ACCEPT = {
    # 材料整理不自动证明科研结论；不把文件存在当成复现验收。
    "experiment_report": set(),
    # 模型 JSON 由 adapter 严格检验，不以字符数/均分自动验收科研方案。
    "research_proposal": set(),
    # ⚠ 2026-10-03：`citation_audit` 从空集变成 `{"report"}`。
    #   加的是 `output_lacks`（挡上游占位符被原样送进 prompt），
    #   **不是**字数守卫 —— 见下面那条专门钉它的用例。
    "citation_audit": {"report"},
    "daily_paper_digest": {"search", "summarize"},
    "literature_map": {"search_classic", "search_recent", "merge_bib", "outline"},
    "method_contrast": {"papers_a", "papers_b", "contrast"},
    "paper_deep_read": {"breakdown"},
    "paper_ingest": set(),
    "paper_rebuttal": {"draft_rebuttal"},
    "paper_submission_prep": {"venue_audit"},
    "metric_freeze_and_human_eval": {"summary_brief"},
    "preregister_experiment_gate": {"redline_and_plan", "run_checklist"},
    "scoop_and_abc_design": {"abc_proposals", "spec_skeleton"},
    "workspace_handoff_pack": {"polish_handoff"},
    # ⚠ 2026-10-04：`repro_bench` 从 `{"viz","report"}` 变成多一个 `find_repo`。
    #   加的是 `output_contains: '"full_name"'`。
    #   实测（.cache/probe/probe_find_repo_zero.py，走真 _classify_result）：
    #     搜到 N 个   → data 非空      判 ok
    #     **搜到 0 个** → data 为空    **判 ok**  ← 这一步的产出就是候选仓库
    #     网络失败   → 带 error 键      判 failed
    #   中间那行原本画绿灯。
    #   **不会在默认路径上恒红**（与上面被否掉的 4 条不同，要说清）：
    #   `paper_title` 默认空串 ⇒ run() 直接返回 error ⇒ 判 failed
    #   ⇒ 引擎只在 status=="ok" 时才求值验收，默认路径根本走不到这条。
    #   只有「用户真给了标题、确实搜了、结果为空」才红 —— 那是
    #   「需要人工介入去找仓库」，判 partial（⚠️）是对的，
    #   判 failed 才是把一次完整的检索说成报错。
    # B-013-3：当前实验指标必须按显式参照核对，未核对不能通过验收。
    "repro_bench": {"find_repo", "metrics_check", "viz", "report"},
}


def _accept_map(tpl: str) -> dict:
    spec = load_workflow(str(_TPL_DIR / ("%s.yaml" % tpl)))
    return {s["id"]: s.get("accept") for s in (spec.get("steps") or [])
            if s.get("accept")}


def test_每个模板的守卫清单被钉死():
    """模板增删步骤时这条会红 —— 那是**提醒**去重新确认，不是阻拦。"""
    actual = {p.stem: set(_accept_map(p.stem))
              for p in sorted(_TPL_DIR.glob("*.yaml"))}
    assert actual == _EXPECTED_ACCEPT


def test_bench一格没跑时判partial而不是ok(tmp_path):
    """删掉 `bench` 的 accept 之后，**拦「一格没跑」的东西必须还在**。

    那是 `run()` 写进 `warnings` 的一行 + `_classify_result` 读它。
    这里钉的就是那条链路：哪天有人把那句 warning 删了，或者
    `_classify_result` 不再把 `warnings` 当信号，`bench` 步就会
    **在没有模板守卫的情况下**重新变成绿灯。

    ⚠ 这条判据必须走**真** `run()`，不能用夹具拼一个 dict ——
      夹具只会证明「dict 里有 warnings 就会被判 partial」，
      证不了「run() 真会写出这句话」。后者才是会退化的那一半。
    """
    import skills.research.benchmark_runner as br

    cfg = tmp_path / "b.yaml"
    cfg.write_text(
        "name: t\nbaseline: m1\n"
        "models:\n  - id: m1\n    provider: openai\n"
        "tasks:\n  - id: math\n    split: test\n"
        "metrics:\n  - accuracy\n", encoding="utf-8")

    res = br.run(config=str(cfg), validate_only=True)      # 一格都不执行
    state, _ = _classify_result(res)
    assert state == "partial", (
        "validate_only=True 下 run() 必须自报「没跑任何格子」⇒ 判 partial。"
        "现在判成 %r —— 「一格没跑却绿灯」这条假绿灯回来了，"
        "而模板里已经没有 accept 兜着。" % (state,))


def test_检索守卫钉的是arxiv_id而不是别的键():
    """0 篇时 arxiv_search 返回 `[]`，引擎判 **ok**（实测）。

    这是「一篇没搜到却一路绿灯」的唯一拦截点。键名写错就等于没拦。
    """
    for tpl, sid in (("daily_paper_digest", "search"),
                     ("method_contrast", "papers_a"),
                     ("method_contrast", "papers_b")):
        assert _accept_map(tpl)[sid] == {"output_contains": '"arxiv_id"'}, (tpl, sid)


def test_bibtex守卫钉的是产物文件里至少有一条entry():
    """实测：空合并写出的 .bib 只有 1 个换行符，且返回**不带 error 键**
    ⇒ 引擎判 ok。「写了文件但交付物是空的」正是这类假绿灯。"""
    for tpl, sid, path in (
            ("literature_map", "search_classic", "${workdir}/classic.bib"),
            ("literature_map", "search_recent", "${workdir}/recent.bib"),
            ("literature_map", "merge_bib", "${bib_out}")):
        spec = _accept_map(tpl)[sid]
        assert spec == {"file_contains": {"path": path, "contains": ["@"]}}, (tpl, sid)


def test_那四条死守卫不许被悄悄加回来():
    """加回来只会制造「看起来在防、其实永不触发」的假安全感。"""
    blob = ""
    for p in sorted(_TPL_DIR.glob("*.yaml")):
        for spec in _accept_map(p.stem).values():
            blob += repr(spec)
    for needle, why in (
            ('"mermaid"', "citation_network：ok_count==0 必带 error ⇒ 步骤 failed"),
            ('"valid": true', "paper_review：降级返回已判 failed（valid/errors 在 _META_KEYS）"),
            ("items_checked", "citation_check：空文本 failed / 有文本时该键必在 ⇒ 恒不触发"),
            ("chunks", "paper_indexer：能落进验收的只有全成功路径 ⇒ 恒绿"),
    ):
        assert needle not in blob, "%s 不该出现在任何 accept 块里 —— %s" % (needle, why)


def test_report步不许加字数守卫_会把诚实的证据不足判红():
    """citation_audit 三路全缺时，正确产出就是「证据不足，无法核实」。

    给它按字数判红 = 教模型「写长点就能过」—— 正是本项目一直在治的病。

    ⚠ 2026-10-03 按**本意**重写并加强。原来的断言是
      `assert _accept_map("citation_audit") == {}`，也就是
      「这个模板一个 accept 都不许有」—— 那比它的本意宽得多，
      于是 2026-10-03 给 report 步加上 `output_lacks`（挡上游占位符
      被原样送进 prompt 那种假绿）时，它红了，而它的本意其实没被违反：
      **被禁止的是字数守卫，不是验收本身。**

    重写后守两件事，且比原来强：
      ① `output_min_chars` 不许出现在 report 步（原意）
      ② 现有的 `output_lacks` **不许误伤诚实的「证据不足」回答**
         —— 这是新守卫**自己**最该防的假红来源：它一旦误伤，
         就从「治假绿」变成「制造假红」，比不做更坏。
    """
    acc = _accept_map("citation_audit").get("report", {}) or {}
    assert "output_min_chars" not in acc, (
        "report 步不许加字数守卫：证据全缺时诚实答案可能很短，"
        "按字数判红等于教模型「写长点就能过」")

    if "output_lacks" in acc:
        # 诚实回答的措辞用的是「未提供 / 无法核实」，**不含**字面占位符
        honest = ("# 可信度核查\n\n## 关键前提\n"
                  "三路证据均未提供，无法核实。\n\n"
                  "## 逐路结论\n### 1. 论文身份\n- 状态：未获得\n"
                  "### 2. 引用规则\n- 状态：未获得\n### 3. 引用网络\n- 状态：未获得\n")
        v, d = evaluate_acceptance({"output_lacks": acc["output_lacks"]}, honest)
        assert v == "passed", (
            "output_lacks 误伤了诚实的「证据不足」回答：%r —— "
            "它会从「治假绿」变成「制造假红」，比不做更坏" % d)

        # 反向（阳性对照）：把上游占位符塞回去，它必须判红 ——
        # 否则这条守卫什么也没防。
        bad = honest.replace("三路证据均未提供", "三路核查均返回 `«未解析:steps.*.result`")
        v2, d2 = evaluate_acceptance({"output_lacks": acc["output_lacks"]}, bad)
        assert v2 == "failed", "含上游占位符的产出居然过了 —— 这条守卫没在防任何东西"


# ── 死守卫的理由本身要可执行（否则注释会悄悄腐烂）──────────────────

def test_死守卫理由1_citation_network零节点必判failed(monkeypatch):
    """实测依据：`total_failure = bool(failed_count or errors) and ok_count == 0`，
    且该分支**提前 return、不导出 mermaid**。⇒ ok_count==0 时步骤必 failed，
    验收不被求值 ⇒ `"mermaid"` 守卫是死的。"""
    from skills.research import citation_network
    # errors 的元素是 {type, message, …} 记录（_fmt_failures 会 rec.get），
    # 不是字符串 —— 早先写成 ["取不到"] 时它自己先崩了。
    monkeypatch.setattr(
        citation_network, "build_network",
        lambda **kw: {"nodes": [], "ok_count": 0, "failed_count": 1,
                      "errors": [{"type": "FetchError", "message": "取不到"}]})
    res = citation_network.run(seeds=["arxiv:1706.03762"], format="mermaid")
    assert "mermaid" not in res, "前提变了：空图现在也导出 mermaid 了"
    assert _classify_result(res)[0] == "failed"


def test_死守卫理由2_citation_check空文本必判failed():
    """实测：`citation_check.run(text="")` → `_not_checked()`，
    带 `error` 键 ⇒ failed ⇒ `"items_checked"` 守卫不被求值。"""
    from skills.research import citation_check
    res = citation_check.run(text="")
    assert "items_checked" not in res
    assert "error" in res
    assert _classify_result(res)[0] == "failed"


def test_死守卫理由3a_paper_review无LLM必判failed(monkeypatch):
    """实测：无 LLM 时返回 {"valid": false, "review": null, "markdown": null,
    "raw": "", "attempts": 1, "errors": [...], …}。`valid` 与 `errors` 都在
    引擎的 `_META_KEYS`（说明性键，不算产出）⇒ `_classify_result` 判 failed
    ⇒ `"valid": true` 守卫不被求值。

    走真函数 + 强制失败的 LLM，不靠网络（真跑一次要等 urlopen 超时）。
    """
    from skills.research import paper_review

    def _boom(*a, **kw):
        raise RuntimeError("测试：没有可用的 LLM")

    monkeypatch.setattr(paper_review, "_default_llm", lambda: _boom)
    res = paper_review.run(action="generate", text="标题：X\n摘要：Y")
    assert res.get("valid") is False
    assert res.get("review") is None
    assert res.get("attempts") == 1
    assert _classify_result(res)[0] == "failed", (
        "前提变了：paper_review 的降级返回现在会被判 ok —— "
        "那时 `output_matches: '\"valid\": true'` 才有意义，该加进模板")


def test_死守卫理由3b_paper_review两次schema不过也必判failed(monkeypatch):
    """**另一条**降级路径：LLM 连得上，但两次生成的 JSON 都没过 schema 校验
    （`skills/research/paper_review.py:330` 那个 return，`attempts: 2`）。

    为什么必须单独一条：只覆盖 3a 时，3b 这条 return 完全没被看守 ——
    早先的变异 V7 就打在那儿，判据**全绿**，因为它压根没被执行到。
    「未判红」在这一例里的原因是**变异打在死代码上**，不是判据恒绿。
    """
    from skills.research import paper_review

    monkeypatch.setattr(paper_review, "_default_llm",
                        lambda: (lambda *a, **kw: "这不是 JSON"))
    res = paper_review.run(action="generate", text="标题：X\n摘要：Y")
    assert res.get("valid") is False
    assert res.get("attempts") == 2
    assert _classify_result(res)[0] == "failed", (
        "前提变了：schema 校验失败的降级返回现在会被判 ok")


# ─────────── 真实模板 × 真实 skill 形状 的端到端（2026-10-03）───────────
#
# 前面所有判据都绕过了这一段：`evaluate_acceptance` 的单元用例直接喂
# `result`；`test_端到端_…` 用的是**合成模板**。缺的是
# 「真实模板 + 真实 skill 的返回形状 + 生产的 `run_workflow`」这一层。
#
# 为什么这一层不能省：守卫的牙齿来自 skill 的**真实失败形状**
# —— `arxiv_search` 0 篇返回裸 `[]`、带 `export_bibtex` 时返回 dict 信封、
# `paper_review` 降级返回带 `errors` 的 dict。这些形状一变，
# 「这条守卫还是不是活的」就会整个翻过来，而单元用例看不出来。

_PAPER = [{"arxiv_id": "1706.03762", "title": "Attention Is All You Need"}]


class _StubRegistry:
    """可控注册表。**不**模拟失败路径 —— 失败形状要真函数给。"""

    def __init__(self, results):
        self.results = results

    def call(self, name, **kw):
        if name not in self.results:
            raise RuntimeError("stub 没有 %s 的结果" % name)
        v = self.results[name]
        return v(**kw) if callable(v) else v


class _StubLLM:
    degraded = False

    def chat(self, **kw):
        return "这是一段足够长的模型产出。" * 40


def _run_tpl(tpl, results, params=None, with_llm=False):
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        return run_workflow(str(_TPL_DIR / ("%s.yaml" % tpl)), params=params,
                            registry=_StubRegistry(results),
                            llm=_StubLLM() if with_llm else None,
                            outputs_dir=td)


class TestRealTemplatesEndToEnd:
    def test_检索到零篇时整条run不许报ok(self):
        """本轮加守卫的**头号动机**：`arxiv_search.run` 无 export_bibtex 时
        返回裸 list，0 篇 → `[]` → `_classify_result([])` 判 **ok**。
        没有这条验收，「一篇没搜到」一路绿灯，还会拿着空列表照样编总结。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": []})
        assert r.step("search").status == "ok", "替身形状变了？0 篇本应是 ok"
        assert r.step("search").accept == "failed", \
            "0 篇的验收没判红 —— 守卫没生效：%s" % r.step("search").accept
        assert r.status != "ok", "0 篇却报整条 run 成功"

    def test_零篇时下游不许照样编(self):
        """守卫只拉红整体还不够：下游 prompt 步必须**被跳过**，
        否则它照样拿空列表编一段「今日研究趋势」。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": []})
        assert r.step("summarize").status == "skipped", \
            "空检索结果还让下游照常生成：%s" % r.step("summarize").status

    def test_验收未过的步骤挂在acceptance的unverified里(self):
        """「没人看的失败」和「没发生」要能分开：
        `unverified_step_ids` 就是给「该验但没过」那批留的出口。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": []})
        acc = r.summary()["acceptance"]
        assert acc["unverified_step_ids"] == ["search"], acc
        assert acc["failed"] == 1 and acc["passed"] == 0, acc

    def test_检索到一篇时守卫判过且整条无验收失败(self):
        """反向钉：不能为了治「谎报失败」把正常路径也染红。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": _PAPER}, with_llm=True)
        assert r.step("search").accept == "passed"
        assert all(s.accept != "failed" for s in r.steps), \
            "正常路径出现了验收失败：%s" % [(s.id, s.accept) for s in r.steps]
        assert r.summary()["acceptance"]["failed"] == 0

    def test_两路检索只坏一路时也必须被抓(self):
        """单侧漂移是真实故障形态：用户给了两个方法名，
        其中一个在 arXiv 上根本搜不到。只报「整体成功」就是把
        半份答案说成全份。"""
        r = _run_tpl(
            "method_contrast",
            {"arxiv_search": lambda **kw: ([] if kw.get("query") == "BM25" else _PAPER),
             "experiment_compare": {"status": "no_comparable_tables"}},
            with_llm=True)
        assert r.step("papers_a").accept == "failed"
        assert r.step("papers_b").accept == "passed"
        assert r.status != "ok"

    def test_没有可比表格时报skipped而不是编一张假表(self):
        """`experiment_compare` 在 pdf_paths 为空时返回
        `status=no_comparable_tables` —— 引擎必须认它是「没干成」，
        而「run 照样 ok、报告里凭空一张表」正是本项目治过的病。"""
        r = _run_tpl(
            "method_contrast",
            {"arxiv_search": lambda **kw: _PAPER,
             "experiment_compare": {"status": "no_comparable_tables"}},
            with_llm=True)
        assert r.step("metric_table").status == "skipped", \
            "空结果被当成有产出：%s" % r.step("metric_table").status

    def test_paper_review真降级被on_error_skip转成skipped(self, monkeypatch):
        """死守卫的**完整证据链**（三条缺一不可）：

            真降级返回 → `_classify_result` 判 failed（见 3a）
                        → 模板写了 `on_error: skip`
                        → 引擎 `engine.py:1541` 把 failed 转成 **skipped**
                        → 验收根本不求值

        ⇒ 给这一步加 `output_matches: '"valid": true'` 永远不会触发。
        这条判据存在的意义是：**哪天 `on_error: skip` 或引擎策略变了，
        这里会红**，提醒「现在那条守卫有牙齿了，可以加进模板」。"""
        from skills.research import paper_review

        def boom(*a, **k):
            raise RuntimeError("没有可用的 LLM")

        monkeypatch.setattr(paper_review, "_default_llm", lambda: boom)

        r = _run_tpl("paper_deep_read",
                     {"paper_summarizer": {"title": "T", "authors": "A",
                                           "abstract": "abs", "sections": ["Intro"]},
                      "paper_review": lambda **kw: paper_review.run(**kw)})
        sr = r.step("structured_review")
        assert sr.status == "skipped", \
            ("前提变了：降级返回现在是 %s 而不是 skipped —— 引擎的 on_error "
             "策略或 paper_review 的返回形状变了，该重新评估那条守卫"
             % sr.status)
        # skipped 的步骤**没有 verdict**，不是 not_declared
        assert sr.accept == "", "跳过的步骤不该有 verdict：%r" % sr.accept

    def test_没声明守卫的步骤如实记not_declared(self):
        """`not_declared` 不是 `passed` —— 混起来就等于把「沉默」当「同意」。"""
        # ⚠⚠ 这个替身**闭包引用了一个本函数里没有的名字** `paper_review`
        # —— 同文件另外两个用例（`from skills import paper_review` 写在函数体里）
        # 是对的，唯独这条漏了 ⇒ ⇒ 静态检查判「未定义名」，
        # 而真跑**碰巧到不了那一步**（extract 之后流程没走到 paper_review）
        # ⇒ ⇒ 于是它一直"绿"。
        # ⚗ 这就是「恒绿不是绿」的另一面：一条**跑不到**的分支，
        # 无论它写得多错，都不会有人从运行结果里发现。
        from skills.research import paper_review

        r = _run_tpl("paper_deep_read",
                     {"paper_summarizer": {"title": "T", "authors": "A",
                                           "abstract": "abs", "sections": ["Intro"]},
                      "paper_review": lambda **kw: paper_review.run(**kw)})
        assert r.step("extract").accept == "not_declared"


# ─────────── declared 数的是「声明了几条」而不是「验了几条」───────────
#
# 2026-10-03 实测出的缺陷（打真实 HTTP 时撞见的）：
# `repro_bench` 全部步骤被跳过的那条 run，验收块报
#
#     acceptance = {"declared": 0, "skipped_or_failed": 6, ...}
#
# 而该模板**声明了 2 条**验收。根因是原式
#
#     c["declared"] = c["passed"] + c["failed"]
#
# 数的是「**被求值过**的」。它紧挨着的那段 docstring 刚刚特意区分过
# 「没验过」（skipped_or_failed）与「没声明」（not_declared），
# 这个式子转头又把两者合了回去。
#
# ⇒ 只看 `declared` 这一个键的调用方，会把「有机会验但没轮到」读成
# 「模板压根没写验收」。两者在界面上长得一样，正是本项目一直在治的形态。

class TestDeclaredIsNotEvaluated:
    def test_全部跳过时declared仍等于模板声明的条数(self, monkeypatch):
        from skills.research import paper_review

        def boom(*a, **k):
            raise RuntimeError("没有可用的 LLM")

        monkeypatch.setattr(paper_review, "_default_llm", lambda: boom)
        r = _run_tpl("paper_deep_read",
                     {"paper_summarizer": {"title": "T", "authors": "A",
                                           "abstract": "abs",
                                           "sections": ["Intro"]},
                      "paper_review": lambda **kw: paper_review.run(**kw)})
        assert r.step("structured_review").status == "skipped", \
            "前提变了：降级返回不再是 skipped"
        acc = r.summary()["acceptance"]
        # paper_deep_read 的 breakdown 声明了 output_min_chars: 500
        assert acc["declared"] == 1, \
            "全部跳过时 declared 归零了 —— 「没验过」被读成了「没声明」：%s" % acc
        assert acc["skipped_or_failed"] >= 1, acc

    def test_每一步都带accept_declared_且与模板一致(self):
        """前端只判 `accept` 为空时，会把 skipped 的声明步骤当成「没声明」。
        `accept_declared` 把这两件事分开。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": []})
        by_id = {s["id"]: s for s in r.summary()["steps"]}
        assert by_id["search"]["accept_declared"] is True
        assert by_id["search"]["accept"] == "failed"
        # summarize 声明了守卫但被跳过 ⇒ accept 为空、accept_declared 为 True
        assert by_id["summarize"]["accept"] is None, by_id["summarize"]
        assert by_id["summarize"]["accept_declared"] is True, by_id["summarize"]
        assert by_id["notify_done"]["accept_declared"] is False, by_id["notify_done"]

    def test_declared在有verdict时与旧口径一致(self):
        """把 `declared` 改成「模板声明的条数」时，别把原有语义改坏：
        有 verdict 时它本来就等于 passed + failed。"""
        r = _run_tpl("daily_paper_digest", {"arxiv_search": _PAPER}, with_llm=True)
        acc = r.summary()["acceptance"]
        assert acc["declared"] == acc["passed"] + acc["failed"], acc
        assert acc["failed"] == 0, acc

    def test_没声明的模板declared恒为0(self):
        """反向钉：别把「声明条数」实现成「步骤总数」。"""
        # 路径必填的准入校验与「步骤有没有声明验收」是两件事；提供路径后
        # 让替身技能实际报错，才能继续检验 declared 不伪装为步骤总数。
        r = _run_tpl("paper_ingest", {"paper_indexer": {"error": "没有 PDF"}},
                     params={"pdf_paths": "/not-existing.pdf"})
        acc = r.summary()["acceptance"]
        assert acc["declared"] == 0, \
            "一个守卫都没声明的模板报出了 declared=%s" % acc["declared"]


# ══════════════════════════════════════════════════════════════════
# ⑩ 模板的依赖结构：depends_on 只列一步 ≠ 只等一步
# ══════════════════════════════════════════════════════════════════
#
# 起因（2026-10-03）：`citation_audit` 的 report 步 prompt 里用了
#   ${steps.truth.result} / ${steps.rule_check.result} / ${steps.network.result}
# 三路，而 `depends_on` **只列了 [rule_check]**。看着像 bug ——
# 如果只等一路，report 拿到的就是 `«未解析:»`，而 report 刚加的
# `output_lacks` 会因此**误报**（那两路只是排在后面，不是失败）。
#
# 实测证伪（探针 `.cache/probe/prove_citation_audit_three_inputs.py`）：
# 三路**都**真的注入了，0 个未解析占位符。两条机制：
#   ① `engine.py:1158` 按 depends_on **拓扑排序**执行，而这里的依赖是
#      链式的 truth → network → rule_check → report ⇒ 传递成立；
#   ② `engine.py:1677` 每步在 `finally` 之后**无条件**执行
#      `ctx["steps"][sr.id] = {...}` ⇒ ctx 全局累积，不是只注入直接依赖。
#
# ⇒ 这两条各可能被「优化」掉（把 ctx 注入改成只取直接 depends_on 是很自然的
#   性能优化；把排序改成两两比较也更像局部修复）。所以钉住它。
class TestDependsOnIsTransitive:
    """真跑 citation_audit，抓 report **实际收到**的 prompt。"""

    _RESULTS = {
        "semantic_scholar": {"title": "A Paper", "abstract": "ABS_TEXT",
                             "year": 2024, "authors": ["Me"]},
        "citation_network": {"mermaid": "graph TD; A-->B;", "ok_count": 3,
                             "failed_count": 0, "errors": []},
        "citation_check": {"valid": True, "verdict": "ok",
                           "items_checked": 3, "issues": []},
    }

    def test_report真的拿到三路证据(self):
        class _Recorder:
            """只回显它收到的 prompt —— 那样我们看的就是引擎真发出去的东西。"""
            def __init__(self):
                self.prompts = []

            def chat(self, system=None, user=None, **kw):
                self.prompts.append(user or "")
                return "回显：收到了三路证据，判定为可信。"

            def chat_full(self, system=None, user=None, temperature=0.0, **kw):
                return {"text": self.chat(system, user), "truncated": False}

        import tempfile
        llm = _Recorder()
        with tempfile.TemporaryDirectory() as td:
            r = run_workflow(str(_TPL_DIR / "citation_audit.yaml"),
                             params={"paper_id": "2608.06161v1", "depth": 1,
                                     "max_nodes": 5},
                             registry=_StubRegistry(self._RESULTS),
                             llm=llm, outputs_dir=td)

        for sid in ("truth", "network", "rule_check"):
            assert r.step(sid).status == "ok", \
                "%s 没跑成功：%s —— 三路注入的前提不成立" % (sid, r.step(sid).status)
        assert llm.prompts, "report 步根本没调 LLM"
        p = llm.prompts[-1]
        for label, needle in (("S2 元数据（truth）", "A Paper"),
                              ("引用网络（network）", "mermaid"),
                              ("规则检查（rule_check）", "items_checked")):
            assert needle in p, \
                "report 的 prompt 里没有%s ⇒ 只列了 [rule_check] 就只等一路，怀疑成立" % label
        assert "«未解析:" not in p, \
            "report 的 prompt 里有未解析占位符：%s" % [ln for ln in p.splitlines()
                                                    if "«未解析:" in ln][:2]

    def test_三路齐全时output_lacks不许误报(self):
        """上面那条性质是**这**条守卫能用的前提。

        `output_lacks` 判的是「输出里不许有占位符」，而三路都到齐时
        根本不该出现占位符 —— 若它那时就红，说明这个守卫在制造假红，
        比不设守卫更坏（模板作者会学着把报告写长来骗过它）。"""
        class _Plain:
            def chat(self, system=None, user=None, **kw):
                return "# 可信度核查\n\n三路证据均已核实，判定为可信。\n"

            def chat_full(self, system=None, user=None, temperature=0.0, **kw):
                return {"text": self.chat(system, user), "truncated": False}

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            r = run_workflow(str(_TPL_DIR / "citation_audit.yaml"),
                             params={"paper_id": "2608.06161v1", "depth": 1,
                                     "max_nodes": 5},
                             registry=_StubRegistry(self._RESULTS),
                             llm=_Plain(), outputs_dir=td)
        assert r.step("report").status == "ok", r.step("report").status
        assert r.step("report").accept == "passed", \
            "三路到齐、输出里也没有占位符，却判了 %r —— output_lacks 在制造假红" \
            % r.step("report").accept


class TestUnresolvedInputCannotPass:
    """**占位符步不许判 passed** —— 这是一条活的假绿的守卫。

    复现的是 2026-10-03 实测到的那次真跑（不是推演）：

    `citation_audit` + `arxiv:1706.03762`，S2 返 429，三路上游全被 skip，
    `report` 拿到字面 `«未解析:steps.truth.result.title»`。
    MiniMax-M3 读到之后**没有复读那个标记**，而是改写成散文
    「三条证据通道全部返回未解析（null/占位符未替换）」，然后写出一份
    语义上完全诚实的「不可核实」报告 —— 但 `output_lacks` 查不到字面量、
    `output_min_chars` 判长度够 ⇒ **verdict = passed**。

    ⇒ 本类守的是「守卫不能建在『模型会不会复读』上」。
      同一份 prompt，模型复读时 `output_lacks` 抓得到、改写时抓不到
      （实测两种都发生过）⇒ 那是**概率**，不是判据。
      引擎自己知道 `_unresolved` 非空，那才是真值。

    两条用例缺一不可：① 证明「该红时红」，② 证明「不该红时别红」。
    """

    _DEAD = {
        "semantic_scholar": RuntimeError("S2 rate-limited (429)"),
        "citation_network": RuntimeError("S2 rate-limited (429)"),
        "citation_check": RuntimeError("上游没产出"),
    }

    _ALIVE = {
        "semantic_scholar": {"title": "A Paper", "abstract": "ABS",
                              "year": 2024, "authors": ["Me"]},
        "citation_network": {"mermaid": "graph TD; A-->B;", "ok_count": 3,
                             "failed_count": 0, "errors": []},
        "citation_check": {"valid": True, "verdict": "ok",
                           "items_checked": 3, "issues": []},
    }

    def _run(self, reply, table, tmp_path):
        class _Reg:
            def call(_s, name, **kw):
                if name not in table:
                    raise RuntimeError("stub 没有 %s" % name)
                v = table[name]
                if isinstance(v, BaseException):
                    raise v
                return v

        class _LLM:
            def __init__(self):
                self.prompts = []

            def chat(_s, system=None, user=None, **kw):
                _s.prompts.append(user or "")
                return reply

            def chat_full(_s, system=None, user=None, temperature=0.0, **kw):
                return {"text": _s.chat(system, user), "truncated": False}

        llm = _LLM()
        r = run_workflow(str(_TPL_DIR / "citation_audit.yaml"),
                         params={"paper_id": "arxiv:1706.03762",
                                 "depth": 1, "max_nodes": 5},
                         registry=_Reg(), llm=llm, outputs_dir=str(tmp_path))
        return r, llm

    def test_模型改写占位符时也必须判failed(self, tmp_path):
        """核心用例：**输出里一个 ``«未解析:`` 字样都没有**，长度也够长。

        这是模型改写的情形 —— ``output_lacks`` 在这里**必然失效**，
        判绿的唯一可能是引擎把 ``_unresolved`` 的真值算进了 verdict。
        """
        reply = (
            "# 可信度判定报告\n\n"
            "## 核心结论：**不可核实**\n\n"
            "三条证据通道全部返回未解析（null/占位符未替换），"
            "无任何实质性证据可供判定。依照「不要把缺失的证据当成没问题」"
            "的原则，无法补全为可信结论。\n\n"
            "## 逐条分析\n\n"
            "### 1. 论文身份是否可核实\n- 状态：未解析\n- 来源：无\n"
        )
        assert "«未解析:" not in reply, "前提错了：这条回复里没有字面标记"

        r, llm = self._run(reply, self._DEAD, tmp_path)
        rep = r.step("report")

        for sid in ("truth", "network", "rule_check"):
            assert r.step(sid).status != "ok", \
                "前提不成立：%s 居然跑成功了，测的就不是占位符那条路" % sid
        assert any("«未解析:" in p for p in llm.prompts), \
            "前提不成立：report 的 prompt 里没有占位符"

        assert rep.accept == "failed", (
            "上游三路全挂、report 拿到的是占位符，却判了 %r —— "
            "界面上这就是「✅ 跑完了 + 验收通过」，而这一步一步没做。"
            "（模型把占位符改写成了散文，output_lacks 拦不住；"
            "这一条必须靠引擎自己的 _unresolved 真值。）" % rep.accept
        )
        assert "未解析" in (rep.accept_detail or ""), \
            "判 failed 但 detail 没说清是占位符的事：%r" % (rep.accept_detail,)
        for sid in ("truth", "network"):
            assert sid in (rep.accept_detail or ""), \
                "detail 没点名 %s ⇒ 用户不知道该去查哪一路：%r" % (sid, rep.accept_detail)

    def test_三路齐全时绝不许误报(self, tmp_path):
        """反误报守卫：上游全好时，这段逻辑一个字都不许说。

        少了这一条，改动就可能把「跑成了且有真数据」也判成 failed ——
        那是另一种形态的假问题（把好代码判成坏的），同样要治。
        """
        r, llm = self._run("三路证据齐全，判定为可信。", self._ALIVE, tmp_path)
        for sid in ("truth", "network", "rule_check"):
            assert r.step(sid).status == "ok", \
                "前提不成立：%s 没跑成功（%s）" % (sid, r.step(sid).status)
        assert not any("«未解析:" in p for p in llm.prompts), \
            "前提不成立：三路齐全，report 的 prompt 里却有占位符"
        assert r.step("report").accept == "passed", (
            "三路齐全、prompt 里没有占位符，却判了 %r —— "
            "这条新逻辑在制造假红" % r.step("report").accept)
