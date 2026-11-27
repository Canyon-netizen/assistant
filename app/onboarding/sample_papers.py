"""app.onboarding.sample_papers — 示例论文（5 篇 arxiv 高引论文）。

供用户首次使用练手，无需自己准备论文也能体验完整价值流。
数据来源：arxiv 高引论文（截至 2024 年）。
"""
from __future__ import annotations

from typing import Any, Dict, List

# 5 篇高引论文（arxiv ID, 标题, 作者, 年份, 摘要关键词）
SAMPLE_PAPERS: List[Dict[str, Any]] = [
    {
        "arxiv_id": "1706.03762",
        "title": "Attention Is All You Need",
        "authors": "Vaswani et al.",
        "year": 2017,
        "abstract_keywords": "transformer, attention, seq2seq, NLP",
        "sample_questions": [
            "Transformer 的核心创新是什么？",
            "注意力机制如何实现并行计算？",
        ],
    },
    {
        "arxiv_id": "1810.04805",
        "title": "BERT: Pre-training of Deep Bidirectional Transformers",
        "authors": "Devlin et al.",
        "year": 2018,
        "abstract_keywords": "BERT, pre-training, language understanding, NLP",
        "sample_questions": [
            "BERT 和 GPT 的主要区别是什么？",
            "BERT 如何实现双向编码？",
        ],
    },
    {
        "arxiv_id": "2005.14165",
        "title": "Language Models are Few-Shot Learners",
        "authors": "Brown et al.",
        "year": 2020,
        "abstract_keywords": "GPT-3, few-shot, in-context learning, scaling",
        "sample_questions": [
            "GPT-3 的 scaling law 是什么？",
            "few-shot 和 zero-shot 的区别？",
        ],
    },
    {
        "arxiv_id": "2203.15556",
        "title": "Hierarchical Text Classification",
        "authors": "Zhang et al.",
        "year": 2022,
        "abstract_keywords": "hierarchical classification, taxonomy, NLP",
        "sample_questions": [
            "层次分类和 flat 分类的差异？",
            "如何处理大类目下的子类别？",
        ],
    },
    {
        "arxiv_id": "2303.08774",
        "title": "GPT-4 Technical Report",
        "authors": "OpenAI",
        "year": 2023,
        "abstract_keywords": "GPT-4, multimodal, LLM, reasoning",
        "sample_questions": [
            "GPT-4 的多模态能力如何实现？",
            "GPT-4 在推理方面有哪些提升？",
        ],
    },
]


def get_sample_papers() -> List[Dict[str, Any]]:
    """获取示例论文列表。"""
    return list(SAMPLE_PAPERS)


def get_sample_paper_by_id(arxiv_id: str) -> Dict[str, Any] | None:
    """根据 arxiv ID 获取单篇论文。"""
    for paper in SAMPLE_PAPERS:
        if paper.get("arxiv_id") == arxiv_id:
            return paper
    return None


def get_all_sample_questions() -> List[str]:
    """获取所有示例问题（用于首问推荐）。"""
    questions: List[str] = []
    for paper in SAMPLE_PAPERS:
        questions.extend(paper.get("sample_questions", []))
    return questions


def format_sample_for_import() -> str:
    """格式化示例论文为可导入的文本（展示用）。"""
    lines = ["📚 示例论文（可直接导入体验）:\n"]
    for i, paper in enumerate(SAMPLE_PAPERS, 1):
        lines.append(
            f"{i}. [{paper['arxiv_id']}] {paper['title']} ({paper['year']})"
        )
        lines.append(f"   作者: {paper['authors']}")
        lines.append(f"   关键词: {paper['abstract_keywords']}")
    return "\n".join(lines)
