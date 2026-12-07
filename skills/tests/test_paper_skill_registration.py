r"""论文/科研类 skill 的路由注册契约测试。

背景：这 8 个模块以前**没有 register(router) 函数**，所以 router_registry.scan()
不会登记它们，`/api/skills/run/{name}` 恒返回 "Skill 'xxx' not found"。
本文件钉住三件事：

1. scan() 之后 8 个模块都在注册表里，且 metadata 有非空 description
2. 适配器签名正确：dispatch 用 `run_fn(**input_data)` 展开调用，多传一个
   未知 key 也不能 TypeError
3. 优雅降级：缺参 / skill 不存在都返回 error dict，不抛异常

⚠️ 本文件**不打网络**：需要真跑 run() 的用例一律 monkeypatch 掉模块的 run()
或底层 HTTP 函数。
"""
from __future__ import annotations

import importlib
from typing import Any, Dict, List

import pytest

# (skill 名, 模块名, 最小可用入参) —— 8 个科研 skill
CASES = [
    ("arxiv_search", "arxiv_search", {"query": "transformer"}),
    ("semantic_scholar", "semantic_scholar", {"action": "search", "query": "transformer"}),
    ("paper_summarizer", "paper_summarizer", {"text": "Attention Is All You Need"}),
    ("pdf_parser", "pdf_parser", {"source": "file_path", "source_value": "/tmp/x.pdf"}),
    ("citation_check", "citation_check", {"text": "Vaswani et al., 2017."}),
    ("bibtex_manager", "bibtex_manager", {"input": "/tmp/x.bib"}),
    ("paper_review", "paper_review", {"action": "schema", "review_json": {"summary": "x"}}),
    ("citation_network", "citation_network", {"seeds": ["arxiv:1706.03762"]}),
]
NAMES = [c[0] for c in CASES]


@pytest.fixture(scope="module")
def registry():
    """扫一遍真实 skills/ 目录（与 app 启动时走的是同一条路径）。"""
    from skills.router_registry import SkillRouterRegistry

    reg = SkillRouterRegistry()
    reg.scan()
    return reg


def _mod(name: str):
    from tests.skill_discovery import import_skill_module
    return import_skill_module(name)


class TestRegistration:
    """注册本身。"""

    def test_scan_registers_all_paper_skills(self, registry):
        names = registry.list_skills()
        missing = [n for n in NAMES if n not in names]
        assert not missing, f"scan() 后这些 skill 仍未注册: {missing}"

    @pytest.mark.parametrize("name,_mod_name,_kwargs", CASES)
    def test_metadata_has_description(self, registry, name, _mod_name, _kwargs):
        meta = registry.get_metadata(name)
        assert "error" not in meta, meta
        assert meta.get("description"), f"{name} 缺 description"
        assert meta["description"].strip()

    @pytest.mark.parametrize("name,_mod_name,_kwargs", CASES)
    def test_metadata_category_is_research(self, registry, name, _mod_name, _kwargs):
        # CATEGORY_MAP 已把这 8 个名字归到 research，验证端点 /api/skills/list 的分类没错
        assert registry.get_metadata(name)["category"] == "research"

    @pytest.mark.parametrize("name,_mod_name,_kwargs", CASES)
    def test_metadata_documents_inputs(self, registry, name, _mod_name, _kwargs):
        """输入参数说明要能让人看懂：每个 input 都有类型和含义。"""
        inputs = registry.get_metadata(name).get("inputs")
        assert isinstance(inputs, dict) and inputs, f"{name} 缺 inputs 说明"
        for key, spec in inputs.items():
            assert isinstance(key, str)
            assert isinstance(spec, dict), f"{name}.{key} 的说明不是 dict"
            assert spec.get("type"), f"{name}.{key} 缺 type"
            assert spec.get("description"), f"{name}.{key} 缺 description"

    def test_metadata_skill_name_matches_registry_key(self, registry):
        """注册用的名字必须和 CATEGORY_MAP 的 key 一致，否则分类会落到默认值。"""
        for name in NAMES:
            assert _mod(name).SKILL_NAME == name


class TestAdapterSignature:
    """dispatch 用 `run_fn(**input_data)` 展开调用 —— 适配器必须扛得住任意 kwargs。"""

    @pytest.mark.parametrize("name,mod_name,kwargs", CASES)
    def test_unknown_keys_are_ignored_not_typerror(self, registry, monkeypatch,
                                                    name, mod_name, kwargs):
        """多传一个未知 key 只能被忽略，不能 TypeError。"""
        mod = _mod(mod_name)
        seen: Dict[str, Any] = {}

        def fake_run(**kw):
            seen.update(kw)
            return {"stub": True}

        monkeypatch.setattr(mod, "run", fake_run)

        payload = dict(kwargs)
        payload["totally_unknown_key"] = 123
        out = registry.dispatch(name, payload)

        assert "error" not in out, out
        assert out["result"] == {"stub": True}
        # 认识的参数确实转发了
        for k in kwargs:
            assert k in seen, f"{name} 没有把 {k} 转给 run()"

    @pytest.mark.parametrize("name,mod_name,kwargs", CASES)
    def test_known_keys_forward_with_values(self, registry, monkeypatch,
                                           name, mod_name, kwargs):
        """参数值要原样传到 run()，不能被适配器改写。"""
        mod = _mod(mod_name)
        seen: Dict[str, Any] = {}

        def fake_run(**kw):
            seen.update(kw)
            return {"stub": True}

        monkeypatch.setattr(mod, "run", fake_run)
        registry.dispatch(name, kwargs)

        for k, v in kwargs.items():
            assert seen.get(k) == v, f"{name}.{k}: 期望 {v!r}，实际 {seen.get(k)!r}"

    def test_real_run_is_reachable_through_adapter(self, monkeypatch):
        """不打网络：patch 掉 arxiv 的 HTTP 层，验证适配器真的能驱动 run() 的成功路径。"""
        from skills.research import arxiv_search as mod

        raw = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<feed xmlns="http://www.w3.org/2005/Atom">'
            b'<entry><id>http://arxiv.org/abs/1706.03762v5</id>'
            b'<title>Attention Is All You Need</title>'
            b'<summary>A transformer.</summary>'
            b'<published>2017-06-12T00:00:00Z</published>'
            b'<author><name>Ashish Vaswani</name></author>'
            b"</entry></feed>"
        )
        monkeypatch.setattr(mod, "_http_get", lambda *a, **k: raw)

        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()
        mod.register(reg)

        out = reg.dispatch("arxiv_search", {"query": "transformer", "max_results": 1,
                                            "unrelated": True})
        assert "error" not in out, out
        assert isinstance(out["result"], list), out["result"]
        assert out["result"][0]["title"] == "Attention Is All You Need"

    def test_paper_summarizer_offline_text(self, registry):
        """paper_summarizer 是 rule-based 的，raw text 路径完全离线。"""
        out = registry.dispatch("paper_summarizer", {"text": "Attention Is All You Need"})
        assert "error" not in out, out
        assert out["result"]["title"].startswith("Attention")


class TestGracefulDegradation:
    """dispatch 绝不能把异常冒给调用方。"""

    def test_nonexistent_skill_returns_error_dict(self, registry):
        out = registry.dispatch("nonexistent_skill_xyz", {"a": 1})
        assert "error" in out
        assert "not found" in out["error"].lower()
        assert "result" not in out

    @pytest.mark.parametrize("name,mod_name,kwargs", CASES)
    def test_missing_required_params_degrade(self, registry, monkeypatch,
                                              name, mod_name, kwargs):
        """空入参：要么适配器拦下给 error dict，要么模块自己返回 error dict。

        无论走哪条路，都不能 TypeError，也不能抛异常。
        """
        mod = _mod(mod_name)
        # 万一某天 run() 改成了先联网再校验，这里会直接炸出来而不是真发请求
        def no_net(*_a, **_k):
            pytest.fail(f"{name} 不该在缺参时发网络请求")

        monkeypatch.setattr(mod, "_http_get", no_net, raising=False)
        monkeypatch.setattr(mod, "urllib", no_net, raising=False)

        out = registry.dispatch(name, {})

        assert "error" not in out or "TypeError" not in str(out.get("error"))
        assert "result" in out, out
        assert isinstance(out["result"], dict), out
        assert "TypeError" not in str(out), f"{name} 缺参时 TypeError: {out}"

    def test_paper_review_generate_without_llm_degrades(self, registry, monkeypatch):
        """LLM 不可用时 paper_review 必须优雅降级，不能抛。"""
        from skills.research import paper_review as mod

        def boom():
            raise RuntimeError("未配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL")

        monkeypatch.setattr(mod, "_default_llm", boom)

        out = registry.dispatch("paper_review",
                                {"action": "generate", "text": "x" * 100})
        assert "error" not in out, out
        # generate_review 内部已降级成 valid=false + errors（不抛）
        assert out["result"]["valid"] is False
        assert out["result"]["errors"], out["result"]

    def test_run_raising_becomes_error_dict(self, registry, monkeypatch):
        """run() 内部抛异常时，适配器翻成可读 error dict，而不是 TypeError。"""
        from skills.research import arxiv_search as mod

        def boom(**_kw):
            raise RuntimeError("arxiv 挂了")

        monkeypatch.setattr(mod, "run", boom)
        out = registry.dispatch("arxiv_search", {"query": "x"})
        assert "error" not in out, out
        assert "arxiv 挂了" in out["result"]["error"]
        assert "TypeError" not in str(out)

    def test_arxiv_search_contract_preserved(self, registry, monkeypatch):
        """两态返回契约不能被适配器改掉：成功 list / 失败 dict 原样转发。"""
        from skills.research import arxiv_search as mod

        reg_list: List[Dict[str, Any]] = [{"arxiv_id": "1706.03762"}]
        err_dict = {"papers": [], "error": "arXiv API 返回了 HTML 错误页"}

        monkeypatch.setattr(mod, "run", lambda **kw: reg_list)
        assert registry.dispatch("arxiv_search", {"query": "x"})["result"] is reg_list

        monkeypatch.setattr(mod, "run", lambda **kw: err_dict)
        assert registry.dispatch("arxiv_search", {"query": "x"})["result"] == err_dict
