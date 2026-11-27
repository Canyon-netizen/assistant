"""tests/benchmarks/test_judge_endpoint_wiring.py

守卫：判分器**去哪儿找模型**（2026-10-06）

## 这条线上原来坏在哪

`benchmarks/harness/judge.py::_get_client()` 只认环境变量，兜底打
``http://localhost:11434/v1``。而用户在 GUI 里配好的模型写在
**应用自己的** ``config.json`` 里 —— 判分器从不去看。

结果：``/chat`` 正常对话、模型明明配好了，判分器却一道题都判不了。
2026-10-01 那份 50 题基线就是这么废掉的（见
``benchmarks/results/README.md``）：20 道题 judge 全挂 → 全部以
``score=0.0`` 落盘 → 头条照样打「平均分 83.3%· 有效 30/50」，
而真实情况是 40% 的题**根本没测**。

那份文件被标成 ``.STALE-`` 退役，而 README 写明：
「要一份可用的基线，只有一条路：修好判分链路后重跑」。

## 本文件钉五件事

① **四档优先级**（且顺序不能乱）
② ``_app_config_llm()`` **成功与失败返回同一个形状** ← 本轮真 bug
③ ``judge_identity()`` **绝不泄漏 api_key**（产物要进 git）
④ 失败原因分**三类**（下一步动作完全不同）
⑤ ``llm_judge()`` 的返回契约**没变**（-1 仍是失败）

## ② 为什么单独立一条

本轮第一版 ``_app_config_llm()`` 成功时返回 3 个键、失败时 ``return {}``，
下游 ``cfg["base_url"]`` 直接 KeyError。

而这一支**只在测试环境触发**（``conftest.py`` 把 ``ASSISTANT_DATA_DIR``
指向沙箱，沙箱里没有 ``config.json``；真机有配置，永远走不到）⇒
真机跑得好好的，判据也全绿，一路漏到今天。

「防御性返回值的形状与成功路径不一致」是本仓反复治的那一族，
而它**只在异常路径上出现**，所以必须由判据显式构造那个异常环境来钉。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from benchmarks.harness import judge

ROOT = Path(__file__).resolve().parents[2]
_TIERS = ("judge_env", "llm_env", "app_config", "ollama_default")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """每条用例都从**干净环境**出发。

    ⚠ 必须清 ``_llm_client`` 模块全局：它一旦被某条用例置成真 client，
      后面所有用例都在测同一个残留对象 —— 那正是「装置被上一轮污染」
      的形态。
    """
    for k in ("JUDGE_BASE_URL", "JUDGE_MODEL", "JUDGE_API_KEY",
              "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))  # 默认：没有 config.json
    judge._llm_client = None
    yield
    judge._llm_client = None


def _write_config(data_dir: Path, llm: dict) -> None:
    (data_dir / "config.json").write_text(
        json.dumps({"llm": llm}, ensure_ascii=False), encoding="utf-8")


# ═════════════ ① 四档优先级 ═════════════


def test_four_tiers_are_declared_in_order():
    assert judge._TIERS == _TIERS, "档位集合/顺序变了 —— 优先级是行为契约"


def test_nothing_configured_falls_to_ollama_and_says_it_is_a_guess(monkeypatch, tmp_path):
    ep = judge.resolve_judge_endpoint()
    assert ep["tier"] == "ollama_default"
    # ⚠ 兜底档必须**自报是猜的**：原来它静默退到 11434，
    #   读的人只看到「判分成功率 0%」，查不出是没配模型还是 judge 在乱判。
    assert "⚠" in ep["detail"] and "大概率不通" in ep["detail"], ep["detail"]


def test_app_config_is_used_when_no_env_vars(monkeypatch, tmp_path):
    """本轮的核心那一档：GUI 配好的模型，判分器必须够得着。"""
    _write_config(tmp_path, {
        "llm_base_url": "https://api.example.com/v1",
        "llm_api_key": "sk-secret-value-123",
        "llm_model": "SomeModel-M",
    })
    ep = judge.resolve_judge_endpoint()
    assert ep["tier"] == "app_config", ep["tier"]
    assert ep["model"] == "SomeModel-M"
    assert ep["base_url"] == "https://api.example.com/v1"


def test_app_config_needs_both_url_and_model(monkeypatch, tmp_path):
    """只配一半不算配好 —— 退到下一档，而不是拿半截配置去连。"""
    _write_config(tmp_path, {"llm_base_url": "https://api.example.com/v1"})
    assert judge.resolve_judge_endpoint()["tier"] == "ollama_default"

    _write_config(tmp_path, {"llm_model": "SomeModel-M"})
    assert judge.resolve_judge_endpoint()["tier"] == "ollama_default"


def test_llm_env_beats_app_config(monkeypatch, tmp_path):
    """优先级：JUDGE_ > LLM_ > app_config > 兜底。"""
    _write_config(tmp_path, {
        "llm_base_url": "https://from-config/v1", "llm_model": "FromConfig"})
    monkeypatch.setenv("LLM_BASE_URL", "https://from-llm-env/v1")
    monkeypatch.setenv("LLM_MODEL", "FromLlmEnv")
    ep = judge.resolve_judge_endpoint()
    assert ep["tier"] == "llm_env" and ep["model"] == "FromLlmEnv"

    monkeypatch.setenv("JUDGE_BASE_URL", "https://from-judge-env/v1")
    monkeypatch.setenv("JUDGE_MODEL", "FromJudgeEnv")
    ep = judge.resolve_judge_endpoint()
    assert ep["tier"] == "judge_env" and ep["model"] == "FromJudgeEnv"


def test_explicit_judge_env_wins_even_when_app_config_exists(monkeypatch, tmp_path):
    """显式指定必须压过一切 —— 这是「可复现」的那条腿。"""
    _write_config(tmp_path, {
        "llm_base_url": "https://from-config/v1", "llm_model": "FromConfig"})
    monkeypatch.setenv("JUDGE_BASE_URL", "https://explicit/v1")
    monkeypatch.setenv("JUDGE_MODEL", "Explicit")
    assert judge.resolve_judge_endpoint()["tier"] == "judge_env"


def test_config_is_read_from_data_root_not_project_root(monkeypatch, tmp_path):
    """⚠ 打包成 .app 之后配置在用户数据目录，不在项目根。

    开发态两者恰好一样，**测不出来** —— 所以这条必须显式构造：
    项目根有 config.json、``data_root()`` 指向别处。
    """
    monkeypatch.setattr(judge, "_ROOT", tmp_path / "fake-app-root")
    _write_config(tmp_path, {"llm_base_url": "https://from-datadir/v1",
                             "llm_model": "FromDataDir"})
    ep = judge.resolve_judge_endpoint()
    assert ep["tier"] == "app_config" and ep["model"] == "FromDataDir"


# ═════════════ ② 成功/失败返回同一个形状（本轮真 bug） ═════════════


def test_app_config_shape_is_identical_on_success_and_failure(monkeypatch, tmp_path):
    """**失败路径不许返回空 dict**。

    原来 ``_app_config_llm()`` 读不到配置时 ``return {}``，
    下游 ``cfg["base_url"]`` 直接 KeyError ⇒ 整条解析链在
    「读不到配置」时抛异常，而不是优雅退到下一档。
    """
    ok = judge._app_config_llm
    # 成功路径
    _write_config(tmp_path, {"llm_base_url": "https://x/v1", "llm_model": "M"})
    shape_ok = set(ok().keys())
    # 失败路径：文件不存在
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "nonexistent"))
    shape_bad = set(ok().keys())
    assert shape_ok == shape_bad == {"base_url", "api_key", "model"}, \
        f"成功 {shape_ok} vs 失败 {shape_bad} —— 形状不一致就会在下游 KeyError"


@pytest.mark.parametrize("content", [
    "",                       # 空文件
    "{",                      # 截断的 JSON
    "[]",                     # 类型不对（是 list 不是 dict）
    '{"llm": null}',
    '{"llm": "not-a-dict"}',
    "\x00\xff binary",         # 非 UTF-8
])
def test_broken_config_never_raises(monkeypatch, tmp_path, content):
    """坏配置一律**退到下一档**，不许抛。

    每一种坏法都要能走通 —— 只测「文件不存在」是不够的：
    JSON 语法坏、顶层类型错、``llm`` 是 null、编码坏，是四条不同的路。
    """
    (tmp_path / "config.json").write_text(content, encoding="utf-8", errors="ignore")
    ep = judge.resolve_judge_endpoint()      # 不许抛
    assert ep["tier"] in _TIERS
    assert ep["base_url"]                    # 下游要的键必须都在


def test_resolve_never_raises_regardless_of_config_state(monkeypatch, tmp_path):
    """总闸：解析本身在任何输入下都返回一个**完整**的 dict。"""
    for content in ("", "{}", "null", "123", '{"llm": {"llm_model": 5}}'):
        (tmp_path / "config.json").write_text(content, encoding="utf-8")
        ep = judge.resolve_judge_endpoint()
        for k in ("tier", "base_url", "model", "api_key", "detail"):
            assert k in ep, f"内容 {content!r} 时缺键 {k}"
            assert isinstance(ep[k], str), f"内容 {content!r} 时 {k} 不是字符串"


# ═════════════ ③ 身份行不许泄漏 key ═════════════


def test_identity_never_contains_the_api_key(monkeypatch, tmp_path):
    """⚠⚠ 评测产物是要进 git 的。身份行里出现 key = 凭据进版本库。

    这是本条最要紧的负控：身份行存在的意义就是「记录谁判的」，
    而它一旦带上 key 就会被人从基线文件里翻出来。
    """
    _write_config(tmp_path, {
        "llm_base_url": "https://api.example.com/v1",
        "llm_api_key": "sk-CANARY-DO-NOT-LEAK-abcdef123456",
        "llm_model": "SomeModel-M",
    })
    ident = judge.judge_identity()
    assert "CANARY" not in ident, ident
    assert "sk-" not in ident, ident
    assert "SomeModel-M" in ident, "身份行必须说清是哪个模型"


def test_identity_records_tier_and_host(monkeypatch, tmp_path):
    """身份要够用：哪个模型、连到哪、走的哪一档。"""
    _write_config(tmp_path, {
        "llm_base_url": "https://api.example.com/v1",
        "llm_api_key": "sk-x", "llm_model": "SomeModel-M"})
    ident = judge.judge_identity()
    assert "SomeModel-M" in ident
    assert "api.example.com" in ident
    assert "app_config" in ident


def test_identity_never_raises_with_broken_config(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text("{", encoding="utf-8")
    assert isinstance(judge.judge_identity(), str)


# ═════════════ ④ 失败原因分三类 ═════════════


def test_no_endpoint_is_its_own_failure_reason(monkeypatch, tmp_path):
    """没配到模型 ⇒ ``no_endpoint``（下一步：去设置里配）。"""
    judge._llm_client = False
    assert judge.llm_judge("q", "r", "a") == -1.0
    assert judge.last_failure_reason() == "no_endpoint"


def test_call_failure_is_its_own_failure_reason():
    """配了但连不上 ⇒ ``call_failed:*``（下一步：查网络/key）。"""
    class _Boom:
        def chat(self, system=None, user=None, **kw):
            raise OSError("connection refused")

    judge._llm_client = _Boom()
    assert judge.llm_judge("q", "r", "a") == -1.0
    assert judge.last_failure_reason().startswith("call_failed:"), \
        judge.last_failure_reason()


def test_unparseable_is_its_own_failure_reason():
    """连上了但输出不是 JSON ⇒ ``unparseable``（下一步：查指令遵循）。"""
    class _Garbage:
        def chat(self, system=None, user=None, **kw):
            return "我觉得这题挺难的"

    judge._llm_client = _Garbage()
    assert judge.llm_judge("q", "r", "a") == -1.0
    assert judge.last_failure_reason() == "unparseable", \
        judge.last_failure_reason()


def test_success_clears_the_failure_reason():
    """成功一次之后不许残留上一条失败原因 —— 否则报告会串味。"""
    class _OK:
        def chat(self, system=None, user=None, **kw):
            return '{"score": 1.0, "reason": "ok"}'

    judge._llm_client = _OK()
    assert judge.llm_judge("q", "r", "a") == 1.0
    assert judge.last_failure_reason() == ""


# ═════════════ ⑤ 返回契约没变 ═════════════


def test_failure_still_returns_minus_one_not_zero():
    """⚠ 契约不许被「顺手改成 0.0」。

    0.0 的含义是「判了，答错了」；-1 才表示「没判成」。
    runner / scorer / gate 三处都靠 ``score < 0`` 区分它们 ——
    改成 0.0 会让「没测」被读成「全错」，正是那份退役基线的死法。
    """
    judge._llm_client = False
    assert judge.llm_judge("q", "r", "a") == -1.0, \
        "失败必须返回 -1；返回 0.0 会让「没测」被读成「答错」"


def test_success_returns_the_parsed_score():
    class _OK:
        def chat(self, system=None, user=None, **kw):
            return '{"score": 0.5, "reason": "部分对"}'

    judge._llm_client = _OK()
    assert judge.llm_judge("q", "r", "a") == 0.5


def test_prompts_registry_failure_falls_back_to_inline_prompt(monkeypatch):
    """`get_prompt` 拿不到模板时必须退回内置 prompt，而不是让判分挂掉。"""
    class _OK:
        def chat(self, system=None, user=None, **kw):
            self.seen = user
            return '{"score": 1.0}'

    cl = _OK()
    judge._llm_client = cl
    monkeypatch.setitem(__import__("sys").modules, "prompts", None)
    assert judge.llm_judge("问题在这", "参考在这", "答案在这") == 1.0
    assert "问题在这" in cl.seen and "答案在这" in cl.seen


# ═════════════ ⑥ 身份必须落进评测产物 ═════════════


def test_run_result_carries_a_judge_field():
    """产物里每条记录都要能回答「谁判的」。

    ⚠ 没有它，同一个模型自评自判这件事在基线里**完全不可见** ——
      读的人会把自评分当客观分。比分数偏高更严重的是
      **结论的可靠性被隐藏了**。
    """
    from benchmarks.harness.runner import RunResult
    assert "judge" in RunResult.__dataclass_fields__, \
        "RunResult 没有 judge 字段 ⇒ 基线里看不出是谁判的"


def test_every_record_carries_identity_including_unevaluated(monkeypatch, tmp_path):
    """**没被判分的那些也必须带身份**。

    只在「判了分」的记录上写身份是不够的：
    恰恰是那批没判的题最需要知道「判分器当时连的是谁/哪一档」。
    """
    from benchmarks.harness import runner

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "some answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "rubric"}

    # (a) 判分成功
    judge._llm_client = type("_OK", (), {
        "chat": lambda self, system=None, user=None, **kw: '{"score": 1.0}'})()
    r = runner.run_one(q, "bare", _LLM())
    assert r.judge, "判了分的记录没有身份"
    assert "api_config" in r.judge or "app_config" in r.judge or "@" in r.judge, r.judge

    # (b) 判分失败 —— 身份照样要在，且 error 必须带上失败原因
    judge._llm_client = False
    r2 = runner.run_one(q, "bare", _LLM())
    assert r2.score is None, "judge 挂了却记了分（0.0 也算分）"
    assert r2.judge, "未评测的记录没有身份"
    assert r2.error.startswith("judge_unavailable:"), \
        f"失败原因没落进 error：{r2.error}（全部写成同一个词就查不出该查哪）"
    assert "no_endpoint" in r2.error, r2.error


def test_recorded_identity_never_contains_api_key(monkeypatch, tmp_path):
    """⚠⚠ 落盘的产物要进 git。身份带 key = 凭据进版本库。"""
    from benchmarks.harness import runner

    _write_config(tmp_path, {
        "llm_base_url": "https://api.example.com/v1",
        "llm_api_key": "sk-CANARY-DO-NOT-LEAK-abcdef123456",
        "llm_model": "SomeModel-M",
    })
    monkeypatch.setattr(judge, "_llm_client", None)

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "rubric"}
    r = runner.run_one(q, "bare", _LLM(), dry_run=True)
    assert "CANARY" not in r.judge, r.judge
    assert "sk-" not in r.judge, r.judge


def test_identity_lookup_never_breaks_the_run(monkeypatch, tmp_path):
    """取身份失败**不许**让整轮评测抛异常 —— 它是元信息不是判据。"""
    from benchmarks.harness import runner

    def _boom():
        raise RuntimeError("judge module 坏了")

    monkeypatch.setattr(judge, "judge_identity", _boom)
    assert "unavailable" in runner._judge_identity_safe()


# ═════════════ ⑦ 两份 runner 必须一起改（5.15 那一族） ═════════════


def test_both_runners_record_judge_identity():
    """⚠⚠⚠ **本轮真犯的错**：判据只查了 `harness/runner.py`，
    而**实际产基线的是 `baselines/runner.py`**（它有自己一份
    `BaselineResult` / `run_one`）。两份 runner 并存。

    后果很具体：跑完一份完整的 50 题基线才发现产物里 `judge=None`
    —— 那个「记录谁判分」的字段，一个值都没写进去，
    而所有判据都是绿的。

    ⇒ 判据必须**同时**钉住两份，否则下一次还是只改一份。
    """
    from benchmarks.baselines.runner import BaselineResult
    from benchmarks.harness.runner import RunResult
    for cls, name in ((BaselineResult, "benchmarks/baselines/runner.py"),
                      (RunResult, "benchmarks/harness/runner.py")):
        assert "judge" in cls.__dataclass_fields__, \
            f"{name} 的结果类没有 judge 字段 ⇒ 产物里看不出是谁判的"


def test_both_runners_stamp_identity_onto_every_record(monkeypatch):
    """两份 runner 都必须在**实际落盘的那一步**盖上身份。

    ⚠ 只查「dataclass 有这个字段」不够 —— 字段存在但没人赋值，
    产物里照样是空串（这正是本轮发生的事：字段加错了文件）。
    """
    from benchmarks.baselines import runner as bl
    from benchmarks.harness import runner as hc

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "rubric"}
    for mod, label in ((bl, "baselines"), (hc, "harness")):
        for run in (lambda: mod.run_one(q, "bare", _LLM(), dry_run=True),):
            r = run()
            assert r.judge, f"{label}/runner.py 的记录没有判分身份"
            assert "sk-" not in r.judge, f"{label}/runner.py 把 key 写进产物了：{r.judge}"


def test_both_runners_report_judge_failure_reason(monkeypatch):
    """两份 runner 的未评测记录都要带**失败原因**。"""
    from benchmarks.baselines import runner as bl
    from benchmarks.harness import runner as hc

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "rubric"}
    judge._llm_client = False
    for mod, label in ((bl, "baselines"), (hc, "harness")):
        r = mod.run_one(q, "bare", _LLM())
        assert r.score is None, f"{label}：judge 挂了却记了分"
        assert r.error.startswith("judge_unavailable:") and "no_endpoint" in r.error, \
            f"{label}：失败原因没落进 error —— {r.error}"
