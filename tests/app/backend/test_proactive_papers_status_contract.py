"""③「今天新来了什么」的**状态契约** —— 后端这一半。

## 这条判据钉的是什么

⚠ 界面四件事第 ③ 件（arXiv 每日推送捞到并落库了什么）的前端是**五状态五文案**
（`proactive-client.js::_papersEmptyHtml`）：

    never_scanned  没跑过每日扫描
    degraded       订阅侧出问题（没订阅 / 暂停 / 提前停）
    error          扫描失败
    ok             扫过了（没有新论文时才走这条空态）
    其它            「状态无法判读，不能当作没有新论文」

⚖ 而后端**存量**的扫描结果有 **6 种** status
（`daily_papers.py::load_result`）：`ok` / `no_new` / `error` /
`paused` / `no_subscription` / `stopped`
⇒ **6 → 4 的映射就发生在 `alerts_payload()` 里** ⇒ 那就是**那道缝**。

⚠⚠ **本文件同时是入库夹具的生成器与校验器**：
`app/frontend/tests/fixtures/proactive_papers_*.json` 是**前端判据**的输入；
它们由**真** `alerts_payload()` 产出（⛔ 不是手写）⇒
本文件会**重新生成一遍并逐条比对** ⇒ 后端一改，夹具当场红，缝不会悄悄烂掉。

    重新生成夹具：
        .venv/bin/python tests/app/backend/test_proactive_papers_status_contract.py --write

## 为什么「没扫过」和「扫过但没新论文」必须分开

⚠⚠ 两者在界面上**都是「没有论文」** ⇒ 混了就是**假绿灯**：
用户以为「我订的方向今天没更新」，而真相是「**系统从来没跑过**」。
⇒ 本文件把这两条**分别**钉住，并断言它们**不可同时成立**。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXDIR = ROOT / "app/frontend/tests/fixtures"

# ⚠ 直接 `python <本文件> --write` 时，仓库根不在 sys.path 里
#   （pytest 走 conftest 会加）⇒ 这里自己补上。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import daily_papers  # noqa: E402


#: 存量扫描结果的 status → 顶层载荷的 status（这是**契约**，前端按它写文案）
EXPECTED_TOP = {
    "ok": "ok",
    "no_new": "ok",
    "error": "error",
    "paused": "degraded",
    "no_subscription": "degraded",
    "stopped": "degraded",
}

#: 这四个是前端认识的顶层 status；别的必须落到「无法判读」兜底
KNOWN_TOP = {"never_scanned", "degraded", "error", "ok"}


#: 存量 status → 后端自己会给的 reason 文案（**照抄** `daily_papers.py` 里的真句子）
#: ⚠ 用真措辞而不是自造：前端正是靠 reason 区分三种降级情形的
#: （后端把 paused / no_subscription / stopped **压成同一个** top="degraded"）
REAL_REASON = {
    "no_new": "今天没有新论文",
    "error": "论文订阅读取失败：RuntimeError: boom",
    "paused": "全部论文订阅已暂停，本次没有检索。",
    "no_subscription": "还没有任何论文订阅。界面上「论文提醒」不会凭空给你推荐。",
    "stopped": "开始前已停止，本次没有检索。",
}

REAL_HOW_TO = "在上方新增或恢复论文订阅，也可在对话里调用 `/arxiv_daily add`。保存不立即扫描。"

#: ⚠⚠ **`no_new` 的 reason 是后端**重写**的**，不是存量里的那句 ——
#: `alerts_payload()` 里 `reason = "今天（%s）扫过了，没有新论文。" % r.get("date")`
#: ⇒ 存量里写什么都会被丢掉 ⇒ 这一条属于契约，必须钉住。
PAYLOAD_REASON = {
    "no_new": "今天（2026-10-20）扫过了，没有新论文。",
}


def _stored(status: str, **over) -> dict:
    """按 `daily_papers.py::finish()` 的真实形状造一份存量结果。"""
    base = {
        "status": status,
        "reason": REAL_REASON.get(status, ""),
        "how_to": REAL_HOW_TO if status in ("paused", "no_subscription") else "",
        "date": "2026-10-20",
        "checked_at": "2026-10-20T09:00:00+08:00",
        "scan_id": "fixture-scan-0001",
        "subs": [
            {
                "name": "steering",
                "keywords": 'abs:"activation steering"',
                "categories": [],
                "new_count": 1,
                "status": "ok",
            }
        ],
        "papers": [],
        "analysis_status": "not_run",
        "partial": False,
        "source": "arxiv",
    }
    base.update(over)
    return base


def _paper(pid: str = "arxiv:2610.00001v1") -> dict:
    return {
        "id": pid,
        "title": "A Fixture Paper",
        "url": "https://arxiv.org/abs/2610.00001",
        "authors": ["Fixture Author"],
        "categories": ["cs.AI"],
        "summary": "",
        "sub": "steering",
        "analysis": {
            "note": "夹具说明",
            "relevance": "部分相关",
            "why": "夹具理由",
        },
    }


def _payload_for(tmp_path: Path, stored: dict | None) -> dict:
    """把存量结果写进临时文件，让**真** `alerts_payload()` 去读它。"""
    path = tmp_path / "daily_papers.json"
    if stored is not None:
        path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    elif path.exists():          # pragma: no cover - 防御
        path.unlink()
    old = daily_papers.store_path
    daily_papers.store_path = lambda: path
    try:
        return daily_papers.alerts_payload()
    finally:
        daily_papers.store_path = old


# ── 一、6 种存量 status → 4 种顶层 status ──────────────────────────

@pytest.mark.parametrize("stored_status,top", sorted(EXPECTED_TOP.items()))
def test_存量status映射到正确的顶层status(tmp_path: Path, stored_status: str, top: str) -> None:
    stored = _stored(stored_status)
    if stored_status == "ok":
        stored["papers"] = [_paper()]
        stored["analysis_status"] = "ok"
    payload = _payload_for(tmp_path, stored)
    assert payload["status"] == top, (
        "存量 status=%r 应当映射成顶层 %r，实际 %r" % (stored_status, top, payload["status"]))
    assert payload["status"] in KNOWN_TOP, "顶层 status 必须落在前端认识的四个里"
    if stored_status in REAL_REASON:
        want = PAYLOAD_REASON.get(stored_status, REAL_REASON[stored_status])
        assert payload["reason"] == want, (
            "存量 status=%r 的 reason 应当原样传给前端，实际 %r（期望 %r）" % (
                stored_status, payload["reason"], want))


def test_从没扫过与扫过但没新论文是两回事(tmp_path: Path) -> None:
    """⚠⚠ 这两条混了就是假绿灯：用户以为「今天没更新」，真相是「从来没跑过」。"""
    never = _payload_for(tmp_path, None)
    assert never["status"] == "never_scanned"
    assert never["alerts"] == [], "没扫过 ⇒ 一篇论文都不能有"
    assert never["reason"], "没扫过 ⇒ 必须说清为什么"

    no_new = _payload_for(tmp_path, _stored("no_new", reason="今天（2026-10-20）扫过了，没有新论文。"))
    assert no_new["status"] == "ok"
    assert no_new["alerts"] == [], "扫过但没新论文 ⇒ 也不该有论文"
    assert no_new["status"] != never["status"], "⚠ 两种情况必须用不同的顶层 status 区分"
    assert no_new["reason"] != never["reason"], "⚠ 两种情况必须用不同的 reason 区分"


def test_永远不编论文(tmp_path: Path) -> None:
    """⚠ 假论文比没有论文更糟：它让用户以为「系统在帮我盯着」。"""
    never = _payload_for(tmp_path, None)
    assert never["alerts"] == []
    for stored_status in sorted(EXPECTED_TOP):
        stored = _stored(stored_status)
        if stored_status == "ok":
            stored["papers"] = [_paper()]
        payload = _payload_for(tmp_path, stored)
        assert len(payload["alerts"]) == len(stored["papers"]), (
            "存量 status=%r 的论文数与载荷不符" % stored_status)


def test_存量的status无法判读时必须报错而不是当成没扫过(tmp_path: Path) -> None:
    """⛔ 关键不变量：读不懂 ≠ 从来没有。

    `load_result()` 对不认识的 status 直接抛错 ⇒ 端点会回 `status="error"`
    ⇒ 绝不能落到 `never_scanned`（那会让用户以为「系统没跑过」）。
    """
    with pytest.raises(ValueError):
        _payload_for(tmp_path, _stored("weird_status_from_the_future"))


def test_端点在读不到结果时报错而不是回落假数据(tmp_path: Path) -> None:
    """端点那层（`proactive_api.py`）的 except 分支必须回 error + 空 alerts。"""
    path = tmp_path / "daily_papers.json"
    path.write_text("{ this is not json", encoding="utf-8")
    old = daily_papers.store_path
    daily_papers.store_path = lambda: path
    try:
        with pytest.raises(Exception):
            daily_papers.alerts_payload()
    finally:
        daily_papers.store_path = old


# ── 二、入库夹具 = 真函数产出（前端判据的输入不能悄悄过期）────────

def _fixtures() -> dict:
    """程序化产出全部夹具（**真** `alerts_payload()`）。"""
    import tempfile

    out = {}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        out["never_scanned"] = _payload_for(tmp, None)

        stored_ok = _stored("ok")
        stored_ok["papers"] = [_paper()]
        stored_ok["analysis_status"] = "ok"
        out["ok"] = _payload_for(tmp, stored_ok)

        out["no_new"] = _payload_for(tmp, _stored("no_new"))
        out["error"] = _payload_for(tmp, _stored("error"))
        for st in ("paused", "no_subscription", "stopped"):
            out[st] = _payload_for(tmp, _stored(st))
    return out


#: ⛔ 手工造的「前端不认识」顶层 status —— 用来钉前端的安全网。
#: 后端**产不出**它（`alerts_payload` 只有四个）⇒ 它专门喂前端的兜底分支。
UNKNOWN_TOP_FIXTURE = {
    "status": "brand_new_status_from_the_future",
    "reason": "未来的后端加了一个新状态",
    "how_to": "",
    "alerts": [],
    "subscriptions": [],
    "analysis_status": None,
    "date": "2026-10-20",
    "checked_at": "2026-10-20T09:00:00+08:00",
    "source": "arxiv",
    "scan_id": "fixture-scan-unknown",
    "partial": False,
}


def test_入库夹具与真函数产出逐条一致() -> None:
    """⚠ 夹具入库是为了让前端判据能跑；**它必须还是真的**。"""
    for name, payload in sorted(_fixtures().items()):
        path = FIXDIR / ("proactive_papers_%s.json" % name)
        assert path.exists(), (
            "缺夹具 %s —— 用 `.venv/bin/python %s --write` 重新生成" % (
                path, Path(__file__).relative_to(ROOT)))
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk == payload, (
            "夹具 %s 与真 `alerts_payload()` 的产出**不一致** ⇒ "
            "后端改了，夹具没跟上 ⇒ 前端判据正在验一份过期的数据" % path.name)


def test_未知顶层status的夹具在库里() -> None:
    path = FIXDIR / "proactive_papers_unknown_top.json"
    assert path.exists(), "缺夹具 %s" % path
    assert json.loads(path.read_text(encoding="utf-8")) == UNKNOWN_TOP_FIXTURE


def _write_fixtures() -> None:
    FIXDIR.mkdir(parents=True, exist_ok=True)
    for name, payload in sorted(_fixtures().items()):
        path = FIXDIR / ("proactive_papers_%s.json" % name)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("  写入 %s" % path.relative_to(ROOT))
    path = FIXDIR / "proactive_papers_unknown_top.json"
    path.write_text(json.dumps(UNKNOWN_TOP_FIXTURE, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("  写入 %s" % path.relative_to(ROOT))


if __name__ == "__main__":
    if "--write" in sys.argv:
        _write_fixtures()
    else:
        print(__doc__)
        print("用法：.venv/bin/python %s --write" % Path(__file__).relative_to(ROOT))
