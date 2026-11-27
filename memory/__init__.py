"""memory — 三层记忆（短期/中期/长期）。

用法：
    from memory.manager import MemoryManager
    mem = MemoryManager(root_dir="memory_store", session_id="s1", user_id="me")
    mem.remember("expertise", "ML PhD")     # 短期 + 长期
    mem.recall("expertise")                 # 先短期后长期
    mem.mid.add_note("dpr", "DPR 用双塔编码器做检索", tags=["retrieval"])
    mem.search("检索")                       # 跨三层

    from memory.monitor import MemoryMonitor, AlertLevel
    mon = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
    metrics = mon.check_capacity("short_term", current=750, max_size=1000)

    from memory.decay import WeightDecay, DecayConfig, DecayFunction
    decay = WeightDecay(DecayConfig(half_life=86400))
    weight = decay.calculate_weight(time.time() - 86400)  # ≈ 0.5

    from memory.conflict import ConflictDetector, ConflictStrategy
    det = ConflictDetector(strategy=ConflictStrategy.MERGE)
    det.write("k", {"a": 1}, "user1")
    det.write("k", {"b": 2}, "user2")  # merge: {"a":1,"b":2}

    from memory.index import InvertedIndex
    idx = InvertedIndex()
    idx.add_document(1, "hello world")
    idx.add_document(2, "hello python")
    results = idx.search("hello")  # [(doc_id, score), ...]

    from memory.storage import SQLiteStorage, migrate_json_object_to_sqlite
    db = SQLiteStorage("/tmp/mem.db", table_name="long_facts")
    migrate_json_object_to_sqlite(Path("memory_store/long_term/u1/profile.json"), db)

    from memory.profile import ProfileExtractor, FactExtractor
    extractor = FactExtractor()
    facts = extractor.extract("我叫 Alice，在 MIT 读博")
"""
from memory.conflict import ConflictDetector, ConflictStrategy, VersionedValue
from memory.decay import DecayConfig, DecayFunction, WeightDecay
from memory.index import InvertedIndex
from memory.long_term import LongTermMemory
from memory.manager import MemoryManager
from memory.mid_term import MidTermMemory
from memory.monitor import AlertLevel, CapacityMetrics, MemoryMonitor
from memory.profile import (
    ExtractedFact,
    FactExtractor,
    ProfileExtractor,
    UserProfile,
)
from memory.session import Session, SessionManager
from memory.short_term import ShortTermMemory
from memory.storage import (
    SQLiteStorage,
    migrate_json_object_to_sqlite,
    migrate_jsonl_to_sqlite,
    rollback_migration,
)

__all__ = [
    "MemoryManager",
    "ShortTermMemory",
    "MidTermMemory",
    "LongTermMemory",
    "MemoryMonitor",
    "AlertLevel",
    "CapacityMetrics",
    "WeightDecay",
    "DecayConfig",
    "DecayFunction",
    "ConflictDetector",
    "ConflictStrategy",
    "VersionedValue",
    "InvertedIndex",
    "SQLiteStorage",
    "migrate_json_object_to_sqlite",
    "migrate_jsonl_to_sqlite",
    "rollback_migration",
    "ProfileExtractor",
    "UserProfile",
    "FactExtractor",
    "ExtractedFact",
    "Session",
    "SessionManager",
]
