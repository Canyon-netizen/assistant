#!/usr/bin/env python3
r"""`\input` / `\include` 展开的判据（2026-10-06 新增）。

## 守的是哪个失败

实测 `2607.02460v1`：PDF 抽取版 58,833 字符，LaTeX 版转换出来**只有 97 字符**。

排查结论不是「选错了主文件」—— `paper.tex` **选对了**，它有
`\documentclass` + `\begin{document}`，名字正则也匹配上了。
真正的原因是：它是个纯壳，正文靠 **8 个 `\input`** 拉进来，而我们把
**单个文件的内容**当纯字符串交给 `pypandoc.convert_text`，
pandoc 没有任何文件系统上下文去展开；`\input` 又不在
`STANDARD_WORDS` 里 ⇒ 被当作未知宏**静默删掉**。

保真度闸把它拦下了（闸门是对的），但闸门只说「不许写」不说「为什么」。
分文件投稿在 arXiv 上很常见，不修就是永久跳过一大片论文。

## 为什么用合成 tar 包

真包要么在 `.cache/`（gitignore）、要么要联网。判据不能依赖它们。
合成包能复现**同一种形状**，而且三条语义都能单独触发。
"""
from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers.extract_latex_source import (  # noqa: E402
    extract_main_source, extract_main_tex, expand_inputs, _tex_index,
)


def make_blob(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, body in files.items():
            data = body.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------- 判据


def test_分文件投稿能拿到全部章节():
    """最核心的一条：主文件只是壳，展开后必须含**每一个**章节的正文。"""
    blob = make_blob({
        "paper.tex": (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\input{secs/abstract}\n"
            "\\input{secs/method}\n"
            "\\end{document}\n"),
        "secs/abstract.tex": "\\begin{abstract}我们提出 X。\\end{abstract}\n",
        "secs/method.tex": "\\section{方法}\n我们用 $h_i = \\sigma(Wx_i)$。\n",
    })
    assert extract_main_tex(blob).strip().endswith("\\end{document}"), (
        "前提不成立：主文件选错了，本用例测不到展开")
    tex, name, n = extract_main_source(blob)
    assert name == "paper.tex"
    assert n == 2, "应当展开 2 个 \\input，实际 %d" % n
    assert "我们提出 X。" in tex and "我们用" in tex, "章节正文没进来：%r" % tex
    assert "\\input" not in tex, "展开后不该还剩 \\input：%r" % tex


def test_嵌套input也展开():
    blob = make_blob({
        "main.tex": "\\input{a}\n",
        "a.tex": "甲\n\\input{b}\n",
        "b.tex": "乙\n",
    })
    tex, _n, n = extract_main_source(blob)
    assert "甲" in tex and "乙" in tex
    assert n == 2, "嵌套的两层都该被计入，实际 %d" % n


def test_循环引用被断开而不是爆栈():
    """a→b→a。若没有环检测，这里会 RecursionError，
    而爆栈发生在 `for` 循环中间 ⇒ 整轮跑白跑。"""
    blob = make_blob({
        "main.tex": "\\input{a}\n",
        "a.tex": "甲\n\\input{b}\n",
        "b.tex": "乙\n\\input{a}\n",
    })
    tex, _name, _n = extract_main_source(blob)
    assert "甲" in tex and "乙" in tex
    assert "已展开过" in tex, "第二个 a 应当被标记成断环而不是再展开一次"
    assert tex.count("甲") == 1, "a 的正文不该被塞进两份：%r" % tex


def test_找不到的文件留下可见标记而不是静默消失():
    """这一条最要紧：静默少一章，产出仍是「一份正常的短文档」，
    后面所有闸门都看不出异常 —— 那正是本仓库反复治的那族假绿灯。"""
    blob = make_blob({
        "main.tex": "\\input{secs/abstract}\n\\input{secs/missing}\n",
        "secs/abstract.tex": "摘要正文\n",
    })
    tex, _name, _n = extract_main_source(blob)
    assert "摘要正文" in tex
    assert "[extract]" in tex and "missing" in tex, (
        "缺失的章节必须留可见标记，实际：%r" % tex)


def test_子目录相对路径按包含它的文件解析():
    r"""`\input{b}` 在 `secs/a.tex` 里指的是 `secs/b.tex`，不是根目录的 `b.tex`。

    两处同名时，选错就会把别处的章节塞进论文里 —— 而那依然「看起来正常」。
    """
    blob = make_blob({
        "main.tex": "\\input{secs/a}\n",
        "secs/a.tex": "\\input{b}\n",
        "secs/b.tex": "正确章节\n",
        "b.tex": "错误章节\n",
    })
    tex, _name, _n = extract_main_source(blob)
    assert "正确章节" in tex, "应当按 secs/ 相对解析"
    assert "错误章节" not in tex, "不该拿根目录那个同名文件"


def test_带tex后缀与不带都能解析():
    blob = make_blob({
        "main.tex": "\\input{a.tex}\n\\input{b}\n",
        "a.tex": "甲\n",
        "b.tex": "乙\n",
    })
    tex, _name, n = extract_main_source(blob)
    assert "甲" in tex and "乙" in tex
    assert n == 2


def test_include也认():
    blob = make_blob({"main.tex": "\\include{ch1}\n", "ch1.tex": "第一章\n"})
    tex, _name, n = extract_main_source(blob)
    assert "第一章" in tex and n == 1


def test_无input的单文件论文不受影响():
    r"""反向锚点：展开逻辑不能动**本来就正常**的那条路。

    `2607.23792v2` 是单文件论文（0 个 `\input`），它必须一字不变。
    """
    全文 = "\\documentclass{article}\n\\begin{document}\n" \
           "\\section{方法}\n公式 $h_i=\\sigma(Wx_i)$。\n" \
           "\\end{document}\n"
    blob = make_blob({"paper.tex": 全文})
    tex, _name, n = extract_main_source(blob)
    assert n == 0
    assert tex == 全文, "没有 \\input 时内容必须原样返回"


def test_深度上限存在_不会无界递归():
    """造一条 30 层深的链：没有深度上限就是 RecursionError。"""
    files = {"main.tex": "\\input{l0}\n"}
    for i in range(30):
        files["l%d.tex" % i] = ("第%d层\n" % i) + "\\input{l%d}\n" % (i + 1)
    files["l30.tex"] = "最深一层\n"
    tex, _name, _n = extract_main_source(make_blob(files))
    assert "超过" in tex and "层" in tex, "应当在深度上限处留下可见标记"
    assert "最深一层" not in tex, "上限之后的内容不该再被拉进来"


def test_空包和不存在的blob都返回None而不是抛错():
    assert extract_main_source(make_blob({"readme.md": "x"})) is None
    assert extract_main_source(b"not a tar at all") is None


def test_索引对同名文件只在唯一时兜底():
    """两个 `b.tex` 时宁可不猜：猜错会把别处的章节塞进论文。"""
    idx = _tex_index(make_blob({
        "x/b.tex": "X 章\n", "y/b.tex": "Y 章\n", "main.tex": "\\input{b}\n",
    }))
    from scripts.papers.extract_latex_source import _resolve_input
    assert _resolve_input(idx, "b", "x") == "x/b.tex", "相对路径优先"
    assert _resolve_input(idx, "b", "") is None, (
        "裸名在多个同名文件面前必须放弃，不能猜")


def test_expand_inputs可以单独用且不需要磁盘():
    idx = _tex_index(make_blob({"m.tex": "\\input{p}\n", "p.tex": "内文\n"}))
    out = expand_inputs("\\input{p}\n", idx, "")
    assert "内文" in out