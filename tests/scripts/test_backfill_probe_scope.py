"""长块容量自证的**报告范围**（2026-10-07）。

## 既有判据（K3/K4）漏掉的那一层

`tests/scripts/test_backfill_embeddings.py` 的 K3/K4 验的是**两条分支**：
「真截断要报出来」/「没截断要报通过」。它们**不验报告的范围**。

## 缺口：报告把 1 个样本的性质推广到了全体

`probe_long_chunk_capacity` 取**真库最长的那条真实块**试打一次，
再把结论推广开：

    "⇒ 本轮回填里**所有长块的向量都是半截的**，换口径后要全部重算。"
    "⇒ ...再对长块重算（--reembed --min-chars 2000）。"

⚠⚠ 真库实测（23804 字符那条最长块 → 最终只吃到 2000 字符）：

| 判据口径 | 块数 | 该不该重算 |
|---|---|---|
| 报告暗示的「> 2000 字符」 | **3416** | ❌ 绝大多数不需要 |
| 真正受影响的「> 8000 字符」 | **54** | ✅ 只有这 54 个 |

差 **63 倍**。根因是把「那条最长块被截到 2000」当成了「2000 字符以上都不行」——
而阶梯 `TRUNCATION_LADDER=(8000,2000,800,500)` 里，**2000 档其实是通过的**
（降级链是 8000→2000，2000 成功）。真正被拒的是 **8000 档**，
所以只有 `clip(t,8000)` 会真的动到的块（即 `length > 8000`）才受影响。

⇒ 这与本项目治过无数次的形状一致：**把个别量级当成分界线**。

## 每条判据的「什么样的坏数据能让它变红」

| 判据 | 变异 | 方向 |
|---|---|---|
| R1 降级到 2000 ⇒ 受影响按 **>8000** 算 | 按 clipped_at 当分界 | 正控 |
| R2 受影响块数与真实计数**一致** | 写死一个数 | 正控 |
| R3 降级到 800 ⇒ 受影响按 **>2000** 算 | 固定用 8000 | 正控 |
| R4 无受影响块 ⇒ 不许劝人重算 | 无条件劝重算 | 负控 |
| R5 措辞不得出现「所有长块」 | 保留笼统措辞 | 负控 |
| R6 必须声明「只对将来回填有效」 | 删掉该声明 | 正控 |

⚠ R1/R3 的桩是**数学上可区分**的：库里放 3 个 9000 字符块 + 10 个 2500 字符块，
  >8000 ⇒ 3，>2000 ⇒ 13，>8000 的「下一档」逻辑错一步就会算出 13。
  桩按 `clipped_at` 固定返回（模拟端点拒收该档），不是「恒截断」——
  恒截断的桩在数学上不可能存在（短块的 `clipped_at` 不会小于自身长度）。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.papers.backfill_embeddings as bf  # noqa: E402


def _lib(tmp_path, name, n_long, long_len, n_short, short_len, n_with_vec=0):
    conn = sqlite3.connect(str(tmp_path / name))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    for i in range(n_long):
        conn.execute("INSERT INTO chunks(id,text) VALUES(?,?)",
                     (i + 1, "长" * long_len))
    for i in range(n_short):
        conn.execute("INSERT INTO chunks(id,text) VALUES(?,?)",
                     (1000 + i, "短" * short_len))
    # ⚠ 2026-10-12：`embeddings` 表也要建，而且**要有与块数不同的行数**。
    #   报告要报「已有向量里有多少是半截的」——若 fixture 里「有向量的块数」
    #   恰好等于「受影响块数」，这个断言就**没有分辨力**（恒等于它）。
    #   ⇒ n_with_vec 必须跨过分界线，让两个数不等。
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, vector BLOB)")
    for i in range(n_with_vec):
        conn.execute("INSERT INTO embeddings(chunk_id, vector) VALUES(?, ?)",
                     (i + 1, b"\x00" * 8))
    conn.commit()
    return conn


def _stub(monkeypatch, clipped_at):
    import core.embed_limits as real

    def f(url, model, text, timeout=120, oai=False, **kw):
        # ⚠ 固定返回同一档 = 模拟「端点拒收该档以上」。不是恒截断：
        #   真实后端对短块不可能报 clipped_at < len(text)。
        return [0.0] * 4, clipped_at, ""
    monkeypatch.setattr(real, "embed_one", f)


def _run(monkeypatch, conn, clipped_at):
    _stub(monkeypatch, clipped_at)
    return "\n".join(bf.probe_long_chunk_capacity(
        "http://x", "bge-m3", True, 60, conn))


def _affected(txt):
    """从报告里抽出「受影响分界长度」与「块数」。

    ⚠⚠ 第一版这里直接 `assert "13" not in txt` —— 而 `"13"` 里**含有** `"3"`
    ⇒ 断言互相打架。子串包含是最容易骗过自己的判据写法。
    ⇒ 改成把两个数字**抽出来**比，子串关系不再有发言权。
    """
    import re
    # ⚠ 2026-10-12：报告措辞改成 `LENGTH(text) > N`，这里**同时**认新旧两种。
    #   ⚠⚠ 只改**抽取规则**，不改期望值 —— 两件事在 diff 里必须分开可见，
    #   否则就成了「改判据让它匹配实现」。
    # ⚠⚠⚠ 那个 `\s*`（反引号与「的块共」之间）是**踩出来的**：
    #   第一版漏了它 ⇒ 正则返回 None，而**实现输出完全正确**
    #   ⇒ 症状看起来像「实现没改」，极易往错的方向查。
    #   ⚠ 判别式：**断言消息里打印的实际输出 ≠ 手工跑实现的输出**
    #      ⇒ 问题在抽取层，不在实现层。
    m = re.search(r"(?:长度\s*>\s*(\d+)\s*字符的块共|`LENGTH\(text\)\s*>\s*(\d+)`"
                  r"\s*的块共)\s*\*\*(\d+)\s*个\*\*", txt)
    if not m:
        return None
    return int(m.group(1) or m.group(2)), int(m.group(3))


def test_R1_降级到2000时受影响按_2000_算(tmp_path, monkeypatch):
    """降级链 8000→2000 ⇒ **实际送进后端的是 clip(t,2000)** ⇒ 受影响是 >2000。

    ⚠⚠ 2026-10-12 **推翻了这一条原先的期望值**（原为 `(8000, 3)`，理由是
    「被拒的是 8000 档」）。推翻依据是**实测**，不是推理：
    `tests/scripts/test_embed_limits_sent_length.py::test_m3_…` 桩了
    `core.embed_limits._post`，数出真实发出的字节长度是 `[8000, 2000]`
    ⇒ 9000 字符的块最终**只用了前 2000 字符**算向量，
    ⇒ 它与那 10 个 2500 字符的块**同样是半截的**。

    ⚠⚠ 旧值错在**默认了「clip 的 limit = 被拒档」**。
    真实代码 `embed_one` 在**每一档的循环第一行**重新 `clip(text, limit)`，
    成功那一档（`clipped_at`）就是实际送出去的字符上限。

    ⚠ 原 commit `84be6ce2` 说这会「差 63 倍」是真问题（真库 3290 vs 53），
    但结论反了：真库 `len>2000` = **3290** 才是受影响的，
    `len>8000` = **53** 是**没**受影响的。**它要避免的白花重算确实该避免**
    （重算走同一条阶梯、结果逐位相同），但那是**另一件事**，
    不该靠改「谁受影响」这个事实来达成。
    """
    conn = _lib(tmp_path, "r1.db", 3, 9000, 10, 2500)
    txt = _run(monkeypatch, conn, 2000)
    conn.close()
    got = _affected(txt)
    assert got == (2000, 13), (
        f"实际送进后端的是 clip(t,2000) ⇒ 应报 (2000, 13)；实际 {got}。\n{txt}")


def test_R3_降级到800时受影响按_800_算(tmp_path, monkeypatch):
    """降级链 8000→2000→800 ⇒ **实际送出去的是 clip(t,800)** ⇒ 受影响是 >800。

    ⚠ 2026-10-12 同 R1：原期望值 `(2000, 13)` 锁的是「被拒档」，已推翻为
    `(800, 13)`。⚠⚠ **块数 13 恰好不变**（库里没有 800~2000 之间的块），
    所以只把分界从 2000 改成 800 就足以让这条判据转红 ——
    ⚠ 这也说明「块数对」并不等于「分界对」，两者必须分别断言。
    """
    conn = _lib(tmp_path, "r3.db", 3, 9000, 10, 2500)
    txt = _run(monkeypatch, conn, 800)
    conn.close()
    got = _affected(txt)
    assert got == (800, 13), (
        f"实际送进后端的是 clip(t,800) ⇒ 应报 (800, 13)；实际 {got}。\n{txt}")


def test_R2_受影响块数与真实计数一致(tmp_path, monkeypatch):
    conn = _lib(tmp_path, "r2.db", 7, 12000, 20, 1000)
    txt = _run(monkeypatch, conn, 2000)
    conn.close()
    got = _affected(txt)
    assert got is not None and got[1] == 7, (
        f"真实有 7 个 >8000 字符的块，报告却给出 {got}：\n{txt}")


def test_R4_只有探针自己受影响时不劝人全量重算(tmp_path, monkeypatch):
    """库里有 1 个超长块（探针自己）+ 20 个短块 ⇒ 受影响恰好 1 个。

    ⚠ 第一版这里写「0 个受影响」，那是**数学上不可能**的：探针文本取的就是
    最长块，而「会截断」意味着它长于被拒的档 ⇒ 受影响块数必然 ≥ 1。
    判据自己算错，比实现有 bug 更难查 —— 它会把实现往错的方向拽。
    """
    conn = _lib(tmp_path, "r4.db", 2, 9000, 20, 1000)
    txt = _run(monkeypatch, conn, 2000)
    conn.close()
    got = _affected(txt)
    # ⚠ 这里**刻意用 2 而不是 1**：变异台架有一条「把受影响块数写死成 1」，
    #   fixture 若真实值也是 1，那条变异就撞上了 ⇒ 判据看似绿、实则没分辨力。
    assert got is not None and got[1] == 2, (
        f"受影响的就是那 2 个超长块（20 个短块不受影响），"
        f"实际 {got}：\n{txt}")
    for bad in ("所有长块", "全部重算"):
        assert bad not in txt, f"为了 2 个块劝人全量重算：\n{txt}"


def test_R5_措辞不得把个别当全体(tmp_path, monkeypatch):
    conn = _lib(tmp_path, "r5.db", 3, 9000, 10, 2500)
    txt = _run(monkeypatch, conn, 2000)
    conn.close()
    for bad in ("所有长块", "全部重算", "全截断"):
        assert bad not in txt, (
            f"报告出现笼统措辞「{bad}」⇒ 把一条探针的性质推广到全体：\n{txt}")


def test_R6_必须报出已有向量里有多少是半截的(tmp_path, monkeypatch):
    """⚠ 2026-10-12 改写：**从「承认做不到」升级成「真去测」**。

    原判据要求报告声明「本条只管将来回填，判不了已有向量的口径」——
    理由是 `embeddings` 表不记 `clipped_at`。那个**局限是真的**。

    ⚠⚠ 但现在报告直接查了库：

        ⇒ 其中 **N 个已经带向量** ⇒ 这些是**半截向量**
          （维度对、chunk_id 对得上，但语义只覆盖前 M 字符）

    ⇒ 不再需要那句免责声明，因为**它已经能报出已有那批的数字**。
    ⚠ 立意（说清「已有向量的口径到底怎么样」）保住了，且被兑现得更强。

    ⚠⚠ fixture 里 **7 个块有向量、其中只有 3 个 > 2000**
    ⇒ 半截数(3) ≠ 有向量的块数(7) ⇒ 断言有分辨力
    （若两者相等，这条判据就成了恒真的装饰）。
    """
    conn = _lib(tmp_path, "r6.db", 3, 9000, 10, 2500, n_with_vec=7)
    txt = _run(monkeypatch, conn, 2000)
    conn.close()
    assert "半截向量" in txt, f"报告没把「已有向量」与「半截」联系起来：\n{txt}"
    assert "**3 个已经带向量**" in txt, (
        f"7 个块有向量、其中 3 个 > 2000 ⇒ 半截数应为 3：\n{txt}")
    assert "**7 个已经带向量**" not in txt, (
        f"把「有向量的块数」当成了「半截数」：\n{txt}")


def test_R7_无超长块时必须报通过(tmp_path, monkeypatch):
    """⚠ 第一版这个 fixture 造了 9000 字符的块却指望报「通过」——
    那是**不可能**的：`clipped_at` 只会取阶梯值（最大 8000），
    永远小于 9000 ⇒ 必然判「会截断」。

    这条 fixture 的失败反而钉住了一个更该说的事实：
    **只要库里存在 >8000 字符的块，这个探针就恒为告警**，
    它反映的是「库里有超长块」，不是「端点能力」。"""
    conn = _lib(tmp_path, "r7.db", 0, 0, 30, 2500)   # 最长 2500 < 8000
    txt = _run(monkeypatch, conn, 8000)
    conn.close()
    assert "整条通过" in txt, txt
    for bad in ("所有长块", "全部重算"):
        assert bad not in txt, f"不截断却劝人重算：\n{txt}"
