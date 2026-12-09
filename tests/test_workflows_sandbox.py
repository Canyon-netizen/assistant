"""workflows 引擎 + sandbox 沙箱测试（框架层）。"""
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.engine import (
    _classify_result, _has_substantive_output, _resolve, load_workflow, run_workflow,
)
from sandbox.runner import run_python


# ══════════ workflows ══════════

class FakeRegistry:
    def __init__(self):
        self.calls = []

    def call(self, name, **kwargs):
        self.calls.append((name, kwargs))
        if name == "boom":
            raise ValueError("skill 炸了")
        return [{"title": "Paper A"}, {"title": "Paper B"}]


class FakeLLM:
    model = "fake"

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        return "总结：" + user[:50]


class ScriptedRegistry:
    """按 skill 名返回预设结果 —— 用来喂"没抛异常但结果里带 error"的场景。"""

    def __init__(self, results: dict):
        self.results = results
        self.calls = []

    def call(self, name, **kwargs):
        self.calls.append((name, kwargs))
        out = self.results[name]
        if isinstance(out, Exception):
            raise out
        return out


# 真实 arxiv_search._dispatch 的降级形状（skills/research/arxiv_search.py:468/476）
ARXIV_DISPATCH_FAILED = {
    "error": "arxiv_search 执行失败：URLError: <urlopen error timed out>",
}
# arxiv_search 正常但 BibTeX 写盘失败（skills/research/arxiv_search.py:362）
ARXIV_BIBTEX_WRITE_FAILED = {
    "papers": [{"title": "Attention Is All You Need"},
               {"title": "DPR: Dense Passage Retrieval"}],
    "bibtex_path": None,
    "bibtex_entries": 0,
    "write_error": "cannot write papers.bib: Read-only file system",
}
# arxiv_search 命中限流，论文一张没拿到（skills/research/arxiv_search.py:337）
ARXIV_RATE_LIMITED = {
    "papers": [],
    "error": "arXiv API 返回空响应：多半是触发限流",
}


def _write_wf(tmp: Path, spec: dict) -> str:
    p = tmp / "wf.yaml"
    p.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    return str(p)


def test_resolve_param_and_type():
    ctx = {"topic": "transformer", "steps": {"s1": {"result": [1, 2, 3]}}}
    assert _resolve("${topic}", ctx) == "transformer"
    assert _resolve("${steps.s1.result}", ctx) == [1, 2, 3]        # 整串保留原类型
    assert _resolve("主题是 ${topic}!", ctx) == "主题是 transformer!"
    assert _resolve({"q": "${topic}"}, ctx) == {"q": "transformer"}


def test_load_workflow_validation(tmp_path):
    bad = _write_wf(tmp_path, {"name": "x", "steps": [
        {"id": "a", "skill": "s"}, {"id": "a", "skill": "s"}]})
    with pytest.raises(ValueError):
        load_workflow(bad)
    bad2 = _write_wf(tmp_path, {"name": "x", "steps": [
        {"id": "a", "skill": "s", "depends_on": ["ghost"]}]})
    with pytest.raises(ValueError):
        load_workflow(bad2)


def test_run_happy_path(tmp_path):
    wf = _write_wf(tmp_path, {
        "name": "t1",
        "params": {"topic": {"default": "abc"}},
        "steps": [
            {"id": "search", "skill": "arxiv_search",
             "params": {"query": "${topic}"}},
            {"id": "summarize", "prompt": "总结 ${steps.search.result}",
             "depends_on": ["search"]},
        ]})
    reg, llm = FakeRegistry(), FakeLLM()
    run = run_workflow(wf, registry=reg, llm=llm)
    assert run.status == "ok"
    assert reg.calls[0] == ("arxiv_search", {"query": "abc"})
    assert "总结" in run.step("summarize").result


def test_run_skip_policy(tmp_path):
    wf = _write_wf(tmp_path, {
        "name": "t2", "steps": [
            {"id": "bad", "skill": "boom", "on_error": "skip"},
            {"id": "after", "prompt": "继续", "depends_on": ["bad"]},
        ]})
    run = run_workflow(wf, registry=FakeRegistry(), llm=FakeLLM())
    assert run.step("bad").status == "skipped"
    # 原意：skip **不阻断**后续步骤 —— 这条没变，after 照样跑完。
    assert run.step("after").status == "ok"
    # 但整体状态 2026-09-30 从 ok 改成 partial。
    # 为什么：skipped 的语义就是"这一步没干成"。报 ok 会让前端把
    # 一次部分失败的工作流画成全绿，用户以为全跑完了。
    # 实测踩过：summarize 步骤 URLError 后变 skipped，run 报 ok，
    # 前端全绿而总结压根没跑。
    assert run.status == "partial"   # skip 不阻断后续，但整体不是全成功


def test_run_fail_stops(tmp_path):
    wf = _write_wf(tmp_path, {
        "name": "t3", "steps": [
            {"id": "bad", "skill": "boom"},              # 默认 fail
            {"id": "never", "prompt": "不该执行"},
        ]})
    run = run_workflow(wf, registry=FakeRegistry(), llm=FakeLLM())
    assert run.status == "failed"
    # ⚠⚠ 2026-10-23 更正：原来断言的是 `"pending"` ⇒ **判据过期**。
    #   引擎对「上游失败 ⇒ 本步骤不会轮到」**故意**落 `skipped` 并带原因
    #   （`workflows/engine.py`：「不是出错，是不会轮到它」）——
    #   因为 `pending` 在本仓的词汇里是「**还在等**」（halted / 等人工）。
    #   ⇒ 这条判据此前**从没被执行过**（`tests/` 根目录，不在回归清单里）。
    assert run.step("never").status == "skipped"   # 未执行（被上游失败挡住）
    # ⚖ 不许只给状态码：得说清**为什么**没跑
    assert "未执行" in (run.step("never").error or "")


def test_human_step_abort(tmp_path):
    wf = _write_wf(tmp_path, {
        "name": "t4", "steps": [
            {"id": "confirm", "type": "human", "prompt": "继续？"},
        ]})
    run = run_workflow(wf, registry=FakeRegistry(),
                       on_human_step=lambda sid, spec: False)
    assert run.status == "failed"
    assert "用户拒绝" in run.step("confirm").error


def test_template_files_valid():
    """仓库内置模板必须可加载。"""
    for t in (_ROOT / "workflows" / "templates").glob("*.yaml"):
        spec = load_workflow(str(t))
        assert spec["steps"]


# ══════════ 三态结果判定（2026-09-30）══════════
#
# 缺陷：skills/ 全局约定是 `except Exception → return {"error": ...}`，
# 引擎却只按"有没有抛异常"记 ok。于是
#     {"error": "arxiv_search 执行失败：URLError: timed out"}
# 被记成成功 → summarize 拿错误文本当论文列表照样生成"总结" → 前端三步全绿。
# 实测 daily_paper_digest 就是这么"全绿但零产出"的。
#
# 但不能反过来"dict 里有 error 就算失败"：arxiv_search 合法存在部分成功
#     {"papers": [...], "error"/"write_error": "cannot write papers.bib"}
# 论文是真拿到了，只是写盘失败。所以必须区分"实质产出"。


class RecordingLLM:
    """记下每次 prompt，好断言下游步骤真的拿到了上游的结果。"""

    def __init__(self):
        self.prompts = []

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        self.prompts.append(user)
        return "总结完毕"


def _wf_two_steps(tmp_path, search_extra=None) -> str:
    """search(skill) → summarize(prompt)，search 可配 on_error。"""
    search = {"id": "search", "skill": "arxiv_search",
              "params": {"query": "dpr"}}
    if search_extra:
        search.update(search_extra)
    return _write_wf(tmp_path, {"name": "t_result", "steps": [
        search,
        {"id": "summarize", "prompt": "总结 ${steps.search.result}",
         "depends_on": ["search"]},
    ]})


def test_result_error_without_output_is_failure(tmp_path):
    """验收①：返回 {"error": ...} 且无产出 → 按 on_error 默认 fail 处理。"""
    wf = _wf_two_steps(tmp_path)
    llm = RecordingLLM()
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_DISPATCH_FAILED}), llm=llm)

    step = run.step("search")
    assert step.status == "failed"
    # 原样带出 skill 里的错误文本，不加 "ResultError:" 之类异常类型前缀
    assert step.error == ARXIV_DISPATCH_FAILED["error"]
    # 关键回归：以前这里报 ok，前端画全绿
    assert run.status == "failed"
    # 失败即中断，下游不该跑
    #
    # ⚠⚠ 2026-10-23 更正：原来断言的是 `"pending"` ⇒ **判据过期**。
    #   引擎的词汇是**分开的**（`workflows/engine.py` 里写得很清楚）：
    #     · `pending` = **还在等**（halted / 等人工确认）—— 见
    #       `workflows/tests/test_run_halt_visible.py`（那里 pending = 卡住）
    #     · `skipped` = 这一步**没干成**（被上游失败挡住 / 被跳过 / 投递失败）
    #   引擎对「上游失败 ⇒ 本步骤不会轮到」这一格**故意**落 `skipped`，
    #   并且带上一句原因（"不是出错，是不会轮到它"）⇒ 因为那**不是**「还在等」。
    #   ⇒ 而这条判据**从来没被执行过**（它在 `tests/` 根目录下，
    #     第二十七轮之前不在回归清单里）⇒ 才让它一直红着。
    assert run.step("summarize").status == "skipped"
    # ⚖ 不许只给状态码：得说清**为什么**没跑（前端要显示这个原因）
    assert "未执行" in (run.step("summarize").error or "")
    assert llm.prompts == []


def test_result_error_with_output_is_partial_and_downstream_runs(tmp_path):
    """验收②：{"papers": [...], "write_error": ...} → 部分成功。

    这一格最容易写反：论文是真拿到了，不能因为附带错误就把整条链掐断，
    但也绝不能报 ok —— run 状态必须是 partial，且要带上 warning。
    """
    wf = _wf_two_steps(tmp_path)
    llm = RecordingLLM()
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_BIBTEX_WRITE_FAILED}), llm=llm)

    step = run.step("search")
    assert step.status == "ok"                 # 有产出，步骤本身不算失败
    assert "cannot write papers.bib" in step.warning
    assert step.error == ""
    # 下游照跑，并且真的拿到了论文
    assert run.step("summarize").status == "ok"
    assert "Attention Is All You Need" in llm.prompts[0]
    # 整体不能是 ok
    assert run.status == "partial"


def test_clean_result_still_ok(tmp_path):
    """验收③：没有错误信号的老形状（list / 干净 dict）行为不变。"""
    wf = _wf_two_steps(tmp_path)
    reg = ScriptedRegistry({"arxiv_search": {
        "papers": [{"title": "A"}], "bibtex_path": "papers.bib",
        "bibtex_entries": 1}})
    run = run_workflow(wf, registry=reg, llm=RecordingLLM())
    assert run.status == "ok"
    assert run.step("search").status == "ok"
    assert run.step("search").warning == ""
    assert run.step("summarize").status == "ok"

    # 非 dict 返回值（老测试里 FakeRegistry 返的 list）同样不误判
    assert _classify_result([{"title": "Paper A"}]) == ("ok", "")
    assert _classify_result([]) == ("ok", "")          # 空结果 ≠ 失败
    assert _classify_result(None) == ("ok", "")


def test_empty_papers_with_error_is_failure(tmp_path):
    """验收④：{"papers": [], "error": ...} → 判失败（最容易写错的一格）。

    长得像"有 papers 键"，实际一张没拿到。空 list 不算实质产出。
    """
    assert _classify_result(ARXIV_RATE_LIMITED)[0] == "failed"

    wf = _wf_two_steps(tmp_path)
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_RATE_LIMITED}), llm=RecordingLLM())
    assert run.step("search").status == "failed"
    assert "限流" in run.step("search").error
    assert run.status == "failed"


def test_result_failure_respects_on_error_skip(tmp_path):
    """结果级失败也要走 on_error 策略，而不是只对异常生效。"""
    wf = _wf_two_steps(tmp_path, {"on_error": "skip"})
    llm = RecordingLLM()
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_RATE_LIMITED}), llm=llm)
    assert run.step("search").status == "skipped"
    # skip 不阻断后续（历史语义不变），但整体不是全成功
    assert run.step("summarize").status == "ok"
    assert run.status == "partial"
    # 错误文本不能被当成论文列表喂给下游
    assert "限流" not in llm.prompts[0]


def test_result_failure_respects_fallback(tmp_path):
    """fallback:<step_id> 策略同样对结果级失败生效。

    ⚠⚠ 2026-10-23 **整条重写**（原来断言的是**旧代码那个撒谎的行为**）。

    原来这里断言：
        step.status == "ok" 且 step.result == {"fallback": "other"}
    ⇒ 那是 2026-10-01 之前的实现：失败步被报成**成功**、结果里塞一个
      `{"fallback": <id>}` 的空壳，而**兜底步骤从没被执行过**
      （实测 `fallback: rescue` 与 `fallback: ghost` 产出完全一样）。

    ⇒ 引擎现在**只让它诚实失败**（`workflows/engine.py` 里有一段专门的注释
      说明为什么是「响亮的失败」而不是「假成功」）⇒ ⇒ 判据必须跟着改，
      而且**改得更严**——不是简单地把 `ok` 换成 `failed`，而是把
      「不许撒谎」这件事本身钉住：

        ① 失败步不许报 ok
        ② 不许编一个 `{"fallback": ...}` 的结果空壳
        ③ 错误文本必须**如实说**「这个策略尚未实现」
        ④ 错误文本必须**如实说**「声明的兜底步骤不会被执行」
        ⑤ 兜底步骤**确实没跑**（不是「报 ok 却没跑」那种更坏的情况）
    """
    wf = _write_wf(tmp_path, {"name": "t_fb", "steps": [
        {"id": "search", "skill": "arxiv_search", "params": {"query": "x"},
         "on_error": "fallback:other"},
        {"id": "other", "prompt": "备用检索"},
    ]})
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_DISPATCH_FAILED}), llm=FakeLLM())
    step = run.step("search")
    # ① 失败步不许报 ok
    assert step.status == "failed"
    # ② 不许编结果空壳
    assert step.result is None
    # ③ 如实说「这个策略没实现」
    assert "尚未实现" in (step.error or "")
    # ④ 如实说「兜底步骤不会跑」（连名字都要对，别把次数当名字）
    assert "不会被执行" in (step.error or "")
    assert "other" in (step.error or "")
    # ⑤ 兜底步骤确实没跑
    assert run.step("other").status == "skipped"
    assert run.status == "failed"


def test_agent_step_result_error_is_failure(tmp_path, monkeypatch):
    """agent 步骤也可能返回 {"error": ...}，判定要一并覆盖。"""
    import workflows.agent_runner as ar
    monkeypatch.setattr(ar, "run_agent", lambda *a, **k: {"error": "编排器炸了"})

    wf = _write_wf(tmp_path, {"name": "t_agent", "steps": [
        {"id": "design", "type": "agent", "agent": "designer", "task": "设计"}]})
    run = run_workflow(wf)
    assert run.step("design").status == "failed"
    assert "编排器炸了" in run.step("design").error
    assert run.status == "failed"


def test_summary_exposes_warning(tmp_path):
    """前端序列化契约：每步恒有 warning 键（无则 None），run 状态反映真实情况。"""
    wf = _wf_two_steps(tmp_path)
    run = run_workflow(wf, registry=ScriptedRegistry(
        {"arxiv_search": ARXIV_BIBTEX_WRITE_FAILED}), llm=FakeLLM())
    steps = {s["id"]: s for s in run.summary()["steps"]}
    assert steps["search"]["warning"] and "cannot write papers.bib" in \
        steps["search"]["warning"]
    assert steps["summarize"]["warning"] is None     # key 恒在，值为 None
    assert run.summary()["status"] == "partial"

    ok_run = run_workflow(wf, registry=FakeRegistry(), llm=FakeLLM())
    assert ok_run.summary()["status"] == "ok"
    assert all(s["warning"] is None for s in ok_run.summary()["steps"])


@pytest.mark.parametrize("value,expected", [
    # 失败：没有实质产出
    ({"error": "URLError: timed out"}, False),
    ({"papers": [], "error": "限流"}, False),
    ({"error": "缺参", "valid_params": ["query", "max_results"]}, False),
    ({"valid": False, "error": "TOML 解析失败"}, False),
    ({"solutions": [], "count": 0, "is_solved": False, "error": "boom"}, False),
    ({"items": [], "rendered": 0, "failed": 3, "error": "matplotlib 缺失"}, False),
    ({"error": "克隆超时", "repo_dir": "/tmp/x"}, False),      # 目录说明性
    ({"error": "无 DSN", "plan": None}, False),
    ({"error": "", "papers": []}, False),                      # 空串不算信号
    ({"error": None, "value": 0.0}, False),                    # 0.0 不算信号
    ({"error": "S2 挂了", "enriched": 3, "requested": 5}, False),  # 裸计数不算产出
    # 有产出
    ({"papers": [{"title": "A"}], "error": "写盘失败"}, True),
    ({"papers": [{"title": "A"}], "write_error": "只读文件系统"}, True),
    ({"data": {"items": [{"id": 1}]}, "error": "补全失败"}, True),
    ({"error": "补全失败", "items": [{"id": 1}]}, True),
    ({"error": "只跑了一半", "text": "已完成的分析"}, True),
    ({"error": "计数异常", "citations": [12, 34]}, True),     # 非空 list 即产出
])
def test_has_substantive_output(value, expected):
    assert _has_substantive_output(value) is expected


@pytest.mark.parametrize("value,state", [
    ([{"title": "A"}], "ok"),
    ("总结文本", "ok"),
    ({}, "ok"),
    ({"papers": [{"title": "A"}]}, "ok"),
    ({"error": "URLError: timed out"}, "failed"),
    ({"papers": [], "error": "限流"}, "failed"),
    ({"error": "缺参", "valid_params": ["query"]}, "failed"),
    ({"papers": [{"title": "A"}], "error": "写盘失败"}, "partial"),
    ({"papers": [{"title": "A"}], "write_error": "只读文件系统"}, "partial"),
])
def test_classify_result(value, state):
    assert _classify_result(value)[0] == state


# ══════════ sandbox ══════════

def test_sandbox_basic():
    r = run_python("print(1 + 1)", timeout=10)
    assert r.ok and r.stdout.strip() == "2"


def test_sandbox_error_captured():
    r = run_python("raise RuntimeError('boom')", timeout=10)
    assert not r.ok
    assert "boom" in r.stderr


def test_sandbox_timeout():
    r = run_python("while True:\n    pass", timeout=2)
    assert not r.ok
    assert "超时" in r.stderr
    assert r.elapsed_ms < 10000


def test_sandbox_isolated_env():
    """isolated 模式：不继承用户 site-packages 的路径注入。"""
    r = run_python("import sys; print(len([p for p in sys.path if p]))")
    assert r.ok


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
