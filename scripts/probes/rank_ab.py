"""排序改动 A/B 台 —— 可复用。

## 为什么要有这个

上一轮量一个排序想法，探针重建了三次生产路、三次量错，
最后靠 `git stash` 切生产才拿到真数字。既然正确姿势已经确定，
就把它固化成一个命令：**给一个候选补丁，自动量「改前 / 改后」，
赢不了就自动回退**。

## 用法

    .venv/bin/python -B .runtime/rank_ab.py .runtime/patches/xxx.patch

流程：
  1. `git apply` 打上候选补丁
  2. 跑「改后」（**独立子进程**，因为 import 早于 patch 就会量到旧模块）
  3. `git apply -R` 撤掉补丁
  4. 跑「改前」（同样是独立子进程）
  5. 打印对照 + top3 标题；工作区**一定回到原状**

## 指标

top5 去重后论文的标题里含该主题核心词的比例。
口径粗（缩写标题 GNN/LSTM/RAG 会被误判），所以同时打印标题原样。
**只用于横向比两个版本，不是绝对质量分。**

⚠ 10 个查询 × 5 = 50 个判定点，1 个点 = 2 个百分点。
  差值小于 2~3 个点基本是噪声，不要据此下结论。
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # scripts/ 的一级就是仓库根
PY = str(ROOT / ".venv/bin/python")
HERE = Path(os.path.abspath(__file__))

QUERIES = [
    ("大语言模型", ["large language model", "llm", "language model"]),
    ("注意力机制", ["attention"]),
    ("图神经网络", ["graph neural", "gnn", "graph network", "graph convolution"]),
    ("检索增强生成", ["retrieval-augmented", "retrieval augmented", "retrieval", "rag"]),
    ("深度学习", ["deep learning", "neural network"]),
    ("长短期记忆", ["lstm", "long short-term", "recurrent"]),
    ("对比学习", ["contrastive"]),
    ("扩散模型", ["diffusion"]),
    ("联邦学习", ["federated"]),
    ("预训练", ["pre-train", "pretrain"]),
]
NOISE_BAND = 3          # 小于这个差值当作噪声


def _measure():
    """必须在**独立进程**里跑（见模块 docstring）。"""
    import re
    import sqlite3
    from core.paths import data_path
    from indexer.search import PaperRetriever

    db = str(data_path("papers.db"))
    con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    titles = {pid: (t or "") for pid, t in
              con.execute("SELECT id, title FROM papers")}
    con.close()
    R = PaperRetriever(db)
    arx = re.compile(r"(\d{4}\.\d{4,5})")

    def relevant(t, kws):
        s = " " + t.lower() + " "
        return any(k in s for k in kws)

    total, rows = 0, []
    for zh, kws in QUERIES:
        seen, order = set(), []
        for h in R.retrieve(zh, top_k=5):
            pid = h.get("paper_id")
            m = arx.match(str(pid or ""))
            k = m.group(1) if m else pid
            if k in seen:
                continue
            seen.add(k)
            order.append(pid)
        n = sum(1 for p in order if relevant(titles.get(p, ""), kws))
        total += n
        rows.append((zh, n, [titles.get(p, "")[:34] for p in order[:2]]))
    return total, rows


def run_side(tag):
    """跑一侧，返回 (总计, 逐查询明细)。必须在独立进程里。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    r = subprocess.run([PY, "-B", str(HERE), "--side", tag],
                       capture_output=True, text=True, env=env, cwd=str(ROOT))
    total, rows = None, []
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("RESULT "):
            total = int(ln.split()[1].split("/")[0])
        elif ln.startswith("ROW "):
            zh, n, t2 = ln[4:].split("|")
            rows.append((zh, int(n), t2.split(" ~ ")))
    if total is None:
        print("  ⚠ %s 侧失败：%s" % (tag, (r.stderr or "")[-300:]))
    return total, rows


def print_side(tag, total, rows):
    print("\n=== %s ===" % tag)
    for zh, n, t2 in rows:
        print("  %-14s %d/5  %s" % (zh, n, " | ".join(t2)))
    print("  合计 %s/50 = %s" % (total, "%.0f%%" % (total * 2.0)))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--side":
        total, rows = _measure()
        for zh, n, t2 in rows:
            print("ROW %s|%d|%s" % (zh, n, " ~ ".join(t2)))
        print("RESULT %d/50" % total)
        return 0

    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    patch = Path(sys.argv[1])
    if not patch.is_absolute():
        patch = ROOT / patch
    if not patch.exists():
        print("找不到补丁：%s" % patch)
        return 1

    def git(*a):
        r = subprocess.run(["git"] + list(a), cwd=str(ROOT),
                           capture_output=True, text=True)
        if r.returncode:
            print("git %s 失败：%s" % (" ".join(a), r.stderr.strip()[:200]))
            sys.exit(1)
        return r.stdout

    print("候选补丁：%s" % patch.name)
    print("补丁内容：")
    for ln in patch.read_text(encoding="utf-8").splitlines():
        if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")):
            print("    " + ln[:110])

    git("apply", str(patch))
    try:
        after_total, after_rows = run_side("after")
    except SystemExit:
        git("apply", "-R", str(patch))
        raise

    git("apply", "-R", str(patch))
    before_total, before_rows = run_side("before")

    if after_total is None or before_total is None:
        print("有一侧没量出来，结论作废；工作区已复原")
        return 1

    print_side("改前（现状）", before_total, before_rows)
    print_side("改后（候选补丁）", after_total, after_rows)

    print("\n" + "=" * 60)
    print("改前 %d/50 (%.0f%%)   改后 %d/50 (%.0f%%)   Δ %+d"
          % (before_total, before_total * 2.0, after_total, after_total * 2.0,
             after_total - before_total))
    d = after_total - before_total
    if abs(d) < NOISE_BAND:
        print("⇒ |Δ| < %d，**在噪声带内**，不作结论。工作区已复原。" % NOISE_BAND)
    elif d > 0:
        print("⇒ 变好 +%d 个点。值得细看，但要再核查具体查询。" % d)
    else:
        print("⇒ **变差 %d 个点，不要落地。** 工作区已复原。" % d)
    print("（工作区已复原：补丁已 -R）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
