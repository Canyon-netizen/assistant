"""app.backend.daily_papers — 「每天自动扫论文 + 分析」的真实现。

## 这个模块为什么存在

2026-10-06 实测：用户问「我让你每天自动扫论文分析你做了吗」，
查出来的答案是**没做**，而且更糟 —— 界面上有一个"论文提醒"面板，
每天给他看 5 篇**硬编码的 demo 论文**，标着「命中 2 条订阅关键词」，
`status` 还是 `ok`。假数据比没有更糟。

原来那套的形状（已核对）：

    proactive_api.py:112-151  五条写死的 candidates + 写死的订阅
                                  ("default", ["retrieval","rag"], ["Lewis"])
    proactive_scheduler.py:181           注释自认「生产环境应有外部论文源，
                                   这里检查内部队列」
    proactive_scheduler.py:27            _simulated_papers，注释「测试用」，
                                  生产代码零调用点 ⇒ 永远是空的

## 真实能力其实早就有了，只没被接上

`skills/research/arxiv_daily.py`（21.5KB）**实测能跑**（2026-10-06）：

    add    → 真查 arXiv，订阅落盘
    digest → 真查 arXiv，按 seen 去重，写 markdown
    再跑一次 → fetched_count=0 / new_count=0（去重正确）

所以缺的不是零件，是**每天调它的那一下**和**分析那一层**。

## 三条语义不许退让

1. **没有订阅就是没有订阅**。不造默认订阅、不拿关键词猜一个。
2. **扫不到就说扫不到**，带上 arXiv 给的真实原因，不返回空列表冒充「今天没新论文」。
3. **分析层降级要显式**。没有模型时论文照样是真的，
   但 `analysis: null` + `analysis_status: "degraded"` —— 论文是真的，
   说「分析了」才是假的。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

STORE_NAME = "daily_papers.json"

# 每天几篇算多。arXiv 每天上千篇，全塞进面板没人看，
# 而「扫了但没告诉用户」和「没扫」在界面上长得一样。
DEFAULT_MAX_PER_SUB = 5

_ANALYZE_SYSTEM = (
    "你是一名科研助理，为读者筛选 arXiv 新论文。"
    "对给定的论文列表，逐篇用中文给出："
    "①一句话说清这篇做了什么（不超过 40 字）；"
    "②与读者订阅方向的关系（高度相关 / 部分相关 / 基本无关，并说明理由）。"
    "严格按给定的 JSON 数组作答，不要输出任何其它文字。"
)


# ── 落盘位置 ──────────────────────────────────────────────────

def store_path() -> Path:
    """扫描结果落在这里（跟着 data_root，打包版也跟着走）。"""
    return data_root() / STORE_NAME


# ── 订阅（真源在 arxiv_daily，这里只读，不另造一份）────────────

def load_subscriptions(config_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """读 `arxiv_daily` 的订阅列表。

    刻意**不自己存一份**：两份订阅必然会漂，而漂了之后
    「你订阅的」和「系统扫的」就不是同一件事了。
    """
    import skills.research.arxiv_daily as ad
    if config_path is None and not os.environ.get("ARXIV_DAILY_CONFIG"):
        from core.directions import active_profiles, to_subscription
        profiles = active_profiles()
        if profiles:
            return [to_subscription(profile) for profile in profiles]
    try:
        # ⚠ 必须先过 `_config_path()`：`_load(path)` 收的是**已解析的 Path**
        #   （它内部直接 `path.exists()`），传 None 会 AttributeError。
        #   第一版就是这么写的，症状是「明明有订阅却报没有订阅」。
        path = ad._config_path(config_path)   # noqa: SLF001
        # ⚠ 显式指定路径时**不**做 legacy 迁移：扫描端点与测试都会传具体路径，
        #   其中「传一个不存在的路径」要表达的是「这里没有订阅」。若让它回退去
        #   读旧位置，会捡到真实订阅，把「没订阅」报成「今天没新论文」——
        #   界面上这两件事要用户做的动作完全相反（去订阅 vs 等着），见
        #   tests/app/test_daily_papers_truth.py::test_a_没有订阅时…
        # ⚠ 走默认路径时**必须**做迁移（2026-10-06 实测补上）：每日扫描这条路
        #   直接调 `_load()`、不经过 `run()`，于是迁移被跳过 ⇒ 升级后扫描端
        #   报 `no_subscription`，而用户在配置里明明还留着订阅。症状是
        #   「界面说没订阅、用户说我就设过」——两边对不上且都显得自己有理。
        if not (config_path or os.environ.get("ARXIV_DAILY_CONFIG")):
            ad._migrate_legacy_once(path)  # noqa: SLF001
        raw = ad._load(path)                  # noqa: SLF001
    except Exception:
        raise  # 不可读不能冒充没有订阅；scan_once 保存真实失败状态。
    subs = (raw or {}).get("subscriptions") or {}
    out: List[Dict[str, Any]] = []
    for name, meta in subs.items():
        if not isinstance(meta, dict):
            raise ad.ConfigCorruptError("订阅条目无法判读")
        if type(meta.get("enabled", True)) is not bool:
            raise ad.ConfigCorruptError("订阅 enabled 须为布尔值")
        out.append({
            "name": name,
            "keywords": meta.get("keywords") or "",
            "categories": meta.get("categories") or [],
            "max_results": int(meta.get("max_results") or DEFAULT_MAX_PER_SUB),
            "enabled": meta.get("enabled", True),
        })
    return out


# ── 分析层 ────────────────────────────────────────────────────

def _analyze(papers: List[Dict[str, Any]], keywords: str,
             client: Any) -> Dict[str, Any]:
    """让模型逐篇给一句话 + 相关度。失败就如实说降级。"""
    if not papers:
        return {"analysis_status": "ok", "notes": {}}
    if client is None:
        return {
            "analysis_status": "degraded",
            "reason": "没有可用的 LLM 客户端（未配置或探测不通过）",
            "notes": {},
        }
    payload = [{
        "title": p.get("title", ""),
        "authors": p.get("authors", [])[:4],
        "abstract": (p.get("summary") or p.get("abstract") or "")[:600],
    } for p in papers]
    user = ("读者的订阅方向：%s\n\n论文列表（JSON）：\n%s\n\n"
            "请返回 JSON 数组，每项形如 "
            '{"title": "<原样回填标题>", "note": "<一句话>", "relevance": '
            '"高度相关|部分相关|基本无关", "why": "<理由>"}'
            % (keywords or "（未指定）", json.dumps(payload, ensure_ascii=False)))
    try:
        raw = client.chat(system=_ANALYZE_SYSTEM, user=user, temperature=0.0)
    except Exception as e:                  # noqa: BLE001
        return {
            "analysis_status": "degraded",
            "reason": "调用模型失败：%s: %s" % (type(e).__name__, e),
            "notes": {},
        }
    notes = _parse_notes(raw, papers)
    if not notes:
        # 模型回了但解析不出来 —— 论文仍然是真的，只是「分析」这一层没有
        return {
            "analysis_status": "degraded",
            "reason": "模型返回的内容解析不出逐篇结论（原文前 120 字：%r）"
                      % str(raw)[:120],
            "notes": {},
        }
    missing = sum(p["title"] not in notes for p in papers)
    if missing:
        return {"analysis_status": "degraded", "notes": notes,
                "reason": "模型未返回 %d 篇论文的可判读结论；保留已返回的分析。" % missing}
    return {"analysis_status": "ok", "notes": notes}


def _parse_notes(raw: str, papers: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """把模型返回的 JSON 数组按标题对回论文。

    按**标题**对而不是按下标：模型很可能打乱顺序或漏项，
    错位一次就会把 A 的话安到 B 头上 —— 那比不给分析更糟。
    """
    s = str(raw or "").strip()
    i, j = s.find("["), s.rfind("]")
    if i < 0 or j <= i:
        return {}
    try:
        arr = json.loads(s[i:j + 1])
    except Exception:                       # noqa: BLE001
        return {}
    if not isinstance(arr, list):
        return {}
    by_title = {str(p.get("title", "")).strip(): p for p in papers}
    out: Dict[str, Dict[str, str]] = {}
    for item in arr:
        if not isinstance(item, dict):
            continue
        t = str(item.get("title", "")).strip()
        if t in by_title:
            out[t] = {
                "note": str(item.get("note") or ""),
                "relevance": str(item.get("relevance") or ""),
                "why": str(item.get("why") or ""),
            }
            if not any(v.strip() for v in out[t].values()):
                del out[t]
    return out


# ── 扫描 ──────────────────────────────────────────────────────

def _digest_value(block, label):
    found = re.search("- " + label + ": (.*)", block)
    return found.group(1) if found else ""


def _digest_papers(result, sub):
    """优先用真实结构化论文，兼容既有 Markdown 摘要格式。"""
    if isinstance(result.get("papers"), list):
        return [{"id": "arxiv:" + str(p["arxiv_id"]), "title": p.get("title", ""),
                 "url": p.get("arxiv_url", ""), "authors": p.get("authors", []),
                 "categories": p.get("categories", []), "summary": p.get("summary", ""), "sub": sub,
                 "published": p["published"][:10] if isinstance(p.get("published"), str) and p["published"] else None,
                 "version": int(version.group(1)) if (version := re.search(r"v(\d+)$", str(p["arxiv_id"]))) else None,
                 "reading_depth": "abstract_only"}
                for p in result["papers"] if isinstance(p, dict) and p.get("arxiv_id")]
    out = []
    for block in re.split(r"\n(?=## )", str(result.get("markdown") or "")):
        match = re.match(r"## \[(.*?)\]\((https?://\S+?)\)", block)
        if not match:
            continue
        out.append({"id": "arxiv:" + match.group(2).rsplit("/", 1)[-1], "title": match.group(1),
                    "url": match.group(2), "authors": [v.strip() for v in _digest_value(block, "Authors").split(",") if v.strip()],
                    "categories": [v.strip() for v in _digest_value(block, "Categories").split(",") if v.strip()],
                    "summary": _digest_value(block, "Abstract"), "sub": sub,
                    "published": None,
                    "version": int(version.group(1)) if (version := re.search(r"v(\d+)$", match.group(2))) else None,
                    "reading_depth": "abstract_only"})
    return out


def _recommend_switch(config_path) -> dict | None:
    """开关关着时不加载新推荐代码；只认 JSON 布尔值 true。"""
    try:
        from skills.research import arxiv_daily as ad
        config = ad._load(ad._config_path(config_path))
        switch = config.get("recommend")
        return switch if isinstance(switch, dict) and switch.get("enabled") is True else None
    except Exception:
        # 已知代价是多一次读取；若文件在两次读取间变化，让旧扫描按原逻辑报错、落盘。
        return None


class _RecommendProgress:
    """只在新路径启用；persisting 沿用旧 finish 的空文案和计数，且只发送一次。"""

    def __init__(self, progress, total):
        self.progress = progress
        self.total = total
        self.persisted = False

    def __call__(self, phase, current="", completed=0, total=0):
        if phase == "persisting":
            if self.persisted:
                return
            self.persisted = True
            current, completed, total = "", 0, self.total
        self.progress(phase, current, completed, total)


def _scan_with_recommend(switch, *, config_path, llm_client, today, now, scan_id,
                         stop_event, progress, tick, finish, direction_versions):
    """只有开关开着才走这里；结果沿用旧落盘函数，不推进旧 seen。"""
    budget_tokens = switch.get("budget_tokens", 400000)
    if type(budget_tokens) is not int or budget_tokens < 0:
        return finish("error", "推荐配置的 budget_tokens 无效：%r，须为非负整数" % (budget_tokens,))
    if llm_client is None:
        return finish("error", "新推荐流水线需要模型打分，但没有可用的模型客户端（未配置或探测不通过）")
    try:
        from datetime import date, timedelta
        from skills.research import arxiv_daily as ad
        from recommend import pipeline
        day = date.fromisoformat(today) - timedelta(days=1)
        profile_path = None if direction_versions else ad._config_path(config_path)
        result = dict(pipeline.run_day(day, data_dir=data_root(), client=llm_client,
                                      config_path=profile_path,
                                      budget_tokens=budget_tokens, notes=False,
                                      stop_event=stop_event, progress=progress))
        result.update(date=today, checked_at=now, scan_id=scan_id)
    except Exception as e:
        return finish("error", "新推荐流水线失败：%s: %s" % (type(e).__name__, e))
    tick("persisting")  # 流水线已发过时，由新路径的进度包装跳过重复通知。
    return _persist(result)


def _direction_digest(subscription):
    from skills.research import arxiv_daily as ad
    with ad._CONFIG_LOCK:
        data = ad._load(ad._config_path())
    fresh, problems = ad.fetch_new_detailed(subscription, data['seen'].get(subscription['name'], []))
    if problems and not fresh:
        return {'error': 'arXiv 抓取失败：'+str(problems), 'query_errors': problems}
    return dict(papers=fresh, new_count=len(fresh), fetched_count=len(fresh),
                subscription_snapshot=subscription, query_errors=problems)


def _merge_direction_seen(name, snapshot, ids, versions):
    from core.directions import active_profiles, to_subscription
    from skills.research import arxiv_daily as ad
    with ad._CONFIG_LOCK:
        profiles = active_profiles()
        if {p['project_id']: p['version'] for p in profiles} != versions:
            return
        if snapshot not in [to_subscription(p) for p in profiles]:
            return
        path = ad._config_path()
        data = ad._load(path)
        seen = data['seen'].setdefault(name, [])
        seen.extend(aid for aid in ids if aid and aid not in seen)
        data['seen'][name] = seen[-ad.SEEN_CAP:]
        ad._save(path, data)


_SCAN_LOCKS_GUARD = threading.Lock()
_SCAN_LOCKS: Dict[str, threading.Lock] = {}


def _scan_lock_for(config_path: Optional[str]) -> threading.Lock:
    """同一配置目标串行扫描；环境变量路径与显式路径共用锁。"""
    target = config_path or os.environ.get("ARXIV_DAILY_CONFIG")
    key = str(Path(target).expanduser().resolve()) if target else "__default__"
    with _SCAN_LOCKS_GUARD:
        return _SCAN_LOCKS.setdefault(key, threading.Lock())


def scan_once(force: bool = False, config_path: Optional[str] = None,
              llm_client: Any = None, *, analyze=True, scan_id=None,
              stop_event=None, progress=None) -> Dict[str, Any]:
    """扫描启用订阅；在途请求完成后停止，先保存结果再推进去重。"""
    with _scan_lock_for(config_path):
        now = time.time()
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if not force:
            last = load_result()
            if last.get("date") == today and last.get("status") == "ok":
                return last
        papers, per_sub, seen_updates, notes, degraded = [], [], [], {}, []
        direction_versions = {}
        total, completed = 0, 0
        def stopped():
            return stop_event is not None and stop_event.is_set()
        def tick(phase, current=""):
            if progress is not None:
                progress(phase, current, completed, total)
        def finish(status, reason="", how_to="", subs=None):
            tick("persisting")
            result = {"status": status, "reason": reason, "how_to": how_to,
                      "date": today, "checked_at": now, "scan_id": scan_id,
                      "subs": per_sub if subs is None else subs, "papers": papers,
                      "analysis_status": ("not_requested" if not analyze else "degraded" if degraded and papers else
                                          "ok" if papers else "not_run"),
                      "partial": bool(degraded), "source": "arxiv"}
            if direction_versions:
                result['direction_versions'] = direction_versions
            saved = dict(_persist(result))
            if not saved.get("persist_error"):
                from skills.research import arxiv_daily as ad
                for name, snapshot, ids in seen_updates:
                    try:
                        if direction_versions:
                            _merge_direction_seen(name, snapshot, ids, direction_versions)
                        else:
                            ad._merge_seen(ad._config_path(config_path), name, snapshot, ids)
                    except Exception as e:
                        # 结果已保留；去重未更新时下次可能重复，不能说论文没抓到。
                        saved["partial"] = True
                        saved["reason"] += "；去重历史保存失败（%s: %s），下次可能重复" % (type(e).__name__, e)
                if saved != result:
                    saved = _persist(saved)
            return saved
        if stopped():
            return finish("stopped", "开始前已停止，本次没有检索。")
        try:
            profiles = []
            if config_path is None and not os.environ.get('ARXIV_DAILY_CONFIG'):
                from core.directions import active_profiles, active_versions, to_subscription
                profiles = active_profiles()
            if profiles:
                versions_before = active_versions()
                all_subs = [to_subscription(p) for p in profiles]
                versions_after = active_versions()
                if (versions_before != versions_after
                        or versions_after != {p['project_id']: p['version'] for p in profiles}):
                    raise ValueError('方向在读取期间已变化，请重试扫描')
                direction_versions = versions_after
            else:
                all_subs = load_subscriptions(config_path)
            subs = [sub for sub in all_subs if sub.get("enabled", True)]
            total = len(subs)
        except Exception as e:
            return finish("error", "论文订阅读取失败：%s: %s" % (type(e).__name__, e))
        if not subs:
            return finish("paused" if all_subs else "no_subscription",
                "全部论文订阅已暂停，本次没有检索。" if all_subs else "还没有任何论文订阅。界面上「论文提醒」不会凭空给你推荐。",
                "在上方新增或恢复论文订阅，也可在对话里调用 `/arxiv_daily add`。保存不立即扫描。", all_subs)
        # 开关关着时不走新推荐代码，下面的旧扫描与 finish 保持原样。
        if (switch := _recommend_switch(config_path)) is not None:
            if progress is not None:
                progress = _RecommendProgress(progress, total)
            return _scan_with_recommend(switch, config_path=config_path, llm_client=llm_client, today=today, now=now,
                                        scan_id=scan_id, stop_event=stop_event, progress=progress, tick=tick, finish=finish,
                                        direction_versions=direction_versions)
        from skills.research import arxiv_daily as ad
        for sub in subs:
            if stopped():
                break
            tick("scanning", sub["name"])
            one = {"name": sub["name"], "keywords": sub["keywords"], "categories": sub["categories"], "new_count": 0}
            try:
                if direction_versions:
                    result = _direction_digest(sub)
                else:
                    result = ad.run(action="digest", name=sub["name"], config_path=config_path,
                                    max_results=sub["max_results"], mark_seen=False)
                if not isinstance(result, dict) or result.get("error"):
                    raise RuntimeError(str(result.get("error") if isinstance(result, dict) else "扫描响应无法判读"))
                snapshot = result.get("subscription_snapshot")
                if isinstance(snapshot, dict):
                    one.update(keywords=snapshot.get("keywords", one["keywords"]), categories=snapshot.get("categories", one["categories"]))
                got = _digest_papers(result, sub["name"])
                if int(result.get("new_count") or 0) and not got:
                    raise RuntimeError("扫描报告有新论文，但内容无法判读；未推进去重")
                papers.extend(got)
                one.update(status="ok", fetched=int(result.get("fetched_count") or 0), new_count=len(got))
                if snapshot and got:
                    seen_updates.append((sub["name"], snapshot, [p["id"].removeprefix("arxiv:") for p in got]))
                if result.get("query_errors"):
                    degraded.append("订阅「%s」部分检索失败：%s" % (sub["name"], result["query_errors"]))
                if got and analyze and not stopped():
                    tick("analyzing", sub["name"])
                    analysis = _analyze(got, one["keywords"], llm_client)
                    notes.update(analysis.get("notes") or {})
                    if analysis.get("analysis_status") != "ok":
                        degraded.append("订阅「%s」分析降级：%s" % (sub["name"], analysis.get("reason") or "未知"))
            except Exception as e:
                why = "%s: %s" % (type(e).__name__, e)
                one.update(status="error", reason=why)
                degraded.append("订阅「%s」扫描失败（%s）" % (sub["name"], why))
            per_sub.append(one)
            completed += 1
            tick("scanning", sub["name"])
        for paper in papers:
            paper["analysis"] = notes.get(paper["title"])
        status = "stopped" if stopped() else "ok" if papers else "error" if degraded else "no_new"
        reason = "；".join(degraded) or ("已停止；保留已抓到的论文，其余订阅没有继续。" if status == "stopped" else
                                      "今天没有新论文" if status == "no_new" else "")
        return finish(status, reason)


def _persist(result: Dict[str, Any]) -> Dict[str, Any]:
    # ⚠ `store_path()` 必须**在 try 里面**。
    #   第一版把它写在 try 外面，于是「解析落盘路径」这一步自己抛
    #   （权限/编码/路径非法）时整个异常冒泡出去 ⇒
    #   调度器看到的是「扫描崩了」，而内存里明明有一批真论文。
    #   故障被渲染成「什么都没扫到」，正是本项目反复治的那一族。
    try:
        p = store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if result.get("scan_id"):
            import re
            if not re.fullmatch(r"[0-9a-f]{32}", result["scan_id"]):
                raise ValueError("扫描号无法判读")
            archive = p.parent / "paper_scan_results" / (result["scan_id"] + ".json")
            archive.parent.mkdir(parents=True, exist_ok=True)
            _write_result(archive, result)
        _write_result(p, result)
    except Exception as e:                  # noqa: BLE001
        # 结果未完全落盘时不能推进 seen；已写出的归档仍保留。
        result = dict(result)
        result["persist_error"] = "%s: %s" % (type(e).__name__, e)
    return result


def _write_result(p, result):
    """同目录独立临时文件；读者只能见到完整 JSON。"""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent, delete=False, prefix=".paper-results-") as handle:
            tmp = handle.name
            handle.write(json.dumps(result, ensure_ascii=False, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, p)
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.unlink(tmp)


def load_result() -> Dict[str, Any]:
    """读最近一次扫描结果。**没有就是没有** —— 不返回任何占位论文。"""
    p = store_path()
    if not p.is_file():
        return {}
    d = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(d, dict) or d.get("status") not in {"ok", "no_new", "error", "paused", "no_subscription", "stopped"}:
        raise ValueError("扫描结果无法判读；不能当作从未扫描")
    return d


def alerts_payload(result=None) -> Dict[str, Any]:
    """给 `/api/proactive/paper-alerts` 用的载荷。

    契约：**永远不编论文**。没扫过 / 没订阅 / 扫失败，三种情况各有各的说法。
    """
    r = load_result() if result is None else result
    if not r:
        return {
            "status": "never_scanned",
            "reason": "还没有跑过每日论文扫描。",
            "how_to": "在上方新增论文订阅，也可在对话里调用 `/arxiv_daily add`。保存不立即扫描；调度状态见当前订阅配置。",
            "alerts": [],
            "subscriptions": [],
            "source": None,
        }
    status = str(r.get("status") or "unknown")
    if status == "ok":
        top, reason, how = "ok", "", ""
    elif status == "no_new":
        top = "ok"
        reason = "今天（%s）扫过了，没有新论文。" % r.get("date")
        how = ""
    elif status in ("no_subscription", "paused", "stopped"):
        top, reason = "degraded", str(r.get("reason") or "")
        how = str(r.get("how_to") or "")
    else:
        top, reason = "error", str(r.get("reason") or "扫描失败，原因未给出")
        how = ""
    return {
        "status": top,
        "scan_status": status,
        "reason": reason,
        "how_to": how,
        "alerts": r.get("papers") or [],
        "subscriptions": r.get("subs") or [],
        "analysis_status": r.get("analysis_status"),
        "date": r.get("date"),
        "checked_at": r.get("checked_at"),
        "source": r.get("source"),
        "scan_id": r.get("scan_id"),
        "partial": r.get("partial", False),
    }
