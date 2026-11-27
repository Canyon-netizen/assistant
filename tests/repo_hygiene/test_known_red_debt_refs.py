"""守卫：已知红登记表里的**债号引用**必须与账本对得上。

## 这道守卫钉的是什么

`tests/known_red.json` 每条登记都带一个 `debt`（账本哪一条）。
⚠⚠ **那个字段是可以随便填的** ⇒ ⇒ 填错、填一个不存在的债号、
或者填一条**已经还了**的债 —— **没有任何东西会发现**。

⇒ 后果不是「多写一行 JSON」：

| 填错的样子 | 后果 |
|---|---|
| 债号在账本里**根本不存在** | 这条红**没有主人** ⇒ 下一任接手的人按账本找不到它 ⇒ 白挂在 CI 上 |
| 指向一条**已经还了**的债 | 债都还了，这条红还挂在「工作队列」里 ⇒ 「还欠多少」这个数**从根上就错** |
| 账本说的条数与表里实际条数**对不上** | 「还欠多少」永远是**猜的** ⇒ 而这个数是账本的卖点之一 |

⚖ 2026-10-23 实测（第三十四轮）：查归属时发现**5 条登记挂着错的债号**
—— 4 条产物新鲜度的挂 **D42**（那条债讲的是「既有红没有名字」，
**本体早还了**），1 条真库指纹的挂 **D42**（真因是**真库基线漂移** ⇒ D40 那一族）
⇒ ⇒ 登记表在**说谎**：它指着一条已经还掉的债。

## ⚠⚠⚠ 第三十五轮修掉了这道守卫的**盲区**（它自己的盲区）

原来判「已还」靠**扫债表标题格里有没有 `✅ **已还`**** ⇒ 而「已还」的标记
在本仓散在**三个地方**（第三十五轮实测 · 逐条读完 52 行）：

| 标记写在哪儿 | 条数 |
|---|---:|
| 债表**标题格**（第 2 格） | **11** |
| **别的格子**（量级 / 根因 / 处方…） | **12** |
| **完全没有标记** | **31** |

⇒ ⇒ 旧口径只认出 **9 笔**已了结的债（真正了结的有 **21** 笔）
⇒ ⇒ **漏 12 笔**（含 1 笔**已作废**）
⇒ ⇒ 也就是说：**登记表可以挂一条早就还掉的债，而旧守卫一声不吭**。

⚖⚠ **两个数都要说清（它们不是一回事）**：

| 口径 | 旧口径认出 | 漏掉 | 说明 |
|---|---:|---:|---|
| **本轮动手之前** | **9** / 21 | **12** | 账本 §3.1 那笔债 **D53** 记的就是这个数 |
| **本轮散文归一化之后** | **12** / 21 | **9** | 归一化顺手让旧口径多认出 **3** 笔（**D6** · **D9** · **D11** —— 它们的「已解决」被改写成了「已还」） |

⚖⚠ **动手之前旧口径还有第二种错**：它把 **D13** 与 **D27**（那两笔当时只还了一半）
判成「已还」⇒ ⇒ **既漏债，又把半还的债当成已还** ⇒ ⇒ 这正是「散文扫描」不可靠的两种表现。

✅ **现在改读账本的「状态」列**（第三十五轮加的 · 取值闭集
`已还` · `已还一半` · `还欠着` · `已作废`）⇒ ⇒
「已了结」= 状态 ∈ {`已还`, `已作废`} ⇒ ⇒ 漏掉的那几笔**全被认出来**。

⚖⚠ **旧口径没有删**，留在 `_legacy_title_only_repaid()` 里 ——
它现在的**唯一**用途是**反向自证**（证明那个盲区是真的，不是我记错了）
⇒ ⇒ ⛔ **不许**拿它当判据依据。

## 与既有守卫的关系

| 守卫 | 钉的是 |
|---|---|
| `tests/repo_hygiene/test_known_red_registry.py` | **表自己**的完整性（合法 JSON · 理由写清 · 文件在位 · 用例收得到 · 牙齿自证） |
| **本文件** | **表与账本之间的关系**（债号存在 · 不指向已了结的债 · 条数对得上） |
| `tests/repo_hygiene/test_ledger_debt_status.py` | **账本那边**：每笔债都有状态 · 取值在闭集里 · 散文不许跟状态列打架 |

⚖ **同一把尺子不许分家**：本文件**复用**账本守卫的解析器
（`test_ledger_structure.py` 的 `_DEBT_ROW` / `_cells` /
**`_status_map`** / **`_normalize_status`**）⇒ ⇒
判据与账本用**同一套**切列与状态解析逻辑 ⇒ ⇒
不会「账本说 7 列、判据说 6 列」，也不会「账本说状态是 `已还一半`、
判据说它已还」。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_known_red_debt_refs.py -q
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "knowledge" / "ledger.md"
REGISTRY = ROOT / "tests" / "known_red.json"

#: 账本里声明「已知红登记表有几条」的那一行（§3.1 债表下面）。
#: ⚠ 必须**唯一** ⇒ 匹配不到或多处匹配 ⇒ 判据直接报错，不许「猜一个」。
_DECLARED_COUNT = re.compile(r"\*\*已知红登记表\*\*[^\n]*?\*\*(\d+)\s*条\*\*")

#: 状态取值里**算「已了结」**的那两个。
#:
#: ⚖ **「已作废」也算了结**：那笔债被前置债消解了（**D28**）
#: ⇒ ⇒ 登记一条指向它的红 ⇒ 同样是「那条红没有主人」⇒ ⇒ 同样要判红。
_CLOSED_STATUSES = frozenset({"已还", "已作废"})


def _load_ledger_parser():
    """复用账本守卫的解析器 —— **同一把尺子不许分家**。"""
    path = ROOT / "tests" / "repo_hygiene" / "test_ledger_structure.py"
    spec = importlib.util.spec_from_file_location("_ledger_structure", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TLS = _load_ledger_parser()


# ── 装置 ────────────────────────────────────────────────────────────

def _registry_entries() -> Dict[str, dict]:
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    entries = data.get("entries")
    assert isinstance(entries, dict), "登记表缺 entries（必须是对象）"
    return entries


def _ledger_text() -> str:
    return LEDGER.read_text(encoding="utf-8")


def _debt_statuses(ledger_text: str) -> Dict[str, Optional[str]]:
    """{债号: 状态词} —— **状态列**是账本里唯一的机器可读真相。"""
    out: Dict[str, Optional[str]] = {}
    for num, (_table_line, raw) in TLS._status_map(ledger_text).items():
        out[num] = TLS._normalize_status(raw)
    return out


def _closed_debts(ledger_text: str) -> Set[str]:
    """**已了结**的债号集合（状态 ∈ {`已还`, `已作废`}）。"""
    return {num for num, status in _debt_statuses(ledger_text).items()
            if status in _CLOSED_STATUSES}


def _legacy_title_only_repaid(ledger_text: str) -> Set[str]:
    """⚠⚠ **旧口径**（只扫债表**标题格**里的 `✅ **已还`）—— **只用于反向自证**。

    ⛔ **不许**拿它当判据依据：第三十五轮实测，它在 **21 笔已了结的债里
    只认出 9 笔** ⇒ ⇒ **漏 12 笔** ⇒ ⇒ 登记表可以挂一条早就还掉的债，
    而它一声不吭。

    ⚖ 留着它，是为了**证明那个盲区是真的**（不是「我记得它漏了」）。
    """
    legacy_mark = "✅ **已还"
    out: Set[str] = set()
    for line in ledger_text.splitlines():
        m = TLS._DEBT_ROW.match(line)
        if not m:
            continue
        cells = TLS._cells(line)
        title = cells[1] if len(cells) > 1 else ""
        if legacy_mark in title:
            out.add(m.group(1))
    return out


def _declared_count(ledger_text: str) -> Optional[int]:
    hits = _DECLARED_COUNT.findall(ledger_text)
    if len(hits) != 1:
        return None
    return int(hits[0])


# ── 三条检查（写成纯函数，好让变异台直接调用）────────────────────────

def _check_debt_exists(entries: Dict[str, dict], debts: Set[str]) -> List[str]:
    bad = []
    for nodeid, ent in entries.items():
        debt = (ent.get("debt") or "").strip()
        if not debt.startswith("D"):
            bad.append("%s：债号 %r 不是 D<n> 的写法" % (nodeid, debt))
            continue
        if debt[1:] not in debts:
            bad.append("%s：债号 %s 在账本 §3.1 里**没有这一行**"
                       % (nodeid, debt))
    return bad


def _check_not_repaid(entries: Dict[str, dict], closed: Set[str]) -> List[str]:
    bad = []
    for nodeid, ent in entries.items():
        debt = (ent.get("debt") or "").strip()
        if debt.startswith("D") and debt[1:] in closed:
            bad.append("%s：指向的债 %s **已经了结**（状态 ∈ %s）⇒ 这条红没有主人"
                       % (nodeid, debt, sorted(_CLOSED_STATUSES)))
    return bad


def _check_count(entries: Dict[str, dict], ledger_text: str) -> List[str]:
    declared = _declared_count(ledger_text)
    if declared is None:
        return ["账本里找不到唯一的「**已知红登记表**：**N 条**」声明行"
                "（要么没有，要么有多处）⇒ 「还欠多少」这个数不可信"]
    if declared != len(entries):
        return ["账本说 **已知红登记表 %d 条**，表里实际 **%d 条**"
                % (declared, len(entries))]
    return []


# ── 判据 ────────────────────────────────────────────────────────────

def test_每条登记的债号在账本里都要有那一行():
    bad = _check_debt_exists(_registry_entries(), set(_debt_statuses(_ledger_text())))
    assert not bad, (
        "这些登记挂的债号在账本 §3.1 里**没有对应行** ⇒ "
        "那条红**没有主人** ⇒ 下一任接手的人按账本找不到它：\n"
        + "\n".join("  · " + b for b in bad)
    )


def test_不许指向已经还了的债():
    entries = _registry_entries()
    bad = _check_not_repaid(entries, _closed_debts(_ledger_text()))
    assert not bad, (
        "这些登记指向**已经了结**的债 ⇒ 债还了、登记还在 ⇒ "
        "「还欠多少」这个数从根上就错：\n"
        + "\n".join("  · " + b for b in bad)
        + "\n⇒ 改指到真正的债上（账本 §3.1 里状态是「还欠着 / 已还一半」的那一条），"
          "或者把这条登记删掉（它可能已经绿了）"
    )


def test_账本声明的条数必须等于登记表实际条数():
    entries = _registry_entries()
    bad = _check_count(entries, _ledger_text())
    assert not bad, (
        "账本与登记表对不上 ⇒ 「还欠多少」永远是猜的：\n"
        + "\n".join("  · " + b for b in bad)
    )


# ── 变异自证：每条判据都要能被证伪 ──────────────────────────────────

def test_变异自证_债号不存在时必须判红():
    """把一条登记的债号改成账本里没有的 ⇒ 必须红。"""
    entries = _registry_entries()
    debts = set(_debt_statuses(_ledger_text()))
    nodeid = next(iter(entries))
    mutated = dict(entries)
    mutated[nodeid] = dict(entries[nodeid], debt="D9999")
    bad = _check_debt_exists(mutated, debts)
    assert bad, "⚠⚠ 债号写成账本里没有的 D9999，判据却没抓住 ⇒ 它没有牙齿"


def test_变异自证_指向已还的债时必须判红():
    """把一条登记指向一条**已还**的债 ⇒ 必须红。"""
    entries = _registry_entries()
    ledger_text = _ledger_text()
    closed = _closed_debts(ledger_text)
    assert closed, "账本里一条「已还」的债都没有 ⇒ 这条判据没法自证"
    target = sorted(closed, key=int)[0]
    nodeid = next(iter(entries))
    mutated = dict(entries)
    mutated[nodeid] = dict(entries[nodeid], debt="D" + target)
    bad = _check_not_repaid(mutated, closed)
    assert bad, ("⚠⚠ 指向已还的债 D%s，判据却没抓住 ⇒ 它没有牙齿" % target)


def test_变异自证_指向已作废的债时必须判红():
    """「已作废」也是**了结** ⇒ 指向它的登记同样没有主人。"""
    entries = _registry_entries()
    ledger_text = _ledger_text()
    statuses = _debt_statuses(ledger_text)
    void = sorted((n for n, s in statuses.items() if s == "已作废"), key=int)
    assert void, "账本里一条「已作废」的债都没有 ⇒ 这条判据没法自证"
    target = void[0]
    closed = _closed_debts(ledger_text)
    nodeid = next(iter(entries))
    mutated = dict(entries)
    mutated[nodeid] = dict(entries[nodeid], debt="D" + target)
    bad = _check_not_repaid(mutated, closed)
    assert bad, ("⚠⚠ 指向已作废的债 D%s，判据却没抓住 ⇒ 它没有牙齿" % target)


def test_变异自证_旧口径漏掉的债必须被状态列认出来():
    """⚠⚠ **第三十五轮那道盲区**的反向自证。

    旧口径（只扫债表**标题格**）漏掉的那几笔 ⇒ **必须**被状态列认出来
    ⇒ ⇒ 证明「盲区是真的，而且已经堵上了」。
    """
    ledger_text = _ledger_text()
    legacy = _legacy_title_only_repaid(ledger_text)
    closed = _closed_debts(ledger_text)
    missed_by_legacy = closed - legacy
    assert missed_by_legacy, (
        "旧口径认出的债已经覆盖全部 ⇒ 盲区不存在 ⇒ 这条反向自证没有意义"
        "（要么盲区还没堵上，要么账本变了 ⇒ 两种都得重新看）")
    # 挑一笔：状态列说它了结，旧口径认不出 ⇒ 它就是盲区里的那一笔
    target = sorted(missed_by_legacy, key=int)[0]
    assert target not in legacy, "变异台选错了目标"

    # ① 旧口径**认不出**它（盲区是真的）
    assert target not in legacy, "旧口径居然认出了 D%s ⇒ 盲区不存在" % target

    # ② 新口径**认得出**它（盲区已堵）
    entries = _registry_entries()
    nodeid = next(iter(entries))
    mutated = dict(entries)
    mutated[nodeid] = dict(entries[nodeid], debt="D" + target)
    bad = _check_not_repaid(mutated, closed)
    assert bad, ("⚠⚠ D%s 在旧口径里是盲区，新口径却也没认出来 ⇒ "
                 "盲区**还没堵上** ⇒ 它没有牙齿" % target)


def test_变异自证_状态列口径不许比旧口径更窄():
    """⚠ **不许**因为换了口径就把「已了结」的债判少了。

    ⇒ 旧口径认出的那些（**11** 笔）⇒ 新口径必须**一个不少**地认出来。
    """
    ledger_text = _ledger_text()
    legacy = _legacy_title_only_repaid(ledger_text)
    closed = _closed_debts(ledger_text)
    lost = legacy - closed
    assert not lost, (
        "旧口径认作「已还」的这几笔，新口径竟然不认了 ⇒ ⇒ "
        "**换了口径反而判得更少** ⇒ ⇒ 「还欠多少」这个数会**悄悄变大**：\n"
        + "\n".join("  · D%s" % n for n in sorted(lost, key=int)))


def test_变异自证_条数对不上时必须判红():
    """把账本里声明的条数改成别的数 ⇒ 必须红。"""
    entries = _registry_entries()
    ledger_text = _ledger_text()
    bad = _check_count(entries, ledger_text)
    assert not bad, "当前状态就该是绿的（否则这条判据没意义）"

    # 把声明行里的数字改掉 ⇒ 必须红
    mutated_text = re.sub(
        r"(\*\*已知红登记表\*\*[^\n]*?\*\*)\d+(\s*条\*\*)",
        lambda m: m.group(1) + str(len(entries) + 1) + m.group(2),
        ledger_text, count=1)
    assert mutated_text != ledger_text, "没改成 ⇒ 变异没生效"
    bad = _check_count(entries, mutated_text)
    assert bad, "⚠⚠ 账本条数改了，判据却没抓住 ⇒ 它没有牙齿"
