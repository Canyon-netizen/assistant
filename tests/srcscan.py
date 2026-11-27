# -*- coding: utf-8 -*-
"""源码扫描助手：把**注释与文档字符串**抹掉，只留真代码。

## 为什么需要它（2026-10-20 实测）

⚠ 本仓的注释里**大量**引用了 SQL 字样，例如
`indexer/pipeline.py` 的注释写着「我第一版把计数放在 `:297` 那行
`DELETE FROM chunks` 之前」⇒ 不抹的话，**静态判据会对着注释判红**，
而那不是缺陷 ⇒ **假警报比没有检查更糟**（它教读者忽略红）。

⚠ 而且注释里的字样会**随注释改动而漂** ⇒ 判据的锚点会莫名其妙地失效
⇒ 那是「判据在量别的东西」。

## 抹掉什么

① **行注释与块注释**（`tokenize` 给的 COMMENT token）——
   按**字符范围**抹（不整行抹，否则会把行尾代码一起抹掉）。
② **文档字符串**（模块/类/函数体的第一个字符串常量）——
   整段抹。它是 `ast` 认得的，不是 `tokenize` 认得的。

## 保留什么

**SQL 字符串要留着** —— 静态判据要判的正是它们
（`"DELETE FROM chunks WHERE paper_id=?"` 是一段代码，不是注释）。
"""
from __future__ import annotations

import ast
import io
import tokenize


def 代码正文(src: str) -> str:
    """返回一份**只含真代码**的源码（注释与文档字符串被抹成空白）。

    ⚖ 行数与列数**保持不变** ⇒ 报错时还能指回原文件的行号。
    """
    lines = src.split("\n")
    # ① 注释：按字符范围抹掉
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type != tokenize.COMMENT:
                continue
            (r0, c0), (r1, c1) = tok.start, tok.end
            if r0 == r1:
                lines[r0 - 1] = lines[r0 - 1][:c0] + " " * max(0, c1 - c0)
            else:
                lines[r0 - 1] = lines[r0 - 1][:c0]
                for r in range(r0 + 1, r1):
                    lines[r - 1] = ""
                lines[r1 - 1] = " " * c1 + lines[r1 - 1][c1:]
    except tokenize.TokenError:
        pass
    # ② 文档字符串：整段抹掉
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return "\n".join(lines)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", [])
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            last = first.value.end_lineno or first.value.lineno
            for r in range(first.value.lineno, last + 1):
                if 0 < r <= len(lines):
                    lines[r - 1] = ""
    return "\n".join(lines)
