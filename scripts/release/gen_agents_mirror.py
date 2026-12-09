#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 `CLAUDE.md` 的**常驻区**重新生成 `AGENTS.md`。

## 为什么有这个脚本

⚠ `AGENTS.md` 曾经是 `CLAUDE.md` 的**一份过期手抄快照**（2,130 行 / 143,623 B），
🔴 尾部 **77.2% 从未被读到**（超出 32,768 B 注入预算），且**头部也已过期**
（从第 16 行起分叉，正是被改掉的 ASCII 目录树）。

⚖ 现在两者的分工是明确定的：

- `CLAUDE.md` = **唯一权威源**（常驻区 + 9,949 行按需披露区）
- `AGENTS.md` = 常驻区的**镜像**，供只读 `AGENTS.md` 的工具使用

⛔ **不要在 `AGENTS.md` 里直接编辑** —— 下次生成会被覆盖。
⇒ ⚠ 改完 `CLAUDE.md` 的常驻区**必须**重跑本脚本，否则镜像会静默失同步。

## 边界怎么定的

🚧 分界 = `CLAUDE.md` 里第一个以 `## 🚧 常驻区到此为止` 开头的 heading。
⚖ 该 heading **本身不镜像**（它是「常驻区到此为止」的告示，属披露区）。

⚖⚠ **注入预算按字节，不按行** —— 实测可见窗口在**第 525 行 / 32,765 B**结束，
⚠ 所以「分界」与「真正被注入的末端」之间有 12 行差额。
⛔ 往分界之上加内容 ⇒ 会把第 517 行的 `docs/knowledge/INDEX.md` 指针挤出预算，
⚖⇒ 9,949 行披露区**没有任何入口且无提示**。详见 `docs/dev/agent-docs-audit.md`。

## 用法

    .venv/bin/python scripts/release/gen_agents_mirror.py            # 写入
    .venv/bin/python scripts/release/gen_agents_mirror.py --check    # 只校验，不写
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = ROOT / "CLAUDE.md"
AGENTS = ROOT / "AGENTS.md"

DIVIDER_PREFIX = "## \U0001F6A7 常驻区到此为止"   # '## 🚧 常驻区到此为止'

HEADER = """# AGENTS.md — 本文件由 `CLAUDE.md` 常驻区生成

> ⚠ **`CLAUDE.md` 是唯一权威源。** 本文件只镜像它的「常驻区」（到 🚧 分界为止），
> ⛔ 不要在本文件里直接编辑 —— 下次生成会被覆盖。
> 📚 🚧 分界以下的内容见 `docs/knowledge/INDEX.md`。
> ⚗ 重新生成：`.venv/bin/python scripts/release/gen_agents_mirror.py`（`--check` 只校验不写）

"""


def build() -> str:
    lines = io.open(CLAUDE, encoding="utf-8").read().split("\n")
    cut = next((i for i, l in enumerate(lines) if l.startswith(DIVIDER_PREFIX)), None)
    if cut is None:
        raise SystemExit(f"⛔ 在 {CLAUDE} 里找不到分界（以 `{DIVIDER_PREFIX}` 开头）")
    body = "\n".join(lines[:cut]).rstrip("\n")
    return HEADER + body + "\n"


def main(argv: list[str]) -> int:
    out = build()
    n_fffd = out.count("\ufffd")
    if n_fffd:
        # ⚠ 用转义写，不把那个字面量放进源码（否则本文件自己会被扫描守卫数到）
        print(f"⛔ 生成结果含 {n_fffd} 个 U+FFFD，拒绝写入")
        return 1

    if AGENTS.exists():
        old = io.open(AGENTS, encoding="utf-8").read()
        if old == out:
            print(f"✅ 已是最新（{len(out.encode())} B），无需改动")
            return 0
        if "--check" in argv:
            print(f"🔴 失同步：现有 {len(old.encode())} B ≠ 应有 {len(out.encode())} B")
            print("   请跑 `.venv/bin/python scripts/release/gen_agents_mirror.py`")
            return 1

    if "--check" in argv:
        print("🔴 AGENTS.md 不存在")
        return 1

    AGENTS.write_text(out, encoding="utf-8")
    print(f"✅ 已生成 AGENTS.md：{out.count(chr(10))} 行 / {len(out.encode())} B"
          f"（分界在第 {out.count(chr(10))} 行以内的 CLAUDE.md 侧）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
