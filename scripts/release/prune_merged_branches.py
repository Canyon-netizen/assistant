#!/usr/bin/env python3
"""清理**已合并**的远端分支 —— 这个仓库的分支纪律守护器。

## 为什么要这个脚本

本仓库的协作方式是「**一个任务一个分支**」：AI 侧（作者 `Worker`）在
`codex/<任务名>` 上开工 → 开 PR → 合并进 `main`。实测这个流程跑了两周，
**合并后从不删分支**，于是远端堆了：

- `codex/*` **84 条**，全部 `git rev-list --count main..<分支>` == **0**
  ⇒ **每一笔提交都已经在 main 里** ⇒ 分支本身是**纯噪声**
- `dependabot/*` **11 条**，每条各带 **1 笔**未合并的提交（依赖版本 bump）

2026-10-21 实测 `git branch -r` 共 97 行，**95 条是主题分支**，
其中 84 条零信息量。后果不是「难看」，而是**真会误导判断**：
新开一个任务时要从 95 条里找「这条是不是已经做过了」，
而答案永远是「早就做过了，但它还挂在那儿看着像个待办」。

⚠ **删已合并的分支不会丢任何东西** —— 这是本脚本唯一允许默认执行的动作，
判据是 `git rev-list --count main..<分支>` == 0，**逐条当场验**，
不是「合并过」这个印象。

## 为什么不自动删未合并的分支

未合并分支各有各的去向（合并 / 提 PR / 放弃 / 等同事审阅），
**那是人的判断，不是脚本的**。本脚本只把它们**列出来并标出各自的唯一提交**，
由人决定。⚠ 想让脚本代劳，用 `--apply-unmerged`，但那要求逐条
在 `--allow` 里点名 —— 目的是让「顺手全删」这件事必须是一次**显式选择**。

## 用法

    # ① 看一眼（**默认就是只读**，什么都不删）
    .venv/bin/python -m scripts.release.prune_merged_branches

    # ② 删掉所有已合并分支（远端），并清理本地远端追踪引用
    .venv/bin/python -m scripts.release.prune_merged_branches --apply

    # ③ 只处理某一类前缀
    .venv/bin/python -m scripts.release.prune_merged_branches --apply --only codex/

    # ④ 连未合并的也删（⚠ 必须逐条点名）
    .venv/bin/python -m scripts.release.prune_merged_branches --apply-unmerged \\
        --allow dependabot/pip/pyyaml-gte-6.0.3

## ⚠ 安全约定

1. **默认只读** —— 删远端分支必须显式 `--apply`。
2. **`main` 永不删**，且**逐条现场复核**「未合并提交数 == 0」才删，
   脚本与远端之间若发生竞态（有人刚推了新提交），这次就跳过。
3. **只删远端**，不动本地工作区 —— ⚠ 本仓库常有**并发会话**在同一个
   工作区里干活，**任何 `git checkout` / `reset --hard` / `clean` / `stash`
   都会毁掉别人的在制品**。本脚本一条都不碰。
4. 删完跑 `git fetch --prune` 收掉本地残留的远端追踪引用。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 永远不碰的分支（删了会把仓库的主干弄没）
PROTECTED = {"main", "master", "develop", "HEAD"}

# 远端名
DEFAULT_REMOTE = "origin"


@dataclass
class BranchInfo:
    """一条远端分支的判定结果。"""

    name: str          # 去掉 `origin/` 前缀的短名
    ahead: int         # 相对 main **独有**的提交数（== 0 ⇒ 已合并）
    behind: int        # 落后 main 的提交数
    last_commit: str   # 最后提交日期
    last_subject: str  # 最后一条提交的标题
    unique_subjects: list[str] = field(default_factory=list)

    @property
    def merged(self) -> bool:
        return self.ahead == 0


def _git(*args: str, check: bool = True) -> str:
    """跑一条 git 命令并拿 stdout。"""
    proc = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def _remote_branches(remote: str) -> list[str]:
    """远端所有分支的短名（去掉 `origin/` 前缀）。"""
    out = _git("for-each-ref", "--format=%(refname:short)", f"refs/remotes/{remote}")
    names = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.endswith("/HEAD"):
            continue
        prefix = f"{remote}/"
        if not line.startswith(prefix):
            continue
        short = line[len(prefix):]
        if short in PROTECTED:
            continue
        names.append(short)
    return names


def _collect(remote: str, base: str) -> list[BranchInfo]:
    """逐条量出每个远端分支相对 base 的领先/落后。"""
    infos: list[BranchInfo] = []
    for short in _remote_branches(remote):
        ref = f"{remote}/{short}"
        ahead = int(_git("rev-list", "--count", f"{base}..{ref}").strip() or 0)
        behind = int(_git("rev-list", "--count", f"{ref}..{base}").strip() or 0)
        meta = _git(
            "log", "-1", "--format=%cs%x00%s", ref
        ).strip("\n")
        date, _, subject = meta.partition("\x00")
        unique: list[str] = []
        if ahead:
            subjects = _git(
                "log", "--format=%s", f"{base}..{ref}"
            ).splitlines()
            unique = [s for s in subjects if s.strip()]
        infos.append(
            BranchInfo(
                name=short,
                ahead=ahead,
                behind=behind,
                last_commit=date,
                last_subject=subject,
                unique_subjects=unique,
            )
        )
    return infos


def _matches(name: str, only: list[str], exclude: list[str]) -> bool:
    """`--only` / `--exclude` 前缀过滤。"""
    if only and not any(name.startswith(p) for p in only):
        return False
    if exclude and any(name.startswith(p) for p in exclude):
        return False
    return True


def _print_table(infos: list[BranchInfo]) -> None:
    """把分支表打出来（已合并 / 未合并分两段）。"""
    merged = [i for i in infos if i.merged]
    unmerged = [i for i in infos if not i.merged]

    if merged:
        print(f"\n已合并进 { 'main' }（独有提交 = 0 ⇒ 删除零损失）：{len(merged)} 条")
        print("-" * 96)
        for i in sorted(merged, key=lambda x: x.last_commit, reverse=True):
            print(f"  {i.name:<52} {i.last_commit:<11} 落后 {i.behind:>5} 笔")
    if unmerged:
        print(f"\n未合并（**各有各的去向，需人工判断**）：{len(unmerged)} 条")
        print("-" * 96)
        for i in sorted(unmerged, key=lambda x: x.last_commit, reverse=True):
            print(f"  {i.name:<52} {i.last_commit:<11} 独有 {i.ahead:>2} 笔 / 落后 {i.behind:>5} 笔")
            for s in i.unique_subjects[:3]:
                print(f"      ↳ {s}")
            if len(i.unique_subjects) > 3:
                print(f"      ↳ …（另有 {len(i.unique_subjects) - 3} 笔）")
    if not infos:
        print("\n远端没有主题分支 —— 已经干净了。")


def _delete(remote: str, name: str, base: str, expect_unmerged: bool = False) -> tuple[bool, str]:
    """删一条远端分支。

    ⚠ **两条路径的闸门不同**（2026-10-21 实测修）：
    「已合并」路径删前**再验一次**独有提交数 == 0，防的是竞态
    （判定之后、删除之前，有人往这条分支上又推了提交）。

    而「未合并但被 --allow 点名」路径，**独有提交数本来就 > 0** ——
    那正是要删的东西。此时那道闸是 **`--allow` 的逐条点名**本身，
    再拿「独有提交 == 0」去卡它，会把显式授权的删除**全部误判成竞态跳过**
    （实测 5 条全部被跳过，删不掉）。
    ⇒ 这条路径改为**如实报出将丢失的提交数**，让人看得见代价。
    """
    ref = f"{remote}/{name}"
    try:
        ahead = int(_git("rev-list", "--count", f"{base}..{ref}").strip() or 0)
    except RuntimeError as exc:
        return False, str(exc)
    if expect_unmerged:
        # 显式授权路径：闸门是 --allow 点名，这里只如实报出代价
        lost = f"，将丢弃 {ahead} 笔未合并提交" if ahead else ""
        detail = f"已按 --allow 显式授权删除{lost}"
    else:
        if ahead != 0:
            return False, f"跳过：现场复核发现已有 {ahead} 笔独有提交（竞态）"
        detail = "已删除"
    proc = subprocess.run(
        ["git", "push", remote, "--delete", name],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return False, proc.stderr.strip() or "push 失败"
    return True, detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="清理已合并的远端分支（默认只读）。",
    )
    parser.add_argument("--remote", default=DEFAULT_REMOTE, help="远端名（默认 origin）")
    parser.add_argument("--base", default="main", help="判定「已合并」的基线分支（默认 main）")
    parser.add_argument("--apply", action="store_true", help="⚠ 真删已合并分支")
    parser.add_argument(
        "--apply-unmerged",
        action="store_true",
        help="⚠ 连未合并分支也删（必须配合 --allow 逐条点名）",
    )
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        help="--apply-unmerged 时允许删除的分支名（可重复）",
    )
    parser.add_argument("--only", action="append", default=[], help="只处理这个前缀（可重复）")
    parser.add_argument("--exclude", action="append", default=[], help="跳过这个前缀（可重复）")
    args = parser.parse_args(argv)

    if args.apply_unmerged and not args.allow:
        print(
            "⛔ --apply-unmerged 必须配合 --allow 逐条点名分支。\n"
            "   （让「顺手全删」必须是一次显式选择，而不是一个默认动作。）",
            file=sys.stderr,
        )
        return 2

    infos = _collect(args.remote, args.base)
    scoped = [i for i in infos if _matches(i.name, args.only, args.exclude)]
    _print_table(scoped)

    if not args.apply and not args.apply_unmerged:
        print(
            "\n👀 只读模式（未删任何东西）。\n"
            "   真要删：加 --apply"
            + ("（未合并的还要再逐条 --allow 点名）" if args.apply_unmerged else "")
        )
        return 0

    targets: list[BranchInfo] = []
    if args.apply:
        targets += [i for i in scoped if i.merged]
    if args.apply_unmerged:
        allow = set(args.allow)
        targets += [i for i in scoped if not i.merged and i.name in allow]

    if not targets:
        print("\n没有可删的分支。")
        return 0

    print(f"\n准备删除 {len(targets)} 条远端分支：")
    ok = failed = skipped = 0
    for info in targets:
        # 已合并路径的闸门是「独有提交 = 0」；显式授权路径的闸门是 --allow 点名
        done, detail = _delete(
            args.remote, info.name, args.base, expect_unmerged=not info.merged
        )
        mark = "✅" if done else "⚠"
        print(f"  {mark} {info.name} —— {detail}")
        if done:
            ok += 1
        elif "竞态" in detail:
            skipped += 1
        else:
            failed += 1

    # 收掉本地残留的远端追踪引用
    _git("fetch", "--prune", args.remote, check=False)

    print(f"\n删除成功 {ok} 条 / 跳过 {skipped} 条 / 失败 {failed} 条")
    if failed:
        print("⚠ 有失败项 ⇒ 手动核对上面的报错。")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
