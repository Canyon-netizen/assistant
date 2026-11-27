"""夜间拉取的 embedding 降级必须**出声**（2026-10-07）。

## 为什么要有这条判据

`db/arxiv_source.py::_replace_chunks` 里，原先是：

    except Exception:      # ollama 没起 → 纯 FTS，与 ingest_dpr 同策略
        vecs = None

**一行都不打。**

降级本身是对的（FTS 检索不需要向量，先让论文可被搜到），
但完全静默的后果是：「这批块没有向量」这件事在**产物上、界面上、
日志里都看不出来**。装上 launchd 之后，夜间 02:30 每跑一次就多一批
无向量的块，而没有任何地方会说这件事 —— 库在、块在、FTS 能搜，
只是检索侧那条腿悄悄死了。

同族已记：① `indexer/pipeline.py` 的同名降级**会**打
`⚠️ embedding 不可用（原因）`，但**夜间走的正是这条安静的**；
② 「兜底路径救了场，判据就永远绿」—— 降级接住异常后，产物层面
**完全不可区分**于走通的情况，唯一的信号是耗时；
③ 「探针的错会伪装成产品缺陷」—— 本机 `11434` 的 `/api/tags` 回 200
（轻量调用不碰 Metal），而真打 `/api/embeddings` 报
`failed to allocate context`。**「ollama 活着」不是「embedding 能用」。**

## 这条判据量的是什么

⚠ 刻意**真跑 `_replace_chunks` 并捕获 stdout**，而不是对源码做正则匹配 ——
本项目吃过「判据量错了东西」的亏：所有检查都绿，绿的却不是承重件。

| 判据 | 变异 |
|---|---|
| D1 embed 失败时必须打出警告 | 还原成裸 `except` ⇒ 红 |
| D2 警告要带异常类型与原因 | 打印固定文案 ⇒ 红 |
| D3 embed 成功时**不许**打警告 | 无条件打印 ⇒ 红 |
| D4 降级仍要写块（不许因为要打印就跳过写库） | 加 `raise` ⇒ 红 |
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.arxiv_source import _replace_chunks  # noqa: E402

_TEXT = ("# Introduction\n\nWe study steering vectors.\n\n"
         "# Method\n\nWe apply a linear probe.\n\n"
         "# Results\n\nAccuracy improves by 3 points.\n")


@pytest.fixture()
def conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    c = connect(str(tmp_path / "p.db"))
    c.execute(
        "INSERT INTO papers (id, title, abstract) VALUES ('2501.00001','T','A')")
    c.commit()
    return c


def _boom(monkeypatch, exc: Exception):
    """让 `indexer.pipeline._embed` 抛 exc（夜间降级的真实触发条件）。"""
    import indexer.pipeline as P
    monkeypatch.setattr(P, "_embed", lambda *a, **kw: (_ for _ in ()).throw(exc))


def _ok(monkeypatch):
    import indexer.pipeline as P
    monkeypatch.setattr(P, "_embed", lambda texts, **kw: [[0.1] * 1024
                                                         for _ in texts])


# ── D1：失败必须出声 ─────────────────────────────────────────────
def test_D1_failure_prints_warning(conn, monkeypatch, capsys):
    _boom(monkeypatch, RuntimeError("embedding 后端 http://localhost:11434 不可用"))
    _replace_chunks(conn, "2501.00001", _TEXT, embed=True)
    out = capsys.readouterr().out
    assert "embedding" in out and "不可用" in out, \
        f"embedding 降级完全静默 —— 夜间任务会悄悄产出无向量块。stdout={out!r}"


def test_D2_warning_carries_type_and_reason(conn, monkeypatch, capsys):
    """必须能区分「连不上」与「后端回了 500」—— 排查方向完全不同。"""
    _boom(monkeypatch, RuntimeError("embedding 后端 X 不可用：Connection refused"))
    _replace_chunks(conn, "2501.00001", _TEXT, embed=True)
    out = capsys.readouterr().out
    assert "RuntimeError" in out, f"没带异常类型：{out!r}"
    assert "Connection refused" in out, f"丢了真因：{out!r}"


# ── D3：成功时不许乱喊 ───────────────────────────────────────────
def test_D3_success_is_silent_and_embeds(conn, monkeypatch, capsys):
    _ok(monkeypatch)
    n = _replace_chunks(conn, "2501.00001", _TEXT, embed=True)
    out = capsys.readouterr().out
    assert n > 0, "没写进任何块"
    assert "embedding" not in out.lower(), \
        f"成功路径也打降级警告 ⇒ 日志噪声会盖掉真的那条：{out!r}"
    cnt = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    assert cnt == n, f"成功却没写向量：embeddings={cnt} 块={n}"


# ── D4：降级不得改变写入行为 ─────────────────────────────────────
def test_D4_degrade_still_writes_chunks_and_fts(conn, monkeypatch, capsys):
    """为「出声」而顺手 raise，会把整轮夜间拉取打挂 —— 这条钉住不许发生。"""
    _boom(monkeypatch, RuntimeError("连不上"))
    n = _replace_chunks(conn, "2501.00001", _TEXT, embed=True)
    assert n > 0, "降级后一块都没写 ⇒ 论文在库里但搜不到"
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == n
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == n
    assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
    assert "embedding" in capsys.readouterr().out.lower(), "D4 顺带确认仍出声"


def test_D4b_no_embed_flag_is_silent(conn, monkeypatch, capsys):
    """embed=False 是用户主动关的，不该被当成故障报警。"""
    _boom(monkeypatch, RuntimeError("不该被调用"))
    n = _replace_chunks(conn, "2501.00001", _TEXT, embed=False)
    assert n > 0
    assert "embedding" not in capsys.readouterr().out.lower()