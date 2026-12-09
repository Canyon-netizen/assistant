"""Embedding 模型选型实测（G-004）。

用法：
    python3 scripts/probes/bench_embedding.py --models bge-m3 nomic-embed-text qwen3-embedding:4b
前提：ollama 已启动且模型已拉取（ollama pull bge-m3 等）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# 内置测试集（30 组：zh→en / en→en / zh→zh）
CASES = [
    # zh→en（中文查询找英文摘要）
    {"query": "注意力机制的计算复杂度", "docs": ["Attention is all you need. Self-attention computes pairwise interactions in O(n^2 d).", "We present a new optimizer for sparse gradients.", "Image classification with convolutional networks."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "混合专家模型的负载均衡", "docs": ["A survey on mixup data augmentation.", "Load balancing loss for mixture-of-experts routing.", "Contrastive learning for image retrieval."], "answer_idx": 1, "lang": "zh-en"},
    {"query": "低秩适配微调大模型", "docs": ["LoRA: Low-Rank Adaptation of Large Language Models.", "Full fine-tuning of vision transformers.", "A study of dropout regularization."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "扩散模型的去噪训练目标", "docs": ["Denoising diffusion probabilistic models learn to predict added noise.", "A GAN for face generation.", "Reinforcement learning with sparse rewards."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "大模型上下文窗口扩展", "docs": ["Scaling laws for language models.", "Extending context length with rotary position interpolation.", "Prompt tuning for few-shot classification."], "answer_idx": 1, "lang": "zh-en"},
    {"query": "知识蒸馏的温度参数", "docs": ["Distilling knowledge via soft labels scaled by temperature.", "Pruning weights by magnitude.", "Quantization aware training."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "图神经网络的过平滑问题", "docs": ["Over-smoothing in deep graph neural networks.", "A benchmark for image segmentation.", "Speech recognition with transformers."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "强化学习的人类反馈对齐", "docs": ["RLHF fine-tunes models with human preference data.", "Classical Q-learning convergence.", "Monte Carlo tree search for Go."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "检索增强生成的分块策略", "docs": ["Chunking strategies for retrieval-augmented generation.", "Adversarial examples in NLP.", "Federated learning privacy."], "answer_idx": 0, "lang": "zh-en"},
    {"query": "大模型的量化压缩", "docs": ["Post-training quantization with GPTQ and AWQ.", "Data augmentation for low-resource translation.", "Curriculum learning schedules."], "answer_idx": 0, "lang": "zh-en"},
    # en→en
    {"query": "gradient checkpointing memory", "docs": ["Gradient checkpointing trades compute for memory by recomputation.", "Batch normalization statistics.", "Dropout as regularization."], "answer_idx": 0, "lang": "en-en"},
    {"query": "speculative decoding speedup", "docs": ["Speculative decoding accelerates generation with a draft model.", "Knowledge graph embeddings.", "Named entity recognition."], "answer_idx": 0, "lang": "en-en"},
    {"query": "vision transformer patch embedding", "docs": ["ViT splits images into patches and embeds them linearly.", "Recurrent networks for sequences.", "Clustering with k-means."], "answer_idx": 0, "lang": "en-en"},
    {"query": "contrastive learning temperature", "docs": ["Temperature controls hardness in InfoNCE contrastive loss.", "Sparse coding for vision.", "Bayesian optimization basics."], "answer_idx": 0, "lang": "en-en"},
    {"query": "sparse mixture of experts routing", "docs": ["Top-k gating routes tokens to expert subnetworks.", "Dense residual connections.", "Layer-wise learning rates."], "answer_idx": 0, "lang": "en-en"},
    {"query": "positional encoding extrapolation", "docs": ["RoPE interpolation enables length extrapolation.", "Weight decay schedules.", "Label smoothing effects."], "answer_idx": 0, "lang": "en-en"},
    {"query": "flash attention io efficiency", "docs": ["FlashAttention reduces HBM reads with tiling.", "Gradient clipping norms.", "Mixed precision training."], "answer_idx": 0, "lang": "en-en"},
    {"query": "instruction tuning dataset", "docs": ["FLAN instruction tuning improves zero-shot generalization.", "Convolutional kernels design.", "Graph partitioning algorithms."], "answer_idx": 0, "lang": "en-en"},
    {"query": "chain of thought prompting", "docs": ["Chain-of-thought prompting elicits multi-step reasoning.", "Random search hyperparameters.", "Dimensionality reduction."], "answer_idx": 0, "lang": "en-en"},
    {"query": "retrieval augmented generation evaluation", "docs": ["RAG evaluation with faithfulness and relevance metrics.", "Texture synthesis methods.", "Time series forecasting."], "answer_idx": 0, "lang": "en-en"},
    # zh→zh
    {"query": "论文复现的常见坑", "docs": ["复现论文时需要核对随机种子与数据划分。", "中文分词工具对比。", "如何写好开题报告。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "实验对比表格怎么做", "docs": ["实验对比表应列出 baseline、指标与显著性检验。", "参考文献格式规范。", "投稿信模板。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "审稿意见怎么回复", "docs": ["逐条回复审稿意见并标注修改位置。", "如何选择期刊分区。", "论文查重注意事项。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "latex 编译报错排查", "docs": ["LaTeX 编译先看 .log 文件中的第一个错误。", "bibtex 文献引用格式。", "图表标题书写规范。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "arxiv 论文订阅", "docs": ["用 arxiv 每日推送跟踪领域最新论文。", "会议截稿日期管理。", "学术会议注册流程。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "小样本学习", "docs": ["小样本学习用少量标注样本适应新任务。", "数据清洗流程。", "模型部署方案。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "消融实验怎么设计", "docs": ["消融实验逐个移除组件验证贡献。", "论文摘要写作。", "引用格式转换。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "预训练模型下载", "docs": ["从 HuggingFace 或 ModelScope 下载预训练权重。", "GPU 云服务器选择。", "数据集标注规范。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "投稿期刊选择", "docs": ["按研究方向与影响因子筛选目标期刊。", "论文排版要求。", "答辩 PPT 制作。"], "answer_idx": 0, "lang": "zh-zh"},
    {"query": "研究方向怎么确定", "docs": ["从导师课题与领域趋势交叉处确定方向。", "文献管理软件对比。", "学术英语写作。"], "answer_idx": 0, "lang": "zh-zh"},
]


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb + 1e-9)


def embed(model: str, text: str):
    import json as _json
    import urllib.request
    req = urllib.request.Request(
        "http://localhost:11434/api/embeddings",
        data=_json.dumps({"model": model, "prompt": text}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return _json.loads(resp.read())["embedding"]


def bench(model: str):
    hits, by_lang, total = 0, {}, 0
    t0 = time.time()
    for case in CASES:
        q = embed(model, case["query"])
        docs = [embed(model, d) for d in case["docs"]]
        best = max(range(len(docs)), key=lambda i: cosine(q, docs[i]))
        ok = best == case["answer_idx"]
        hits += ok
        total += 1
        lang = case["lang"]
        by_lang.setdefault(lang, [0, 0])
        by_lang[lang][0] += ok
        by_lang[lang][1] += 1
    elapsed = time.time() - t0
    print("\n%s: recall@1 = %.1f%% · %.0fms/query" % (model, hits / total * 100, elapsed / total * 1000))
    for lang, (h, n) in sorted(by_lang.items()):
        print("  %s: %.0f%% (%d/%d)" % (lang, h / n * 100, h, n))
    return {"model": model, "recall_at_1": hits / total, "ms_per_query": elapsed / total * 1000}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+",
                    default=["bge-m3", "nomic-embed-text", "qwen3-embedding:4b"])
    args = ap.parse_args()
    results = []
    for m in args.models:
        try:
            results.append(bench(m))
        except Exception as e:
            print("✗ %s: %s（是否 ollama pull %s？）" % (m, e, m))
    print("\n| 模型 | recall@1 | ms/query |")
    print("|------|---------|----------|")
    for r in results:
        print("| %s | %.1f%% | %.0f |" % (r["model"], r["recall_at_1"] * 100, r["ms_per_query"]))


if __name__ == "__main__":
    main()
