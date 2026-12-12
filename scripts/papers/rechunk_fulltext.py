"""把**已落地的论文全文**灌进索引（默认 dry-run）。

背景
----
`scripts/papers/dryrun_fulltext_chunk.py` 是只读预演，`scripts/papers/rechunk_sections.py`
能把现有知识卡按小节重切 —— 但**没有工具能把磁盘上的全文灌进索引**。
实测那批库（`scripts/papers/doctor_papers.py` 会报出来）：

    有全文的 834 篇，磁盘合计 63.3 MB
    索引里的正文合计 1.6 MB —— 只有 2.5% 的已落地全文进了索引
    每篇平均 1.0 个 chunk —— 这是摘要级知识卡，不是全文

于是「开不开全文回填」这个决定即便拍板了，也没有一条命令可以执行。
本工具补上那一段。**本工具不替这个决定背书，只负责在决定开了之后把它执行好。**

安全设计（沿用 `rechunk_sections.py` 已定下的范式）
--------------------------------------------------
1. **默认 dry-run**，必须显式 `--apply` 才写
2. **`--apply` 必须配 `--backup`**，没给直接 rc=3 拒绝
3. 备份路径已存在 → 拒绝覆盖
4. 写完**立刻自检**（chunks / chunks_fts 数量一致、没有孤儿 FTS 行）
5. **只动「当前恰好 1 块」的论文**。那些是还没被全文索引过的；追加之后
   每篇都不止 1 块，再跑一次自然落在这里 ⇒ **天然幂等**，不需要额外的
   「已处理过」标记。

与知识卡版最重要的差别：它**追加**在摘要卡之后，不替换
------------------------------------------------------------
`rechunk_sections.py` 是把一张摘要卡切成 4 块；本工具是在摘要卡**后面**
接上几十块全文块。摘要卡原样保留。

⚠⚠ 这不是风格选择，是**修一个真事故**。初版写成「删掉旧块再写新的」，
  后果是**中文检索整体失效**：

      注意力机制            3 条 → 0 条
      图神经网络            3 条 → 0 条
      联邦学习              3 条 → 0 条
      transformer attention 3 条 → 3 条   ← 英文查询照样能回

  DPR/arXiv 的**摘要卡是中文**（实测 837 块 100% 含非 ASCII），
  而 arXiv **全文是英文**。`cjk_segment()` 让中文查询去匹配汉字，
  英文全文里根本没有那些汉字。**只测英文查询根本发现不了这件事。**
  摘要卡与全文是两份不同的数据（前者来自元数据源，后者来自 PDF 抽取），
  用一份换另一份是数据丢失。

于是下面两条担心的性质也变了：

- **embedding 不再被级联删除**。`embeddings.chunk_id REFERENCES chunks(id)
  ON DELETE CASCADE` 只在删块时触发，追加不删块。旧向量仍指向旧摘要卡，
  覆盖不到新块 —— 报告里会说明这一点，而不是谎报「向量会被删光」。
- **全文质量不如摘要的风险依然是真的**。已实测 Jina 抽取的行宽失控：
  8.73% 的块 > 1800 字符，最长 23,804（400 条参考文献被连成一行）。
  不过摘要卡**还在**，所以最坏情况是「多召回一些噪声块」，
  而不是像替换版那样把唯一的中文可检索内容弄没。
  本工具不替你判断哪些论文该灌 —— 它把逐篇统计打出来，`--limit` 可以
  先灌一小批验检索效果，再决定要不要全量。

⚠ 实测代价（2026-10-02，同一语料 / 同一批查询 / 仅切换开关）
--------------------------------------------------------------------
⚠⚠ **下面这张表已经作废，保留是为了说明「顺序为什么重要」。**
  它量的是**替换语义 + 没有 References 过滤**时的状态。两条都修了之后
  （`337629c` 改追加、`dc64569` 加 References 过滤、`c9650f6` 把每篇限额
  挪到截断前），最新的一组数在下面第二张表。

    每次查询命中不同论文数   5.0（每次都是） → 3.2（最差 1 篇）
    REFERENCES 类命中条数   0/50 → 9/50（18%）

两点，且**第二点更要命**：

1. 挤占可以部分压住。`retrieve(max_per_paper=1)` 能把不同篇数拉到 4.5，
   但代价是 **10 个查询里有 3 个凑不满 5 条** —— 它在排序之后过滤，
   不会往更深的排名里回填。`=2` 是 4.0 篇 / 1 次不足。
2. **参考文献噪声对任何 `max_per_paper` 都免疫**（9/50 → 10/50，不变）。
   那是**小节级**问题不是每篇篇数问题：相关论文里的目录/致谢/参考文献
   本来就匹配查询词，却答不了问题。参考文献被连成超长行（见上）又放大了它。

### 修完之后（2026-10-02，真实库 51958 块，14 查询 × top5）

    开关组合                          不同论文数   凑不满 5 条
    默认（无过滤、无限额）               3.7        0/14
    + References 过滤                 3.9        0/14
    + References 过滤 + max_per_paper=1  **5.0**   0/14
    + References 过滤 + max_per_paper=2  4.2        0/14

所以第一条已经不是问题了：每篇限额挪到截断**之前**之后，
`=1` 不再饿死任何查询（原先 3/14）。第二条也解决了 ——
References 过滤之后是 0/50，而 `max_per_paper` 对它本来就无效。

⇒ 结论从「先修 References 再灌全文」变成「**灌之前先修 References**，
  灌之后再开每篇限额」；两者都已落地，召回侧的已知问题清零。

`max_per_paper` 现在也能从 `/search?max_per_paper=1` 传进来
（`ea1c936`）—— 在那之前它**零调用方**，写了也没人调得到。

用法
----
    # 只看会发生什么（不写任何东西）
    python3 scripts/papers/rechunk_fulltext.py

    # 先只灌 5 篇，验一下检索
    python3 scripts/papers/rechunk_fulltext.py --apply --backup <备份.db> --limit 5

    # 全量
    python3 scripts/papers/rechunk_fulltext.py --apply --backup <备份.db>
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import fts_orphan_count                  # noqa: E402
from indexer.chunker import chunk_by_section  # noqa: E402
from db.fts_shape import (fts_delete_chunk, fts_index_count,  # noqa: E402
                           fts_insert_chunk)


def open_rw(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def survey(conn, limit=None, chunker=chunk_by_section, only=None):
    """先算一遍：会变成什么样。

    返回 (plan, 跳过原因)。plan 里每项是
    ``(paper_id, 旧卡文本, [(seq, section, 文本), ...], 全文字节数)``。

    ⚠ `only` 是**单篇白名单**（一个 paper_id 字符串或序列）。
      `--limit N` 只能取「计划里的前 N 篇」，改一个字的数据就要连带
      前 N-1 篇一起重切 —— 要精确重抽一篇时它用不了
      （2026-10-06：从 PDF 重抽 2607.23792v2 时撞上的）。

    ⚠ 白名单里的论文**绕过 `HAVING n = 1` 这道闸**。
      那道闸筛的是「整篇塞成单块、还没按全文索引过」的旧论文；
      而**重抽过 PDF 的论文块数正常（19 块之类），反而会被它挡掉**，
      报出来的是「已有全文索引」—— 一句看起来像「不用做」的话，
      实际是「它压根没看见你要重切的那一篇」。
      块是从**旧文本**切出来的，重抽不重切就等于索引还指着旧文本。
    """
    if only is None:
        单块 = conn.execute(
            "SELECT paper_id, MIN(seq) s, COUNT(*) n FROM chunks "
            "GROUP BY paper_id HAVING n = 1").fetchall()
    else:
        白 = {only} if isinstance(only, str) else set(only)
        单块 = []
        for pid in sorted(白):
            r = conn.execute(
                "SELECT paper_id, MIN(seq) s, COUNT(*) n FROM chunks "
                "WHERE paper_id=? GROUP BY paper_id", (pid,)).fetchone()
            if r is not None:
                单块.append(r)
            else:
                # 没有旧块 = 新论文，直接按 0 块进计划（下方会重新 INSERT）
                单块.append({"paper_id": pid, "s": -1, "n": 0})
    跳过 = {"已有全文索引": 0, "无本地全文": 0, "文件不在": 0, "全文读不出": 0,
            "全文切不出块": 0}
    plan = []
    for r in 单块:
        pid = r["paper_id"]
        row = conn.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
        if row is None:
            跳过["无本地全文"] += 1
            continue
        try:
            meta = json.loads(row["meta_json"]) if row["meta_json"] else {}
        except (TypeError, ValueError):
            meta = {}
        local = meta.get("local_txt")
        if not local:
            跳过["无本地全文"] += 1
            continue
        p = Path(local)
        if not p.is_file():
            跳过["文件不在"] += 1
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            跳过["全文读不出"] += 1
            continue
        if not text.strip():
            跳过["全文切不出块"] += 1
            continue
        pieces = chunker(text)
        if not pieces:
            跳过["全文切不出块"] += 1
            continue
        old = conn.execute("SELECT text FROM chunks WHERE paper_id=?", (pid,)).fetchone()
        plan.append((pid, old["text"] if old else "", pieces, len(text)))
        if limit and len(plan) >= limit:
            break
    # 已经被全文索引过的（多块）论文，明确记一笔
    多块 = conn.execute(
        "SELECT COUNT(*) FROM (SELECT paper_id FROM chunks "
        "GROUP BY paper_id HAVING COUNT(*) > 1)").fetchone()[0]
    跳过["已有全文索引"] = 多块
    return plan, 跳过


def _会连带删除的向量数(conn, plan):
    """删块会级联删 embeddings。**先把代价打出来再动手。**

    本库 embeddings 是空的，但别人的库未必 —— 静默删掉用户辛苦建的
    向量索引，是比「召回变差」严重得多的损失。
    """
    if not plan:
        return 0
    ids = [p[0] for p in plan]
    qs = ",".join("?" * len(ids))
    return conn.execute(
        "SELECT COUNT(*) FROM embeddings WHERE chunk_id IN "
        "(SELECT id FROM chunks WHERE paper_id IN (%s))" % qs, ids).fetchone()[0]


def print_report(plan, 跳过, 向量数, dry_run=True):
    新块 = sum(len(p) for _pid, _o, p, _n in plan)
    sec = sum(1 for _p, _t, pieces, _n in plan for x in pieces if x[1])
    旧字 = sum(len(o) for _p, o, _pieces, _n in plan)
    新字 = sum(len(x[2]) for _p, _o, pieces, _n in plan for x in pieces)
    print("=" * 68)
    print("  全文灌索引        %s" % ("（DRY RUN，未写任何东西）" if dry_run else ""))
    print("=" * 68)
    print("  会追加的论文     : %d 篇（每篇**保留**原摘要卡，后面接 N 块全文）"
          % len(plan))
    print("  块数             : %d → %d（其中 %d 张摘要卡原样保留）"
          % (len(plan), 新块 + len(plan), len(plan)))
    print("  正文字数         : %.1f 万 → %.1f 万 (%.0fx)"
          % (旧字 / 1e4, 新字 / 1e4, 新字 / 旧字 if 旧字 else 0))
    print("  section 非空     : %d / %d = %.0f%%"
          % (sec, 新块, 100.0 * sec / 新块 if 新块 else 0))
    print("  跳过多块论文     : %d（追加之后再跑一次就落在这里 ⇒ 天然幂等）"
          % 跳过.get("已有全文索引", 0))
    for k in ("无本地全文", "文件不在", "全文读不出", "全文切不出块"):
        if 跳过.get(k):
            print("  跳过 %-12s : %d" % (k, 跳过[k]))
    if 向量数:
        print("\n  ℹ 库里现有 %d 条 embedding。追加**不删块**，所以旧向量不丢；"
              "但它们仍指向旧的摘要卡，覆盖不到新灌的全文块 —— "
              "要用向量腿检索全文，需要重算这批块的向量。" % 向量数)
    names = {}
    for _p, _t, pieces, _n in plan:
        for x in pieces:
            if x[1]:
                names[x[1]] = names.get(x[1], 0) + 1
    if names:
        print("\n  认出的小节名（前 8）: %s"
              % ", ".join("%s(%d)" % (k, v)
                          for k, v in sorted(names.items(), key=lambda kv: -kv[1])[:8]))
    # 逐篇跨度：太长说明这份全文切出来是垃圾块，值得先看一眼
    if plan:
        跨度 = [len(p) for _p, _o, p, _n in plan]
        print("  每篇块数         : 最小 %d / 中位 %d / 最大 %d"
              % (min(跨度), sorted(跨度)[len(跨度) // 2], max(跨度)))
        # 单篇块数极端偏多的会**挤占 top_k**：一次检索回 10 条，
        # 其中 8 条来自同一篇长文，别的论文根本没机会出现。
        # 这是「开不开全文回填」最该先看的数，所以点名列出而不是只给最大值。
        最多 = sorted(plan, key=lambda x: -len(x[2]))[:5]
        if 最多[0] and len(最多[0][2]) > 3 * sorted(跨度)[len(跨度) // 2]:
            print("\n  ⚠ 块数最多的 5 篇（会挤占 top_k，检索时可能整屏都是同一篇）：")
            for pid, _o, pieces, 字 in 最多:
                print("      paper_id=%-6s %4d 块 / 全文 %6.1f KB"
                      % (pid, len(pieces), 字 / 1024))


def apply_plan(conn, plan, paper_ids=None):
    """把全文块**追加**到每篇论文已有的摘要卡之后。

    ⚠⚠ 2026-10-02 **这里是修一个真事故**：初版是「删掉旧块再写新的」
      （`DELETE FROM chunks WHERE paper_id=?` + 重新 INSERT 全部块），
      于是**摘要卡被全文块顶掉了**。实测后果不是「少了个功能」，是
      **中文检索整体失效**：

          查询              初版（替换）    修正前真实库    修正后
          注意力机制            3 条  →        0 条        3 条
          图神经网络            3 条  →        0 条        3 条
          联邦学习              3 条  →        0 条        3 条
          transformer attention 3 条  →        3 条        3 条

      原因：DPR/arXiv 的**摘要卡是中文**（实测 837 块 100% 含非 ASCII），
      而 arXiv **全文是英文**。`cjk_segment()` 让中文查询去匹配汉字，
      英文全文里根本没有那些汉字 ⇒ 中文查询全灭。
      英文查询照样能回，所以**只测英文根本发现不了**。

    ⇒ 摘要卡与全文是**两份不同的数据**（前者来自元数据源，后者来自
      PDF 抽取），用一份换另一份是数据丢失，不是「索引升级」。
      正确做法是追加：摘要卡继续当 chunk 0，全文块接在它后面。
      顺带好处是中文摘要（往往带关键词、影响面最广）仍然可被中文查询命中。

    幂等性靠的是调用方那道「只动当前恰好 1 块」的门槛：
    追加之后每篇都不止 1 块，再跑一次自然跳过。

    ⚠⚠ 但 `--paper-id` **恰好绕过了那道门槛**（白名单里的论文块数正常，
    本来就该被 `HAVING n = 1` 挡掉），于是「再跑一次自然跳过」不成立 ——
    **每跑一次就追加一遍**。2026-10-06 实测：对同一篇连跑 4 次，
    块数从 22 → 90，正文被重复索引 4 份。
    ⇒ 白名单路径必须**显式删掉上一轮追加的块**再写，且**只删 `seq > 0`**：
    `seq = 0` 是中文摘要卡（见上面的事故记录），删了就中文检索全灭。
    """
    done = 0
    for pid, _old, pieces, _n in plan:
        if paper_ids and pid in paper_ids:
            # ⚠ 白名单路径必须**先删**上一轮追加的全文块，否则每跑一次追加一遍。
            #   只删 seq>0：seq=0 是中文摘要卡，删了中文检索全灭（见 docstring 事故）。
            #   FTS 行跟着块 id 一并清（下面按新块重建，孤儿行由自检兜住）。
            stale = conn.execute(
                "SELECT id FROM chunks WHERE paper_id=? AND seq>0", (pid,)
            ).fetchall()
            for (cid,) in stale:
                fts_delete_chunk(conn, cid)
                conn.execute("DELETE FROM embeddings WHERE chunk_id=?", (cid,))
                conn.execute("DELETE FROM chunks WHERE id=?", (cid,))
            print("  %s：删掉上一轮的 %d 个全文块后重写"
                  % (pid, len(stale)), flush=True)
        # 已有块的 seq 上界。全库 seq 不唯一（没有 UNIQUE 约束），
        # 所以只按本篇取，不动别的论文。
        base = conn.execute(
            "SELECT COALESCE(MAX(seq), -1) FROM chunks WHERE paper_id=?", (pid,)
        ).fetchone()[0]
        for i, (_seq, section, ctext) in enumerate(pieces):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)", (pid, base + 1 + i, ctext, section, len(ctext) // 4))
            # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
            #   它按 `chunks_fts` 的**形状**选语句（普通 / external content），
            #   并**显式给 rowid = chunk_id**（FTS 自分配的 rowid 与 chunk_id
            #   不相等 ⇒ `WHERE rowid IN (...)` 会取回**别的块**
            #   ⇒ 「精确命中」标签挂错；对齐后省 0.37 s/次）。
            fts_insert_chunk(conn, cur.lastrowid, ctext, pid)
        done += 1
        if done % 50 == 0:
            conn.commit()
            print("  …已追加 %d 篇" % done, flush=True)
    conn.commit()
    return done


def verify(conn, 期望新增=None):
    """写完立刻自检 —— 「跑完了」不等于「结果对」。"""
    total, sec = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN section IS NOT NULL AND section<>'' THEN 1 "
        "ELSE 0 END) FROM chunks").fetchone()
    # ⚠⚠ 2026-10-20：这个数是**索引里有几条**，不是「内容表有几行」。
    #   external content 形状下两者不是一回事 ⇒ 拿 COUNT 当「索引行数」
    #   会让下面那句 `fts == total` **恒成立** ⇒ 自检的「不一致」永不响。
    fts = fts_index_count(conn)
    # ⚠ 2026-10-02 换掉原来的 LEFT JOIN。那条在 51124 块的真实库上跑了
    #   280 秒没出来（chunks_fts 是虚表、chunk_id 是 UNINDEXED 列 ⇒ O(n²)），
    #   当时差点把一次**已经提交成功**的回填误判成失败 ——
    #   挂住的是紧随其后的这条自检，不是写入。
    #   为什么不能就地改写成 NOT IN / NOT EXISTS：两种写法在同一个库上
    #   实测同样挂死（SQLite 对虚表逐行重扫而不物化子查询）。
    #   正确做法与全部实测数字见 db.fts_orphan_count 的 docstring。
    orphan = fts_orphan_count(conn)
    print("\n  自检")
    print("    chunks 块数        : %d" % total)
    print("    chunks_fts 行数   : %d" % fts)
    # 口径必须写清：这里是**全库** section 覆盖率（含未被替换的摘要卡，
    # 它们的 section 本来就是空的），与报告里「新块」的 section 非空率
    # 不是同一个数。2026-10-02 两个数并排出现却不标口径，正是本轮
    # 在反复消灭的那类歧义。
    print("    section 覆盖率     : %.0f%%（全库口径，含未被替换的摘要卡）"
          % (100.0 * sec / total if total else 0))
    print("    没有 FTS 行的块    : %d %s"
          % (orphan, "✓" if orphan == 0 else "✗ 不一致！"))
    ok = (orphan == 0 and fts == total)
    if 期望新增 is not None and total != 期望新增:
        ok = False
        print("    期望块数          : %d，实际 %d ✗" % (期望新增, total))
    print("    结论              : %s" % ("一致 ✓" if ok else "**不一致，需要查**"))
    return ok


def main():
    ap = argparse.ArgumentParser(
        description="把已落地的论文全文灌进索引（默认 dry-run）")
    ap.add_argument("--db", default=None, help="论文库路径（默认取 PAPERS_DB 或应用数据目录）")
    ap.add_argument("--apply", action="store_true",
                    help="真的写入。**不加这个就是 dry-run**")
    ap.add_argument("--backup", default=None, help="写入前的整库备份路径")
    ap.add_argument("--limit", type=int, default=None,
                    help="只处理前 N 篇（建议先小批量验检索）")
    ap.add_argument("--paper-id", action="append", default=None,
                    metavar="PID",
                    help="只处理指定论文（可重复）。⚠ 与 --limit 不同："
                         "这个是**白名单**，不会连带前面的篇目一起重切")
    args = ap.parse_args()

    from core.pull_state import current_db_path
    db_path = Path(args.db or current_db_path()).expanduser().resolve()
    if not db_path.is_file():
        print("找不到论文库: %s" % db_path, file=sys.stderr)
        return 2

    try:
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            plan, 跳过 = survey(conn, args.limit, only=args.paper_id)
            向量数 = _会连带删除的向量数(conn, plan) if plan else 0
    except sqlite3.DatabaseError as exc:
        print("无法读取论文库 %s：%s" % (db_path, exc), file=sys.stderr)
        return 2

    if not plan:
        print("没有可追加的论文（可能都已按全文索引过，或库里没有落地全文）")
        for k, v in 跳过.items():
            if v:
                print("  %s: %d" % (k, v))
        return 0
    print_report(plan, 跳过, 向量数, dry_run=not args.apply)

    if not args.apply:
        print("\n  这是 dry-run。加 --apply 才会真的写入。")
        print("  写入必须同时给 --backup <路径>：")
        print("    python3 scripts/papers/rechunk_fulltext.py --apply --backup <备份.db>")
        print("\n  ℹ 摘要卡会**原样保留**（它是中文的，删掉中文检索就全灭了），"
              "全文块接在它后面。")
        print("    建议先小批量：--apply --backup <备份.db> --limit 5")
        return 0

    if not args.backup:
        print("\n  ✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
        print("    索引可以从磁盘全文重建，但不该在没退路的情况下改用户的库。",
              file=sys.stderr)
        return 3

    bak = Path(args.backup).expanduser()
    if bak.exists():
        print("✗ 备份路径已存在，拒绝覆盖: %s" % bak, file=sys.stderr)
        return 3
    bak.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    # ⚠⚠ 2026-10-23（D62）：原来这里是 `conn.close()` + `shutil.copy2`
    #   ⇒ 「先关连接」只有在**没人还开着这个库**时才能保住 WAL 内容
    #   ⇒ ⇒ 后端跑着的时候，那份「备份」**不含**未 checkpoint 的提交
    #   ⇒ ⇒ 换成 `db.backup.safe_backup`：**在线备份 API** 取一致快照
    #   （**不必**关连接、也不怕别人开着）⇒ 备份不可用 ⇒ **不许**改库
    from db.backup import safe_backup
    if safe_backup(db_path, bak) is None:
        return 3

    with closing(open_rw(db_path)) as conn:
        print("\n  已备份到 %s" % bak)

        旧块 = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        # 追加语义：旧的摘要卡**一个都不删**，所以是纯加法。
        # 初版写的是 `旧块 - len(plan) + 新块`（替换语义），
        # 改成追加后忘了改这里 → 自检永远判「期望块数不符」返回 rc=1。
        # 症状能指回这一行，是因为自检把「期望」和「实际」都打出来了。
        期望 = 旧块 + sum(len(pieces) for _p, _o, pieces, _n in plan)
        # ⚠ 白名单路径是**替换**语义：上一轮追加的全文块会被先删掉
        #   （见 `apply_plan`）。期望值必须把删除量减掉，否则自检永远判
        #   「期望块数不符」返回 rc=1 —— 而那时其实是对的。
        白 = set(args.paper_id or [])
        if 白:
            将删 = sum(
                conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=? AND seq>0",
                             (pid,)).fetchone()[0]
                for pid, _o, _p, _n in plan if pid in 白)
            if 将删:
                print("  （白名单替换：预计删掉 %d 个旧全文块）" % 将删)
            期望 -= 将删
        done = apply_plan(conn, plan, paper_ids=白)
        print("  追加完成：%d 篇，%.1f 秒" % (done, time.time() - t0))
        if not verify(conn, 期望新增=期望):
            return 1
        print("\n  备份留在 %s —— 确认检索没问题之后再删。" % bak)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
