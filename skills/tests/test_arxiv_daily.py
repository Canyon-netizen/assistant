r"""Tests for arxiv_daily skill — subscription config persistence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skills.research.arxiv_daily import (
    ConfigCorruptError,
    _config_path,
    _load,
    _save,
    run,
)


# ─── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    """Provide an isolated config path for each test."""
    config_path = tmp_path / "arxiv_daily.json"
    monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(config_path))
    return config_path


# ─── Path Resolution ────────────────────────────────────────────────────────────


class TestConfigPath:
    def test_default_uses_data_root(self, tmp_path, monkeypatch):
        """无 env / 无显式参数 → 落在 **data_root** 下（2026-10-06 起）。

        ⚠ 原来这条钉的是「默认 = ``~/.research-assistant/``」。那是全部运行时
        状态里唯一不受 data_root 管的：打包版升级不丢数据对它是假的
        （frozen 下 data_root 指向 ``~/Library/Application Support/``），
        多实例与测试隔离也失效，且写 home 会在受限环境里 PermissionError
        而 `daily_papers` 把异常吞掉不抛 ⇒ **每天静默失败**。
        与其删掉这条，不如把它改钉到新契约上。
        """
        monkeypatch.delenv("ARXIV_DAILY_CONFIG", raising=False)
        monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
        from core.paths import data_root
        assert _config_path() == data_root() / "arxiv_daily.json"

    def test_env_overrides_default(self, tmp_path, monkeypatch):
        """ARXIV_DAILY_CONFIG takes precedence."""
        custom = tmp_path / "custom.json"
        monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(custom))
        assert _config_path() == custom

    def test_explicit_overrides_env(self, tmp_path, monkeypatch):
        """Explicit parameter wins over env var."""
        custom = tmp_path / "explicit.json"
        monkeypatch.setenv("ARXIV_DAILY_CONFIG", str(tmp_path / "env.json"))
        assert _config_path(str(custom)) == custom


# ─── Load / Save ──────────────────────────────────────────────────────────────


class TestLoadSave:
    def test_missing_file_returns_skeleton(self, tmp_config):
        """Non-existent config returns empty structure, not error."""
        data = _load(tmp_config)
        assert data["subscriptions"] == {}
        assert data["seen"] == {}
        assert data["version"] == 1

    def test_corrupt_json_raises_instead_of_skeleton(self, tmp_config):
        """JSON 损坏必须抛错，**不能**返回空骨架。

        2026-10-01 修掉的 A7：原来这里返回空骨架，于是 list 报 count=0
        （看着像「你没订阅」），紧接着的 add 把空骨架当权威写回，用户原有
        的订阅和 seen 历史一起消失，而两步都被引擎判成 ok。
        损坏配置的端到端行为见 test_arxiv_daily_config_guard.py。
        """
        tmp_config.write_text("{ broken", encoding="utf-8")
        with pytest.raises(ConfigCorruptError):
            _load(tmp_config)

    def test_save_and_load_roundtrip(self, tmp_config):
        """Write then read preserves data."""
        data = {"version": 1, "subscriptions": {"test": {"name": "test"}}, "seen": {}}
        _save(tmp_config, data)
        loaded = _load(tmp_config)
        assert loaded["subscriptions"]["test"]["name"] == "test"

    def test_atomic_write_uses_tmp(self, tmp_config):
        """Save creates a .tmp file then replaces the real file."""
        data = {"version": 1, "subscriptions": {}, "seen": {}}
        _save(tmp_config, data)
        # The final file should exist, no .tmp should remain
        assert tmp_config.exists()
        assert not tmp_config.with_suffix(".json.tmp").exists()


# ─── Actions ───────────────────────────────────────────────────────────────────


class TestRun:
    def test_list_empty(self, tmp_config):
        result = run(action="list")
        assert result["count"] == 0
        assert result["subscriptions"] == []

    def test_add_subscription(self, tmp_config):
        result = run(
            action="add",
            name="rlhf",
            keywords="RLHF reward model",
            categories=["cs.LG", "cs.CL"],
            max_results=30,
        )
        assert result["subscription"]["name"] == "rlhf"
        assert result["subscription"]["keywords"] == "RLHF reward model"
        assert result["subscription"]["max_results"] == 30
        assert result["count"] == 1

    def test_add_requires_name_and_keywords(self, tmp_config):
        result = run(action="add", name="test")
        assert "error" in result
        assert "name" in result["error"].lower() or "keywords" in result["error"].lower()

    def test_add_overwrites_existing(self, tmp_config):
        """Same name silently replaces previous subscription."""
        run(action="add", name="test", keywords="first")
        result = run(action="add", name="test", keywords="second")
        assert result["subscription"]["keywords"] == "second"
        assert result["count"] == 1  # Still only one subscription

    def test_remove_existing(self, tmp_config):
        run(action="add", name="test", keywords="x")
        result = run(action="remove", name="test")
        assert result["removed"] is True
        assert result["count"] == 0

    def test_remove_nonexistent_returns_false(self, tmp_config):
        result = run(action="remove", name="does_not_exist")
        assert result["removed"] is False

    def test_unknown_action_returns_error(self, tmp_config):
        result = run(action="invalid")
        assert "error" in result
        assert "valid_actions" in result

    def test_max_results_clamped_to_50(self, tmp_config):
        result = run(action="add", name="test", keywords="x", max_results=999)
        assert result["subscription"]["max_results"] == 50

    def test_max_results_minimum_1(self, tmp_config):
        result = run(action="add", name="test", keywords="x", max_results=0)
        assert result["subscription"]["max_results"] == 1

    def test_seen_cleared_on_remove(self, tmp_config):
        """Removing a subscription also clears its seen history."""
        # Manually add seen entry
        data = {"version": 1, "subscriptions": {"test": {"name": "test", "keywords": "x"}}, "seen": {"test": ["abc"]}}
        _save(tmp_config, data)
        run(action="remove", name="test")
        loaded = _load(tmp_config)
        assert "test" not in loaded["seen"]


# ─── Digest (B-011-2) ─────────────────────────────────────────────────────────


# 用于 mock arxiv_search 的固定返回值（避免真实网络）
_FAKE_PAPERS = [
    {
        "arxiv_id": "2401.00001",
        "title": "Paper A",
        "authors": ["Alice", "Bob"],
        "categories": ["cs.LG"],
        "published": "2024-05-01T00:00:00Z",
        "arxiv_url": "https://arxiv.org/abs/2401.00001",
        "abstract": "This is the abstract of paper A.\nIt has multiple lines.\n\nAnd blank lines.",
    },
    {
        "arxiv_id": "2401.00002",
        "title": "Paper B",
        "authors": ["Carol"],
        "categories": ["cs.CL", "cs.LG"],
        "published": "2024-05-02T00:00:00Z",
        "arxiv_url": "https://arxiv.org/abs/2401.00002",
        "abstract": "Abstract B is shorter.",
    },
]


def _fake_runner(query, max_results, categories=None, sort_by="relevance", **_kw):
    """Mock arxiv_search.run — 返回固定论文列表。"""
    return list(_FAKE_PAPERS)[:max_results]


def _fake_runner_raises(*_args, **_kw):
    """Mock arxiv_search.run — 网络异常。"""
    raise ConnectionError("simulated arXiv timeout")


class TestTruncateAbstract:
    """摘要清理 + 截断是 digest 唯一涉及文本处理的小函数。"""

    def test_collapse_whitespace(self):
        from skills.research.arxiv_daily import _truncate_abstract
        out = _truncate_abstract("a\nb\n\nc  d", 100)
        assert out == "a b c d"

    def test_truncate_with_ellipsis(self):
        from skills.research.arxiv_daily import _truncate_abstract
        out = _truncate_abstract("abcdef" * 50, 20)
        assert len(out) == 23  # 20 + "..."
        assert out.endswith("...")

    def test_no_truncate_when_short(self):
        from skills.research.arxiv_daily import _truncate_abstract
        out = _truncate_abstract("short", 100)
        assert out == "short"
        assert "..." not in out

    def test_zero_chars_returns_empty(self):
        from skills.research.arxiv_daily import _truncate_abstract
        out = _truncate_abstract("anything", 0)
        assert out == ""

    def test_empty_input_returns_empty(self):
        from skills.research.arxiv_daily import _truncate_abstract
        assert _truncate_abstract("", 100) == ""


class TestBuildDigest:
    """Markdown 渲染结构。"""

    def test_includes_title_and_count(self):
        from skills.research.arxiv_daily import build_digest
        md = build_digest("rlhf", _FAKE_PAPERS, "2024-05-03", abstract_chars=300)
        assert "# arXiv digest · rlhf · 2024-05-03" in md
        assert "共 2 篇新论文" in md

    def test_each_paper_has_heading_and_authors(self):
        from skills.research.arxiv_daily import build_digest
        md = build_digest("rlhf", _FAKE_PAPERS, "2024-05-03")
        assert "## [Paper A](https://arxiv.org/abs/2401.00001)" in md
        assert "- Authors: Alice, Bob" in md
        assert "- Categories: cs.LG" in md
        assert "- Published: 2024-05-01T00:00:00Z" in md

    def test_abstract_truncated(self):
        from skills.research.arxiv_daily import build_digest
        md = build_digest("rlhf", _FAKE_PAPERS, "2024-05-03", abstract_chars=20)
        # 多余的空白被合并后截断；"abstract" 自身 8 字符 = 12 + 8 = 20
        assert "Abstract: This is the abstract..." in md

    def test_abstract_omitted_when_zero(self):
        from skills.research.arxiv_daily import build_digest
        md = build_digest("rlhf", _FAKE_PAPERS, "2024-05-03", abstract_chars=0)
        assert "Abstract:" not in md


class TestFetchNew:
    """fetch_new 通过注入的 runner 避免真实网络。"""

    def test_drops_seen_papers(self):
        from skills.research.arxiv_daily import fetch_new
        sub = {"keywords": "x", "max_results": 10, "categories": []}
        fresh = fetch_new(sub, ["2401.00001"], arxiv_runner=_fake_runner)
        assert [p["arxiv_id"] for p in fresh] == ["2401.00002"]

    def test_no_seen_returns_all(self):
        from skills.research.arxiv_daily import fetch_new
        sub = {"keywords": "x", "max_results": 10, "categories": ["cs.LG"]}
        fresh = fetch_new(sub, [], arxiv_runner=_fake_runner)
        assert len(fresh) == 2

    def test_passes_categories_and_sort(self):
        """确保 submittedDate 与 categories 透传给 runner。"""
        from skills.research.arxiv_daily import fetch_new
        captured = {}

        def runner(query, max_results, categories=None, sort_by="relevance", **_kw):
            captured["query"] = query
            captured["max_results"] = max_results
            captured["categories"] = categories
            captured["sort_by"] = sort_by
            return []

        sub = {"keywords": "RLHF", "max_results": 5, "categories": ["cs.CL"]}
        fetch_new(sub, [], arxiv_runner=runner)
        assert captured["query"] == "RLHF"
        assert captured["sort_by"] == "submittedDate"
        assert captured["categories"] == ["cs.CL"]
        assert captured["max_results"] == 5


class TestMaxResultsIsPerQuery:
    """⚠⚠ `max_results` 是**每条检索式**的上限，**不是整轮上限**。

    ## 撞到的那次（2026-10-15 实测）

    默认参数跑一轮（`--max-results 20` × `--max-subs 8`），全文腿
    一路下到 **54 篇仍在涨**，而当时 `--max-results` 在 `--help` 里
    **连 help 文案都没有** —— 读起来像「整轮 20 篇」。

    真因在 `skills/research/arxiv_daily.py:491`：`max_results` 是**在每条检索式的
    循环里**当单条上限传给 runner 的。

    ## 为什么这条必须钉住

    整轮规模 = `max_results` × 检索式条数，而这个倍数**直接乘在墙钟上**：
    全文腿每篇 3s 硬间隔 ⇒ 20 × 8 = 160 篇 ⇒ 最坏 8 分钟。
    ⇒ 将来谁把那个上限挪到循环外面（变成整轮 20 篇），看起来是"优化"，
    实际是**静默把每轮抓取量砍到 1/8**，而没有任何判据会红。

    ⛔ 钉的是**行为**（runner 被调几次、每次拿到几），不是 `--help` 文案 ——
    文案随时会被改写，行为不会。
    """

    def test_runner_called_once_per_query_with_full_max_results(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        calls = []
        seq = [0]

        def runner(query, max_results, categories=None, sort_by="relevance", **_kw):
            calls.append((query, max_results))
            out = []
            for _ in range(max_results):
                seq[0] += 1
                out.append({
                    "arxiv_id": "2401.%05d" % seq[0],
                    "title": "Paper %d" % seq[0],
                    "authors": ["Alice"],
                    "categories": ["cs.LG"],
                    "published": "2024-05-01T00:00:00Z",
                    "arxiv_url": "https://arxiv.org/abs/2401.%05d" % seq[0],
                    "abstract": "abstract text",
                })
            return out

        sub = {"keywords": ["RLHF", "value alignment"],
               "max_results": 3, "categories": []}
        papers, problems = fetch_new_detailed(
            sub, [], arxiv_runner=runner, min_interval=0)

        assert not problems
        # ① 一条检索式 = 一次请求（这是节流 3s 的作用对象）
        assert [q for q, _ in calls] == ["RLHF", "value alignment"]
        # ② ⚠ 核心断言：**每一次都拿到完整的 max_results**，
        #    不是「整轮共享一个池子」
        assert [m for _, m in calls] == [3, 3], (
            "每条检索式都该拿到完整 max_results ⇒ 整轮上限是 "
            "max_results × 检索式条数；若这里变成 [3, 0] 之类，"
            "说明上限被挪到循环外，每轮抓取量会静默变成 1/条数")
        # ③ 去重前总量 = 3 × 2
        assert len(papers) == 6

    def test_single_query_still_gets_max_results(self):
        """对照组：只有一条检索式时，它就是整轮上限（不缩水的边界）。"""
        from skills.research.arxiv_daily import fetch_new_detailed
        got = {}

        def runner(query, max_results, categories=None, sort_by="relevance", **_kw):
            got["max_results"] = max_results
            return []

        fetch_new_detailed({"keywords": ["RLHF"], "max_results": 7,
                            "categories": []}, [],
                           arxiv_runner=runner, min_interval=0)
        assert got["max_results"] == 7


class TestRunDigest:
    """run_digest 是 digest 动作的总入口，覆盖抓取/去重/写盘/回写 seen 全链路。"""

    def test_digest_action_requires_name(self, tmp_config):
        result = run(action="digest", name=None)
        assert "error" in result

    def test_digest_unknown_subscription(self, tmp_config):
        result = run(action="digest", name="nonexistent")
        assert "error" in result
        assert "nonexistent" in result["error"]

    def test_digest_writes_markdown_and_updates_seen(self, tmp_config, tmp_path):
        """端到端：抓取 -> 写文件 -> seen 回写。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        out_path = str(tmp_path / "digest.md")

        result = run(
            action="digest",
            name="rlhf",
            out=out_path,
            today="2024-05-03",
            arxiv_runner=_fake_runner,
        )

        assert "error" not in result
        assert result["new_count"] == 2
        assert Path(result["out"]).read_text(encoding="utf-8").startswith("# arXiv digest · rlhf · 2024-05-03")

        # seen 已回写
        loaded = _load(tmp_config)
        assert sorted(loaded["seen"]["rlhf"]) == ["2401.00001", "2401.00002"]

    def test_digest_second_run_dedupes(self, tmp_config, tmp_path):
        """连续跑两次，第二次 new_count=0（同一批论文全在 seen）。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        run(
            action="digest", name="rlhf",
            out=str(tmp_path / "d1.md"), today="2024-05-03",
            arxiv_runner=_fake_runner,
        )
        result = run(
            action="digest", name="rlhf",
            out=str(tmp_path / "d2.md"), today="2024-05-04",
            arxiv_runner=_fake_runner,
        )
        assert result["new_count"] == 0
        assert result["fetched_count"] == 0

    def test_digest_partial_overlap(self, tmp_config, tmp_path):
        """seen 里只有一条时，第二次只追加新增的那条。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        # 预先塞一个 seen
        data = _load(tmp_config)
        data["seen"]["rlhf"] = ["2401.00001"]
        _save(tmp_config, data)

        result = run(
            action="digest", name="rlhf",
            out=str(tmp_path / "d.md"), today="2024-05-03",
            arxiv_runner=_fake_runner,
        )
        assert result["new_count"] == 1
        assert result["papers"][0]["arxiv_id"] == "2401.00002"

    def test_digest_mark_seen_false_does_not_persist(self, tmp_config, tmp_path):
        """--no-mark-seen 调试时反复生成 seen 不变。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        result = run(
            action="digest", name="rlhf",
            out=str(tmp_path / "d.md"), today="2024-05-03",
            mark_seen=False, arxiv_runner=_fake_runner,
        )
        assert result["new_count"] == 2
        loaded = _load(tmp_config)
        # seen 应为空（或至少不含本次新增）
        assert loaded["seen"].get("rlhf", []) == []

    def test_digest_seen_cap_truncates_tail(self, tmp_config, tmp_path, monkeypatch):
        """seen 超过 SEEN_CAP 时只保留尾部。"""
        from skills.research import arxiv_daily as mod
        monkeypatch.setattr(mod, "SEEN_CAP", 3)

        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        for i in range(5):
            papers = [{"arxiv_id": f"2401.0000{i}", "title": f"P{i}",
                       "authors": [], "categories": [], "published": "2024-05-01T00:00:00Z",
                       "arxiv_url": "", "abstract": ""}]
            run(
                action="digest", name="rlhf",
                out=str(tmp_path / f"d{i}.md"), today=f"2024-05-0{i + 1}",
                arxiv_runner=lambda *_a, _papers=papers, **_kw: _papers,
            )
        loaded = _load(tmp_config)
        assert len(loaded["seen"]["rlhf"]) == 3
        # 保留尾部：最新 3 条
        assert loaded["seen"]["rlhf"] == ["2401.00002", "2401.00003", "2401.00004"]

    def test_digest_path_template_placeholders(self, tmp_config, tmp_path):
        """{date} / {name} 占位正确展开。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        tpl = str(tmp_path / "{date}-{name}.md")
        result = run(
            action="digest", name="rlhf", out=tpl,
            today="2024-05-03", arxiv_runner=_fake_runner,
        )
        assert result["out"].endswith("2024-05-03-rlhf.md")

    def test_digest_default_out_path(self, tmp_config, monkeypatch, tmp_path):
        """不传 out 时使用 digests/{date}-{name}.md，cwd 决定位置。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        monkeypatch.chdir(tmp_path)
        result = run(
            action="digest", name="rlhf",
            today="2024-05-03", arxiv_runner=_fake_runner,
        )
        assert result["out"].endswith("digests/2024-05-03-rlhf.md")
        assert Path(result["out"]).exists()

    def test_digest_fetch_failure_returns_error_no_seen_update(self, tmp_config, tmp_path):
        """抓取失败时 seen 不被更新（避免吞论文）。"""
        run(action="add", name="rlhf", keywords="RLHF", max_results=5)
        result = run(
            action="digest", name="rlhf",
            out=str(tmp_path / "d.md"), today="2024-05-03",
            arxiv_runner=_fake_runner_raises,
        )
        assert "error" in result
        loaded = _load(tmp_config)
        # seen 仍未写入
        assert loaded["seen"].get("rlhf", []) == []


# ─── 多条检索式（2026-10-02）────────────────────────────────────────────────
#
# 起因：用户真实 profile 里的「研究领域」是「扩散模型 + 检索增强」。
# 实测 `_rewrite_zh_to_en("扩散模型 + 检索增强")` 返回 `("", ["扩散模型"])` ——
# 「检索增强」不在 85 条术语表内，安全闸门（「宁可查不到也不要查错」）
# 于是让**整条**查询作废。照直用会天天拉到 0 篇，而且不报错。
#
# 修法不是去扩术语表（永远追不上），而是允许 keywords 是**列表**，
# 逐条独立执行、合并去重、一条失败只损失那一条。


class TestNormalizeRunnerResult:
    """`arxiv_search.run` 的返回类型不一致，成功 list / 失败 dict。"""

    def test_成功返回list(self):
        from skills.research.arxiv_daily import _normalize_runner_result
        ps, err = _normalize_runner_result([{"arxiv_id": "2305.16291v1"}])
        assert err == "" and len(ps) == 1

    def test_失败返回dict要取出error(self):
        from skills.research.arxiv_daily import _normalize_runner_result
        ps, err = _normalize_runner_result(
            {"papers": [], "error": "arXiv 请求失败：共尝试 3 次"})
        assert ps == []
        assert "共尝试 3 次" in err, "限流原因被吃掉了"

    def test_bibtex导出形态也能收(self):
        from skills.research.arxiv_daily import _normalize_runner_result
        ps, err = _normalize_runner_result(
            {"papers": [{"arxiv_id": "x"}], "bibtex_path": "/tmp/b.bib"})
        assert err == "" and len(ps) == 1

    def test_无法识别的类型不当成论文(self):
        from skills.research.arxiv_daily import _normalize_runner_result
        ps, err = _normalize_runner_result("boom")
        assert ps == [] and "无法识别" in err

    def test_原实现会崩的地方现在不崩(self):
        """回归：旧代码直接迭代返回值，失败 dict 的键是字符串。"""
        from skills.research.arxiv_daily import _normalize_runner_result
        ps, _ = _normalize_runner_result({"papers": [], "error": "429"})
        for p in ps:                      # 旧实现在这里 AttributeError
            assert p.get("arxiv_id") is not None


class TestQueriesOf:
    def test_字符串包成单元素列表(self):
        from skills.research.arxiv_daily import queries_of
        assert queries_of({"keywords": "RLHF"}) == ["RLHF"]

    def test_列表原样(self):
        from skills.research.arxiv_daily import queries_of
        assert queries_of({"keywords": ["rl", "mas"]}) == ["rl", "mas"]

    def test_空值给空列表(self):
        from skills.research.arxiv_daily import queries_of
        for kw in ("", None, [], "   "):
            assert queries_of({"keywords": kw}) == [], kw

    def test_缺keywords键不炸(self):
        from skills.research.arxiv_daily import queries_of
        assert queries_of({}) == []


class TestMultiQuery:
    def _runner(self, mapping, calls):
        def run_it(**kw):
            q = kw.get("query")
            calls.append(q)
            got = mapping.get(q)
            if isinstance(got, Exception):
                raise got
            if isinstance(got, dict) and "error" in got:
                return got
            return got or []
        return run_it

    def test_多条检索式逐条执行并合并(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        calls = []
        runner = self._runner({
            "rl": [{"arxiv_id": "1v1", "published": "2026-01-01"}],
            "mas": [{"arxiv_id": "2v1", "published": "2026-01-02"}],
        }, calls)
        papers, problems = fetch_new_detailed(
            {"keywords": ["rl", "mas"], "max_results": 5}, [], arxiv_runner=runner)
        assert calls == ["rl", "mas"]
        assert {p["arxiv_id"] for p in papers} == {"1v1", "2v1"}
        assert problems == []

    def test_一条失败不拖累其余(self):
        """这是拆成多条的唯一理由：一条坏词不能拖垮全部。"""
        from skills.research.arxiv_daily import fetch_new_detailed
        calls = []
        runner = self._runner({
            "rl": [{"arxiv_id": "1v1", "published": "2026-01-01"}],
            "检索增强": {"papers": [], "error": "arXiv 请求失败：429"},
        }, calls)
        papers, problems = fetch_new_detailed(
            {"keywords": ["rl", "检索增强"], "max_results": 5}, [],
            arxiv_runner=runner)
        assert [p["arxiv_id"] for p in papers] == ["1v1"]
        assert len(problems) == 1 and problems[0]["query"] == "检索增强"
        assert "429" in problems[0]["error"]

    def test_抛异常也算该条失败而非整轮崩(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        runner = self._runner({"rl": RuntimeError("boom")}, [])
        papers, problems = fetch_new_detailed(
            {"keywords": ["rl"]}, [], arxiv_runner=runner)
        assert papers == [] and len(problems) == 1
        assert "RuntimeError" in problems[0]["error"]

    def test_同篇被两条命中只留一份但记下来源(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        dup = {"arxiv_id": "9v1", "published": "2026-01-01", "title": "T"}
        runner = self._runner({"rl": [dict(dup)], "mas": [dict(dup)]}, [])
        papers, _ = fetch_new_detailed(
            {"keywords": ["rl", "mas"]}, [], arxiv_runner=runner)
        assert len(papers) == 1
        assert papers[0]["matched_query"] == "rl"
        assert papers[0]["matched_queries"] == ["rl", "mas"]

    def test_按published倒序(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        runner = self._runner({"rl": [
            {"arxiv_id": "a", "published": "2026-01-01"},
            {"arxiv_id": "b", "published": "2026-06-01"},
        ]}, [])
        papers, _ = fetch_new_detailed(
            {"keywords": ["rl"]}, [], arxiv_runner=runner)
        assert [p["arxiv_id"] for p in papers] == ["b", "a"]

    def test_已seen的过滤掉(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        runner = self._runner({"rl": [
            {"arxiv_id": "1v1", "published": "2026-01-01"},
            {"arxiv_id": "2v1", "published": "2026-01-02"},
        ]}, [])
        papers, _ = fetch_new_detailed(
            {"keywords": "rl"}, ["1v1"], arxiv_runner=runner)
        assert [p["arxiv_id"] for p in papers] == ["2v1"]

    def test_无keywords给出一条问题而不是静默返回空(self):
        from skills.research.arxiv_daily import fetch_new_detailed
        papers, problems = fetch_new_detailed(
            {"keywords": ""}, [], arxiv_runner=self._runner({}, []))
        assert papers == [] and len(problems) == 1


class TestDigestFailureSemantics:
    def test_全失败返回error且不推进seen(self, tmp_config, tmp_path):
        """回归：旧实现把限流当「今天没新论文」，seen 照推 → 论文永久丢失。"""
        from skills.research.arxiv_daily import _load as _load_cfg
        run(action="add", name="x", keywords=["rl"], max_results=5)
        result = run(
            action="digest", name="x", out=str(tmp_path / "d.md"),
            today="2026-10-02",
            arxiv_runner=lambda **kw: {"papers": [], "error": "429 限流"})
        assert "error" in result, result
        assert "429" in result["error"], "限流原因要透出来"
        assert _load_cfg(tmp_config)["seen"].get("x", []) == [], \
            "抓取失败却推进了 seen —— 这批论文下次不会再被拉"

    def test_部分失败仍返回论文但显式带出失败条目(self, tmp_config, tmp_path):
        from skills.research.arxiv_daily import _load as _load_cfg
        run(action="add", name="x", keywords=["rl", "bad"], max_results=5)

        def runner(**kw):
            if kw["query"] == "bad":
                return {"papers": [], "error": "429"}
            return [{"arxiv_id": "1v1", "title": "T",
                     "published": "2026-10-02", "arxiv_url": "u"}]

        result = run(action="digest", name="x", out=str(tmp_path / "d.md"),
                     today="2026-10-02", arxiv_runner=runner)
        assert "error" not in result
        assert result["new_count"] == 1
        assert len(result["query_errors"]) == 1
        assert result["query_errors"][0]["query"] == "bad"
        # 拿到的那篇仍要推进 seen，否则明天重复推送
        assert _load_cfg(tmp_config)["seen"].get("x") == ["1v1"]
