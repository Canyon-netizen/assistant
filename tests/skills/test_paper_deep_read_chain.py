r"""paper_deep_read 精读链的"假绿灯"回归测试。

这个文件的存在理由（先读这里再读断言）：

`workflows/templates/paper_deep_read.yaml` 那条链
    extract(paper_summarizer) -> structured_review(paper_review) -> breakdown(prompt)
在本项目上踩过两次"界面全绿 / status=ok 但零产出"。本文件锁住**每一种
会产生假绿灯的坏输入**，并锁住引擎对它们的判定（用真的 _classify_result，
不是自己另写一套）。

实测发现的三个真问题（修复前）：
  1. summarize_arxiv 把 feed 里的 title/authors/abstract 拼成假文本再交给启发式
     重新解析 → authors 变成 Python list 的 repr（"['Ashish Vaswani', ...]"，
     单引号不是合法 JSON，会原样糊进下游 prompt）。
  2. 同一个假文本走 _extract_abstract 的 fallback 时有 1500 字符硬上限，超过就
     **静默丢弃**：arXiv:2005.14165（GPT-3，摘要 1789 字）抽出来是
     abstract=None，而且**不带任何 error 键** → extract 判 ok → 下游收到
     "摘要：\nnull" → LLM 照样能编出一份 schema 合法的 review。
  3. paper_review 只兜住了"构造 LLMClient 失败"，没兜住"LLM 调用本身失败"。
     而 LLMClient 的 base_url/model 全是硬编码默认值，构造几乎不会失败，
     真正会失败的是那次网络调用 —— 实测 ollama 没起时抛 URLError 一路冒出
     run()，既没走 designed 的 valid=false 降级，也没进重试。

跑法（必须分进程，本项目有已知的 mock 泄漏）：
    python3 -m pytest tests/skills/ -q
"""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from unittest import mock

import pytest

from skills.research import paper_review as pr
from skills.research import paper_summarizer as ps
from workflows.engine import _classify_result

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE = os.path.join(REPO_ROOT, "workflows", "templates", "paper_deep_read.yaml")


# ──────────────────── arXiv feed 夹具 ────────────────────

# GPT-3 的真实摘要长度：1789 字符。这正是踩坑的那篇。
GPT3_ABSTRACT = (
    "Recent work has demonstrated substantial gains on many NLP tasks and benchmarks by "
    "pre-training on a large corpus of text followed by fine-tuning on specific task inputs. "
    "In this paper, we show that scaling up language model performance by training on a "
    "fewer number of task-specific examples can outperform increasing the model size. "
    "We focus on few-shot learning, i.e. a regime where a small number of examples for a "
    "task are provided as input to the model. In this setting, GPT-3 obtains much better "
    "performance than previous models by a wide margin on numerous tasks, including "
    "translation, question answering, and cloze. At the same time, we also identify some "
    "datasets where GPT-3's few-shot learning still struggles, as well as some datasets "
    "where it does not surpass the state-of-the-art by a wide margin. In order to study the "
    "way these gains scale, we study model performance across a number of different orders "
    "of magnitude. We find that scaling smoothly improves performance across a wide range "
    "of zero-shot, one-shot, and few-shot settings, sometimes to stunning degrees. In a "
    "few-shot setting, GPT-3 often rivals or outright exceeds the performance of models "
    "trained on one to one hundred times as much data. For example, 64-example GPT-3 can "
    "achieve 70.0 zero-shot F1 on 7-way Task data matching, outperforming GPT-2 which, "
    "though three orders of magnitude smaller, achieves an F1 of 30.9 on the same task. In "
    "all, GPT-3 improves performance on a wide range of benchmarks despite having no task "
    "specific fine-tuning. We use these findings to show that larger model performance "
    "arises from broad improvements in in-context learning, rather than from improvements "
    "in memorization of training data. This offers further evidence that deep learning "
    "approaches do not require a narrow notion of similarity, and instead learn rich "
    "statistical patterns from data that can generalize in meaningful ways."
)

FEED_TEMPLATE = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<feed xmlns="http://www.w3.org/2005/Atom">\n'
    "  <entry>\n"
    "    <id>http://arxiv.org/abs/{aid}v1</id>\n"
    "    <published>2017-06-12T17:57:34Z</published>\n"
    "    <updated>2017-08-02T00:00:00Z</updated>\n"
    "    <title>{title}</title>\n"
    "    <summary>{summary}</summary>\n"
    "{authors}"
    '    <link href="http://arxiv.org/abs/{aid}v1" rel="alternate" type="text/html"/>\n'
    '    <link title="pdf" href="http://arxiv.org/pdf/{aid}v1" rel="related" type="application/pdf"/>\n'
    "  </entry>\n"
    "</feed>\n"
)

AUTHOR_BLOCK = (
    '    <author><name>Ashish Vaswani</name></author>\n'
    '    <author><name>Noam Shazeer</name></author>\n'
    '    <author><name>Niki Parmar</name></author>\n'
)


def _feed(aid="1706.03762", title="Attention Is All You\n  Need", summary="", authors=AUTHOR_BLOCK):
    return FEED_TEMPLATE.format(
        aid=aid, title=title, summary=summary, authors=authors
    ).encode("utf-8")


class _FakeResponse:
    """urlopen 的最小替身：可返回字节，也可抛异常。"""

    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(payload=None, exc=None):
    if exc is not None:
        return mock.patch.object(
            urllib.request, "urlopen", side_effect=exc)
    return mock.patch.object(
        urllib.request, "urlopen", return_value=_FakeResponse(payload))


# pytest 的 parametrize 会去 param 值上找 __name__ 生成用例 id，异常对象上挂
# tempfile 的 __getattr__ 会被它撞出 KeyError。所以这里只传字符串标签，
# 异常在用例内部现造。
def _make_exc(label):
    if label == "network-unreachable":
        return OSError("Network is unreachable")
    if label == "socket-timeout":
        return socket.timeout("timed out")
    if label == "generic-timeout":
        return TimeoutError("timed out")
    if label == "http-404":
        return urllib.error.HTTPError("u", 404, "Not Found", None, None)
    if label == "http-500":
        return urllib.error.HTTPError("u", 500, "Server Error", None, None)
    if label == "urlerror-refused":
        return urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    if label == "urlerror-timeout":
        return urllib.error.URLError("timed out")
    if label == "runtime-error":
        return RuntimeError("provider down")
    raise AssertionError("未登记的异常标签: %s" % label)


TRANSPORT_LABELS = [
    "network-unreachable", "http-404", "http-500", "socket-timeout", "generic-timeout",
]


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch):
    """兜住"测试不小心真去连 LLM"：默认让 LLM 当场把测试打红。

    LLMClient 的 base_url 默认是 https://api.openai.com/v1，超时基值 30s
    （2026-10-03 起会按本次请求的 max_tokens 往上缩，放大后的上限见
    `LLMClient.TIMEOUT_CEILING`）——
    一个忘了 stub 的用例会静默卡很久，看起来像测试卡死。

    用 pytest.fail 而不是 raise：它派生自 BaseException，不会被
    generate_review 的 `except Exception` 降级分支吃掉 —— 否则"忘了 stub"
    会被伪装成一次正常的 LLM 降级，又变成一盏假绿灯。
    """
    def refuse(system, user, temperature=0.0):
        pytest.fail("测试里不该调真 LLM，请显式注入 llm= 或 patch _default_llm")

    monkeypatch.setattr(pr, "_default_llm", lambda: refuse)


# ═══════════════════ paper_summarizer ═══════════════════


class TestArxivExtractsRealContent:
    """问题 1+2：feed 里的字段必须原样抽出来，不许经过启发式二次解析。"""

    def test_long_abstract_is_not_silently_dropped(self):
        """GPT-3 的 1789 字摘要必须抽到 —— 修复前因 1500 上限变成 None 且不带 error。"""
        assert len(GPT3_ABSTRACT) > 1500, "夹具前提失效：这段摘要本来就不到 1500 字"
        with _patch_urlopen(_feed(aid="2005.14165",
                                  title="Language Models are Few-Shot Learners",
                                  summary=GPT3_ABSTRACT)):
            r = ps.run(arxiv_id="2005.14165")
        assert r.get("abstract") == GPT3_ABSTRACT
        assert "error" not in r, r.get("error")
        assert _classify_result(r)[0] == "ok"

    def test_authors_are_not_python_repr(self):
        """修复前 authors 是 "['Ashish Vaswani', 'Noam Shazeer', ...]"，单引号非法 JSON。"""
        with _patch_urlopen(_feed(summary="We propose a transformer that drops recurrence.")):
            r = ps.run(arxiv_id="1706.03762")
        authors = r["authors"]
        assert not authors.startswith("["), "authors 是 Python list 的 repr"
        assert "'" not in authors, "authors 里带 Python repr 的单引号: %r" % authors
        assert authors == "Ashish Vaswani, Noam Shazeer, Niki Parmar"
        assert r["authors_list"] == ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar"]

    def test_title_whitespace_normalised(self):
        """Atom 里标题常带换行排版，必须压成单空格，不能原样带换行进 prompt。"""
        with _patch_urlopen(_feed(summary="We propose a transformer that drops recurrence.")):
            r = ps.run(arxiv_id="1706.03762")
        assert r["title"] == "Attention Is All You Need"
        assert "\n" not in r["title"]

    def test_metadata_fields_preserved(self):
        with _patch_urlopen(_feed(summary="We propose a transformer that drops recurrence.")):
            r = ps.run(arxiv_id="1706.03762")
        assert r["arxiv_id"] == "1706.03762"
        assert r["published"] == "2017-06-12T17:57:34Z"
        assert r["pdf_url"] == "http://arxiv.org/pdf/1706.03762v1"
        assert r["source"] == "arxiv:1706.03762"

    def test_extract_still_reports_stats(self):
        """authors/abstract 换成 feed 真值后，stats 不能跟着丢。"""
        with _patch_urlopen(_feed(summary=GPT3_ABSTRACT)):
            r = ps.run(arxiv_id="2005.14165")
        assert r["stats"]["word_count"] > 200
        assert r["head_500_chars"]


class TestArxivNoFakeGreenLight:
    """问题 2 的兜底：抽不到就不能返回一个干干净净的"成功"。"""

    def test_empty_abstract_carries_error(self):
        """合法 feed 但 summary 为空 → 抽象缺失要挂 error，引擎判 partial 而不是 ok。"""
        with _patch_urlopen(_feed(summary="")):
            r = ps.run(arxiv_id="2401.00001")
        assert r["abstract"] is None
        assert "error" in r and "abstract" in r["error"]
        assert _classify_result(r)[0] == "partial"

    def test_entry_with_no_title_and_no_abstract_is_hard_error(self):
        with _patch_urlopen(_feed(title="", summary="", authors="")):
            r = ps.run(arxiv_id="2401.00002")
        assert "error" in r
        assert _classify_result(r)[0] == "failed"

    def test_summarize_text_without_abstract_carries_error(self):
        """text 路径同理：抽不到摘要别装作成功。"""
        r = ps.summarize_text("Some Header\n\njust a fragment with no abstract cues at all")
        assert r["abstract"] is None
        assert "error" in r and "abstract" in r["error"]
        assert _classify_result(r)[0] == "partial"


class TestArxivBadResponses:
    """问题 3 的同类：每种坏响应都要变成 error dict，且 run() 不许抛。"""

    @pytest.mark.parametrize("label", TRANSPORT_LABELS)
    def test_transport_failures(self, label):
        with _patch_urlopen(exc=_make_exc(label)):
            r = ps.run(arxiv_id="1706.03762")     # 修复前 socket 超时会冒出 run()
        assert "error" in r, label
        assert _classify_result(r)[0] == "failed", label

    @pytest.mark.parametrize(
        "label,payload",
        [
            # 限流/维护页：HTML 恰好是良构 XML 时会走到"没找到 entry"，
            # 但正常错误页带 <br> / <meta> 这类未闭合标签，修复前抛 ParseError。
            ("html-error-page",
             b"<!DOCTYPE html>\n<html><head><br>\n<body>503 Service Unavailable</body></html>"),
            ("html-wellformed-but-not-atom",
             b"<html><body>rate limited</body></html>"),
            ("truncated-xml",
             b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
             b"<entry><id>http://arxiv.org/abs/1706"),
            ("empty-body", b""),
            ("json-instead-of-xml", b'{"status":"rate_limited"}'),
        ],
    )
    def test_malformed_payloads(self, label, payload):
        with _patch_urlopen(payload):
            r = ps.run(arxiv_id="1706.03762")     # 修复前 ET.ParseError 直接冒出 run()
        assert "error" in r, "%s -> %r" % (label, r)
        assert _classify_result(r)[0] == "failed", label

    def test_html_error_page_error_mentions_the_real_cause(self):
        """报错要能让人看出是 arXiv 那边返回了 HTML，而不是"mismatched tag"。"""
        with _patch_urlopen(b"<!DOCTYPE html>\n<html><head><br>\n<body>503</body></html>"):
            r = ps.run(arxiv_id="1706.03762")
        assert "Atom" in r["error"] or "HTML" in r["error"] or "html" in r["error"]

    def test_feed_without_entry(self):
        feed = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
                b"<title>ArXiv Query</title></feed>")
        with _patch_urlopen(feed):
            r = ps.run(arxiv_id="9999.99999")
        assert "error" in r and "9999.99999" in r["error"]

    def test_dispatch_never_raises(self):
        with _patch_urlopen(exc=OSError("boom")):
            r = ps._dispatch(arxiv_id="1706.03762")
        assert "error" in r


# ═══════════════════ paper_review ═══════════════════


VALID_REVIEW_JSON = json.dumps({
    "summary": "This paper presents the Transformer, a sequence transduction model "
               "based solely on attention mechanisms.",
    "strengths": [{"claim": "Removes recurrence entirely", "evidence": "Sec 3",
                   "suggestion": "n/a"}],
    "weaknesses": [{"claim": "Only WMT tasks are evaluated", "evidence": "Sec 5.1",
                    "suggestion": "Add more domains"}],
    "questions": ["How does it scale beyond 100 layers?"],
    "soundness": 4, "contribution": 4, "presentation": 3, "overall": 8,
    "confidence": 4, "recommendation": "accept",
})


class TestReviewDegradation:
    """问题 3：LLM 不可用必须降级成 valid=false，不许抛。"""

    @pytest.mark.parametrize("label", [
        "urlerror-refused", "urlerror-timeout", "socket-timeout", "http-500", "runtime-error",
    ])
    def test_llm_call_failure_returns_valid_false(self, label):
        def boom(system, user, temperature=0.0):
            raise _make_exc(label)
        r = pr.generate_review("Attention Is All You Need", llm=boom)
        assert r["valid"] is False, label
        assert r["review"] is None and r["markdown"] is None, label
        assert r["errors"] and "LLM 调用失败" in r["errors"][0], label
        assert _classify_result(r)[0] == "failed", label

    def test_run_does_not_raise_when_llm_unreachable(self):
        """实测形态：LLMClient 有硬编码默认值 → 构造成功 → 调用时抛 → 曾经冒出 run()。"""
        def boom(system, user, temperature=0.0):
            raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
        with mock.patch.object(pr, "_default_llm", return_value=boom):
            r = pr.run(action="generate", text="Attention Is All You Need")
        assert r["valid"] is False
        assert r["errors"]
        assert _classify_result(r)[0] == "failed"

    def test_transport_failure_does_not_waste_a_retry(self):
        """连接失败重试没有意义，只该调一次 LLM。"""
        calls = []

        def boom(system, user, temperature=0.0):
            calls.append(1)
            raise urllib.error.URLError("refused")
        r = pr.generate_review("Attention Is All You Need", llm=boom)
        assert len(calls) == 1
        assert r["attempts"] == 1

    def test_empty_body_still_reaches_the_llm(self):
        """**已锁定的既有契约，不是本轮认可的行为**，见报告。

        skills/tests/test_review_generate.py::test_empty_text_handled 是 committed
        的，它断言 generate_review("") 仍然调 LLM 并 valid=True（注释写着
        "空文本也要走通 schema 校验"）。我本想在这里加"正文为空就不问 LLM"的
        护栏 —— 空正文确实能拿回一份 schema 合法、纯属编造的 review —— 但那会让
        一个我无权修改的 committed 测试变红，所以保持现状。

        实际链路上这个洞没那么大：run(action="generate") 在入口就挡住了空 body
        （返回 {"error": "generate 动作需要 text 或 path 参数"}），模板拼出来的
        body 也永远非空。真正没被挡住的是"body 非空但没有实质内容"（例如摘要
        槽位被插成 "null"），那一条在报告里作为待决策项列出。
        """
        calls = []

        def spy(system, user, temperature=0.0):
            calls.append(1)
            return VALID_REVIEW_JSON
        r = pr.generate_review("", llm=spy)
        assert calls == [1]
        assert r["valid"] is True
        assert r["truncated"] is False

    def test_run_entrypoint_still_rejects_empty_body(self):
        """入口层（run）是挡住空正文的 —— 链路上真正走得到的那一层。"""
        r = pr.run(action="generate", text="")
        assert "error" in r
        assert r.get("valid") is not True

    def test_whitespace_only_body_is_rejected_before_model_call(self):
        """无可读材料时不向模型请求审稿，避免为三格空白生成意见。"""
        calls = []

        def stub(system, user, temperature=0.0):
            calls.append(1)
            return VALID_REVIEW_JSON
        with mock.patch.object(pr, "_default_llm", return_value=stub):
            r = pr.run(action="generate", text="   \n  ")
        assert calls == []
        assert "error" in r and r.get("valid") is not True

    def test_truncation_flag_still_reported(self):
        r = pr.generate_review("x" * 500, llm=lambda s, u, temperature=0.0: VALID_REVIEW_JSON,
                               max_chars=100)
        assert r["truncated"] is True
        assert r["valid"] is True


class TestReviewHappyPath:
    """锁住正常路径没被我加的 try/except 误伤。"""

    def test_valid_llm_output_is_accepted(self):
        calls = []

        def ok(system, user, temperature=0.0):
            calls.append((system, user, temperature))
            return VALID_REVIEW_JSON
        r = pr.generate_review("Attention Is All You Need", llm=ok)
        assert r["valid"] is True and r["attempts"] == 1
        assert len(calls) == 1
        assert r["markdown"].startswith("## 阅读范围")
        assert "## Summary" in r["markdown"]
        assert "accept" in r["markdown"]
        assert _classify_result(r)[0] == "ok"

    def test_schema_failure_retries_once_then_succeeds(self):
        calls = []

        def flaky(system, user, temperature=0.0):
            calls.append(1)
            return "Looks like a solid paper, I'd give it an 8." if len(calls) == 1 \
                else VALID_REVIEW_JSON
        r = pr.generate_review("Attention Is All You Need", llm=flaky)
        assert r["valid"] is True and r["attempts"] == 2
        assert len(calls) == 2

    def test_schema_failure_twice_returns_valid_false(self):
        calls = []

        def always_prose(system, user, temperature=0.0):
            calls.append(1)
            return "Looks like a solid paper, I'd give it an 8."
        r = pr.generate_review("Attention Is All You Need", llm=always_prose)
        assert r["valid"] is False
        assert r["attempts"] == 2 and len(calls) == 2

    def test_rejected_prose_is_judged_failed_not_partial(self):
        """LLM 可用但两次都吐出散文（schema 校验不过）→ 必须判 **failed**。

        ⚠ 2026-10-01 修：这条用例原本叫 `..._keeps_step_green`，断言
        `_classify_result(r)[0] == "partial"`，断言消息里写着
        「若已修复，此断言应改为 failed」。原 docstring 把它记成
        「**已知残留**，不是本轮要修的目标」。

        当时的判断是「改 raw 的语义会波及 CLI 的调试输出和既有测试」——
        这个顾虑不成立：本次**没有改 `raw` 本身**（`generate_review` 仍在
        两个返回分支里带上它，CLI 仍打 `result['raw'][:200]`），
        只是把 `"raw"` 加进引擎的 `_META_KEYS`，让 `_has_substantive_output`
        不再把这条调试串算成交付物。

        修复前的实际后果：structured_review 步骤状态是 ok（带 warning），
        而且这段**没通过校验的散文**会跟着 ${steps.structured_review.result}
        一起进 breakdown 的 prompt —— 模型会被喂一段「Looks like a solid
        paper, I'd give it an 8.」，却没有任何标记说明它不是 review。

        与上面 test_llm_call_failure_returns_valid_false 的差别仍然成立：
        那边 LLM 压根没返回任何东西（raw=""）；这边模型确实说了话，
        只是说的不是 review。**两条都必须判 failed。**
        """
        r = pr.generate_review(
            "Attention Is All You Need",
            llm=lambda s, u, temperature=0.0: "Looks like a solid paper, I'd give it an 8.")
        assert r["valid"] is False and r["review"] is None
        assert r["raw"], "raw 仍要保留被拒输出用于调试（CLI 依赖它）"
        state, msg = _classify_result(r)
        assert state == "failed", (
            "被判成 %r —— 一段没通过 schema 校验的散文被当成了产出" % state)
        assert "schema" in msg or "JSON" in msg or "校验" in msg, \
            "失败原因要带出来：%r" % msg


# ═══════════════════ 整条链（真模板 + 真 skill） ═══════════════════


class _StubRegistry:
    """只认 paper_summarizer / paper_review，其余一律显式失败（别静默通过）。"""

    _SKILLS = {"paper_summarizer": ps, "paper_review": pr}
    seen = {}

    def call(self, skill, **kwargs):
        if skill not in self._SKILLS:
            raise AssertionError("模板里出现了未预期的 skill: %s" % skill)
        if skill == "paper_review":
            _StubRegistry.seen["review_text"] = kwargs.get("text")
            _StubRegistry.seen["review_text_kind"] = kwargs.get("text_kind")
            _StubRegistry.seen["review_source_label"] = kwargs.get("source_label")
        return self._SKILLS[skill]._dispatch(**kwargs)


class _StubLLM:
    def __init__(self):
        self.prompts = []

    def chat(self, system=None, user=None, **kwargs):
        self.prompts.append(user)
        return "① 动机 ② 方法 ③ 实验 ④ 局限"


def _llm_refused():
    """本机没起 ollama 的真实形态：LLMClient 构造成功，调用时抛 URLError。"""
    def refused(system, user, temperature=0.0):
        raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    return mock.patch.object(pr, "_default_llm", return_value=refused)


def _run_template(arxiv_id, feed_bytes):
    from workflows.engine import run_workflow
    _StubRegistry.seen = {}
    llm = _StubLLM()
    with _patch_urlopen(feed_bytes), _llm_refused():
        run = run_workflow(TEMPLATE, params={"arxiv_id": arxiv_id},
                           registry=_StubRegistry(), llm=llm)
    return run, llm


@pytest.mark.skipif(
    not os.environ.get("RUN_PAPER_CHAIN_NETWORK"),
    reason="真实 arXiv 网络冒烟；设 RUN_PAPER_CHAIN_NETWORK=1 才跑",
)
def test_real_arxiv_smoke():
    """真实网络：Attention Is All You Need 必须真的抽出摘要。"""
    r = ps.run(arxiv_id="1706.03762")
    assert "error" not in r, r.get("error")
    assert r["title"] == "Attention Is All You Need"
    assert r["abstract"] and len(r["abstract"]) > 500
    assert "Vaswani" in r["authors"]


def _json_blob_after(prompt: str, header: str) -> str:
    """取出 prompt 里紧跟 header 的那一段 JSON。

    ⚠ 为什么不按「下一个【」切
    ------------------------
    原来这里写的是 `prompt.split(header)[1].split("【")[0]`。那段 JSON 是
    `json.dumps(extract_result)`，而 extract_result 里有**论文标题与摘要原文**
    —— 中文论文用【】做强调是常规写法（实测
    .cache/probe/probe_guard_split_soundness.py：摘要含一个「【」时 JSON 被
    截到 44 字节，json.loads 直接报 Unterminated string）。

    ⇒ 那条红灯**不是**某次改动造成的，是这条守卫一直在赌「正文里不会出现
    【】」。赌输了的样子是「一条判红指向守卫的实现，而没人知道真因在正文里」。

    ⇒ 改成按花括号配平：字符串内的花括号不算，JSON 里的转义引号要算。
    这样结束位置由 JSON 自己的结构决定，与正文里出现什么字符无关。
    """
    assert header in prompt, "prompt 里没有 %r 这一段" % header
    rest = prompt.split(header, 1)[1]
    start = rest.find("{")
    assert start != -1, "%r 之后没有 JSON" % header
    i, depth, in_str, esc = start, 0, False, False
    while i < len(rest):
        ch = rest[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return rest[start:i + 1]
        i += 1
    raise AssertionError("%r 之后的 JSON 没有闭合（花括号配平失败）" % header)


class TestChainInterpolation:
    """下游能不能感知到"review 是空的"，而不是把它当有效内容传下去。"""

    def test_missing_body_in_breakdown_is_unresolved_not_null(self):
        """真模板内嵌的正文槽位必须保留缺失信号，不把 None 串成 null。"""
        import yaml
        from workflows.engine import _resolve, UNRESOLVED_MARK
        with open(TEMPLATE, encoding="utf-8") as fh:
            spec = yaml.safe_load(fh)
        prompt = next(s for s in spec["steps"] if s["id"] == "breakdown")["prompt"]
        ctx = {"focus": "全部", "steps": {
            "extract": {"result": {"title": "材料缺失夹具", "abstract": "只有摘要",
                                   "evidence_scope": "仅摘要"}},
            "fulltext": {"result": {"body_text": None, "body_note": None, "text_source": None}},
            "structured_review": {"result": {"valid": False}},
        }}
        resolved = _resolve(prompt, ctx)
        for field in ("body_text", "body_note", "text_source"):
            assert UNRESOLVED_MARK % ("steps.fulltext.result." + field) in resolved

    @pytest.mark.parametrize("aid,title,summary", [
        ("1706.03762", "Attention Is All You Need",
         "The dominant sequence transduction models are based on complex recurrent "
         "networks. We propose a new simple network architecture, the Transformer, "
         "based solely on attention mechanisms, dispensing with recurrence entirely."),
        # 1789 字的长摘要 —— 修复前这条会退化成 "摘要：\nnull"
        ("2005.14165", "Language Models are Few-Shot Learners", GPT3_ABSTRACT),
    ])
    def test_review_step_receives_the_real_abstract(self, aid, title, summary):
        run, _ = _run_template(aid, _feed(aid=aid, title=title, summary=summary))
        extract = run.step("extract")
        assert extract.status == "ok", extract.error
        assert extract.warning == "", "extract 报降级：%s" % extract.warning

        text = _StubRegistry.seen["review_text"]
        assert summary[:120] in text, "review 步骤没拿到真摘要"
        assert text == summary, "PDF 不可用时必须保留完整的原始摘要"
        assert _StubRegistry.seen["review_text_kind"] == "abstract"
        assert _StubRegistry.seen["review_source_label"] == "arXiv:" + aid
        # 元数据仍由 extract 传给 breakdown，不混进按字符预算选取的证据正文。
        assert "['" not in text and "\"['" not in text
        assert extract.result["authors"] == "Ashish Vaswani, Noam Shazeer, Niki Parmar"

    def test_breakdown_prompt_has_no_python_repr(self):
        """${steps.extract.result} 走 json.dumps，不该出现 Python list/dict repr。"""
        run, llm = _run_template(
            "1706.03762",
            _feed(summary="We propose a transformer that drops recurrence entirely and "
                          "reaches 28.4 BLEU on WMT 2014 English-to-German."))
        assert run.step("breakdown").status == "ok"
        prompt = llm.prompts[-1]
        assert "['Ashish Vaswani'" not in prompt
        assert "'summary':" not in prompt and "'title':" not in prompt
        # 结构化摘要是合法 JSON
        parsed = json.loads(_json_blob_after(prompt, "【结构化摘要（规则抽取，可回溯）】"))
        assert parsed["title"] == "Attention Is All You Need"
        assert parsed["abstract"]

    def test_结构化摘要里的中文括号不许把JSON截断(self):
        """守卫自己的取法曾经靠「下一个『【』」，而中文论文摘要里就有【】。

        原来的 `split("【")[0]` 只要遇到一个「【」就把 JSON 拦腰截断
        （实测：.cache/probe/probe_guard_split_soundness.py，形态 B 直接
        `json.loads` 报 Unterminated string）。那条红灯与 2026-10-04 那笔
        改动**无关** —— 任何含【】的论文都会触发，只是此前没跑到过。
        ⇒ 这条把「论文正文里可以出现任意字符」钉成契约。
        """
        run, llm = _run_template(
            "1706.03762",
            _feed(summary="本文提出【多头注意力】机制，"
                          "在多项任务上验证有效性，reaches 28.4 BLEU on WMT 2014."))
        assert run.step("breakdown").status == "ok"
        parsed = json.loads(_json_blob_after(llm.prompts[-1],
                                             "【结构化摘要（规则抽取，可回溯）】"))
        assert "【多头注意力】" in parsed["abstract"], (
            "取 JSON 的方式把正文里的【】当成了段落结束标记"
        )

    def test_llm_unavailable_is_visible_not_invisible(self):
        """LLM 挂了：structured_review 挂掉、run 不是 ok、但 extract 的真内容仍在。"""
        from workflows.engine import run_workflow
        _StubRegistry.seen = {}
        with _patch_urlopen(_feed(summary=GPT3_ABSTRACT)), _llm_refused():
            run = run_workflow(TEMPLATE, params={"arxiv_id": "2005.14165"},
                               registry=_StubRegistry(), llm=_StubLLM())

        extract = run.step("extract")
        review = run.step("structured_review")
        assert extract.status == "ok" and extract.result["abstract"] == GPT3_ABSTRACT
        assert review.status == "skipped", review.status
        assert review.result is None, "失败的 review 步骤不能把错误文本往下传"
        assert run.status != "ok", "有步骤没跑成就不能报 ok"

    def test_abstract_extraction_failure_does_not_reach_the_prompt_as_null(self):
        """feed 摘要为空时，review 步骤要么被挡下，要么明确看到"没有摘要"。"""
        from workflows.engine import UNRESOLVED_MARK, run_workflow
        _StubRegistry.seen = {}
        with _patch_urlopen(_feed(aid="2401.00001", title="A Paper With No Abstract",
                                  summary="")), _llm_refused():
            run = run_workflow(TEMPLATE, params={"arxiv_id": "2401.00001"},
                               registry=_StubRegistry(), llm=_StubLLM())
        extract = run.step("extract")
        assert extract.warning, "摘要抽不到却没留下任何降级信号"
        assert "abstract" in extract.warning
        assert run.status != "ok"

        # extract 是 partial（标题/作者拿到了），引擎会继续跑 review。
        # ⚠ 这条断言 2026-10-01 被**改过方向**：原来断言的是
        #   `after.lstrip().startswith("null")` —— 也就是要求「摘要槽位
        #   必须是字面量 null」。可这个用例的名字说的是
        #   does_not_reach_the_prompt_as_null，注释也写着「**已知残留**」。
        #   名字、注释、断言三者里只有断言是错的：它把一个已知缺陷
        #   钉成了预期行为，于是修好缺陷反而会让测试变红。
        #   现在按用例自己的名字断言：null 不许出现，且要看到标记。
        text = _StubRegistry.seen.get("review_text")
        assert text is not None
        assert text == UNRESOLVED_MARK % "steps.extract.result.abstract"
        review = run.step("structured_review")
        assert review.status == "skipped" and review.result is None
        assert "text 或 path" in review.error, "没有摘要与正文时必须在模型调用之前拒绝"
