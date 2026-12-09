"""app/tests/test_startup_log_bounded.py — 启动日志文件有界 + 格式诚实。

背景（2026-10-02 实测）：`app/backend/logging.py` 往
`memory_store/logs/startup.json` 每起一次后端追加一行，但

  1. **没有上限**。实测 13 天长到 15,976 行 / 2.5MB，其中 2026-10-01
     单日 12,326 行（第 179 行在**模块导入期**就写一条，每起一次后端算一次）。
     照这个速度一年就是几十 MB 纯 ballast。
  2. **名字骗人**。文件叫 `.json`，内容却是 JSONL，`json.load()` 直接抛
     `JSONDecodeError: Extra data: line 2 column 1`（实测，不是推测）。
  3. **只写不读**。全仓 grep `STARTUP_LOG_FILE` 只有定义和写入两处，
     没有任何代码回读它。这条本身不算缺陷（它是给用户报 bug 时附的诊断轨迹），
     但必须写进 docstring 免得下一个人以为加个读取就有了历史。

本文件钉住 1 和 2；3 由 docstring 记录。

⚠ 测试隔离：`_write_to_file` 用的 `STARTUP_LOG_FILE` 是**导入期**求值的
模块级常量，而 tests/conftest.py 把 ASSISTANT_DATA_DIR 指向了沙箱。
所以这里直接 monkeypatch 模块属性，不去碰 data_root()。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def logmod(monkeypatch, tmp_path):
    """把 STARTUP_LOG_FILE 指向 tmp_path，并导入 logging 模块。

    ⚠ 临时文件名**取自产品自己的常量**（`lg.STARTUP_LOG_FILE.name`），
    不是这里写死的 "startup.jsonl"。写死的话，`test_后缀是jsonl不是json`
    断言的就是本夹具自己造出来的名字 —— 把产品改成 .json 它照样绿，
    变成一条永远为真的假断言（这坑本文件第一版就踩了）。
    """
    import app.backend.logging as lg

    target = tmp_path / lg.STARTUP_LOG_FILE.name
    monkeypatch.setattr(lg, "STARTUP_LOG_FILE", target)
    lg.startup_logger.clear()
    return lg, target


def _prefill(path: Path, n: int) -> None:
    """写 n 行可区分的 JSONL：第 i 行是 {"seq": i}。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({"seq": i}) + "\n")


# ────────────────────────── 1. 有界 ──────────────────────────


def test_超过上限_只保留最近N行(logmod, monkeypatch):
    """文件超限后，行数被压回上限，且留下的是**尾部**（最近的启动）。"""
    lg, target = logmod
    monkeypatch.setattr(lg, "_MAX_LOG_LINES", 50)
    monkeypatch.setattr(lg, "_MAX_LOG_BYTES", 1)  # 字节阈值设 1 ⇒ 必然触发

    _prefill(target, 300)
    assert len(target.read_text(encoding="utf-8").splitlines()) == 300

    lg.startup_logger.log("backend", "success", "新的一条")

    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 50, f"截断后应剩 50 行，实际 {len(lines)}"
    # 留的是最后 49 条预填 + 新写入的这条
    assert json.loads(lines[-1])["message"] == "新的一条"
    assert json.loads(lines[0])["seq"] == 300 - (50 - 1)


def test_未超上限_一行都不动(logmod, monkeypatch):
    """没超限就**不许**截断，也不该**重写**文件。

    这条是上面那条的对照：两条都过，才说明阈值真的在起作用，
    而不是「反正截了」。

    ⚠ 断的是 **inode** 不是 mtime：追加本身就会改 mtime，两种实现下
    mtime 都会变，只有「用 tmp + replace 替换」才会换 inode。
    光断言行数和内容，M3（去掉提前 return）这种变异抓不到 ——
    那是等价变异，而它等价的原因正是「不重写」这条性质没人钉。
    """
    lg, target = logmod
    monkeypatch.setattr(lg, "_MAX_LOG_LINES", 50)
    monkeypatch.setattr(lg, "_MAX_LOG_BYTES", 10 * 1024 * 1024)  # 远大于实际体积

    _prefill(target, 10)
    ino_before = target.stat().st_ino
    lg.startup_logger.log("backend", "success", "追加")

    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 11
    assert json.loads(lines[-1])["message"] == "追加"
    assert target.stat().st_ino == ino_before, "没超限却重写了文件（白做一次 IO）"


def test_行数未超但字节超_也不截断(logmod, monkeypatch):
    """只有 3 行、但每行很长时，不该因为字节数超了就丢掉历史。

    截断的语义是「只留最近 N 次启动」，不是「按字节砍」。
    字节阈值只是**触发器**，行数才是**裁决**。
    """
    lg, target = logmod
    monkeypatch.setattr(lg, "_MAX_LOG_LINES", 50)
    monkeypatch.setattr(lg, "_MAX_LOG_BYTES", 10)  # 必然超

    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        for i in range(3):
            f.write(json.dumps({"seq": i, "pad": "x" * 500}) + "\n")
    ino_before = target.stat().st_ino

    lg.startup_logger.log("backend", "success", "追加")

    assert len(target.read_text(encoding="utf-8").splitlines()) == 4
    assert target.stat().st_ino == ino_before, "行数没超却重写了文件"


# ────────────────────────── 2. 格式诚实 ──────────────────────────


def test_后缀是jsonl不是json(logmod):
    """文件名必须与内容对上：内容是 JSONL，扩展名就不能是 .json。

    断言的是**产品常量** `lg.STARTUP_LOG_FILE`，不是夹具造出来的临时文件
    （夹具的文件名就是从这个常量派生的，所以两者必然一致）。
    """
    lg, target = logmod
    assert lg.STARTUP_LOG_FILE.suffix == ".jsonl"
    assert target.suffix == ".jsonl"


def test_每行都能单独解析(logmod):
    """逐行 json.loads 必须全过 —— 这正是旧 .json 名字骗人的地方。"""
    lg, target = logmod
    for i in range(5):
        lg.startup_logger.log("backend", "progress", f"第 {i} 步")

    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 5
    for i, line in enumerate(lines):
        obj = json.loads(line)  # 旧实现下整个文件一起 load 会炸
        assert obj["message"] == f"第 {i} 步"
        assert obj["stage"] == "backend"


def test_整个文件不是单个JSON文档(logmod):
    """反向钉住：多行时 json.load() 整个文件**必须**失败。

    这条看着奇怪，但它是「扩展名说谎」这个 bug 的直接判据：
    如果哪天有人把它改成真 JSON（一个数组），这条会红，
    提醒他同时改扩展名和本文档第 2 节的标题。
    """
    lg, target = logmod
    for i in range(3):
        lg.startup_logger.log("backend", "progress", f"第 {i} 步")

    with pytest.raises(json.JSONDecodeError):
        json.loads(target.read_text(encoding="utf-8"))


# ────────────────────────── 3. 截断不许伤到主流程 ──────────────────────────


def test_截断失败_写入照样成功(logmod, monkeypatch):
    """截断是锦上添花，它炸了不能把日志功能带下水。"""
    lg, target = logmod
    monkeypatch.setattr(lg, "_MAX_LOG_LINES", 50)
    monkeypatch.setattr(lg, "_MAX_LOG_BYTES", 1)
    _prefill(target, 300)

    def boom(self):
        raise OSError("磁盘炸了")

    monkeypatch.setattr(lg.StartupLogger, "_truncate_if_oversized", boom)
    lg.startup_logger.log("backend", "success", "这条必须留下")

    lines = target.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["message"] == "这条必须留下"


def test_截断中途失败_原历史一条不少(logmod, monkeypatch):
    """截断写到一半崩了，**原来的历史必须完好**。

    这是「先写 tmp 再 replace」这条原子写存在的唯一理由。

    故障注入点选在 ``Path.replace``：模拟「trim 后的内容已经写进 tmp，
    但还没换上去就崩了/断电了」。

    - 原子写：崩在 rename 之前 ⇒ **原文件根本没被碰过**，301 行全在
    - 直接覆写：压根没有 rename 那一步，覆写当场生效 ⇒ 只剩 50 行

    ⚠ 断言的是「**原有那 300 行还在、顺序没变**」，不是文件的总行数。
    总行数是 301 而不是 300 —— 因为追加发生在截断**之前**，
    崩掉的是截断那一步，那条新记录本来就该留下（它已经落盘了）。
    本文件第二版写成 `== 300`，是断言前提写错，不是产品错。

    ⚠ 注入点不能选 ``Path.write_text``：那样会把 tmp 的写入也一起打挂，
      两条实现都在同一处失败，根本区分不开（本文件第一版的错）。
    """
    lg, target = logmod
    monkeypatch.setattr(lg, "_MAX_LOG_LINES", 50)
    monkeypatch.setattr(lg, "_MAX_LOG_BYTES", 1)
    _prefill(target, 300)
    before = target.read_text(encoding="utf-8")

    def boom(self, *args, **kwargs):
        raise OSError("写到一半崩了")

    monkeypatch.setattr(Path, "replace", boom)
    lg.startup_logger.log("backend", "success", "触发一次截断")

    after_lines = target.read_text(encoding="utf-8").splitlines()
    assert after_lines[:300] == before.splitlines(), "截断失败把原有历史弄坏了"
    assert json.loads(after_lines[-1])["message"] == "触发一次截断"


@pytest.mark.parametrize(
    "directory",
    ["missing", "\0bad"],
    ids=["missing-parent", "invalid-path"],
)
def test_写盘失败不抛异常(logmod, monkeypatch, directory):
    """写盘失败时仍保留内存日志。"""
    lg, target = logmod
    monkeypatch.setattr(lg, "STARTUP_LOG_FILE", target.parent / directory / target.name)
    message = "这条启动日志必须保留"
    lg.startup_logger.log("backend", "success", message)

    entry, = lg.startup_logger.get_logs()
    assert entry["message"] == message


# ────────────────────────── 4. 真实常量本身要合理 ──────────────────────────


def test_默认上限不是摆设(logmod):
    """钉住默认阈值：太小会天天截断丢历史，大了等于没设。"""
    lg, _ = logmod
    assert lg._MAX_LOG_LINES >= 500, "太小：正常用户几天就丢历史"
    assert lg._MAX_LOG_LINES <= 20000, "太大：省不了多少磁盘"
    assert 64 * 1024 <= lg._MAX_LOG_BYTES <= 8 * 1024 * 1024
