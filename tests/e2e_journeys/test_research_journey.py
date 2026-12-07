"""E2E 旅程测试 - 科研用户场景。

测试场景：
- 启动应用 → 检查环境
- 询问"找 5 篇关于 retrieval-augmented generation 的最新论文"
- 验证：arxiv_search skill 被调用
- 验证：返回至少 3 个 arxiv ID
- 用户追问"总结第一篇"
- 验证：返回的内容非空
- 用户收藏 → 验证收藏列表更新

说明：arxiv_search / paper_summarizer 属于 B2-B4 批 skill，入口是模块级
`run(...)`，由 `registry.yaml` 驱动 `SkillRegistry` 加载（不在
`SkillRouterRegistry` 里）。本文件不再 patch `arxiv_search.search_papers` /
`paper_summarizer.summarize`（这两个函数从来不存在）：
- arxiv：patch 真正存在的网络层 `skills.research.arxiv_search._http_get`，返回真实
  arXiv Atom XML，让 skill 自己的 `_parse_entry` / 过滤逻辑跑起来；
- summarizer：直接喂真实文本走 `run(text=...)`（它本来就是 rule-based，
  不需要 mock）。

运行方式：
    pytest tests/e2e_journeys/test_research_journey.py -v
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import pytest

# 与 skills/tests/test_smoke.py 一致：用绝对路径，避免依赖 pytest 的 cwd
SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


@pytest.fixture
def temp_root(tmp_path):
    """创建临时目录用于测试"""
    return tmp_path


ARXIV_ENTRIES = [
    ("2310.12345v1", "Retrieval-Augmented Generation for Knowledge-Based NLP",
     "Patrick Lewis, Ethan Perez",
     "We introduce retrieval-augmented generation (RAG), a general recipe for "
     "combining parametric and non-parametric memory, and show it performs strongly "
     "on open-domain question answering.", "2023-10-15"),
    ("2310.67890v2", "RAG vs Fine-tuning: A Comprehensive Comparison",
     "Jane Smith",
     "We present a systematic comparison of retrieval-augmented generation against "
     "fine-tuning across knowledge intensive tasks and analyse the trade-offs.",
     "2023-10-20"),
    ("2311.01234v1", "Improving RAG with Dense Retrieval",
     "Alex Zhang, Wei Wu",
     "We propose a dense retriever fine-tuning recipe that improves recall for "
     "retrieval-augmented generation under a fixed latency budget.", "2023-11-01"),
    ("2311.05678v1", "Survey of Retrieval-Augmented Generation",
     "Dana Wang",
     "In this work we survey retrieval-augmented generation pipelines, indexing "
     "strategies and evaluation protocols used across the literature.",
     "2023-11-05"),
    ("2311.09000v1", "Real-time RAG for Conversational Systems",
     "Chris Johnson",
     "We demonstrate that a streaming retrieval architecture keeps "
     "retrieval-augmented generation responsive for conversational workloads.",
     "2023-11-10"),
]

ATOM_NS = "http://www.w3.org/2005/Atom"
ARXIV_NS = "http://arxiv.org/schemas/atom"


@pytest.fixture
def arxiv_atom_xml():
    """真实形状的 arXiv Atom feed 字节串（供 _http_get 打桩）。"""
    entries = []
    for arxiv_id, title, authors, summary, published in ARXIV_ENTRIES:
        author_xml = "".join(
            f"<author><name>{name.strip()}</name></author>" for name in authors.split(",")
        )
        entries.append(f"""
  <entry>
    <id>http://arxiv.org/abs/{arxiv_id}</id>
    <published>{published}T00:00:00Z</published>
    <title>{title}</title>
    <summary>{summary}</summary>
    {author_xml}
    <category term="cs.CL" />
    <link href="http://arxiv.org/abs/{arxiv_id}" rel="alternate" type="text/html" />
    <link title="pdf" href="http://arxiv.org/pdf/{arxiv_id}" rel="related" type="application/pdf" />
  </entry>""")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="{ATOM_NS}" xmlns:arxiv="{ARXIV_NS}">
  <title>ArXiv Query</title>
  {''.join(entries)}
</feed>"""
    return xml.encode("utf-8")


@pytest.fixture
def search_papers(arxiv_atom_xml):
    """走 SkillRegistry 真实调用 arxiv_search.run，只打桩网络层。"""
    from skills.registry import SkillRegistry

    registry = SkillRegistry.from_dir(SKILLS_DIR)
    assert "arxiv_search" in {s.name for s in registry.list()}

    with patch("skills.research.arxiv_search._http_get", return_value=arxiv_atom_xml) as mocked:
        papers = registry.call("arxiv_search", query="retrieval-augmented generation",
                               max_results=5)

    assert mocked.called, "应该真的发起了 arXiv 请求"
    return papers


class TestResearchJourney:
    """科研用户典型旅程测试"""

    @pytest.mark.e2e_journey
    def test_arxiv_search_skill_invoked(self, temp_root, search_papers):
        """验证 arxiv_search skill 被正确调用并解析出论文"""
        papers = search_papers

        assert isinstance(papers, list)
        assert len(papers) >= 3, f"Expected at least 3 papers, got {len(papers)}"
        assert len(papers) == 5, "max_results=5 应原样返回 5 条"
        assert all(p["title"] for p in papers), "每条都应有标题"

    @pytest.mark.e2e_journey
    def test_arxiv_returns_valid_ids(self, temp_root, search_papers):
        """验证返回的论文包含有效的 arxiv ID"""
        papers = search_papers
        arxiv_ids = [p["arxiv_id"] for p in papers]

        assert len(arxiv_ids) >= 3, f"Expected at least 3 arxiv IDs, got {len(arxiv_ids)}"

        # 真实 ID 形如 2310.12345v1（带版本后缀）
        for arxiv_id in arxiv_ids[:3]:
            m = re.fullmatch(r"(\d{4})\.(\d{4,5})v\d+", arxiv_id)
            assert m, f"Invalid arxiv ID format: {arxiv_id}"
            year, num = m.groups()
            assert year.isdigit() and len(year) == 4, f"Invalid year in {arxiv_id}"
            assert num.isdigit(), f"Invalid number in {arxiv_id}"

        # 关联字段也应被解析出来（pdf_url 透传 feed 里的 href，arXiv 给的是 http）
        first = papers[0]
        assert first["arxiv_url"] == "https://arxiv.org/abs/2310.12345v1"
        assert first["pdf_url"] == "http://arxiv.org/pdf/2310.12345v1"
        assert "cs.CL" in first["categories"]
        assert "Patrick Lewis" in first["authors"]

    @pytest.mark.e2e_journey
    def test_arxiv_max_results_is_capped(self, temp_root, arxiv_atom_xml):
        """max_results 真的会截断（用户只要 2 条）"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        with patch("skills.research.arxiv_search._http_get", return_value=arxiv_atom_xml):
            papers = registry.call("arxiv_search", query="rag", max_results=2)

        assert len(papers) == 2

    @pytest.mark.e2e_journey
    def test_paper_summary_generation(self, temp_root, search_papers):
        """验证论文摘要生成（非空内容）"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        assert "paper_summarizer" in {s.name for s in registry.list()}

        paper = search_papers[0]
        # 与 summarize_arxiv 内部同样的拼法：title + authors + abstract
        paper_text = f"{paper['title']}\n{paper['authors']}\n\n{paper['abstract']}"

        summary = registry.call("paper_summarizer", text=paper_text)

        assert "error" not in summary, summary.get("error")
        assert summary["title"] == paper["title"]
        assert summary["authors"], "应抽出作者行"
        assert summary["abstract"], "应抽出 abstract 段"
        assert "retrieval-augmented generation" in summary["abstract"].lower()
        assert summary["head_500_chars"], "摘要不应为空"
        assert summary["stats"]["word_count"] > 20, "摘要应足够有内容"
        assert summary["source"] == "raw"

    @pytest.mark.e2e_journey
    def test_paper_summary_empty_text_degrades(self, temp_root):
        """空输入走降级分支，返回 error 而不是抛异常"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        summary = registry.call("paper_summarizer", text="   ")

        assert summary["error"] == "输入文本为空"

    @pytest.mark.e2e_journey
    def test_favorite_collection_update(self, temp_root):
        """验证收藏列表更新"""
        from memory.short_term import ShortTermMemory

        session_id = "test_research_session"
        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 模拟用户收藏论文
        favorite_papers = [
            {"arxiv_id": "2310.12345v1", "title": "RAG Paper 1", "saved_at": "2024-01-01T00:00:00"},
            {"arxiv_id": "2310.67890v2", "title": "RAG Paper 2", "saved_at": "2024-01-01T00:01:00"},
        ]

        memory.set("favorites", favorite_papers)

        # 验证收藏列表已更新
        saved = memory.get("favorites")
        assert saved is not None
        assert len(saved) == 2
        assert saved[0]["arxiv_id"] == "2310.12345v1"

    @pytest.mark.e2e_journey
    def test_research_journey_full_flow(self, temp_root, search_papers):
        """完整科研用户旅程：从搜索到收藏"""
        from skills.registry import SkillRegistry
        from memory.short_term import ShortTermMemory

        session_id = "test_full_research_journey"

        # 1) 启动应用，检查环境
        registry = SkillRegistry.from_dir(SKILLS_DIR)
        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 2) 用户搜索论文（search_papers fixture 已完成真实 dispatch）
        papers = search_papers
        assert len(papers) >= 3, "Search should return at least 3 papers"

        # 3) 存储搜索结果到记忆
        memory.set("last_search", {"query": "retrieval-augmented generation", "results": papers})

        # 4) 用户追问"总结第一篇"
        first_paper = papers[0]
        paper_text = f"{first_paper['title']}\n{first_paper['authors']}\n\n{first_paper['abstract']}"
        summary = registry.call("paper_summarizer", text=paper_text)

        assert "error" not in summary, summary.get("error")
        assert len(summary["abstract"]) > 0

        # 5) 用户收藏论文
        favorites = memory.get("favorites") or []
        favorites.append({
            "arxiv_id": first_paper["arxiv_id"],
            "title": first_paper["title"],
            "saved_at": "2024-01-01T12:00:00"
        })
        memory.set("favorites", favorites)

        # 6) 验证收藏列表
        saved_favorites = memory.get("favorites")
        assert len(saved_favorites) == 1
        assert saved_favorites[0]["arxiv_id"] == first_paper["arxiv_id"]
        assert saved_favorites[0]["title"] == first_paper["title"]

        # 搜索结果也真的落到了会话记忆里
        assert len(memory.get("last_search")["results"]) == 5
