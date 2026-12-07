r"""Tests for skills.research.semantic — C-031 semantic routing via TF-IDF cosine."""
from __future__ import annotations

import pytest

from skills.research.semantic import SemanticRouter, run


# ⚠⚠ 2026-10-22 修：这里原来写的是
#     `pytestmark = pytest.mark.skipif(not HAS_SKLEARN, ...)`
#   —— 而 `HAS_SKLEARN` 的初值是 **None**（「还没试过」的哨兵值）
#   ⇒ ⇒ `not None` 为真 ⇒ ⇒ **整份判据永远被跳过**
#   ⇒ ⇒ 这份文件里的用例**从来没执行过**
#   ⇒ ⇒ 连 2026-10-22 修好的 `route()` 排序路径（`np` → `_np`）也因此没人验过。
#
#   ⇒ ⇒ 跳过条件必须来自**一次真实的 import**，不能来自「还没解析的哨兵值」。
#   ⇒ ⇒ `pytest.importorskip` 正是干这个的：它**真的去 import**，
#        装了就跑，没装才跳（而不是「没装也跳」）。
pytest.importorskip("sklearn", reason="scikit-learn not installed")


# ─── 夹具 ────────────────────────────────────────────────────────────────


@pytest.fixture
def sample_skills():
    return [
        {"name": "arxiv_search", "description": "Search arXiv for academic papers by query, authors, categories"},
        {"name": "pdf_parser", "description": "Extract text, tables, and images from PDF documents"},
        {"name": "bibtex_manager", "description": "Parse, deduplicate, and merge BibTeX entries"},
        {"name": "python_sandbox", "description": "Run Python code safely in a sandboxed subprocess with CPU/memory limits"},
        {"name": "latex_compile", "description": "Compile LaTeX projects to PDF with bibliography support"},
    ]


@pytest.fixture
def router(sample_skills):
    return SemanticRouter(skills=sample_skills)


# ─── 构造 ────────────────────────────────────────────────────────────────


class TestInit:
    def test_basic_construction(self, sample_skills):
        r = SemanticRouter(skills=sample_skills)
        assert r.skills == sample_skills

    def test_empty_skills_no_crash(self):
        """空 skills 列表不崩，route 返回 []。"""
        r = SemanticRouter(skills=[])
        assert r.route("anything") == []

    def test_no_skills_no_crash(self):
        r = SemanticRouter()
        assert r.route("anything") == []

    def test_skills_dir_load(self, tmp_path):
        """从 registry.yaml 加载。"""
        import yaml
        (tmp_path / "registry.yaml").write_text(
            yaml.safe_dump({"skills": [
                {"name": "a", "file": "a.yaml"},
                {"name": "b", "file": "b.yaml"},
            ]}),
            encoding="utf-8",
        )
        (tmp_path / "a.yaml").write_text(
            yaml.safe_dump({"name": "a", "description": "alpha skill"}),
            encoding="utf-8",
        )
        (tmp_path / "b.yaml").write_text(
            yaml.safe_dump({"name": "b", "description": "beta skill"}),
            encoding="utf-8",
        )
        r = SemanticRouter(skills_dir=str(tmp_path))
        names = {s["name"] for s in r.skills}
        assert names == {"a", "b"}

    def test_invalid_ngram_range_rejected_by_sklearn(self):
        """ngram_range 必须是 (1,1) 或 (1,2) 等合法元组。"""
        # TfidfVectorizer 内部会校验，传入 (2, 1) 会抛
        with pytest.raises(ValueError):
            SemanticRouter(skills=[{"name": "x", "description": "y"}],
                          ngram_range=(2, 1))


# ─── route 核心 ──────────────────────────────────────────────────────────


class TestRoute:
    def test_basic_route(self, router):
        results = router.route("search for papers about transformer")
        assert len(results) > 0
        # arxiv_search 应该排第一（语义最接近）
        assert results[0]["skill"] == "arxiv_search"
        assert results[0]["score"] > 0

    def test_returns_top_k(self, router):
        results = router.route("paper", top_k=2)
        assert len(results) <= 2

    def test_results_sorted_desc(self, router):
        results = router.route("paper about transformer architecture")
        scores = [r["score"] for r in results]
        assert scores == sorted(scores, reverse=True)

    def test_each_result_has_required_fields(self, router):
        results = router.route("transformer")
        for r in results:
            assert "skill" in r
            assert "score" in r
            assert "description" in r
            assert isinstance(r["score"], float)

    def test_min_score_filters(self, router):
        results_all = router.route("transformer", min_score=0.0)
        results_high = router.route("transformer", min_score=0.5)
        assert len(results_high) <= len(results_all)

    def test_unrelated_query_low_scores(self, router):
        """完全不相关的查询应返回低分。"""
        results = router.route("xyzzy frobnicate qwerty", top_k=1)
        # 可能返回空（score=0）或分数很低
        if results:
            assert results[0]["score"] < 0.3

    def test_zero_score_filtered(self):
        """score=0 的不应返回——即使 min_score=0.0。"""
        from skills.research.semantic import SemanticRouter
        r = SemanticRouter(skills=[
            {"name": "x", "description": "alphabetic skill"},
        ])
        results = r.route("一二三四五六七八九十")  # 中文对英文 skill 几乎无匹配
        for res in results:
            assert res["score"] > 0, "score=0 的项应被过滤"


# ─── add_skill 动态增删 ──────────────────────────────────────────────────


class TestAddSkill:
    def test_add_rebuilds_index(self, router):
        original = router.route("brand new skill")
        router.add_skill({"name": "foo_bar", "description": "brand new skill"})
        # 重建索引后新 skill 应能匹配
        results = router.route("brand new skill")
        assert any(r["skill"] == "foo_bar" for r in results)

    def test_add_empty_skills_still_works(self):
        r = SemanticRouter(skills=[])
        assert r.route("x") == []
        r.add_skill({"name": "x", "description": "x skill"})
        results = r.route("x skill")
        assert any(rr["skill"] == "x" for rr in results)


# ─── route_with_tags 加分 ─────────────────────────────────────────────────


class TestRouteWithTags:
    def test_tag_boost_adds_score(self, router):
        plain = router.route("search", top_k=3)
        boosted = router.route_with_tags("search", tags=["arxiv"], top_k=3)
        # tag="arxiv" 在 arxiv_search 的 name 里命中 → 加分
        arxiv_plain = next(r for r in plain if r["skill"] == "arxiv_search")
        arxiv_boosted = next(r for r in boosted if r["skill"] == "arxiv_search")
        assert arxiv_boosted["score"] >= arxiv_plain["score"]
        assert arxiv_boosted.get("tag_boost", 0) >= 0

    def test_no_matching_tag_no_boost(self, router):
        plain = router.route("search", top_k=3)
        boosted = router.route_with_tags("search", tags=["nonexistent_tag"], top_k=3)
        # score 应该一致
        plain_dict = {r["skill"]: r["score"] for r in plain}
        boosted_dict = {r["skill"]: r["score"] for r in boosted}
        for k in plain_dict:
            assert plain_dict[k] == pytest.approx(boosted_dict[k], abs=1e-6)

    def test_empty_tags(self, router):
        results = router.route_with_tags("paper", tags=[], top_k=3)
        assert isinstance(results, list)


# ─── run() 入口 ──────────────────────────────────────────────────────────


class TestRun:
    def test_run_with_explicit_skills(self, tmp_path):
        """run 用 skills_dir 路径加载。"""
        import yaml
        (tmp_path / "registry.yaml").write_text(
            yaml.safe_dump({"skills": [{"name": "x", "file": "x.yaml"}]}),
            encoding="utf-8",
        )
        (tmp_path / "x.yaml").write_text(
            yaml.safe_dump({"name": "x", "description": "exemplar skill"}),
            encoding="utf-8",
        )
        result = run("exemplar query", skills_dir=str(tmp_path))
        assert "results" in result
        assert result["query"] == "exemplar query"

    def test_run_error_path(self, tmp_path):
        """无 skills 时 run 不崩。"""
        result = run("anything", skills_dir=str(tmp_path / "empty"))
        assert "error" in result or result.get("count", 0) == 0


# ─── 中英文场景 ──────────────────────────────────────────────────────────


class TestMixedLanguage:
    def test_english_query(self, router):
        results = router.route("search for arxiv paper on attention")
        assert results

    def test_chinese_query_works(self, router):
        """中文查询虽不匹配英文为主的 skill 描述，但应不崩。"""
        results = router.route("搜索机器学习论文")
        # 可能返回空或低分（取决于 skill 描述），但不应抛异常
        assert isinstance(results, list)