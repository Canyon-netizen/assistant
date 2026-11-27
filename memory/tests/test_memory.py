"""memory 三层记忆测试（LRU / 契约 / 跨层搜索 / 导出导入）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# 让"从项目根 import"成立
APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from memory.manager import MemoryManager
from memory.short_term import ShortTermMemory


@pytest.fixture()
def mem(tmp_path):
    return MemoryManager(root_dir=str(tmp_path), session_id="s1", user_id="u1")


# ── LRU（C-001） ──

def test_lru_eviction(tmp_path):
    st = ShortTermMemory(tmp_path, session_id="lru", max_size=3, persist=False)
    st.set("a", 1); st.set("b", 2); st.set("c", 3)
    st.get("a")                 # a 变成最近使用
    st.set("d", 4)              # 应淘汰 b
    assert st.get("a") == 1
    assert st.get("b") is None
    assert st.get("c") == 3
    assert st.get("d") == 4
    assert st.stats()["evictions"] == 1


def test_lru_capacity_never_exceeded(tmp_path):
    st = ShortTermMemory(tmp_path, session_id="cap", max_size=5, persist=False)
    for i in range(50):
        st.set(f"k{i}", i)
    assert st.stats()["size"] == 5
    assert st.stats()["evictions"] == 45


# ── MemoryLike 契约 ──

def test_remember_recall(mem):
    mem.remember("expertise", "ML PhD")
    assert mem.recall("expertise") == "ML PhD"
    assert mem.recall("nonexistent", "fallback") == "fallback"


def test_recall_falls_back_to_long_term(mem, tmp_path):
    mem.remember("field", "NLP")
    mem.short.clear()                       # 模拟新会话（短期清空）
    assert mem.recall("field") == "NLP"     # 仍能从长期拿到


# ── 写穿持久化 ──

def test_short_term_persists_across_instances(tmp_path):
    a = ShortTermMemory(tmp_path, session_id="persist")
    a.set("k", {"nested": [1, 2, 3]})
    b = ShortTermMemory(tmp_path, session_id="persist")
    assert b.get("k") == {"nested": [1, 2, 3]}


# ── 中期 ──

def test_mid_term_notes(mem):
    assert mem.mid.add_note("proj-a", "第一条笔记", tags=["x"])
    assert mem.mid.add_note("proj-a", "第二条笔记")
    assert mem.mid.add_note("proj-b", "另一个项目")
    assert set(mem.mid.list_projects()) == {"proj-a", "proj-b"}
    assert len(mem.mid.notes("proj-a")) == 2


# ── 长期 ──

def test_long_term_profile(mem):
    mem.long.remember("name", "Zhou")
    mem.long.remember("role", "researcher")
    assert mem.long.profile()["name"] == "Zhou"
    assert "u1" in mem.long.list_users()
    assert mem.long.forget("role")
    assert "role" not in mem.long.profile()


# ── 跨层搜索（C-010） ──

def test_cross_layer_search(mem):
    mem.short.set("topic", "diffusion model")
    mem.mid.add_note("papers", "读了一篇 diffusion 的综述")
    mem.long.remember("interest", "diffusion")
    hits = mem.search("diffusion")
    layers = {h["layer"] for h in hits}
    assert {"short_term", "mid_term", "long_term"} <= layers


# ── 导出 / 导入（C-009） ──

def test_export_import_roundtrip(mem, tmp_path):
    mem.remember("k1", "v1")
    mem.mid.add_note("p1", "note one")
    bundle = mem.export_all()

    fresh = MemoryManager(root_dir=str(tmp_path / "fresh"), session_id="s2", user_id="u2")
    n = fresh.import_all(bundle)
    assert n["short"] >= 1 and n["mid"] >= 1 and n["long"] >= 1
    assert fresh.recall("k1") == "v1"
    assert any("note one" in x.get("text", "") for x in fresh.mid.notes("p1"))


def test_export_to_file(mem, tmp_path):
    mem.remember("k", "v")
    out = tmp_path / "bundle.json"
    assert mem.export_to_file(str(out))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["version"] == 1


# ── stats ──

def test_stats_shape(mem):
    s = mem.stats()
    assert s["short"]["layer"] == "short_term"
    assert s["mid"]["layer"] == "mid_term"
    assert s["long"]["layer"] == "long_term"
