"""深度思考（thinking）在三条协议下的提取与下发。

为什么要有这个测试：2026-09-30 用户报「没有办法设置思考模式」。查下来是三处缺陷
叠在一起，其中最隐蔽的是**协议差异**：

    同一个 MiniMax-M3，走 /v1 省略 thinking 就是**开**，
    走 /anthropic 官方明确「默认关闭、需显式 adaptive」。

所以「关」绝不能靠"不发参数"来表示，必须显式下发。本文件把这两个契约钉住：
1. 三种响应形态都能把思考抽出来（Anthropic block / OpenAI reasoning_* / 行内标签）
2. 开和关都会**显式**出现在请求体里
"""

from skills.router import (
    AnthropicClient,
    LLMClient,
    _extract_reasoning,
    split_thinking,
)


class TestAnthropicThinking:
    """Anthropic 原生协议：思考是独立的 content block。"""

    def test_thinking_block_is_not_dropped(self):
        # 早先的实现只取 type=="text"，thinking 块被整段跳过 —— UI 上什么都不显示
        body = {
            "content": [
                {"type": "thinking", "thinking": "先确认稀疏奖励的成因"},
                {"type": "text", "text": "答案是 HER。"},
            ]
        }
        r = AnthropicClient._extract_text_thinking(body, "u")
        assert r["text"] == "答案是 HER。"
        assert r["thinking"] == "先确认稀疏奖励的成因"

    def test_text_only_has_empty_thinking(self):
        r = AnthropicClient._extract_text_thinking(
            {"content": [{"type": "text", "text": "hi"}]}, "u")
        assert r["text"] == "hi"
        assert r["thinking"] == ""

    def test_multiple_text_blocks_are_joined(self):
        body = {"content": [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]}
        assert "A" in AnthropicClient._extract_text_thinking(body, "u")["text"]

    def test_no_text_block_raises(self):
        # 空串会被上层误判成"模型没话说"，必须报错
        import pytest
        with pytest.raises(RuntimeError):
            AnthropicClient._extract_text_thinking(
                {"content": [{"type": "thinking", "thinking": "只有思考"}]}, "u")

    def test_legacy_extract_text_still_works(self):
        # 老接口不能因为重构而失效（它是 chat() 的实现细节）
        body = {"content": [{"type": "text", "text": "hi"}]}
        assert AnthropicClient._extract_text(body, "u") == "hi"


class TestOpenAIReasoning:
    """OpenAI 兼容协议：思考在 message 的各个扩展字段里。"""

    def test_reasoning_content(self):
        assert _extract_reasoning({"reasoning_content": "推理中", "content": "答案"}) == "推理中"

    def test_reasoning_details(self):
        msg = {"reasoning_details": [{"type": "thinking", "text": "推理中"}], "content": "答案"}
        assert _extract_reasoning(msg) == "推理中"

    def test_ollama_thinking_field(self):
        assert _extract_reasoning({"thinking": "推理中", "content": "答案"}) == "推理中"

    def test_duplicates_are_deduped(self):
        # MiniMax 常常同时给 reasoning_content 和 reasoning_details，是同一份
        msg = {"reasoning_content": "同一份", "reasoning_details": [{"type": "thinking", "text": "同一份"}]}
        assert _extract_reasoning(msg) == "同一份"

    def test_no_reasoning_fields(self):
        assert _extract_reasoning({"content": "答案"}) == ""


class TestInlineThinkTags:
    """行内 `<think>…</think>`（没开 reasoning_split 时的形态）。"""

    def test_paired(self):
        assert split_thinking("<think>推理</think>\n正文A") == ("正文A", "推理")

    def test_unclosed_tag(self):
        # 模型被 max_tokens 截断时标签不闭合，剩下半截不能漏进正文
        text, thinking = split_thinking("未闭合<think>半截推理")
        assert "<think>" not in text
        assert thinking == "半截推理"

    def test_no_tag(self):
        assert split_thinking("普通正文") == ("普通正文", "")

    def test_empty(self):
        assert split_thinking("") == ("", "")


class TestThinkingAlwaysExplicit:
    """开和关都**必须**出现在请求体里 —— 两条协议的"省略"语义相反。"""

    @staticmethod
    def _payload_for(thinking):
        """截获 LLMClient 发出去的 payload（不发真请求）。"""
        import json
        import urllib.request

        captured = {}

        class _Resp:
            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"content": "答案"}}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode())
            return _Resp()

        orig = urllib.request.urlopen
        urllib.request.urlopen = _fake_urlopen
        try:
            c = LLMClient(base_url="http://x/v1", api_key="k", model="m")
            c.chat_full("s", "u", thinking=thinking)
        finally:
            urllib.request.urlopen = orig
        return captured["payload"]

    def test_enabled_sends_adaptive(self):
        assert self._payload_for(True)["thinking"] == {"type": "adaptive"}

    def test_disabled_sends_disabled(self):
        # 关键：/v1 省略即开，所以"关"必须显式发 disabled
        assert self._payload_for(False)["thinking"] == {"type": "disabled"}

    def test_none_leaves_it_out(self):
        # None = 完全不碰这个参数，按端点自己的默认来
        assert "thinking" not in self._payload_for(None)


class TestAnthropicPayload:
    """Anthropic 端点的 thinking 参数同样要显式。"""

    @staticmethod
    def _payload_for(thinking):
        import json
        import urllib.request

        captured = {}

        class _Resp:
            def read(self):
                return json.dumps(
                    {"content": [{"type": "text", "text": "答案"}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode())
            return _Resp()

        orig = urllib.request.urlopen
        urllib.request.urlopen = _fake_urlopen
        try:
            c = AnthropicClient(base_url="http://x", api_key="k", model="m")
            c.chat_full("s", "u", thinking=thinking)
        finally:
            urllib.request.urlopen = orig
        return captured["payload"]

    def test_enabled_sends_adaptive(self):
        assert self._payload_for(True)["thinking"] == {"type": "adaptive"}

    def test_disabled_sends_disabled(self):
        # MiniMax 在 /anthropic 上默认就是关的；这里仍显式发，避免换端点后行为漂移
        assert self._payload_for(False)["thinking"] == {"type": "disabled"}

    def test_none_leaves_it_out(self):
        assert "thinking" not in self._payload_for(None)


class TestBackwardCompatible:
    """chat() 签名不能变 —— 全项目 35 处调用点。"""

    def test_chat_still_returns_str(self):
        import json
        import urllib.request

        class _Resp:
            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"content": "答案"}}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        orig = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: _Resp()
        try:
            c = LLMClient(base_url="http://x/v1", api_key="k", model="m")
            out = c.chat("s", "u")
        finally:
            urllib.request.urlopen = orig
        assert out == "答案"
        assert isinstance(out, str)


# ──────────────────── 推理档位（标准 / 思考 / Ultra） ────────────────────


class TestReasoningMode:
    """6 档解析（default/low/medium/high/xhigh/max）。

    ⚠ 这一组断言在 2026-09-30 被**整体重写**：原先断言的是三档
       off/think/ultra，用户明确要求改成 MiniMax 官方客户端的 6 档。
       改的是**规格**不是实现 —— 下面每条都逐条对应新规格。
    """

    def test_six_legal_levels(self):
        from app.backend.chat import EFFORT_LEVELS, resolve_reasoning
        assert EFFORT_LEVELS == ("default", "low", "medium", "high", "xhigh", "max")
        for m in EFFORT_LEVELS:
            assert resolve_reasoning(m) == m

    def test_none_defaults_to_default(self):
        from app.backend.chat import resolve_reasoning
        assert resolve_reasoning(None) == "default"
        assert resolve_reasoning("") == "default"

    def test_old_boolean_maps_to_high(self):
        # 老配置只有 thinking_enabled 布尔，升级不能把用户的开关键弄丢
        from app.backend.chat import resolve_reasoning
        for v in ("on", "true", "1", "enabled"):
            assert resolve_reasoning(v) == "high"

    def test_garbage_falls_back_to_default(self):
        from app.backend.chat import resolve_reasoning
        for v in ("乱写", "ULTRAA", "yes", "xhighh"):
            assert resolve_reasoning(v) == "default"

    def test_case_insensitive(self):
        from app.backend.chat import resolve_reasoning
        assert resolve_reasoning("XHIGH") == "xhigh"
        assert resolve_reasoning(" High ") == "high"

    def test_legacy_three_levels_migrate(self):
        """0.20 的三档必须映射到新档位，且不能丢用户的高档选择。"""
        from app.backend.chat import LEGACY_EFFORT, resolve_reasoning
        assert LEGACY_EFFORT == {"off": "default", "think": "high", "ultra": "max"}
        assert resolve_reasoning("off") == "default"
        assert resolve_reasoning("think") == "high"
        assert resolve_reasoning("ultra") == "max"

    def test_level_to_params(self):
        """每档 → (是否思考, reasoning_effort, max_tokens 倍率)。"""
        from app.backend.chat import EFFORT_PARAMS
        assert EFFORT_PARAMS["default"] == (False, None, 0)
        assert EFFORT_PARAMS["low"] == (True, "low", 2)
        assert EFFORT_PARAMS["medium"] == (True, "medium", 4)
        assert EFFORT_PARAMS["high"] == (True, "high", 6)
        assert EFFORT_PARAMS["xhigh"] == (True, "xhigh", 10)
        assert EFFORT_PARAMS["max"] == (True, "max", 16)

    def test_every_level_differs_in_output_ceiling(self):
        """档位之间必须有**可测量**的差别。

        为什么这条是铁律：reasoning_effort 实测在 /anthropic 上未被采纳
        （六档思考字数无单调性），如果 max_tokens 也不变，6 个档位就退化成
        6 个等价按钮 —— 那是我上次删掉的「骗人的 Ultracode 胶囊」的同一种错误。
        """
        from app.backend.chat import EFFORT_LEVELS, effort_max_tokens
        seen = []
        for lv in EFFORT_LEVELS:
            seen.append(effort_max_tokens(lv, 2048))
        # default 不覆盖（None），其余五档必须严格递增
        assert seen[0] is None
        rest = [x for x in seen[1:]]
        assert all(x is not None for x in rest)
        assert rest == sorted(rest), f"各档输出上限必须递增，实际 {rest}"
        assert len(set(rest)) == len(rest), f"各档输出上限不能重复，实际 {rest}"

    def test_max_tokens_ceiling_is_capped(self):
        """手滑把基数配成天文数字时不能跟着放大。"""
        from app.backend.chat import EFFORT_MAX_TOKENS_CAP, effort_max_tokens
        assert effort_max_tokens("max", 999999) == EFFORT_MAX_TOKENS_CAP
        assert effort_max_tokens("max", 2048) == 32768

    def test_missing_or_bad_base_does_not_crash(self):
        from app.backend.chat import effort_max_tokens
        for base in (0, None, "", "abc", -5):
            assert effort_max_tokens("high", base) is None

    def test_every_level_fits_inside_the_timeout(self):
        """每一档的输出上限都必须在超时内跑得完。

        为什么是铁律：算过一笔账 —— max_tokens=65536 纯生成要 655s（@100tps），
        留一倍余量是 1311s，塞不进任何合理封顶。也就是说「最高档」会变成
        **必然超时**＝废掉。所以封顶收到 32768，阶梯改成 2/4/6/10/16。
        """
        from app.backend.chat import EFFORT_LEVELS, effort_max_tokens
        from skills.router import AnthropicClient
        for lv in EFFORT_LEVELS:
            mt = effort_max_tokens(lv, 2048) or 2048
            t = AnthropicClient._timeout_for(mt)
            need = mt / 100 * 2          # 100 tps + 一倍余量
            assert t >= need, (
                f"档位 {lv}: max_tokens={mt} 需要 ~{need:.0f}s，但超时只有 {t}s "
                f"→ 这一档必然超时，等于废掉")
            assert t <= 900, "别让手滑配大变成挂死 15 分钟"


class TestUltraParamsReachedTheWire:
    """Ultra 的三件套必须真的出现在请求体里，且只出现在 ultra。"""

    @staticmethod
    def _payload(thinking, service_tier=None, max_tokens=None):
        import json
        import urllib.request
        captured = {}

        class _Resp:
            def read(self):
                return json.dumps(
                    {"content": [{"type": "text", "text": "答案"}],
                     "stop_reason": "end_turn"}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake(req, timeout=None):
            captured["p"] = json.loads(req.data.decode())
            return _Resp()

        orig = urllib.request.urlopen
        urllib.request.urlopen = _fake
        try:
            c = AnthropicClient(base_url="http://x", api_key="k", model="m",
                                 max_tokens=2048)
            r = c.chat_full("s", "u", thinking=thinking, service_tier=service_tier,
                            max_tokens=max_tokens)
        finally:
            urllib.request.urlopen = orig
        return captured["p"], r

    def test_ultra_sends_all_three(self):
        p, _ = self._payload(True, "priority", 16384)
        assert p["thinking"] == {"type": "adaptive"}
        assert p["service_tier"] == "priority"
        assert p["max_tokens"] == 16384

    def test_off_does_not_send_tier(self):
        p, _ = self._payload(False, None, None)
        assert p["thinking"] == {"type": "disabled"}
        assert "service_tier" not in p
        assert p["max_tokens"] == 2048     # 沿用 client 自己的配置值

    def test_truncation_is_reported(self):
        # 截断信号必须能传出去，否则用户以为模型答完了
        import json
        import urllib.request

        class _Resp:
            def read(self):
                return json.dumps(
                    {"content": [{"type": "text", "text": "半截"}],
                     "stop_reason": "max_tokens",
                     "usage": {"output_tokens": 2048}}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        orig = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: _Resp()
        try:
            c = AnthropicClient(base_url="http://x", api_key="k", model="m")
            r = c.chat_full("s", "u", thinking=True, max_tokens=2048)
        finally:
            urllib.request.urlopen = orig
        assert r["truncated"] is True
        assert r["stop_reason"] == "max_tokens"
        assert r["output_tokens"] == 2048
        assert r["max_tokens"] == 2048

    def test_not_truncated_when_end_turn(self):
        _, r = self._payload(True, None, None)
        assert r["truncated"] is False


class TestModeNameIsNotCoercedToBool:
    """回归：档位名绝不能在入口被 bool() 强转。

    踩过的坑：端点里写 `bool(body.get("thinking"))`，
    而 `bool("off") is True` —— 于是「标准档」被当成思考档发出去，
    实测标准档回来 2413 字思考内容。签名很隐蔽：类型没变、没报错，
    只是"标准档偷偷在思考"。
    """

    def test_bool_coercion_would_be_wrong(self):
        assert bool("off") is True          # 这就是 bug 的根源
        assert bool("think") is True
        assert bool("") is False            # 只有空串才假 —— 靠运气才对

    def test_endpoints_pass_the_string_through(self):
        import pathlib
        src = pathlib.Path(__file__).resolve().parents[2] / "app" / "backend" / "chat.py"
        code = src.read_text()
        # 剥掉行注释再看
        lines = [ln.split("//")[0] for ln in code.split("\n")]
        bare = "\n".join(lines)
        assert 'bool(body.get("thinking"))' not in bare, (
            "入口又出现 bool() 强转：bool('off') 是 True，标准档会被当成思考档")
        assert bare.count('body.get("thinking")') == 2, (
            "/chat 与 /api/chat/stream 两个端点都应原样透传档位名")

    def test_off_really_means_off(self):
        """旧档名 "off" 迁到 "default"，且 default 档**真的不开思考**。

        这条回归的价值在于 bool() 强转：bool("off") is True，
        曾经把"默认档"变成思考档（实测 off 档回来 2413 字思考）。
        """
        from app.backend.chat import EFFORT_PARAMS, resolve_reasoning
        assert resolve_reasoning("off") == "default"
        assert EFFORT_PARAMS[resolve_reasoning("off")][0] is False


class TestWebSearchResolution:
    """联网开关的「显式覆盖 vs 设置默认值」语义。

    修的 bug：端点里写的是 `bool(body.get("web_search"))`，请求没带这个字段
    → False。于是**页面刚加载、设置还没 fetch 回来就发消息的那一次会静默不联网**，
    而界面上的「🌐 联网」按钮明明是亮的。
    """

    def test_explicit_value_wins(self):
        from app.backend.chat import resolve_web_search
        assert resolve_web_search(True) is True
        assert resolve_web_search(False) is False

    def test_absent_falls_back_to_config(self):
        from app.backend import config as cfg
        from app.backend.chat import resolve_web_search
        old = cfg.config.llm.web_search_enabled
        try:
            cfg.config.llm.web_search_enabled = True
            assert resolve_web_search(None) is True
            cfg.config.llm.web_search_enabled = False
            assert resolve_web_search(None) is False
        finally:
            cfg.config.llm.web_search_enabled = old

    def test_explicit_false_overrides_config_on(self):
        """用户在界面上临时关掉，必须真能压过「设置里是开的」。"""
        from app.backend import config as cfg
        from app.backend.chat import resolve_web_search
        old = cfg.config.llm.web_search_enabled
        try:
            cfg.config.llm.web_search_enabled = True
            assert resolve_web_search(False) is False
        finally:
            cfg.config.llm.web_search_enabled = old

    def test_config_symbol_is_actually_reachable(self):
        """回归：cfg_mod 在 chat.py 里是**函数内**局部导入，模块级没有这个名字。
        曾经在 resolve_web_search 里直接用模块级的 cfg_mod，NameError 被
        `except Exception` 吞掉，于是缺省永远解析成 False（功能形同虚设，
        而且没有任何报错）。"""
        import inspect
        from app.backend.chat import resolve_web_search
        src = inspect.getsource(resolve_web_search)
        body = "\n".join(ln.split("#")[0] for ln in src.split("\n"))
        # 用到 cfg_mod 的地方必须同时有局部 import
        assert "cfg_mod" in body
        assert "from app.backend import config as cfg_mod" in body, (
            "resolve_web_search 用了 cfg_mod 却没有局部导入它 —— "
            "NameError 会被 except 吞掉，缺省永远返回 False")
