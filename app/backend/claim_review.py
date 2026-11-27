"""C-023-2：手动逐句核查当轮片段的支持关系，并随回复保存报告。"""
import asyncio
import json
import re
import threading
import uuid
from datetime import datetime

from agents import SourceClaimReviewer
from core.citation_groups import numeric_markers
from app.backend.citation_audit import _number, _prose, is_title_only
from app.backend.session import get_store, message_fingerprint, message_snapshot

MAX_TEXT = 64_000
MAX_CLAIMS = 16
MAX_SOURCE = 4_000
MAX_SOURCE_TOTAL = 24_000
SCOPE = ("仅依据这条回复保存的来源片段，逐句给出支持关系的模型建议；"
         "引句原字定位只证明出处；仅空白差异候选会明确标注，未认证论文真实性或科学正确性。未引用、"
         "片段不足、未处理文本及模型无法判读的部分均未完成核查。")
LABELS = {"supported": "模型建议：片段支持", "contradicted": "模型建议：片段矛盾",
          "insufficient": "模型建议：证据不足", "non_claim": "模型建议：非事实断言", "unknown": "未能核查"}
_guard = threading.Lock()
_running = set()


def _partition_version(message):
    """旧报告的单句编号不能借新版分句指向另一句。"""
    report = message.get('claim_review')
    if isinstance(report,dict) and report.get('fingerprint') == message_fingerprint(message):
        return report.get('claim_partition_version',1)
    return 2


def _claim_candidates(text, version):
    if version == 1:
        return _legacy_claim_candidates(text)
    from app.backend.reading_citations import markers as reading_markers
    from core.scientific_text import math_regions
    masked = _prose(text,keep_numeric_groups=True)
    chars = list(masked)
    for region in math_regions(text):
        # 保留数学原字跨度，但不在公式内部的句点/换行处分句。
        chars[region.start:region.end] = ['x'] * (region.end-region.start)
    markers = reading_markers(text)
    for marker in markers:
        a,b = marker['span']
        chars[a:b] = ['x'] * (b-a)
    masked = ''.join(chars)
    by_start = {m['span'][0]:m for m in markers}
    start,candidates,marker_index = 0,[],0
    for end in re.finditer(r'[。！？!?]+|\.(?=\s|$)|\n+|$',masked):
        if end.end() <= start:continue
        finish = end.end()
        if '\n' not in end[0]:
            # 仅当前行句后相邻组属于前句；不从下一行借来源。
            while True:
                gap = re.match(r'[ \t]*',text[finish:])
                marker = by_start.get(finish+gap.end())
                if marker is None:break
                finish = marker['span'][1]
        a,b = start,finish
        start = finish
        prose = masked[a:b]
        if not prose.strip():continue
        a += len(prose)-len(prose.lstrip())
        b -= len(prose)-len(prose.rstrip())
        while marker_index < len(markers) and markers[marker_index]['span'][1] <= a:
            marker_index += 1
        bound = []
        while marker_index < len(markers) and markers[marker_index]['span'][0] < b:
            marker = markers[marker_index]
            if a <= marker['span'][0] < marker['span'][1] <= b:bound.append(marker)
            marker_index += 1
        candidates.append(dict(id=len(candidates)+1,text=text[a:b],span=[a,b],
            citations=sorted({n for m in bound for n in m['numbers']}),
            citation_spans=[[m['span'][0]-a,m['span'][1]-a] for m in bound if not m['reason']],
            reason='引用编号组无效或超过处理上限' if any(m['reason'] for m in bound) else ''))
    return candidates


def _legacy_claim_candidates(text):
    masked = _prose(text)
    start, candidates = 0, []
    ends = re.finditer(r'[。！？!?]+[ \t]*(?:\[[0-9]+\][ \t]*)*|\.(?=\s|$)[ \t]*(?:\[[0-9]+\][ \t]*)*|\n+|$', masked)
    for end in ends:
        a, b = start, end.end()
        start = b
        prose = masked[a:b]
        if not prose.strip():
            continue
        a += len(prose) - len(prose.lstrip())
        b -= len(prose) - len(prose.rstrip())
        markers = numeric_markers(masked[a:b])
        citations = sorted({n for m in markers for n in m['numbers']})
        candidates.append({"id": len(candidates) + 1, "text": text[a:b], "span": [a, b],
                           "citations": citations, "citation_spans": [m["span"] for m in markers if not m["reason"]], "reason": "引用编号组无效或超过处理上限" if any(m["reason"] for m in markers) else ""})
    return candidates


def prepare(message, *, partition_version=None):
    """候选只用显式引用来源；新版识别完整组，旧绑定报告保留原分句。"""
    version = _partition_version(message) if partition_version is None else partition_version
    if type(version) is not int or version not in (1,2):
        raise ValueError('核查分句版本未知，请重新核查整条回复')
    text = message['content']
    candidates = _claim_candidates(text[:MAX_TEXT],version)
    entries = candidates[:MAX_CLAIMS]
    groups, sources, used, clipped = {}, {}, 0, False
    for source in message.get("sources") or []:
        if isinstance(source, dict) and _number(source.get("n")) is not None:
            groups.setdefault(_number(source["n"]), []).append(source)
    for claim in entries:
        if claim["reason"]:
            continue
        if not claim["citations"]:
            claim["reason"] = "未标注可判读数字来源，支持关系未知"
        elif len(claim["text"]) > 2_000:
            claim["reason"] = "候选句超过处理长度上限，未调用模型核查此句"
        else:
            for n in claim["citations"]:
                rows = groups.get(n, [])
                if len(rows) != 1:
                    claim["reason"] = f"[{n}] 来源缺失或编号重复，无法唯一定位"
                    break
                src = rows[0]
                identity = src.get("paper_id") or src.get("url")
                snippet = src.get("snippet")
                if (not isinstance(identity, (str, int)) or isinstance(identity, bool)
                        or not str(identity).strip() or not isinstance(snippet, str)
                        or not snippet.strip() or is_title_only(src)):
                    claim["reason"] = f"[{n}] 缺少可读证据或只有标题，无法核查支持关系"
                    break
                if n not in sources:
                    snippet = snippet[:MAX_SOURCE]
                    if used + len(snippet) > MAX_SOURCE_TOTAL:
                        claim["reason"] = f"[{n}] 超出本次片段预算，未核查此句"
                        clipped = True
                        break
                    clipped |= len(src["snippet"]) > len(snippet)
                    sources[n] = dict(src, snippet=snippet)
                    used += len(snippet)
    # 非核查候选句可能已收集片段，只发送真正有用的那些。
    needed = {n for c in entries if not c["reason"] for n in c["citations"]}
    sources = {n: src for n, src in sources.items() if n in needed}
    coverage = {"claim_partition_version": version, "state": "partial" if len(text) > MAX_TEXT or len(candidates) > MAX_CLAIMS or clipped else "bounded",
                "candidate_count": len(candidates), "included": len(entries),
                "omitted_candidates": max(0, len(candidates) - len(entries)),
                "omitted_characters": max(0, len(text) - MAX_TEXT), "snippets_limited": clipped,
                "limits": {"text": MAX_TEXT, "candidates": MAX_CLAIMS, "source": MAX_SOURCE, "source_total": MAX_SOURCE_TOTAL}}
    return entries, sources, coverage


def _target(store, body):
    sid, index, expected = body.get("session_id"), body.get("index"), body.get("expected")
    if (not isinstance(sid, str) or type(index) is not int or index < 0 or not isinstance(expected, dict)):
        raise ValueError("请求缺少有效的消息定位和快照")
    session = store.load(sid)
    messages = (session or {}).get("messages") or []
    if not session or index >= len(messages) or not isinstance(messages[index], dict):
        raise LookupError("回复已删除或消息序号改变，请重新打开会话")
    message = messages[index]
    if message.get("role") != "assistant" or expected != message_snapshot(message):
        raise LookupError("回复或来源已改变，请重新打开会话")
    if message.get("generation_status") == "failed":
        raise ValueError("本次没有生成回答，不能把失败通知当作科研断言核查")
    if not isinstance(message.get("content"), str) or not isinstance(message.get("sources") or [], list):
        raise ValueError("已保存回复格式无法判读")
    if len(json.dumps(expected, ensure_ascii=False, allow_nan=False)) > 2_000_000:
        raise ValueError("回复快照超过处理上限")
    return sid, index, message, message_fingerprint(message)


def cached_report(message, fingerprint):
    report = message.get("claim_review")
    return report if isinstance(report, dict) and report.get("fingerprint") == fingerprint else None


def select_claim(body, message, entries):
    """客户端只给保存提示的位置；在最新快照内唯一映射，不让句号借位。"""
    if 'qualifier_span' in body and 'claim_id' in body:
        raise ValueError('不能同时指定候选句编号与限定提示')
    if 'qualifier_span' not in body:
        if 'claim_id' not in body:return None, None
        cid=body['claim_id']
        if type(cid) is not int or cid<1:raise ValueError('单句编号无效')
        selected=next((c for c in entries if c['id']==cid),None)
        if selected is None:raise ValueError('所选句不在本次候选范围内')
        return selected, None
    pair=body['qualifier_span'];text=message.get('content')
    if (message.get('scoped') is not True or not isinstance(text,str) or len(text)>MAX_TEXT
        or not isinstance(pair,list) or len(pair)!=2 or any(type(n) is not int for n in pair)
        or not 0<=pair[0]<pair[1]<=len(text)):
        raise ValueError('限定提示位置无效或不属于已保存单篇回复')
    from app.backend.method_qualifiers import bound_entries
    audit=message.get('citation_audit')
    report=audit.get('qualifier_review') if isinstance(audit,dict) else None
    qualifiers=bound_entries(report,text,message.get('sources'))
    rows=[e for e in (qualifiers or []) if e['span']==pair]
    if len(rows)!=1:raise ValueError('限定提示已改变、无法唯一绑定或尚未保存，请重新打开会话')
    qualifier=rows[0]
    claims=[c for c in entries if c['span'][0]<=pair[0]<pair[1]<=c['span'][1]]
    if len(claims)!=1 or not set(qualifier['cited_numbers']).issubset(claims[0]['citations']):
        raise ValueError('限定提示未唯一对应可核查候选句，不代填附近句子或来源')
    return claims[0], dict(locator='saved_qualifier_span',qualifier_span=list(pair),qualifier_kind=qualifier['kind'])


def run_review(body, store=None):
    """网络调用在会话锁外；限制同时核查数，重复点击不生成并发报告。"""
    from app.backend.chat import build_llm_client
    store = store or get_store()
    sid, index, message, fingerprint = _target(store, body)
    key = (str(store.dir.resolve()), sid, index)
    with _guard:
        if key in _running or len(_running) >= 2:
            return {"status": "busy", "error": "核查正在运行，请稍后重试"}
        _running.add(key)
    try:
        # 单句沿已展示报告；主动整答重跑才采用新版分句。
        single = 'claim_id' in body or 'qualifier_span' in body
        entries, sources, coverage = prepare(message,partition_version=None if single else 2)
        selected, selection_origin = select_claim(body, message, entries)
        selected_id = selected['id'] if selected is not None else None
        pending = [selected] if selected is not None else entries
        client, unavailable = (None, "")
        if any(not c["reason"] for c in pending):
            try:
                client, unavailable = build_llm_client()
            except Exception:
                unavailable = "模型配置无法读取"
        reviewer = SourceClaimReviewer()
        result = (reviewer.review_single_indexed(selected, sources, client) if selection_origin is not None
                  else reviewer.review_single(selected, sources, client) if selected is not None
                  else reviewer.review(entries, sources, client))
        from app.backend.claim_scope import apply_qualifier_scope
        scope_pending,scope_blocked=apply_qualifier_scope(result.entries,sources,scoped=message.get('scoped'))
        result.model_reviewed=max(0,result.model_reviewed-scope_blocked)
        if scope_pending and not result.reason:
            result.reason='模型建议已保留，同句原文的限定范围仍待核实；不以字面差异判定语义错误'
        for entry in result.entries:
            entry.update(prompt_id=result.prompt_id, prompt_version=result.prompt_version, prompt_digest=result.prompt_digest,
                         review_model=str(getattr(client, "model", "") or "")[:200])
        if selected is not None:
            updated_model_reviewed = result.model_reviewed
            prior = cached_report(message, fingerprint)
            previous = {e.get("id"): e for e in prior.get("entries", []) if isinstance(e, dict)} if prior else {}
            merged = []
            for claim in entries:
                old = previous.get(claim["id"])
                if claim["id"] == selected_id:
                    merged.append(result.entries[0])
                elif old and all(old.get(k) == claim[k] for k in ("text", "span", "citations")):
                    kept = dict(old)
                    kept.setdefault("prompt_id", prior.get("prompt_id", "旧报告未记录"))
                    kept.setdefault("prompt_version", prior.get("prompt_version", ""))
                    kept.setdefault("prompt_digest", prior.get("prompt_digest", ""))
                    kept.setdefault("review_model", prior.get("model", ""))
                    merged.append(kept)
                else:
                    from core.numeric_evidence import unknown_number_check
                    merged.append(dict(claim, verdict="unknown", evidence=[],
                                       number_check=unknown_number_check(),
                                       reason=claim.get("reason") or "本次只核查所选句，此句尚未核查"))
            result.entries = merged
            result.model_reviewed = sum(e.get("verdict") in {"supported", "contradicted", "insufficient", "non_claim"}
                                        for e in merged)
            coverage = dict(coverage, selection={"claim_id": selected_id, "model_reviewed": updated_model_reviewed, "scope": "本次仅更新所选句，其余有效绑定历史结果保留", **(selection_origin or {})})
        report = {"version": 1, "claim_partition_version": coverage["claim_partition_version"], "fingerprint": fingerprint,
                  "report_id": uuid.uuid4().hex,
                  "created_at": datetime.now().isoformat(timespec="seconds"),
                  "scope": SCOPE, "coverage": coverage, "entries": result.entries,
                  "model_reviewed": result.model_reviewed,
                  "model": str(getattr(client, "model", "") or "")[:200],
                  "prompt_id": result.prompt_id, "prompt_version": result.prompt_version, "prompt_digest": result.prompt_digest,
                  "reason": result.reason or "", "state": "advisory" if result.model_reviewed else "unknown"}
        if unavailable and (selected is not None or not result.model_reviewed):
            # build_llm_client 的原因由产品生成，不记录服务端异常正文。
            report["reason"] = "当前模型不可用，本次核查支持关系未知；已绑定的其它历史结果仍保留，请在设置中检查模型连接"
        saved = store.set_message_review(sid, index, fingerprint, report)
        if saved == "changed":
            return {"status": "changed", "error": "核查期间回复或来源已改变，未保存报告"}
        if saved != "saved":
            return {"status": "storage_error", "error": "核查已运行但报告保存失败", "report": report}
        return {"status": "ok", "report": report}
    finally:
        with _guard:
            _running.discard(key)


def report_markdown(report, *, sources=None):
    lines = ["# 回复证据核查", "", report["scope"], "", f"时间：{report['created_at']}",
             f"模型：{report.get('model') or '未调用'}", f"提示词：{report.get('prompt_version') or '未调用'} / {report.get('prompt_digest') or '无'}",
             f"回复绑定：{report['fingerprint']}", "", report.get("reason") or "",
             "覆盖范围：" + json.dumps(report["coverage"], ensure_ascii=False), ""]
    for entry in report["entries"]:
        lines += [f"## 候选句 {entry['id']}（字符 {entry['span'][0]}~{entry['span'][1]}）", "", entry["text"], "",
                  LABELS.get(entry["verdict"], LABELS["unknown"]), entry.get("reason") or ""]
        if 'scope_review' in entry:
            from app.backend.claim_scope import bound_scope_entries
            hints=bound_scope_entries(entry,sources)
            lines += ["", "限定范围仍待核实；原模型分项建议保留，字面差异本身不证明语义错误。"]
            if hints:
                for hint in hints:
                    lines += ["限定差异候选："+hint['claim']]
                    for check in hint['source_checks']:
                        for candidate in check['candidates']:
                            fence='`'*max(3,max((len(m[0])+1 for m in re.finditer(r'`+',candidate['raw'])),default=3))
                            lines += [f"原文 [{check['n']}]（仅限定字面候选）：",fence+'text',candidate['raw'],fence]
            else:lines += ["限定记录未能与当前原答/来源重绑，范围状态未知；不代填原文。"]
        if entry.get("prompt_version"):
            lines += ["该句提示词：" + entry.get("prompt_id", "旧报告未记录") + " / " + entry["prompt_version"] + " / " + entry.get("prompt_digest", ""),
                      "该句模型：" + entry.get("review_model", "") ]
        lines.extend(entry.get("warnings") or [])
        check = entry.get("number_check")
        if isinstance(check, dict):
            lines += ["", "数值证据：" + (check.get("reason") or "未完成核对"), check.get("scope") or "",
                      "核对值：" + "、".join(n["raw"] for n in check.get("values", [])),
                      "缺少同值：" + "、".join(n["raw"] for n in check.get("missing", []))]
        else:
            lines += ["", "数值证据未记录；可重新核查，旧报告不代表已核对数值。"]
        if entry.get("parts"):
            lines += ["", "逐项模型建议（仍需人工核对支持关系）："]
            for i, part in enumerate(entry["parts"], 1):
                fence = '`' * max(3, max((len(m[0])+1 for m in re.finditer(r'`+', part['text'])), default=3))
                lines += [f"{i}. {LABELS.get(part['verdict'], LABELS['unknown'])}", fence+"text", part["text"], fence,
                          part["reason"], "对应原文引句序号：" + ("、".join(map(str, part["evidence"])) or "未提供")]
        else:
            lines += ["", "未记录有效逐项结果，不代表已逐项核对。"]
        for quote_index, ev in enumerate(entry["evidence"], 1):
            src = ev["source"]
            fence = '`' * max(3, max((len(m[0]) + 1 for m in re.finditer(r'`+', ev['quote'])), default=3))
            label = ("模型选择的原文片段 " + ev.get("evidence_id", "")
                     if ev.get("quote_origin") == "catalog_selection" else
                     "原文空白候选" if ev.get("quote_match") == "whitespace_candidate" else "原文")
            if ev.get("quote_match") == "whitespace_candidate":
                lines += ["", "模型返回引句未逐字复制；仅折叠ASCII空白，以下为唯一定位的原窗字符：", "模型引句：", fence + "text", str(ev.get("model_quote") or ""), fence]
            lines += ["", f"引句 {quote_index} · {label} [{ev['n']}]：", fence + "text", ev["quote"], fence,
                      "来源：" + json.dumps(src, ensure_ascii=False)]
        lines.append("")
    return "\n".join(lines)


def register_claim_review_routes(app):
    from fastapi import HTTPException
    from fastapi.responses import PlainTextResponse

    def target(body):
        try:
            return _target(get_store(), body)
        except LookupError as exc:
            raise HTTPException(409, str(exc))
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/chat/claim-review/status")
    async def status(body: dict):
        _, _, message, fingerprint = target(body)
        report = cached_report(message, fingerprint)
        if report is not None:
            from app.backend.claim_revision import cached_revision
            return {"status": "ok", "report": report, "revision": cached_revision(message, fingerprint)}
        entries, _, coverage = prepare(message)
        from core.numeric_evidence import unknown_number_check
        preview = {"scope": SCOPE, "coverage": coverage, "model_reviewed": 0,
                   "reason": "尚未调用模型，可选择单句或核查整条回复", "state": "unknown",
                   "entries": [dict(c, verdict="unknown", evidence=[], number_check=unknown_number_check(),
                                    reason=c.get("reason") or "尚未调用模型核查此句") for c in entries]}
        return {"status": "ok", "report": None, "preview": preview}

    @app.post("/api/chat/claim-review/run")
    async def run(body: dict):
        target(body)
        try:
            return await asyncio.to_thread(run_review, body)
        except LookupError as exc:
            raise HTTPException(409, str(exc))
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/chat/claim-review/qualifier-run")
    async def qualifier_run(body: dict):
        # 独立地址让旧后端返回404，避免不识别新定位字段时跑整答。
        if 'qualifier_span' not in body or 'claim_id' in body:
            raise HTTPException(400, '限定单句入口必须提供唯一提示位置')
        return await run(body)

    @app.post("/api/chat/claim-review/export")
    async def export(body: dict):
        _, _, message, fingerprint = target(body)
        report = cached_report(message, fingerprint)
        if report is None or body.get("report_id") != report.get("report_id"):
            raise HTTPException(409, "报告已改变或尚未保存，请重新打开核查结果")
        return PlainTextResponse(report_markdown(report,sources=message.get("sources")), headers={"Content-Disposition": 'attachment; filename="claim-review.md"'})


    @app.post("/api/chat/claim-review/revise")
    async def revise(body: dict):
        from app.backend.claim_revision import run_revision
        target(body)
        try:
            return await asyncio.to_thread(run_revision, body)
        except LookupError as exc:
            raise HTTPException(409, str(exc))
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/chat/claim-review/qualifier-revise")
    async def qualifier_revise(body: dict):
        if 'qualifier_span' not in body or 'claim_id' in body:
            raise HTTPException(400,'限定草稿入口必须提供唯一保存提示')
        from app.backend.claim_revision import run_revision
        target(body)
        try:
            return await asyncio.to_thread(run_revision,body,preserve_qualifier=True)
        except LookupError as exc:
            raise HTTPException(409,str(exc))
        except (ValueError,TypeError) as exc:
            raise HTTPException(400,str(exc))

    @app.post("/api/chat/claim-review/revision-export")
    async def revision_export(body: dict):
        from app.backend.claim_revision import cached_revision, revision_markdown
        _, _, message, fingerprint = target(body)
        draft = cached_revision(message, fingerprint)
        if draft is None or body.get("revision_id") != draft.get("revision_id"):
            raise HTTPException(409, "草稿已改变或尚未保存，请重新打开结果")
        return PlainTextResponse(revision_markdown(draft,sources=message.get("sources")), headers={"Content-Disposition": 'attachment; filename="claim-revision.md"'})
