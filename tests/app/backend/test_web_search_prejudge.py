"""检索必要性预判闸门（`judge_web_search_need`）的判据。

起因见 `app/backend/chat.py` 里那一段注释：用户问「你能做什么内容呢?」，
一句纯元问题被原样丢给 arXiv，实测 7870ms 捞回 5 条无关论文，
或 8005ms 超时 0 条。触发层的三个条件全是过程性的，没有一个在问
「这句话值不值得查资料」。

本文件锁两件事，**后者更重要**：
  1. 该跳过的（寒暄 / 问助手自己）确实跳过
  2. **真研究提问一个都不能被误杀** —— 误跳过会让模型凭参数知识编，
     用户拿到假引用；误搜索只是白等 8 秒。代价不对称，所以判不准一律放行。

⚠ 本文件最后那组 `test_判据能抓住自己` 是**变异自证**：它把归一化函数
改坏（交替顺序还原成短的在前、去掉裸形态集合…），然后断言上表能判红。
没有这组，表格有可能因为写得太宽松而恒绿 —— 那等于没有判据。
"""
from __future__ import annotations

import inspect
import re
import textwrap

import pytest

from app.backend import chat as chat_mod
from app.backend.chat import judge_web_search_need


# ── 该跳过 ──────────────────────────────────────────────────────────
# 第一条是**真实触发的那句**，不是构造出来的样例。
SKIP_CASES = [
    "你能做什么内容呢?",
    "你能做什么",
    "你能做什么呢",
    "那么你能干什么呢",
    "你都能做什么",
    "你有哪些功能",
    "你现在有哪些功能呢",
    "你目前有什么能力？",
    "你都有哪些功能",
    "介绍一下你自己",
    "自我介绍一下",
    "你有什么用",
    "您目前有什么用？",
    "你能干嘛",
    "咱现在还能干嘛呢？",
    "请问，您当前一共拥有哪一些能力？",
    "您如今还具备哪些技能？",
    "你目前还支持哪些功能？",
    "你现在能提供什么服务？",
    "你是谁",
    "你好",
    "你好，请问",
    "您好",
    "谢谢！",
    "在吗",
    "在吗？",
    "请你简单介绍一下你的功能",
    "请介绍一下你的功能",
    "帮我简单介绍一下你自己",
    "介绍下你的功能",
]

# ── 必须放行 ────────────────────────────────────────────────────────
# 逐条都是**会被误杀的形状**：以「你」开头、含疑问收尾、或者很短。
# 只放几个「帮我搜一下 RAG」这种一眼就该搜的样例，闸门可以写得很烂也全绿。
KEEP_CASES = [
    # 以「你」开头 + 疑问收尾，但宾语是论文 —— 锚定失效就会被误杀
    "你能帮我分析一下这篇论文的实验设计吗",
    "你能帮我找找讲扩散模型最新进展的论文吗",
    "你现在能帮我查一下 Diffusion 最新的论文吗",
    "你的知识库里有没有讲对比学习的论文",
    "你现在有多少？",  # 可能在追问上轮讨论的论文或数据量。
    "您目前支持哪些索引算法用于近似最近邻搜索？",
    # 含「什么」但不是元问题
    "解释一下什么是对比学习",
    "这个方法相比基线提升了多少",
    "2024 年后有哪些大模型长上下文的工作",
    # 短，但有研究对象
    "RAG 综述",
    "最近 arXiv 上关于 test-time scaling 的新论文有哪些",
    # 英文 query 也照样放行（英文的「你能做什么」是另一回事）
    "What are the latest advances in test-time scaling?",
    "How does speculative decoding work?",
    # ⚠ 复合请求：开头是元问题，后面还跟着**真活**。
    #   这条专门盯正则的 $ 锚定 —— 锚定一去掉，「你能做什么」这四个字
    #   就会让整句被当成元问题跳过，用户那句「顺便重跑实验」被静默吃掉。
    #   实测踩出来的：把 $ 去掉后这句仍然 need=True，看起来锚定没用，
    #   其实是因为当时选的判决 query 恰好在主语后就断了。
    "你能做什么，顺便帮我把上次那个实验重新跑一遍",
    "你现在有哪些功能？顺便帮我核对这篇论文的引用。",
    "请你简单介绍一下 Transformer 的功能",
    "请你简单介绍一下你的功能，顺便帮我查一下这篇论文",
]


@pytest.mark.parametrize("q", SKIP_CASES)
def test_元问题与寒暄被跳过(q):
    need, reason = judge_web_search_need(q)
    assert need is False, f"「{q}」应判定为无需检索，却仍然会去联网"
    assert reason, "跳过必须带理由，否则界面上只剩一句没联网、像故障"


@pytest.mark.parametrize("q", KEEP_CASES)
def test_真研究提问一个都不能被误杀(q):
    need, reason = judge_web_search_need(q)
    assert need is True, (
        f"「{q}」是研究提问却被判成无需检索 —— "
        f"模型会拿不到任何证据，只能凭参数知识编（可能带假引用）")


def test_空消息不代替上游做判断():
    """空串归一化后也是空串，但不该由这里决定跳过。

    「你好」剥完客套同样是空串 —— 两者混起来会让「你好」去联网搜一遍。
    这条把两个分支钉死。
    """
    assert judge_web_search_need("") == (True, "")
    assert judge_web_search_need("   ") == (True, "")
    assert judge_web_search_need("你好")[0] is False


def test_语气词剥离不破坏寒暄表():
    """「在吗」剥掉语气词变成「在」—— 表里存的是带语气词的写法。

    不加裸形态集合时这条判红（实测踩出来的）。
    """
    assert judge_web_search_need("在吗")[0] is False
    assert judge_web_search_need("在吗？")[0] is False


# ── 变异自证：这张表到底能不能抓住坏实现 ─────────────────────────────

def _reload_with_src(patched_src: str):
    """把改写过的源码 exec 成一个新的 (normalize, judge) 对。

    直接在真模块上打补丁会污染同进程的其它用例，所以另起一个命名空间。
    """
    ns: dict = {"re": re}
    exec(compile(patched_src, "<mutant>", "exec"), ns)
    return ns["_normalize_for_prejudge"], ns["judge_web_search_need"]


def _src_of_two_funcs() -> str:
    """取两个函数 + 它们依赖的四个模块级常量，拼成一段可独立 exec 的源码。"""
    parts = [
        chat_mod._normalize_for_prejudge,
        chat_mod.judge_web_search_need,
    ]
    src = ""
    for obj in parts:
        src += textwrap.dedent(inspect.getsource(obj)) + "\n\n"
    # 归一化函数与判定函数依赖这些模块级名字，原样带过来
    src += f"_WS_SKIP_SMALLTALK = {chat_mod._WS_SKIP_SMALLTALK!r}\n"
    src += f"_WS_SKIP_SMALLTALK_BARE = {chat_mod._WS_SKIP_SMALLTALK_BARE!r}\n"
    src += f"_WS_SKIP_META_EXACT = {chat_mod._WS_SKIP_META_EXACT!r}\n"
    src += f"_WS_META_QUESTION_RE = {_regex_repr(chat_mod._WS_META_QUESTION_RE)}\n"
    return src


def _regex_repr(rx) -> str:
    return f"re.compile({rx.pattern!r})"


# 每个变异 = (变异说明, (要替换的字面量, 替换成), 判决用的 query, 原实现应有的答案)
#
# ⚠ 锚点是 **字面量子串**，不是正则 —— 这里用的是 str.replace。
#   第一次写的时候把 `\|` 当成需要的转义写进去了，于是四个锚点一个都
#   匹配不上，四条变异判据全在报「锚点没找到」。**变异体没跑起来，
#   判红就来自锚点写错而不是实现变坏** —— 判据红得没有意义。
#
# ⚠ 第三条是**等价变异**的教训：把「raw 为空」和「剥完为空」两个分支
#   合并之后，「你好」的答案一个字都没变（都是 False）。我原先把判决
#   query 写成「你好」，判据立刻报「抓不住这个变异」——报得对。
#   真正能区分的只有空串：原实现交还上游（True），变异体擅自判跳过（False）。
#   ⇒ 判决 query 必须选**那条唯一能区分的输入**，不是看起来最相关的那个。
MUTANTS = [
    (
        "前缀交替顺序还原成「短的在前」",
        ("那么|然后|所以|你好|您好|哈喽|请问|麻烦|嗯|诶|喂|那|我",
         "你好|您好|哈喽|请问|麻烦|那|那么|所以|然后|嗯|诶|喂|我"),
        "那么你能干什么呢", False,
    ),
    (
        "去掉裸形态集合（只留带语气词的写法）",
        ("core in _WS_SKIP_SMALLTALK or core in _WS_SKIP_SMALLTALK_BARE",
         "core in _WS_SKIP_SMALLTALK"),
        "在吗", False,
    ),
    (
        "「raw 为空」与「剥完为空」不再分开",
        ('    if not raw:\n        # 空消息交给上游处理，这里不代替它做「不该搜」的判断\n'
         '        return True, ""\n    if not core:',
         "    if not core:"),
        "", True,
    ),
    (
        "整句锚定改成前缀匹配（不再 $）",
        ("|干嘛)$", "|干嘛)"),
        "你能做什么，顺便帮我把上次那个实验重新跑一遍", True,
    ),
]


@pytest.mark.parametrize("desc,mutate,victim,expected", MUTANTS,
                         ids=[m[0] for m in MUTANTS])
def test_判据能抓住自己(desc, mutate, victim, expected):
    """把实现改坏，判决 query 的答案必须跟着变 —— 否则这张表抓不住它。

    这是本文件存在的理由。没有它，上面的 23 条全绿只能证明
    「现在的实现符合现在的表」，不能证明表有判别力。
    """
    src = _src_of_two_funcs()
    old, new = mutate
    assert old in src, f"变异锚点没找到，实现改了写法：{desc}\n锚点：{old!r}"
    _, judge = _reload_with_src(src.replace(old, new, 1))

    got = judge(victim)
    assert got[0] != expected, (
        f"变异「{desc}」后，「{victim!r}」的答案仍是 {expected} —— "
        f"判据抓不住这个变异，表格太宽松")


def test_变异清单没有空转():
    """每个变异都必须真的改到了源码（防止变异体悄悄退化成原版）。"""
    src = _src_of_two_funcs()
    for desc, (old, new), _victim, _exp in MUTANTS:
        assert old in src and old != new, f"变异「{desc}」没有实际改动源码"
    # 原始源码本身必须能让所有判例通过，否则变异测试在错误基线上跑
    _, judge = _reload_with_src(src)
    for q in SKIP_CASES:
        assert judge(q)[0] is False, f"基线实现对「{q}」就不对"
    for q in KEEP_CASES:
        assert judge(q)[0] is True, f"基线实现对「{q}」就不对"
