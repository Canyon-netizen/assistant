#!/usr/bin/env python3
# tests/indexer/test_mutation_guard.py
#
# 变异自测：证明 indexer/ 与 db/indexer/ 的守护用例**真的会因为实现被改回去
# 而变红**。全绿说明不了任何问题，除非能证明它还会红。
#
# 与 workflows/tests、tests/app/backend 那两份是**三份独立的**，不是一份：
# 被守护的源码不同（那边 engine.py / server.py，这边 search.py +
# incremental.py），而且各自原地改自己的源码。合成一份的话，一次运行要同时
# 动三个互不相干的文件，还原顺序一错就是半个仓库停在变异态。
#
# ⚠ 崩溃保护：本文件**原地改仓库源码**。进程被 kill / 断电时 finally 不执行，
#   仓库就永久停在变异态，症状极阴（别的测试全红，看起来像代码坏了，
#   实际只是自测没还原）。所以改动前先落 .bak，任何一次进入本文件都先自愈。
"""索引与检索行为的变异自测。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SEARCH = ROOT / "indexer" / "search.py"
_INCR = ROOT / "db" / "indexer" / "incremental.py"
_MIGRATE = ROOT / "db" / "migrate.py"
# ⚠⚠ 2026-10-20 第八轮：FTS 的写入语句搬进了 `db/fts_shape.py`
# （`chunks_fts` 有了**两种形状**，语句要按形状选）⇒ 变异点也跟着搬。
_FTS_SHAPE = ROOT / "db" / "fts_shape.py"

TARGETS = {
    _SEARCH: _SEARCH.with_suffix(".py.mutationbak"),
    _INCR: _INCR.with_suffix(".py.mutationbak"),
    _MIGRATE: _MIGRATE.with_suffix(".py.mutationbak"),
    _FTS_SHAPE: _FTS_SHAPE.with_suffix(".py.mutationbak"),
}


def _heal_if_left_mutated():
    for src, bak in TARGETS.items():
        if bak.exists():
            src.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()


_heal_if_left_mutated()


# (被测文件, 变异名, 目标源文件, 锚点, 替换成)
MUTATIONS = [
    # ── indexer/search.py ──
    ("tests/indexer/test_search_relaxed.py", "has_embeddings不再看model",
     _SEARCH,
     '                    "SELECT 1 FROM embeddings WHERE model=? LIMIT 1",\n'
     '                    (self.embed_model,)).fetchone())',
     '                    "SELECT 1 FROM embeddings LIMIT 1").fetchone())'),

    # ⚠ 2026-10-03：这条变异原本打的是 **Python 回退循环**里那三行。
    # 上了 numpy 矩阵路径之后，那段循环在有 numpy 的环境里是**死代码**
    # ⇒ 变异打上去，`test_search_relaxed.py` 照样全绿（实测）。
    #
    # 「未判红」在这里是二义的：可能是判据没牙齿，也可能是变异打偏了。
    # 查下来是后者 —— 锚点还在、替换也生效，是**打在被 numpy 取代的那段上**。
    # ⇒ 拆成两条：一条守活的矩阵路径，一条守降级路径。
    #    只重指锚点、不补降级那条，等于宣布「降级时可以不跳过维度」。
    #
    # ⚠⚠ 2026-10-09 重指这两条（fp16 改造）。**性质变了，必须记下来**：
    #   锚点从 `len(blob) // 4 == qdim` 变成
    #   `rdim == qdim and _embed_codec.blob_matches_dim(blob, rdim)`。
    #   改动前后的**红法不一样**：
    #     · 改动前：维度不符的行漏过筛选 → `_cosine` 记 0 分 →
    #       混进 top-N（这就是 2026-10-01 那个 bug 的形状）。
    #     · 改动后：筛选与解包**共用同一个有效性条件**
    #       （`unpack_np` 用 `count=dim`、`unpack` 用 `blob_dtype`，两者
    #        对不上长度都会**抛错**）⇒ 漏过筛选的行根本走不到打分，
    #        变红的形式是**下游解包报错**，不是「安静地算错」。
    #   ⇒ 仍然守的是同一件事（维度不符的行不许进结果集），且守得更死；
    #     但它**不再**是「跳过 vs 记 0 分」那条 bug 的行为级回归台。
    #     那条现在由下面新增的 `fp16行又被当成维度不符` /
    #     `降级路径也不认fp16` 以**干净语义红**的方式守着。
    ("tests/indexer/test_search_relaxed.py", "维度不符不再跳过",
     _SEARCH,
     "            keep = [(cid, blob) for cid, blob, rdim in rows\n"
     "                    if rdim == qdim and _embed_codec.blob_matches_dim(blob, rdim)]",
     # ⚠ 变异体保留 3 元组形状：**不是** `list(rows)`。
     #   rows 现在是 `(cid, blob, dim)` 三元组，`list(rows)` 会让下游
     #   `for i, (_cid, blob) in enumerate(keep)` 直接抛 ValueError ——
     #   那样变红的原因是「形状对不上」，与「维度没被拦」无关。
     #   守测试时要守**性质**，不能守**崩溃**。
     "            keep = [(cid, blob) for cid, blob, rdim in rows]"),

    ("tests/indexer/test_vector_search_fast.py", "降级路径也不再跳过维度",
     _SEARCH,
     "            if rdim != qdim or not _embed_codec.blob_matches_dim(blob, rdim):\n"
     "                skipped += 1\n"
     "                continue",
     "            if False:\n"
     "                skipped += 1\n"
     "                continue"),

    # ── fp16：维度对得上的 fp16 行**不许被当成维度不符** ──
    # 这两条是 2026-10-09 新加的，也是上面两条重指后**缺口**的补齐：
    # `len(blob) // 4` 只认 fp32，fp16 行（dim*2 字节）会被**静默跳过**。
    # 与上面两条方向相反 —— 上面守「不该进的别进」，这两条守
    # 「该进的别被赶出去」；症状是候选无声变少，体检按块数算覆盖率
    # 也查不出来。变异体就是**改回 `len(blob) // 4` 那个旧写法**。
    ("tests/indexer/test_search_relaxed.py", "fp16行又被当成维度不符",
     _SEARCH,
     "if rdim == qdim and _embed_codec.blob_matches_dim(blob, rdim)]",
     "if len(blob) // 4 == qdim]"),

    ("tests/indexer/test_vector_search_fast.py", "降级路径也不认fp16",
     _SEARCH,
     "if rdim != qdim or not _embed_codec.blob_matches_dim(blob, rdim):",
     "if len(blob) // 4 != qdim:"),

    ("tests/indexer/test_search_version_dedup.py", "同篇多块又被折成一条",
     _SEARCH,
     "            if ver == best_ver[key]:\n"
     "                groups[key].append(r)\n"
     "                r[\"_ver\"] = ver",
     "            if not groups[key]:\n"
     "                groups[key].append(r)\n"
     "                r[\"_ver\"] = ver"),

    # ⚠ 2026-10-02 移除的条目：「非arXiv又被折成一条」
    #   （原变异 = 把 `key = ... if m else "#chunk#%s" % chunk_id` 退回成
    #     `key = self._base_paper_id(raw_id)`）
    #
    #   为什么它不再有区分力：2026-10-02 把去重改成分组式之后，
    #   非 arXiv 的 `ver` 恒为 0，于是 `ver == best_ver[key]` **恒成立**，
    #   所有块都会被 `groups[key].append(...)` 收下 —— 折成一条这件事
    #   **光靠 `#chunk#` 分支之外就不成立了**。换句话说两条写法在全部输入上
    #   等价，变异体已经杀不动任何断言。
    #
    #   「造不出能区分的输入 = 变异体等价」时该换守卫，而不是继续找输入。
    #   `#chunk#` 分支仍留在生产代码里（它是对 docstring 意图的显式表达，
    #   且 `test_自测本身不留残骸` 钉着它在），但不再为它挂一个假的变异。
    #   真正被守的行为换成上面那条「同篇多块又被折成一条」。

    ("tests/indexer/test_search_version_dedup.py", "高版本来了旧块不清空",
     _SEARCH,
     "            elif ver > best_ver[key]:\n"
     "                # 更高版本出现了：先前那一版的块全部作废（不是\"再收一条\"）\n"
     "                best_ver[key] = ver\n"
     "                groups[key] = []",
     "            elif ver > best_ver[key]:\n"
     "                best_ver[key] = ver"),

    # ── db/indexer/incremental.py ──
    ("tests/indexer/test_incremental_honesty.py", "embedding失败又返回随机向量",
     _INCR,
     "        print(f\"[incremental] embedding 失败（{type(e).__name__}: {e}）—— 本篇走纯 FTS\")\n"
     "        return None",
     "        import random\n"
     "        return [random.random() for _ in range(EMBED_DIM)]"),

    ("tests/indexer/test_incremental_honesty.py", "FTS又写裸文本不cjk分段",
     _FTS_SHAPE,
     # ⚖⚠ 2026-10-20：**变异点也搬了家**。
     # 第七轮时锚点在 `db/indexer/incremental.py` 的那句 INSERT 上；
     # 第八轮把写入收进 `db/fts_shape.fts_insert_chunk()`
     # （因为 `chunks_fts` 有了**两种形状**，语句要按形状选）
     # ⇒ 锚点跟着搬到**分段真正发生的那一行**。
     # ⚖ 这次搬锚点顺带救活了一条**恒绿**的判据：
     #   旧判据读 `chunks_fts.text` 看有没有空格 ⇒ external content 形状下
     #   那一列读出来的是**内容表里的原文** ⇒ 恒绿 ⇒ 变异打上去也不红。
     #   判据已改成**问行为**（用分段后的短语查，命中才算）。
     "    seg = cjk_segment(text)",
     "    seg = text"),

    ("tests/indexer/test_incremental_honesty.py", "重索引不删旧FTS行",
     _INCR,
     # ⚖⚠ 2026-10-20 第八轮：删除语句搬进了 `db.fts_shape.fts_delete_paper()`
     # ⇒ 锚点跟着搬（**且它现在还多背一件事**：必须**先于**删 chunks）。
     "    fts_delete_paper(conn, pid)\n",
     ""),

    # ── db/migrate.py：空值覆盖真值 / NOT NULL 崩溃 ──
    ("tests/db/test_migrate_no_data_loss.py", "title又被空串覆盖",
     _MIGRATE,
     "                     title=COALESCE(NULLIF(excluded.title, ''), papers.title),\n"
     "                     abstract=COALESCE(NULLIF(excluded.abstract, ''), papers.abstract),",
     "                     title=excluded.title,\n"
     "                     abstract=excluded.abstract,"),
    ("tests/db/test_migrate_no_data_loss.py", "title为null又崩掉整次迁移",
     _MIGRATE,
     '                (str(pid), str(p.get("title") or ""), str(p.get("abstract") or ""),',
     '                (str(pid), p.get("title", ""), p.get("abstract", ""),'),
    ("tests/db/test_migrate_no_data_loss.py", "坏行又被静默吞掉",
     _MIGRATE,
     "                n_bad_json += 1\n                continue",
     "                continue"),

    ("tests/indexer/test_incremental_honesty.py", "0chunk也记index_hash",
     _INCR,
     "        conn.commit()\n        return pid, 0",
     "        conn.execute(\"UPDATE papers SET meta_json=? WHERE id=?\",\n"
     "                     (json.dumps({\"index_hash\": _get_file_hash(pdf_path)}), pid))\n"
     "        conn.commit()\n        return pid, 0"),
]


def _run(target_test):
    import subprocess
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(target_test), "-q",
         "-p", "no:cacheprovider", "--no-header"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize(
    "target_test,name,src,new,old",
    [(t, n, s, a, b) for (t, n, s, a, b) in MUTATIONS],
    ids=[m[1] for m in MUTATIONS],
)
def test_变异自测_改回旧实现_必须有用例变红(target_test, name, src, new, old):
    bak = TARGETS[src]
    original = src.read_text(encoding="utf-8")
    mutated = original.replace(new, old, 1)
    assert mutated != original, "变异锚点已失效，源码结构变了：%s" % name
    try:
        bak.write_text(original, encoding="utf-8")
        src.write_text(mutated, encoding="utf-8")
        code, out = _run(ROOT / target_test)
    finally:
        src.write_text(original, encoding="utf-8")
        if bak.exists():
            bak.unlink()
    # 还原后必须重新变绿，否则「刚才红过」可能只是文件被写坏了
    back, back_out = _run(ROOT / target_test)
    assert back == 0, ("还原源码后仍然不是全绿，测试本身有问题：\n%s"
                       % back_out[-2000:])
    assert code != 0, ("把「%s」改回旧实现后依然全绿 —— "
                       "说明这些断言没在守这个行为" % name)


def _residue_failures(texts, baseline=None):
    """检查「源码没有停在变异态」，返回问题清单（空 = 干净）。

    ⚠⚠ 2026-10-09 把判据从「`new` 在不在」改成「**`new` 的出现次数
    是不是变少了**」。原因是实测撞出来的：

        `维度不符不再跳过` 的锚 = 「keep = …\n<if rdim == qdim and …]>」
        `fp16行又被当成维度不符` 的锚 = 「if rdim == qdim and …]>」   ← 前者的**子串**

      两条变异打的是**同一行**（这是合理的：一个「整条筛选被摘掉」、
      一个「筛选退回 fp32-only」，本来就是两种坏法）。于是给后者打上变异时，
      前者的锚连坐消失、后者自己的锚却因为文件里**还有第二处相同文本**
      而仍然「存在」⇒ 只报得出前者。

      只看「在不在」在这里必然判错：同一个字符串在文件里出现 N 次时，
      替换掉其中一处，「还在」≠「没被动过」。按**次数**比才是同一个问题的答案。

    ⚠ `baseline` 是干净源码的同一份 texts；不传就拿 texts 自己当基准
      （自测「干净源码就该零报告」时两者相同，差值恒为 0）。
    """
    base = baseline if baseline is not None else texts
    bad = []
    for target_test, name, src, new, old in MUTATIONS:
        if old and new in old:
            # old 是 new 的超集 ⇒ 变异体里 new 仍是 old 的子串，
            # 次数判不出来，只能查 old 不在
            if old in texts[src]:
                bad.append("「%s」：`old` 锚点还在 %s 里（old ⊇ new，"
                           "只能查 old）—— 可能停在变异态，对应 %s"
                           % (name, src.name, target_test))
        else:
            n_before = base[src].count(new)
            n_now = texts[src].count(new)
            if n_now < n_before:
                bad.append("「%s」的 `new` 锚点在 %s 里从 %d 处降到 %d 处"
                           "（可能停在变异态，对应 %s）"
                           % (name, src.name, n_before, n_now, target_test))
    for src, bak in TARGETS.items():
        if bak.exists():
            bad.append("遗留了 %s，说明上次自测没跑完" % bak)
    return bad


def test_自测本身不留残骸():
    """**逐条从 `MUTATIONS` 推导**，不是手写另一组字符串。

    ## 为什么改成推导（2026-10-05 实测打出来的）

    这一版原来是 11 条手写 `assert "…" in src`。拿它与 `MUTATIONS` 对表，
    **13 条变异里 5 条一条都没被覆盖**：

        维度不符不再跳过          ← **就是真实漏出去的那一条**
        同篇多块又被折成一条
        高版本来了旧块不清空
        embedding失败又返回随机向量
        0chunk也记index_hash

    2026-10-05 真的漏过一次：`make test-all` 跑完之后
    `indexer/search.py:1317` 停在

        keep = list(rows)          ← 维度过滤被摘掉

    而 `tests/indexer` 3 条红正确报警，抓住它的**不是**这条残骸自测
    —— 它当时断言的是 `if len(blob) // 4 != qdim:`，那是文件里
    **另一个位置**（降级路径）的字符串，`keep = list(rows)` 残留时
    它照样在 ⇒ **照样绿**。

    ⚠ **手写 = 与被检查物不同源**：改代码的人不会同时改检查，
      改检查的人也不知道自己漏了几条。**对表才知道漏了 5 条。**

    同一张表还查出**反向的问题**：3 条手写断言
    （`"#chunk#%s"` / `"index_failed"` / `if vector_hits:`）
    **不对应任何现存变异** —— 它们是孤立的生产代码检查，
    保留（见下），但必须标清楚它们**不是**残骸自测，
    否则下一次对表的人会以为覆盖是完整的。

    ## 判据的形状

    每条变异断言 **`new` 锚点存在**。**不**断言 `old` 不存在 ——
    有些 `old` 是极短的通用串，源码别处本来就有：

        坏行又被静默吞掉   old = "                continue"

    `migrate.py` 里 `continue` 多得很，断言「它不存在」会当场误报。
    `new` 锚点带足够上下文（`n_bad_json += 1\\n                continue`），
    残留时它必然消失 ⇒ **只查 `new` 就足够，且不会误报**。
    """
    texts = {p: p.read_text(encoding="utf-8") for p in TARGETS}
    bad = _residue_failures(texts)
    assert not bad, "源码可能停在变异态：\n" + "\n".join(bad)

    # ── 以下三条**不是**残骸自测（不对应任何 MUTATIONS 里的变异）──
    # 它们钉的是生产代码里的具体写法，保留是因为那几处一旦被「顺手清理」
    # 掉就是行为改变，但它们查不出「本轮自测有没有还原干净」。
    s = texts[_SEARCH]
    assert '"#chunk#%s"' in s, (
        "search.py 的非 arXiv 折叠键没了（2026-10-02 起它的变异已移除，"
        "这条保留为生产代码检查，**不是**残骸自测）")
    assert "if vector_hits:" in s, "search.py 的 source 又改回按 qvec 判了"
    assert '"index_failed"' in texts[_INCR], \
        "incremental.py 不记 0 chunk 的失败原因了"


def test_残骸自测能抓住变异态():
    """⚠⚠ 这条是「残骸自测自己的牙齿」。

    上一版**没有**这条，于是「残骸自测覆盖不全」这件事一直没人知道 ——
    实测 5/13 的变异没有覆盖，而真正漏出去的那一条恰好在没覆盖的那 5 条里。

    做法：把每条变异应用到**内存副本**上（不碰磁盘），断言
    `_residue_failures` 报得出**那一条**。
    ⇒ 两条性质一起验：
      ① 干净源码 ⇒ 零报告（`test_自测本身不留残骸` 验的）
      ② 任意一条变异 ⇒ 恰好报出它
    """
    texts = {p: p.read_text(encoding="utf-8") for p in TARGETS}
    assert not _residue_failures(texts), "干净源码就报问题，判据本身有问题"

    for target_test, name, src, new, old in MUTATIONS:
        mutated = dict(texts)
        mutated[src] = texts[src].replace(new, old, 1)
        assert mutated[src] != texts[src], (
            "变异锚点已失效，源码结构变了：%s" % name)
        # ⚠ baseline 必传：判据现在按**出现次数**比，
        #   不给基准就等于拿变异态跟自己比（差值恒 0 ⇒ 恒绿）。
        bad = _residue_failures(mutated, baseline=texts)
        assert bad, (
            "把「%s」改成变异态之后，残骸自测**一条都没报** —— "
            "它查不出自己声明的变异" % name)
        assert any(name in b for b in bad), (
            "报出来的不是「%s」这一条：%s" % (name, bad))
