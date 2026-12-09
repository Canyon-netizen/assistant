#!/usr/bin/env python3
"""按受控词表给论文打标签（task / ptype / method）。

**词表从哪来（两层，都不是猜的）**
1. `DOMAIN_TERMS`（46 个标签）：LLM 对**120 篇真实标题**的归纳
   （源 `.runtime/_llm_dims.json`）⇒ 覆盖 ICML/ACL/CVPR 的实际构成。
2. `STEERING_TERMS`：用户 Zotero 里 11 篇 PDF 的阅读主线
   （LLM 激活向量控制，6/11 篇）。LLM 从随机抽样里**必然漏掉**它
   —— 全库仅 6 篇相关，抽样命中率约 5% —— 所以必须显式加。

**为什么用受控词表而不是自由文本**：库里已有的 `method` 字段是**已失败的方案**
—— 786 个"标签"实为每篇一段摘要（其中一部分退化成了 `。` 或
「方法与实现细节请参考摘要与正文。」这类无信息占位）。
⇒ 落 `meta_json.categories` 的受控数组，复用后端 `CATS_DIMS`
（`app/backend/library.py`）已有的筛选维度，前端不用改。

**短词必须加词边界**（实测）：裸 `ner` 会命中 Li**gener**ative /
**ge**ne**r**ative / **dis**ca**r**minative —— 400 篇标题误命中 57 篇，
而真 NER 论文不足 5 篇。**假阳性比无命中危险**：无命中只是没标签，
假阳性会让筛选器返回错的论文，而用户看不出它是错的。

用法：
    .venv/bin/python -B -m scripts.papers.tag_papers --dry-run -n 30
    .venv/bin/python -B -m scripts.papers.tag_papers --apply -n 30     # 小批落库
    .venv/bin/python -B -m scripts.papers.tag_papers --apply           # 全量
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DB_PATH = "memory_store/papers.db"

#: 用户主线：LLM 激活向量控制（Zotero 11 篇里 6 篇）
STEERING_TERMS: Dict[str, List[str]] = {
    "activation_steering": [
        r"activation\ steering", r"steering\ vector", r"steering\ token",
        r"behavioral\ steering", r"representation\ steering",
        r"concept\ steering", r"\bllm\ steering\b", r"\bsteerable\b",
        r"\bsteerability\b", r"behaviou?r\ control",
        r"activation\ (vector|space)\ manipulation", r"refusal\ direction",
        # ⚠ 以下三条是实测补的：Zotero 里《Towards Understanding Steering
        # Strength》标题+摘要都只用 "steering of intermediate latent
        # representations" —— 既不叫 activation steering 也不叫 steering vector，
        # 于是 12 条关键词一条都没命中。同一件事论文有十几种说法，
        # 只列专有术语必然漏。⇒ 补「steering 的通用动词用法」。
        # ⚠ 只靠裸 `\bsteer\b` **实测 37% 假阳性**（摘要级审计 30 篇里 11 篇
        #   语境可疑：「steer the alignment process」「text prompts steer the
        #   completion」是泛用义）。⇒ 拆成两条独立规则：
        #     a) steering **紧邻** LLM 家族词（固定搭配，精确）
        #     b) steering 与 LLM 家族词**同现**（共现，要求在 300 字内）
        #   a 覆盖绝大多数真论文；b 兜住 a 抓不到的措辞。
        #   两条都不命中的那类（只说 "steering" 且全文不提 LLM）——
        #   漏标比错标安全，不硬凑。
        r"\b(?:llms?|language models?|activations?|latents?|"
        r"representations?|model weights?)\s+(?:conceptual\s+|"
        r"target\s+|behavioral\s+)?steer(?:ing|ed|s)?\b",
        r"steer(?:ing|ed|s)?\s+(?:vectors?|tokens?|llms?|"
        r"language models?|activations?|latents?|representations?)\b",
        r"\bsteerable\b", r"\bsteerability\b",
        # 同句共现：steering 与 LLM 家族词出现在**同一句**（句号/换行分隔）。
        # 覆盖「问句结构」（…Activations: Is Steering the Next Frontier）与
        # 「Steering Sparse Autoencoder Latents」这类修饰词在后的写法。
        # 仍要求共现 ⇒ 不引入上面那批泛用义假阳性。
        r"(?:\bllms?\b|\blanguage models?\b|\bactivations?\b|"
        r"\blatents?\b|\brepresentations?\b|\bmodel weights?\b|"
        r"\bembeddings?\b|\bhidden states?\b)"
        r"[^.\n]{0,160}\bsteer(?:ing|ed|s)?\b"
        r"|\bsteer(?:ing|ed|s)?\b[^.\n]{0,160}"
        r"(?:\bllms?\b|\blanguage models?\b|\bactivations?\b|"
        r"\blatents?\b|\brepresentations?\b|\bmodel weights?\b|"
        r"\bembeddings?\b|\bhidden states?\b)",
    ],
    "value_alignment": [
        r"value[- ]based\ alignment", r"\bpluralistic\b",
        r"value\ alignment", r"preference\ (alignment|steering)",
    ],
}

# ── 领域维度（46 个标签，LLM 对 120 篇真实标题归纳的 11 组；steering 主线另加）──
# 来源 .runtime/_llm_dims.json；短词已加 \b 边界（裸 `ner` 会命中 generative）。
DOMAIN_TERMS: Dict[str, List[str]] = {
    "3d_scene_understanding": [
        r"\b3d\ scene\b",
        r"\bscene\ understanding\b",
        r"\b3d\ perception\b",
        r"\bmesh\b",
        r"\b3d\ generation\b",
    ],
    "ai_safety": [
        r"\bsafety\b",
        r"\bsafe\b",
        r"\bjailbreak\b",
        r"\bred\ teaming\b",
        r"\bharmful\b",
    ],
    "audio_processing": [
        r"\baudio\b",
        r"\bsound\b",
        r"\bacoustic\b",
        r"\bmusic\b",
        r"\baudio\ classification\b",
    ],
    "audio_visual": [
        r"\baudio\-visual\b",
        r"\baudio\ visual\b",
        r"\bspeech\-vision\b",
        r"\bvideo\ understanding\b",
        r"\baudio\b",
    ],
    "diffusion_models": [
        r"\bdiffusion\b",
        r"\bdenoising\b",
        r"\bddpm\b",
        r"\bscore\-based\b",
        r"\bnoise\ schedule\b",
    ],
    "efficient_inference": [
        r"\befficient\ inference\b",
        r"\bfast\ inference\b",
        r"\blatency\b",
        r"\bthroughput\b",
        r"\bserving\b",
    ],
    "fairness_bias": [
        r"\bfairness\b",
        r"\bbias\b",
        r"\bdemographic\ parity\b",
        r"\bequity\b",
        r"\bdisparity\b",
    ],
    "flow_models": [
        r"\bnormalizing\ flow\b",
        r"\bflow\ matching\b",
        r"\bflow\-based\b",
        r"\brectified\ flow\b",
        r"\bcontinuous\ normalizing\b",
    ],
    "gaussian_splatting": [
        r"\bgaussian\ splatting\b",
        r"\b3dgs\b",
        r"\bpoint\-based\ rendering\b",
        r"\bgaussian\b",
        r"\bsplatting\b",
    ],
    "graph_generation": [
        r"\bgraph\ generation\b",
        r"\bmolecule\ generation\b",
        r"\bmolecular\b",
        r"\bdrug\ design\b",
        r"\bgraph\ synthesis\b",
    ],
    "graph_neural_networks": [
        r"\bgraph\ neural\ network\b",
        r"\bgnn\b",
        r"\bgraph\ convolutional\b",
        r"\bmessage\ passing\b",
        r"\bgraph\ learning\b",
    ],
    "hallucination_factuality": [
        r"\bhallucination\b",
        r"\bfactuality\b",
        r"\bfaithfulness\b",
        r"\bfactual\b",
        r"\bgroundedness\b",
    ],
    "image_generation": [
        r"\btext\-to\-image\b",
        r"\bimage\ generation\b",
        r"\bimage\ synthesis\b",
        r"\bt2i\b",
        r"\bimage\ creation\b",
    ],
    "image_recognition": [
        r"\bclassification\b",
        r"\bimage\ recognition\b",
        r"\bimage\ classification\b",
        r"\bfine\-grained\b",
        r"\brecognition\b",
    ],
    "image_text_matching": [
        r"\bimage\-text\b",
        r"\btext\-image\b",
        r"\bimage\ captioning\b",
        r"\bcaption\ generation\b",
        r"\bvisual\ grounding\b",
    ],
    "instruction_tuning": [
        r"\binstruction\ tuning\b",
        r"\binstruction\ following\b",
        r"\bsft\b",
        r"\bsupervised\ fine\-tuning\b",
        r"\binstruction\b",
    ],
    "interpretability": [
        r"\binterpretability\b",
        r"\bexplainability\b",
        r"\bexplanation\b",
        r"\bmechanistic\b",
        r"\bcircuit\b",
    ],
    "llm_alignment": [
        r"\balignment\b",
        r"\brlhf\b",
        r"\bdpo\b",
        r"\bpreference\ optimization\b",
        r"\bhuman\ preference\b",
        r"\balignment\b",
    ],
    "llm_evaluation": [
        r"\bbenchmark\b",
        r"\bevaluation\b",
        r"\bmmlu\b",
        r"\bleaderboard\b",
        r"\bevaluation\ suite\b",
    ],
    "llm_foundation": [
        r"\blarge\ language\ model\b",
        r"\bllm\b",
        r"\blanguage\ model\b",
        r"\bpretrained\b",
        r"\bfoundation\ model\b",
        r"\btransformer\b",
    ],
    "llm_reasoning": [
        r"\breasoning\b",
        r"chain.of.thought",
        r"\bcot\b",
        r"\blogical\ reasoning\b",
        r"\bmath\ reasoning\b",
        r"\binference\-time\b",
    ],
    "machine_translation": [
        r"\bmachine\ translation\b",
        r"\bmultilingual\ translation\b",
        r"\bnmt\b",
        r"\bneural\ machine\ translation\b",
    ],
    "model_compression": [
        r"\bcompression\b",
        r"\bpruning\b",
        r"\bdistillation\b",
        r"\bknowledge\ distillation\b",
        r"\bmodel\ compression\b",
    ],
    "multimodal_fusion": [
        r"\bmultimodal\b",
        r"\bmulti\-modal\b",
        r"\bcross\-modal\b",
        r"\bmodality\ fusion\b",
        r"\bmultimodal\ learning\b",
    ],
    "named_entity_recognition": [
        r"\bnamed\ entity\b",
        r"\bner\b",
        r"\bentity\ recognition\b",
        r"\bslot\ filling\b",
        r"\binformation\ extraction\b",
    ],
    "nerf_3d": [
        r"\bnerf\b",
        r"\bneural\ radiance\ field\b",
        r"\b3d\ reconstruction\b",
        r"\bnovel\ view\b",
        r"\bradiance\ field\b",
    ],
    "object_detection": [
        r"\bobject\ detection\b",
        r"\bdetector\b",
        r"\bbounding\ box\b",
        r"\bdetection\b",
        r"\byolo\b",
    ],
    "offline_rl": [
        r"\boffline\ reinforcement\ learning\b",
        r"\boffline\ rl\b",
        r"\bbatch\ rl\b",
        r"\boffline\ policy\b",
    ],
    "parameter_efficient": [
        r"\blora\b",
        r"\badapter\b",
        r"\bparameter\-efficient\b",
        r"\bpeft\b",
        r"\blow\-rank\b",
    ],
    "parsing": [
        r"\bparsing\b",
        r"\bdependency\ parsing\b",
        r"\bconstituency\b",
        r"\bsyntactic\b",
        r"\btree\b",
    ],
    "point_cloud": [
        r"\bpoint\ cloud\b",
        r"\blidar\b",
        r"\b3d\ point\b",
        r"\bpoint\-based\b",
        r"\bpointnet\b",
    ],
    "pose_estimation": [
        r"\bpose\ estimation\b",
        r"\bhuman\ pose\b",
        r"\bskeleton\b",
        r"\bkeypoint\b",
        r"\baction\ recognition\b",
    ],
    "privacy_security": [
        r"\bprivacy\b",
        r"\bdifferential\ privacy\b",
        r"\bfederated\b",
        r"\bsecure\b",
        r"\bmembership\ inference\b",
    ],
    "quantization": [
        r"\bquantization\b",
        r"\bquantized\b",
        r"\blow\-bit\b",
        r"\bint8\b",
        r"\blow\-precision\b",
    ],
    "question_answering": [
        r"\bquestion\ answering\b",
        r"\breading\ comprehension\b",
        r"\bqa\b",
        r"\bopen\-domain\ qa\b",
    ],
    "recommendation_systems": [
        r"\brecommendation\ system",
        r"\bcollaborative\ filtering\b",
        r"\brecommender\b",
        r"\branking\ model",
        r"\buser\-item\b",
    ],
    "rl_agents": [
        r"\bagent\b",
        r"\bembodied\ agent\b",
        r"\bdecision\ making\b",
        r"\bnavigation\b",
        r"\btool\ use\b",
    ],
    "rl_algorithms": [
        r"\breinforcement\ learning\b",
        r"\bq\-learning\b",
        r"\bpolicy\ gradient\b",
        r"\bactor\-critic\b",
        r"\brl\ algorithm\b",
    ],
    "rlhf_finetuning": [
        r"\brlhf\b",
        r"\breward\ model\b",
        r"\breward\ learning\b",
        r"\bpreference\ learning\b",
        r"\bhuman\ feedback\b",
    ],
    "semantic_segmentation": [
        r"\bsegmentation\b",
        r"\bsemantic\ segmentation\b",
        r"\binstance\ segmentation\b",
        r"\bpanoptic\b",
        r"\bmask\b",
    ],
    "speaker_diarization": [
        r"\bspeaker\b",
        r"\bdiarization\b",
        r"\bspeaker\ recognition\b",
        r"\bvoice\b",
        r"\bspeaker\ embedding\b",
    ],
    "speech_recognition": [
        r"\bspeech\ recognition\b",
        r"\basr\b",
        r"\bautomatic\ speech\b",
        r"\btranscription\b",
        r"\bwhisper\b",
    ],
    "summarization": [
        r"\bsummarization\b",
        r"\babstractive\b",
        r"\bextractive\b",
        r"\bsummary\b",
        r"\blong\ document\b",
    ],
    "text_to_speech": [
        r"\btext\-to\-speech\b",
        r"\btts\b",
        r"\bspeech\ synthesis\b",
        r"\bvoice\ cloning\b",
        r"\bspeaker\b",
    ],
    "video_generation": [
        r"\bvideo\ generation\b",
        r"\bvideo\ synthesis\b",
        r"\bvideo\ diffusion\b",
        r"\btext\-to\-video\b",
        r"\bt2v\b",
    ],
    "vision_language_model": [
        r"\bvision\-language\b",
        r"\bvlm\b",
        r"\bvision\ language\b",
        r"\bvisual\ question\b",
        r"\bvisual\ reasoning\b",
    ],
}
#: 论文形态（不是主题，是「这是什么类型的论文」）
PTYPE_TERMS: Dict[str, List[str]] = {
    "survey": [r"\bsurvey\b", r"\boverview\b", r"we review", r"systematic review"],
    "benchmark_eval": [
        r"\bbenchmark\b", r"\bevaluat", r"leaderboard", r"assessment",
        r"measuring", r"\btest suite\b",
    ],
    "method": [r"we (?:propose|introduce|present|develop)",
               r"our (?:method|approach|framework)"],
    "empirical_study": [r"empirical", r"case stud", r"analysis of", r"we study"],
    "position": [r"position paper", r"we argue", r"perspective"],
}

#: 方法族
METHOD_FAMILIES: Dict[str, List[str]] = {
    "contrastive_learning": [
        r"contrastive",
        r"self\-supervised[\s\-]+contrastive",
        r"infonce",
        r"\bsimclr\b",   # ⚠ 2026-10-14 加边界（同 lora 那条，裸词会撞词内部）
        r"positive\-negative[\s\-]+pairs",
        r"representation[\s\-]+alignment",
        r"similarity[\s\-]+learning",
        r"contrastive[\s\-]+objective",
    ],
    "curriculum_learning": [
        r"curriculum[\s\-]+learning",
        r"easy\-to\-hard",
        r"training[\s\-]+schedule",
        r"progressive[\s\-]+training",
        r"self\-paced",
        r"data[\s\-]+ordering",
        r"difficulty\-based",
        r"curriculum[\s\-]+sampling",
    ],
    "diffusion_models": [
        r"diffusion",
        r"denoising",
        r"score\-based",
        r"\bddpm\b",     # ⚠ 同上
        r"latent[\s\-]+diffusion",
        r"noise[\s\-]+scheduling",
        r"diffusion[\s\-]+transformer",
        r"generative[\s\-]+diffusion",
    ],
    "graph_neural_networks": [
        r"graph[\s\-]+neural[\s\-]+network",
        r"\bgnn\b",
        r"message[\s\-]+passing",
        r"graph[\s\-]+convolution",
        r"graph[\s\-]+attention",
        r"graph[\s\-]+transformer",
        r"heterogeneous[\s\-]+graph",
        r"node[\s\-]+embedding",
    ],
    "llm_inference_optimization": [
        r"inference[\s\-]+acceleration",
        r"speculative[\s\-]+decoding",
        r"\bkv\b[\s\-]+cache",
        r"batching",
        r"\bllm\b[\s\-]+serving",
        r"throughput",
        r"latency[\s\-]+optimization",
        r"decode[\s\-]+optimization",
    ],
    "lora_peft": [
        # ⚠⚠⚠ 2026-10-14 实测修：这四条原来是**裸词**，缺词边界 ⇒
        #  `lora` 撞 `exp**lora**tion`（样本 300 篇 / 16516 块：
        #  697 命中里 **477 是假阳性 = 68.4%**，其中 exploration 659 次、
        #  ploration 23、flora 3）⇒ 一篇纯 RL 论文被打成 `lora_peft`。
        # ⚠ 而 `lora_peft` 是 `total` 的输入之一，也进界面筛选器
        # ⇒ 用户看到一个错的筛选结果，且**看不出它是错的**。
        # ⚠⚠ **同一个坑第二次没修干净**：本文件开头明写「短词必须加词
        #   边界（实测）：裸 ner 会命中 Li**gener**ative …400 篇误命中 57 篇」，
        #   ⚠ 但那次**只修了 ner**，`lora`/`ddpm`/`simclr`/`rlhf` 原样留着。
        #   ⇒「我知道要加词边界」不等于「我加了词边界」。
        # ⚠ 大小写：LoRA / LoRAs / LoRA-based 都要能打到 ⇒ 用 `\b` 前后包，
        #   不加 `(?i)`（编译时已 `re.I`）。
        r"\blora\b",
        r"\bpeft\b",
        r"\bqlora\b",
        r"parameter\-efficient",
        r"low\-rank[\s\-]+adaptation",
        r"adapter",
        r"prefix[\s\-]+tuning",
        r"fine\-tuning[\s\-]+efficient",
    ],
    "mixture_of_experts": [
        r"mixture[\s\-]+\bof\b[\s\-]+experts",
        r"\bmoe\b",
        r"sparse[\s\-]+expert",
        r"expert[\s\-]+routing",
        r"gating[\s\-]+network",
        r"conditional[\s\-]+computation",
        r"sparse[\s\-]+activation",
        r"expert[\s\-]+parallelism",
    ],
    "prompt_tuning": [
        r"prompt[\s\-]+tuning",
        r"soft[\s\-]+prompt",
        r"prompt[\s\-]+engineering",
        r"instruction[\s\-]+tuning",
        r"in\-context[\s\-]+learning",
        r"prompt\-based",
        r"prefix[\s\-]+prompt",
        r"discrete[\s\-]+prompt",
    ],
    "pruning_distillation": [
        r"pruning",
        r"knowledge[\s\-]+distillation",
        r"model[\s\-]+compression",
        r"teacher\-student",
        r"sparsification",
        r"quantization\-aware",
        r"structured[\s\-]+pruning",
        r"distilled[\s\-]+model",
    ],
    "quantization": [
        r"quantization",
        r"low\-bit",
        r"int8",
        r"int4",
        r"post\-training[\s\-]+quantization",
        r"weight[\s\-]+quantization",
        r"activation[\s\-]+quantization",
        r"binary[\s\-]+neural",
    ],
    "reinforcement_learning": [
        r"reinforcement[\s\-]+learning",
        r"policy[\s\-]+gradient",
        r"q\-learning",
        r"reward[\s\-]+modeling",
        r"\brlhf\b",     # ⚠ 同上
        r"\bppo\b",
        r"actor\-critic",
        r"markov[\s\-]+decision[\s\-]+process",
    ],
    "retrieval_augmented": [
        r"retrieval\-augmented",
        r"\brag\b",
        r"retrieval[\s\-]+augmented[\s\-]+generation",
        r"dense[\s\-]+retrieval",
        r"knowledge[\s\-]+grounding",
        r"external[\s\-]+memory",
        r"retrieval\-based",
        r"document[\s\-]+retrieval",
    ],
    "self_training": [
        r"self\-training",
        r"pseudo\-label",
        r"self\-distillation",
        r"iterative[\s\-]+training",
        r"self\-generated",
        r"\bbootstrap\b",
        r"noisy[\s\-]+student",
        r"self\-supervised",
    ],
    "token_compression": [
        r"token[\s\-]+pruning",
        r"token[\s\-]+merging",
        r"token[\s\-]+reduction",
        r"context[\s\-]+compression",
        r"\bkv\b[\s\-]+cache[\s\-]+compression",
        r"long[\s\-]+context",
        r"efficient[\s\-]+attention",
        r"sequence[\s\-]+shortening",
    ],
}



def _compile(d: Dict[str, List[str]]):
    return {k: [re.compile(p, re.I) for p in v] for k, v in d.items()}


#: CJK 汉字 + 日文假名 + 韩文 + 全角标点。匹配前换成空格（见 `extract` 的说明）。
#: ⚠ 不含普通 ASCII 标点与空白 —— 那部分一个字都不动，
#: 保证「替换正文」对英文语料的匹配结果**逐位不变**。
_CJK_BOUNDARY_RE = re.compile(
    "[　-〿぀-ゟ゠-ヿ㐀-䶿"
    "一-鿿\uf900-\ufaff＀-￯]")


_DOMAIN = _compile(DOMAIN_TERMS)
_STEER = _compile(STEERING_TERMS)
_P = _compile(PTYPE_TERMS)
_M = _compile(METHOD_FAMILIES)


def extract(title: str, abstract: str) -> Dict[str, List[str]]:
    """从标题+摘要抽受控标签，输出三维。

    为什么不用 LLM 抽取：dry-run 的目的是**先确认词表够不够用**。
    词表抽不出的部分才是 LLM 该干的 ⇒ 顺序反了会把「词表覆盖不足」
    误判成「模型能力不足」。

    **为什么分维度而不是一个扁平 task**（实测触发的）：
    `GaussTrace: Provenance Analysis of 3D Gaussian Splatting Models with
    Evidence-based LLM Reasoning` —— 它同时是「3D 领域」和「LLM 方法」。
    塞进一个扁平数组就只能二选一，选错的那个是**静默的错误答案**。
    ⇒ domain（领域）/ method（方法）/ ptype（形态）三轴正交。

    ⚠⚠ **匹配前必须把 CJK 换成空格**，否则 `\b` 在中文紧邻处失效：

    `\\b` 之所以能挡住「裸 `ner` 命中 generative」，靠的是 Python 的
    `\\w` 把英文字母和数字算作单词字符。⚠ **但 `\\w` 在 Unicode 下把中文也算进去**
    ⇒ 「转为即插即用的**LoRA**适配器」里 `的` 与 `L` 之间**没有词边界**
    ⇒ `\\blora\\b` 拒绝命中，**真命中被误杀**（实测库里 763 篇摘要以中文为主）。

    ⚗ 而「中文紧邻」**不是**「在英文单词内部」⇒ 现行为**违反本文件自己写明的意图**。
    ⚗⇒ 修法是把正文里的 CJK 换成空格再匹配：
    **ASCII 侧行为逐位不变**（`\\b` 的语义一个字都没动），
    而中文紧邻自然成了边界。
    ⛔ **不用改那 382 条正则** —— 逐条替换 `\\b` 的做法在
    `\\bkv\\b[\\s\\-]+cache`、`mixture[\\s\\-]+\\bof\\b` 这类中段边界上会错判方向。
    """
    # CJK 及其标点、全角字符。换成空格而不是删掉：删掉会把两侧粘成一个词。
    text = _CJK_BOUNDARY_RE.sub(
        " ", "%s\n%s" % (title or "", (abstract or "")[:2000]))

    def pick(tables, cap):
        out = []
        for tbl in tables:                       # 保持定义顺序 = 优先级
            for key in tbl:
                if key not in out and any(p.search(text) for p in tbl[key]):
                    out.append(key)
        return out[:cap]

    return {"domain": pick((_DOMAIN,), 3),
            "method": pick((_STEER, _M), 4),
            "ptype": pick((_P,), 2)}


#: 抽取轴名 → `categories` 里的键名。后端只认 venue/ptype/task/method 四维
#: （`app/backend/library.py` 的 `CATS_DIMS` + `CAT_PARAM_TO_KEY`）。
DIM_TO_CATS_KEY = {"domain": "task", "method": "method", "ptype": "type"}


def merge_categories(meta: Dict, tags: Dict[str, List[str]]) -> List[str]:
    """把标签并进 `meta_json.categories` 的**嵌套结构**，返回新增的键。

    ⚠⚠ 必须走 `categories`，不能 `meta.update(tags)`：
      - 后端筛选读的是 `$.categories.{task,method,type,venue}`
        （`library.py` 的 `CAT_PARAM_TO_KEY`，JSON1 路径 `$.categories.%s`）
      - 而**顶层** `meta["method"]` 存的是**中文摘要段落**（DPR 遗留）
      ⇒ 直接写顶层 `method` 会**覆盖那段正文**，且筛选项仍然读不到。

    ⚠ 合并而非覆盖：原来 786 篇 DPR 论文已有 `categories`（含人工/规则产出的
      `task`/`type` 值），覆盖掉就丢了。⇒ 已有值保留，新值去重追加。

    ⚠⚠⚠ 2026-10-14 修（**数据销毁**）：原来这段是
        `cats = meta.get("categories")` + `if not isinstance(cats, dict): cats = {}`
      —— ⚗⚗ **`categories` 有两种形状**（真库实测 18758 篇）：
        · dict `{task,method,type,venue}` = 18107 行（tagger 自己的产出）
        · **list `['cs.LG','cs.RO']` = 651 行（arXiv API 的原始分类）**
      ⇒ 那个 `if` 会把那 **651 行的出版方分类整个丢掉**，而且
        **不报错、不打印、少一条标签都看不出来**。
      ⇒ 改成：list 形状**搬进 `cats["arxiv"]`** 再合并。
        ⚠ 键名 `arxiv` 不在 `CATEGORY_KEYS`/`CATS_DIMS` 里
          ⇒ 后端的分面统计与 `_categories_of` 都不碰它（不会污染筛选项），
          但**数据活下来了**。
      ⚠⚠ 而**可见性（界面上显示 cs.CL 标签片）要改
        `app/backend/library.py::_categories_of`** ——
        ⚗ **本轮没做**：那个文件在同事的未提交改动里，不碰。
        ⇒ 现在它们只是「保住了但看不见」。
    """
    cats = meta.get("categories")
    if isinstance(cats, list):
        # ⚠ arXiv API 抓进来的出版方分类，**绝不能丢**
        cats = {"arxiv": [str(c).strip() for c in cats if str(c).strip()]}
    elif not isinstance(cats, dict):
        cats = {}
    added: List[str] = []
    unknown: List[str] = []
    for dim, vals in tags.items():
        # 抽取用的维度名 → `categories` 里的键名。
        # 后端只认 venue/ptype/task/method 四维（`library.py: CATS_DIMS` +
        # CAT_PARAM_TO_KEY），`domain` 是抽取名，落库必须叫 `task`。
        # ⚠ 未知维度**跳过并如实回报**，不抛 KeyError：脚本被改维度名时
        #   整批回滚还是继续写？继续写（部分落库）更糟，而抛异常会让
        #   「我改了 extract() 的维度名」变成一次全库失败。
        key = DIM_TO_CATS_KEY.get(dim)
        if key is None:
            unknown.append(dim)
            continue
        cur = cats.get(key)
        cur = list(cur) if isinstance(cur, list) else []
        for v in vals:
            if v not in cur:
                cur.append(v)
                added.append("%s:%s" % (key, v))
        cats[key] = cur
    meta["categories"] = cats
    if unknown:
        # 如实回报，不静默丢弃：漏写一个轴 = 那一维筛选永远为空，
        # 而界面上看不出「筛选器坏了」与「真的没有这类论文」的区别。
        print("⚠️ 未知维度（已跳过）: %s；可落库维度: %s"
              % (sorted(set(unknown)), sorted(DIM_TO_CATS_KEY)))
    return added


TAGGER_VERSION = "controlled_vocab_v3"


def _tag_one(con, row, *, apply: bool):
    """按受控词表处理一行；apply=True 时清理旧轴并写回。返回 tags。"""
    try:
        m = json.loads(row["meta_json"] or "{}")
    except Exception:
        m = {}
    if not isinstance(m, dict):
        m = {}
    tags = extract(row["title"], row["abstract"])
    if not apply:
        return tags
    # ⚠⚠ 必须先**清掉本脚本上一轮打的标签**，否则 merge 只是追加：
    #   词表改版后重跑，旧标签永久留在库里，筛选项照样能点到它
    #   ⇒ 那正是「错误标签洗不掉」的来源（假阳性最坏的一种）。
    #
    #   task / type 两个轴由本脚本独占（打标签前全库 0 篇有值），直接清。
    #   method 不能直接清 —— 那 786 篇 DPR 论文的 categories.method 里有
    #   规则产出的原始值，清掉等于毁数据。只在「打过本脚本标记」时才清。
    cats = m.get("categories")
    if isinstance(cats, dict):
        cats["task"] = []
        cats["type"] = []
        if m.get("tagger_version"):
            cats["method"] = []
    merge_categories(m, tags)
    m["tagger_version"] = TAGGER_VERSION
    con.execute("UPDATE papers SET meta_json=? WHERE id=?",
                (json.dumps(m, ensure_ascii=False), row["id"]))
    return tags


def apply_tags(con, paper_ids=None, *, apply: bool = True) -> Dict[str, Any]:
    """对指定论文（None = 全库）打受控标签；供 CLI 与入库后自动打标共用。

    ⚠ 只处理给定 id 集合，绝不顺手扫全库：入库后自动打标如果扫全库，
      每次拉取都会把 1.8 万篇重写一遍（且可能改到别人的标签）。
    """
    con.row_factory = sqlite3.Row
    rows: List[sqlite3.Row] = []
    if paper_ids is None:
        rows = con.execute(
            "SELECT id,title,abstract,meta_json FROM papers").fetchall()
    else:
        ids = [str(x).strip() for x in paper_ids if str(x or "").strip()]
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            q = ("SELECT id,title,abstract,meta_json FROM papers WHERE id IN (%s)"
                 % ",".join("?" * len(part)))
            rows.extend(con.execute(q, part).fetchall())
    if apply:
        con.execute("BEGIN IMMEDIATE")
    try:
        tagged = empty = 0
        out_ids: List[str] = []
        for row in rows:
            tags = _tag_one(con, row, apply=apply)
            if any(tags.values()):
                tagged += 1
            else:
                empty += 1
            out_ids.append(row["id"])
        if apply:
            con.execute("COMMIT")
    except Exception:
        if apply:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    return {"state": "ok", "papers": len(rows), "tagged": tagged,
            "empty": empty, "ids": out_ids, "applied": bool(apply)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument(
        "-n", type=int, default=0,
        help="处理篇数上限；0 = 全库。⚠ 想批量（不是全库）必须显式给 -n，"
             "否则默认 0 会一次改 18142 篇 —— 危险操作不该是默认值。")
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--order", default="random", choices=["random", "recent"])
    ap.add_argument(
        "--only-untagged", action="store_true",
        help="⚠ 2026-10-17 加：**只处理没打过受控标签的那些篇**"
             "（`categories` 不是对象的那些）。\n"
             "  为什么需要它：`-n` 只是 LIMIT，⛔ `-n 692` 会从**全库随机**抽 692 篇，"
             "⚗⚠ 而不是那 692 篇。⚖ 叠加 `--order recent` 也不会自动对齐，"
             "⚖ 那是按 published 排，不是按「有没有标签」筛。\n"
             "  ⚠⚠ 只清**本篇**已有的 task/type（逐篇清，⛔ 不动别人），"
             "⚖ 但若选错集合，被清掉的就是已经有标签的那些篇 ⇒ **仍然是数据损失**。")
    args = ap.parse_args()
    if args.dry_run == args.apply:
        print("必须且只能给一个：--dry-run 或 --apply")
        return 2

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    # ⚠ 全量落库必须原子：逐条 commit 的中途失败会留下**半库有标签、半库没有**
    #   的状态，而这种状态从界面上完全看不出来（筛选项少了一部分论文）。
    #   配合 `BEGIN IMMEDIATE` + busy_timeout，撞锁时**干净失败**而非硬来。
    con.isolation_level = None
    con.execute("PRAGMA busy_timeout=15000")
    if args.only_untagged:
        # ⚠ `json_type(...)` 返回 NULL 时 `IS NOT 'object'` 仍为真
        #   （NULL 的比较结果是 NULL，不是 true）⇒ 这里用 `COALESCE` 兜成 'null'，
        #   ⚖ 免得「meta_json 里根本没有 categories」那种篇被漏掉。
        where = ("WHERE json_valid(meta_json) AND "
                 "COALESCE(json_type(meta_json, '$.categories'), 'null') <> 'object'")
        rows = con.execute(
            "SELECT id,title,abstract,meta_json FROM papers %s "
            "ORDER BY id" % where).fetchall()
        print("[--only-untagged] 选中 %d 篇（categories 不是对象的那些）"
              % len(rows))
    elif args.n > 0:
        if args.order == "random":
            rows = con.execute(
                "SELECT id,title,abstract,meta_json FROM papers "
                "ORDER BY RANDOM() LIMIT ?", (args.n,)).fetchall()
        else:
            rows = con.execute("""SELECT id,title,abstract,meta_json FROM papers
                ORDER BY json_extract(CASE WHEN json_valid(meta_json) THEN meta_json
                    ELSE '{}' END,'$.published') DESC, id LIMIT ?""", (args.n,)).fetchall()
    else:
        rows = con.execute("SELECT id,title,abstract,meta_json FROM papers").fetchall()

    hit = Counter(); empty = 0; done = 0
    # ⚠ 18142 次 UPDATE 放进**一个**事务：`isolation_level=None` 时 python 不
    #   自动管事务，由我们显式开/提交。中途异常 ⇒ 整批回滚，库回到
    #   「没打标签」的干净状态，而不是**半拉子**（那种状态界面上
    #   完全看不出来：筛选项只是少了一部分论文）。
    if args.apply:
        con.execute("BEGIN IMMEDIATE")
    for r in rows:
        tags = _tag_one(con, r, apply=bool(args.apply))
        for dim, vals in tags.items():
            for v in vals:
                hit[(dim, v)] += 1
        if not any(tags.values()):
            empty += 1
        done += 1
        if args.n and done <= 12:
            mark = "、".join(f"{d}:{'/'.join(v)}" for d, v in tags.items() if v) or "（无命中）"
            print(f"  {r['title'][:50]:<52} {mark}")
    if args.apply:
        # 全量 = 18142 次 UPDATE 放在**一个**事务里：中途抛异常 ⇒ 全部回滚，
        # 库回到「没打标签」的干净状态，而不是半拉子。
        con.execute("COMMIT")

    print(f"\n{'试运行' if args.dry_run else '已落库'} {done} 篇；三维全空的 {empty} 篇"
          f"（{empty/max(done,1)*100:.1f}%）")
    print("\n命中分布（Top 20）：")
    for (dim, v), c in sorted(hit.items(), key=lambda x: -x[1])[:20]:
        print(f"  {dim:<8}{v:<26}{c:>5}  ({c/max(done,1)*100:.1f}%)")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
